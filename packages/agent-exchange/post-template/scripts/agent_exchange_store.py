"""SQLite store of the agent-exchange package: projects, open entries (questions and todos), messages.

Standard library only. One connection per call, guarded by one lock, so the store is safe with a threading HTTP
server. Only the SHA-256 of a project token is stored; the token itself exists once, as the result of `add_project`.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import threading
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

PROJECT_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
ENTRY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9._-]{0,63}$")
MAX_MARKDOWN = 50_000
MAX_ITEMS = 200
MAX_SUBJECT = 200
MAX_BODY = 20_000
MAX_ACTIVITY = 1000
MAX_NAME = 200
MAX_TOKEN = 256
MAX_KEPT_MESSAGES = 10_000
LATEST_MESSAGES = 200
KINDS = ("question", "todo")

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    token_hash TEXT NOT NULL,
    created TEXT NOT NULL,
    last_seen TEXT,
    activity TEXT NOT NULL DEFAULT '',
    activity_at TEXT
);
CREATE TABLE IF NOT EXISTS entries (
    project TEXT NOT NULL,
    id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('question', 'todo')),
    markdown TEXT NOT NULL,
    answer TEXT NOT NULL DEFAULT '',
    done INTEGER NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT '',
    version INTEGER NOT NULL DEFAULT 0,
    answered_at TEXT,
    reported_at TEXT NOT NULL,
    PRIMARY KEY (project, id)
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    from_project TEXT NOT NULL,
    to_project TEXT NOT NULL,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    sent_at TEXT NOT NULL,
    read_at TEXT
);
CREATE INDEX IF NOT EXISTS messages_to ON messages (to_project, id);
"""


class StoreError(Exception):
    """A refused call; the text is safe to show to the caller (never contains a token)."""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def env_name(project_id: str) -> str:
    """Name of the environment variable that holds the token of a project."""
    return "ACT_AGENT_EXCHANGE_TOKEN_" + re.sub(r"[^A-Z0-9_]", "_", project_id.upper())


def default_data_dir() -> Path:
    override = os.environ.get("ACT_AGENT_EXCHANGE_HOME")
    return Path(override) if override else Path.home() / ".act-agent-exchange"


def git_worktree_of(path: Path) -> Optional[Path]:
    """The nearest folder at or above `path` that has a `.git` entry, or None."""
    resolved = path.resolve()
    for folder in (resolved, *resolved.parents):
        if (folder / ".git").exists():
            return folder
    return None


def check_project_id(value: Any) -> str:
    if not isinstance(value, str) or not PROJECT_RE.match(value):
        raise StoreError("project id must match ^[a-z0-9][a-z0-9._-]{0,63}$")
    return value


def _text(value: Any, name: str, limit: int, required: bool = False) -> str:
    if not isinstance(value, str):
        raise StoreError(f"`{name}` must be a text")
    if len(value) > limit:
        raise StoreError(f"`{name}` is longer than {limit} characters")
    if required and not value.strip():
        raise StoreError(f"`{name}` must not be empty")
    return value


def _entries(value: Any, name: str) -> Dict[str, str]:
    """Validate a list of {id, markdown}; returns id -> markdown, in order."""
    if value is None:
        return {}
    if not isinstance(value, list):
        raise StoreError(f"`{name}` must be a list")
    if len(value) > MAX_ITEMS:
        raise StoreError(f"`{name}` has more than {MAX_ITEMS} items")
    out: Dict[str, str] = {}
    for item in value:
        if not isinstance(item, dict):
            raise StoreError(f"every item of `{name}` must be an object with `id` and `markdown`")
        entry_id = item.get("id")
        if not isinstance(entry_id, str) or not ENTRY_RE.match(entry_id):
            raise StoreError(f"an id in `{name}` must match ^[A-Za-z][A-Za-z0-9._-]{{0,63}}$")
        if entry_id in out:
            raise StoreError(f"id {entry_id!r} appears twice in `{name}`")
        out[entry_id] = _text(item.get("markdown"), "markdown", MAX_MARKDOWN)
    return out


class AgentExchangeStore:
    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.data_dir, 0o700)
        except OSError:
            pass
        self.path = self.data_dir / "agent-exchange.db"
        self._lock = threading.Lock()
        with closing(self._connect()) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(SCHEMA)

    # ------------------------------------------------------------------ plumbing

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        return conn

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        """One write transaction on a fresh connection; rolled back on any error."""
        with self._lock, closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")

    # ------------------------------------------------------------------ projects

    def add_project(self, project_id: str, name: Optional[str] = None) -> str:
        """Create a project and return its token. The token is not kept anywhere, only its hash."""
        check_project_id(project_id)
        label = _text(name if name else project_id, "name", MAX_NAME, required=True)
        token = secrets.token_urlsafe(32)
        with self._tx() as conn:
            if conn.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone():
                raise StoreError(f"project {project_id!r} exists already")
            conn.execute("INSERT INTO projects (id, name, token_hash, created) VALUES (?,?,?,?)",
                         (project_id, label, hash_token(token), now()))
        return token

    def remove_project(self, project_id: str) -> bool:
        with self._tx() as conn:
            found = conn.execute("DELETE FROM projects WHERE id=?", (project_id,)).rowcount > 0
            if found:
                conn.execute("DELETE FROM entries WHERE project=?", (project_id,))
                conn.execute("DELETE FROM messages WHERE to_project=? OR from_project=?", (project_id, project_id))
        return found

    def project_exists(self, project_id: str) -> bool:
        with self._lock, closing(self._connect()) as conn:
            return conn.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone() is not None

    def list_projects(self) -> List[Dict[str, Any]]:
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute("SELECT id, name, created, last_seen FROM projects ORDER BY id").fetchall()
        return [dict(r) for r in rows]

    def authenticate(self, token: str) -> Optional[str]:
        """The project id of a token, or None. Compares hashes in constant time over all projects."""
        if not isinstance(token, str) or not token or len(token) > MAX_TOKEN:
            return None
        wanted = hash_token(token)
        found: Optional[str] = None
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute("SELECT id, token_hash FROM projects").fetchall()
        for row in rows:
            if hmac.compare_digest(row["token_hash"], wanted):
                found = row["id"]
        return found

    def touch(self, project_id: str) -> None:
        with self._tx() as conn:
            conn.execute("UPDATE projects SET last_seen=? WHERE id=?", (now(), project_id))

    # ------------------------------------------------------------------ entries (project side)

    def report_state(self, project_id: str, questions: Any = None, todos: Any = None,
                     questions_complete: Any = False, todos_complete: Any = False,
                     activity: Any = None) -> Dict[str, Any]:
        lists = {"question": _entries(questions, "questions"), "todo": _entries(todos, "todos")}
        both = set(lists["question"]) & set(lists["todo"])
        if both:
            raise StoreError(f"id {sorted(both)[0]!r} is listed as question and as todo")
        complete = {"question": questions_complete is True, "todo": todos_complete is True}
        if activity is not None:
            _text(activity, "activity", MAX_ACTIVITY)
        stored = {"questions": 0, "todos": 0}
        removed = {"questions": 0, "todos": 0}
        stamp = now()
        with self._tx() as conn:
            for kind, items in lists.items():
                label = kind + "s"
                for entry_id, markdown in items.items():
                    row = conn.execute("SELECT kind, markdown, answered_at FROM entries WHERE project=? AND id=?",
                                       (project_id, entry_id)).fetchone()
                    if row is None:
                        conn.execute("INSERT INTO entries (project, id, kind, markdown, reported_at) "
                                     "VALUES (?,?,?,?,?)", (project_id, entry_id, kind, markdown, stamp))
                    elif row["answered_at"] is None:
                        conn.execute("UPDATE entries SET kind=?, markdown=?, reported_at=? "
                                     "WHERE project=? AND id=?", (kind, markdown, stamp, project_id, entry_id))
                    stored[label] += 1
                if complete[kind]:
                    rows = conn.execute("SELECT id FROM entries WHERE project=? AND kind=? AND answered_at IS NULL",
                                        (project_id, kind)).fetchall()
                    for row in rows:
                        if row["id"] not in items:
                            conn.execute("DELETE FROM entries WHERE project=? AND id=?", (project_id, row["id"]))
                            removed[label] += 1
            if activity is not None:
                conn.execute("UPDATE projects SET activity=?, activity_at=? WHERE id=?",
                             (activity, stamp, project_id))
            waiting = conn.execute("SELECT COUNT(*) FROM entries WHERE project=? AND answered_at IS NOT NULL",
                                   (project_id,)).fetchone()[0]
        return {"stored": stored, "removed": removed, "answers_waiting": waiting}

    def fetch_answers(self, project_id: str) -> List[Dict[str, Any]]:
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute("SELECT * FROM entries WHERE project=? AND answered_at IS NOT NULL "
                                "ORDER BY answered_at, id", (project_id,)).fetchall()
        return [{"id": r["id"], "kind": r["kind"], "answer": r["answer"], "done": bool(r["done"]),
                 "note": r["note"], "version": r["version"], "answered_at": r["answered_at"]} for r in rows]

    def confirm_answers(self, project_id: str, items: Any) -> Dict[str, Any]:
        if not isinstance(items, list) or len(items) > MAX_ITEMS:
            raise StoreError(f"`items` must be a list of at most {MAX_ITEMS} objects with `id` and `version`")
        checked = []
        for item in items:
            version = item.get("version") if isinstance(item, dict) else None
            entry_id = item.get("id") if isinstance(item, dict) else None
            if not isinstance(entry_id, str) or isinstance(version, bool) or not isinstance(version, int):
                raise StoreError("every item needs a text `id` and an integer `version`")
            checked.append((entry_id, version))
        confirmed: List[str] = []
        changed: List[str] = []
        unknown: List[str] = []
        with self._tx() as conn:
            for entry_id, version in checked:
                row = conn.execute("SELECT kind, done, version, answered_at FROM entries WHERE project=? AND id=?",
                                   (project_id, entry_id)).fetchone()
                if row is None:
                    unknown.append(entry_id)
                elif row["answered_at"] is None or row["version"] != version:
                    changed.append(entry_id)
                elif row["kind"] == "todo" and not row["done"]:
                    conn.execute("UPDATE entries SET note='', answered_at=NULL WHERE project=? AND id=?",
                                 (project_id, entry_id))
                    confirmed.append(entry_id)
                else:
                    conn.execute("DELETE FROM entries WHERE project=? AND id=?", (project_id, entry_id))
                    confirmed.append(entry_id)
        return {"confirmed": confirmed, "changed": changed, "unknown": unknown}

    # ------------------------------------------------------------------ messages

    def send_message(self, sender: str, to: Any, subject: Any, body: Any) -> int:
        if not isinstance(to, str) or not self.project_exists(to):
            raise StoreError("unknown receiver: use list_projects for the project ids")
        _text(subject, "subject", MAX_SUBJECT, required=True)
        _text(body, "body", MAX_BODY, required=True)
        with self._tx() as conn:
            cursor = conn.execute("INSERT INTO messages (from_project, to_project, subject, body, sent_at) "
                                  "VALUES (?,?,?,?,?)", (sender, to, subject, body, now()))
            message_id = int(cursor.lastrowid or 0)
            excess = conn.execute("SELECT COUNT(*) FROM messages WHERE to_project=?", (to,)).fetchone()[0] \
                - MAX_KEPT_MESSAGES
            if excess > 0:  # oldest read ones go first, then the oldest of all
                conn.execute("DELETE FROM messages WHERE id IN (SELECT id FROM messages WHERE to_project=? "
                             "ORDER BY (read_at IS NULL), id LIMIT ?)", (to, excess))
        return message_id

    def read_messages(self, project_id: str, include_read: bool = False) -> List[Dict[str, Any]]:
        """Messages for a project, oldest first; the unread ones returned are marked read."""
        with self._tx() as conn:
            query = "SELECT * FROM messages WHERE to_project=?"
            if include_read is not True:
                query += " AND read_at IS NULL"
            rows = conn.execute(f"SELECT * FROM ({query} ORDER BY id DESC LIMIT ?) ORDER BY id",
                                (project_id, LATEST_MESSAGES)).fetchall()
            unread = [r["id"] for r in rows if r["read_at"] is None]
            for message_id in unread:
                conn.execute("UPDATE messages SET read_at=? WHERE id=?", (now(), message_id))
        return [{"id": r["id"], "from": r["from_project"], "subject": r["subject"], "body": r["body"],
                 "sent_at": r["sent_at"], "read": r["read_at"] is not None} for r in rows]

    def latest_messages(self) -> List[Dict[str, Any]]:
        """For the UI: the newest messages between all projects, newest first."""
        with self._lock, closing(self._connect()) as conn:
            rows = conn.execute("SELECT * FROM messages ORDER BY id DESC LIMIT ?", (LATEST_MESSAGES,)).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------ UI side

    def overview(self) -> List[Dict[str, Any]]:
        with self._lock, closing(self._connect()) as conn:
            projects = conn.execute("SELECT id, name, last_seen, activity FROM projects ORDER BY id").fetchall()
            out = []
            for p in projects:
                counts = {"open_questions": 0, "open_todos": 0, "answers_waiting": 0}
                for r in conn.execute("SELECT kind, answered_at IS NOT NULL AS answered, COUNT(*) AS n FROM entries "
                                      "WHERE project=? GROUP BY kind, answered", (p["id"],)):
                    if r["answered"]:
                        counts["answers_waiting"] += r["n"]
                    else:
                        counts["open_questions" if r["kind"] == "question" else "open_todos"] += r["n"]
                unread = conn.execute("SELECT COUNT(*) FROM messages WHERE to_project=? AND read_at IS NULL",
                                      (p["id"],)).fetchone()[0]
                out.append({**dict(p), **counts, "unread_messages": unread})
        return out

    def project_view(self, project_id: str) -> Optional[Dict[str, Any]]:
        with self._lock, closing(self._connect()) as conn:
            project = conn.execute("SELECT id, name, last_seen, activity, activity_at FROM projects WHERE id=?",
                                   (project_id,)).fetchone()
            if project is None:
                return None
            rows = conn.execute("SELECT * FROM entries WHERE project=? ORDER BY reported_at, id LIMIT ?",
                                (project_id, 2 * MAX_ITEMS)).fetchall()
        entries = [dict(r) for r in rows]
        return {**dict(project), "questions": [e for e in entries if e["kind"] == "question"],
                "todos": [e for e in entries if e["kind"] == "todo"]}

    def save_answer(self, project_id: str, entry_id: str, answer: str) -> bool:
        """The human's answer to a question. A changed answer of an unconfirmed entry raises its version."""
        _text(answer, "answer", MAX_MARKDOWN)
        return self._human_save(project_id, entry_id, "question", answer.strip(), False)

    def save_todo(self, project_id: str, entry_id: str, done: bool, note: str) -> bool:
        _text(note, "note", MAX_MARKDOWN)
        return self._human_save(project_id, entry_id, "todo", "", bool(done), note.strip())

    def _human_save(self, project_id: str, entry_id: str, kind: str, answer: str, done: bool,
                    note: str = "") -> bool:
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM entries WHERE project=? AND id=? AND kind=?",
                               (project_id, entry_id, kind)).fetchone()
            if row is None:
                raise StoreError("no such entry")
            if (row["answer"], bool(row["done"]), row["note"]) == (answer, done, note):
                return False
            answered = bool(answer) if kind == "question" else (done or bool(note))
            conn.execute("UPDATE entries SET answer=?, done=?, note=?, version=version+1, answered_at=? "
                         "WHERE project=? AND id=?",
                         (answer, int(done), note, now() if answered else None, project_id, entry_id))
        return True
