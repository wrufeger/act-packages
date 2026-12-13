"""Tests of the agent exchange store: projects, entries, answers, messages. Everything runs in a temporary folder."""
from __future__ import annotations

import contextlib
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "packages" / "agent-exchange" / "post-template" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import agent_exchange_store  # noqa: E402
from agent_exchange_store import AgentExchangeStore, StoreError  # noqa: E402


def user_version(data_dir: Path) -> int:
    with contextlib.closing(sqlite3.connect(str(data_dir / "agent-exchange.db"))) as conn:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])


class StoreTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name) / "data"
        self.store = AgentExchangeStore(self.dir)
        self.store.register_project("alpha")
        self.store.register_project("beta")


class ProjectTests(StoreTestCase):
    def test_register_validates_and_is_idempotent(self) -> None:
        for bad in ("", "Big", "-x", "a b", "a" * 65, "alpha\n", None):
            with self.assertRaises(StoreError):
                self.store.register_project(bad)  # type: ignore[arg-type]
        before = {p["id"]: p for p in self.store.list_projects()}
        self.store.register_project("alpha")
        after = {p["id"]: p for p in self.store.list_projects()}
        self.assertEqual(set(after), {"alpha", "beta"})
        self.assertEqual((after["alpha"]["name"], after["alpha"]["created"]),
                         (before["alpha"]["name"], before["alpha"]["created"]))
        self.assertIsNotNone(after["alpha"]["last_seen"])

    def test_schema_version_is_2_and_survives_reopening(self) -> None:
        self.store.report_state("alpha", [{"id": "Q1", "markdown": "kept"}])
        self.assertEqual(user_version(self.dir), 2)
        reopened = AgentExchangeStore(self.dir)
        view = reopened.project_view("alpha")
        assert view is not None
        self.assertEqual([q["id"] for q in view["questions"]], ["Q1"])
        self.assertEqual(user_version(self.dir), 2)

    def test_old_schema_database_is_refused_and_left_alone(self) -> None:
        old = Path(self._tmp.name) / "old"
        old.mkdir()
        path = old / "agent-exchange.db"
        with contextlib.closing(sqlite3.connect(str(path))) as conn:
            conn.execute("CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT NOT NULL, token_hash TEXT NOT NULL, "
                         "created TEXT NOT NULL, last_seen TEXT, activity TEXT NOT NULL DEFAULT '', activity_at TEXT)")
            conn.commit()
        before = path.read_bytes()
        with self.assertRaises(StoreError) as caught:
            AgentExchangeStore(old)
        self.assertIn(str(old), str(caught.exception))
        self.assertIn("move or delete", str(caught.exception))
        self.assertIn("earlier version", str(caught.exception))
        self.assertEqual(path.read_bytes(), before)  # no migration, no silent change
        self.assertEqual(user_version(old), 0)
        with contextlib.closing(sqlite3.connect(str(path))) as conn:
            self.assertEqual([r[1] for r in conn.execute("PRAGMA table_info(projects)")][2], "token_hash")

    def test_newer_schema_database_is_refused_and_left_alone(self) -> None:
        newer = Path(self._tmp.name) / "newer"
        AgentExchangeStore(newer).register_project("kept")
        path = newer / "agent-exchange.db"
        with contextlib.closing(sqlite3.connect(str(path))) as conn:
            conn.execute("PRAGMA user_version=3")
        before = path.read_bytes()
        with self.assertRaises(StoreError) as caught:
            AgentExchangeStore(newer)
        self.assertIn("made by a newer version of agent-exchange; update the package", str(caught.exception))
        self.assertIn(str(newer), str(caught.exception))
        self.assertNotIn("earlier version", str(caught.exception))
        self.assertEqual((path.read_bytes(), user_version(newer)), (before, 3))
        with contextlib.closing(sqlite3.connect(str(path))) as conn:  # version 1 counts as earlier
            conn.execute("PRAGMA user_version=1")
        with self.assertRaises(StoreError) as caught:
            AgentExchangeStore(newer)
        self.assertIn("earlier version", str(caught.exception))

    def test_project_limit_refuses_the_next_project_and_registers_nothing(self) -> None:
        self.assertEqual(agent_exchange_store.MAX_PROJECTS, 100)
        with mock.patch.object(agent_exchange_store, "MAX_PROJECTS", 3):
            self.store.register_project("gamma")  # the third
            with self.assertRaises(agent_exchange_store.ProjectLimitError) as caught:
                self.store.register_project("delta")
            self.assertEqual(str(caught.exception), "project limit reached (3 projects); remove one with "
                                                    "--remove-project <id>")
            self.assertEqual([p["id"] for p in self.store.list_projects()], ["alpha", "beta", "gamma"])
            self.store.register_project("alpha")  # a known project is only marked seen
            self.store.remove_project("beta")
            self.store.register_project("delta")
        self.assertEqual(len(self.store.list_projects()), 3)

    def test_remove_project_drops_entries_and_messages(self) -> None:
        self.store.report_state("alpha", questions=[{"id": "Q1", "markdown": "x"}])
        self.store.send_message("beta", "alpha", "s", "b")
        self.assertTrue(self.store.remove_project("alpha"))
        self.assertFalse(self.store.remove_project("alpha"))
        self.assertEqual([p["id"] for p in self.store.list_projects()], ["beta"])
        self.assertIsNone(self.store.project_view("alpha"))
        self.assertEqual(self.store.latest_messages(), [])

    def test_git_worktree_of(self) -> None:
        repo = Path(self._tmp.name) / "repo"
        (repo / ".git").mkdir(parents=True)
        self.assertEqual(agent_exchange_store.git_worktree_of(repo / "deep" / "data"), repo.resolve())


class EntryTests(StoreTestCase):
    def test_report_stores_replaces_and_removes(self) -> None:
        result = self.store.report_state("alpha", [{"id": "Q1", "markdown": "one"}, {"id": "Q2", "markdown": "two"}],
                                         [{"id": "U1", "markdown": "t"}], True, True, "working")
        self.assertEqual(result["stored"], {"questions": 2, "todos": 1})
        self.store.report_state("alpha", [{"id": "Q1", "markdown": "one changed"}], None, True, False)
        view = self.store.project_view("alpha")
        assert view is not None
        self.assertEqual([(q["id"], q["markdown"]) for q in view["questions"]], [("Q1", "one changed")])
        self.assertEqual(len(view["todos"]), 1)  # todos_complete was false: kept
        self.assertEqual(view["activity"], "working")

    def test_answered_entry_survives_complete_report_and_markdown_change(self) -> None:
        self.store.report_state("alpha", [{"id": "Q1", "markdown": "one"}])
        self.store.save_answer("alpha", "Q1", "yes")
        result = self.store.report_state("alpha", [{"id": "Q2", "markdown": "two"}], None, True)
        self.assertEqual(result["removed"]["questions"], 0)
        self.assertEqual(result["answers_waiting"], 1)
        self.store.report_state("alpha", [{"id": "Q1", "markdown": "rewritten"}])
        view = self.store.project_view("alpha")
        assert view is not None
        q1 = [q for q in view["questions"] if q["id"] == "Q1"][0]
        self.assertEqual((q1["markdown"], q1["answer"]), ("one", "yes"))

    def test_validation_refuses_and_stores_nothing(self) -> None:
        bad_lists = [
            [{"id": "1bad", "markdown": "x"}], [{"id": "Q1"}], ["Q1"], "no",
            [{"id": "Q1", "markdown": "x"}, {"id": "Q1", "markdown": "y"}],
            [{"id": "Q1", "markdown": "x" * 50_001}],
            [{"id": f"Q{i}", "markdown": "x"} for i in range(201)],
        ]
        for bad in bad_lists:
            with self.assertRaises(StoreError, msg=str(bad)[:40]):
                self.store.report_state("alpha", bad)
        with self.assertRaises(StoreError):
            self.store.report_state("alpha", [{"id": "Q1", "markdown": "x"}], [{"id": "Q1", "markdown": "y"}])
        with self.assertRaises(StoreError):
            self.store.report_state("alpha", [{"id": "Q1", "markdown": "ok"}], activity="a" * 1001)
        view = self.store.project_view("alpha")
        assert view is not None
        self.assertEqual(view["questions"], [])

    def test_answer_fetch_confirm_removes_question(self) -> None:
        self.store.report_state("alpha", [{"id": "Q1", "markdown": "one"}])
        self.assertEqual(self.store.fetch_answers("alpha"), [])
        saved = self.store.save_answer("alpha", "Q1", "  yes  ")
        assert saved is not None
        self.assertEqual((saved["changed"], saved["version"], saved["entry"]["answer"]), (True, 1, "yes"))
        first = self.store.fetch_answers("alpha")
        self.assertEqual([(a["id"], a["kind"], a["answer"], a["version"]) for a in first], [("Q1", "question", "yes", 1)])
        self.assertEqual(self.store.fetch_answers("alpha"), first)  # repeats until confirmed
        self.assertEqual(self.store.confirm_answers("alpha", [{"id": "Q1", "version": 1}])["confirmed"], ["Q1"])
        self.assertEqual(self.store.fetch_answers("alpha"), [])
        view = self.store.project_view("alpha")
        assert view is not None
        self.assertEqual(view["questions"], [])
        self.assertIsNone(self.store.save_answer("alpha", "Q1", "late"))  # confirmed and removed: not found
        self.assertIsNone(self.store.save_todo("alpha", "Q1", True, ""))  # wrong kind: not found

    def test_changed_answer_raises_version_and_is_not_confirmed(self) -> None:
        self.store.report_state("alpha", [{"id": "Q1", "markdown": "one"}])
        self.store.save_answer("alpha", "Q1", "yes")
        same = self.store.save_answer("alpha", "Q1", "yes")  # same text: no new version
        assert same is not None
        self.assertEqual((same["changed"], same["version"]), (False, 1))
        newer = self.store.save_answer("alpha", "Q1", "no")
        assert newer is not None
        self.assertEqual((newer["changed"], newer["version"]), (True, 2))
        result = self.store.confirm_answers("alpha", [{"id": "Q1", "version": 1}, {"id": "Q9", "version": 1}])
        self.assertEqual((result["confirmed"], result["changed"], result["unknown"]), ([], ["Q1"], ["Q9"]))
        self.assertEqual(self.store.fetch_answers("alpha")[0]["version"], 2)

    def test_empty_answer_or_unchecked_empty_todo_withdraws_the_entry(self) -> None:
        self.store.report_state("alpha", [{"id": "Q1", "markdown": "one"}], [{"id": "U1", "markdown": "t"}])
        self.store.save_answer("alpha", "Q1", "yes")
        self.store.save_todo("alpha", "U1", True, "")
        self.assertEqual([a["id"] for a in self.store.fetch_answers("alpha")], ["Q1", "U1"])  # ready at once
        for saved in (self.store.save_answer("alpha", "Q1", " \n "), self.store.save_todo("alpha", "U1", False, "  ")):
            assert saved is not None
            self.assertEqual((saved["changed"], saved["version"], saved["entry"]["answered_at"]), (True, 2, None))
        self.assertEqual(self.store.fetch_answers("alpha"), [])
        view = self.store.project_view("alpha")
        assert view is not None
        self.assertEqual([(e["id"], e["version"], e["answered_at"]) for e in view["questions"] + view["todos"]],
                         [("Q1", 2, None), ("U1", 2, None)])
        self.assertEqual(self.store.confirm_answers("alpha", [{"id": "Q1", "version": 1}])["changed"], ["Q1"])
        still = self.store.save_answer("alpha", "Q1", "")  # still empty: no new version
        assert still is not None
        self.assertEqual((still["changed"], still["version"]), (False, 2))
        entry = self.store.get_entry("alpha", "Q1")
        assert entry is not None
        self.assertEqual(entry["version"], 2)
        self.assertIsNone(self.store.get_entry("alpha", "nope"))

    def test_todo_done_is_deleted_note_only_stays_open(self) -> None:
        self.store.report_state("alpha", None, [{"id": "U1", "markdown": "a"}, {"id": "U2", "markdown": "b"}])
        self.store.save_todo("alpha", "U1", True, "")
        self.store.save_todo("alpha", "U2", False, "later")
        answers = {a["id"]: a for a in self.store.fetch_answers("alpha")}
        self.assertTrue(answers["U1"]["done"])
        self.assertEqual(answers["U2"]["note"], "later")
        self.store.confirm_answers("alpha", [{"id": "U1", "version": answers["U1"]["version"]},
                                             {"id": "U2", "version": answers["U2"]["version"]}])
        view = self.store.project_view("alpha")
        assert view is not None
        self.assertEqual([(t["id"], t["note"], t["answered_at"]) for t in view["todos"]], [("U2", "", None)])
        self.assertEqual(self.store.fetch_answers("alpha"), [])

    def test_confirm_validates_items(self) -> None:
        for bad in (None, "x", [{"id": "Q1"}], [{"id": "Q1", "version": True}], [{"id": 1, "version": 1}]):
            with self.assertRaises(StoreError):
                self.store.confirm_answers("alpha", bad)

    def test_projects_are_isolated(self) -> None:
        self.store.report_state("alpha", [{"id": "Q1", "markdown": "one"}])
        self.store.save_answer("alpha", "Q1", "yes")
        self.assertEqual(self.store.fetch_answers("beta"), [])
        self.assertEqual(self.store.confirm_answers("beta", [{"id": "Q1", "version": 1}])["unknown"], ["Q1"])
        self.assertEqual(len(self.store.fetch_answers("alpha")), 1)

    def test_overview_counts(self) -> None:
        self.store.report_state("alpha", [{"id": "Q1", "markdown": "a"}, {"id": "Q2", "markdown": "b"}],
                                [{"id": "U1", "markdown": "c"}])
        self.store.save_answer("alpha", "Q1", "yes")
        self.store.send_message("beta", "alpha", "s", "b")
        row = [r for r in self.store.overview() if r["id"] == "alpha"][0]
        self.assertEqual((row["open_questions"], row["open_todos"], row["answers_waiting"], row["unread_messages"]),
                         (1, 1, 1, 1))


class MessageTests(StoreTestCase):
    def test_send_read_marks_read(self) -> None:
        message_id = self.store.send_message("alpha", "beta", "hello", "body")
        first = self.store.read_messages("beta")
        self.assertEqual([(m["id"], m["from"], m["subject"], m["read"]) for m in first],
                         [(message_id, "alpha", "hello", False)])
        self.assertEqual(self.store.read_messages("beta"), [])
        again = self.store.read_messages("beta", include_read=True)
        self.assertEqual([(m["id"], m["read"]) for m in again], [(message_id, True)])
        self.assertEqual(self.store.read_messages("alpha", include_read=True), [])

    def test_unknown_receiver_and_limits(self) -> None:
        with self.assertRaises(StoreError):
            self.store.send_message("alpha", "nobody", "s", "b")
        with self.assertRaises(StoreError):
            self.store.send_message("alpha", None, "s", "b")
        for subject, body in (("", "b"), ("s", ""), ("s" * 201, "b"), ("s", "b" * 20_001), (1, "b")):
            with self.assertRaises(StoreError):
                self.store.send_message("alpha", "beta", subject, body)

    def test_cap_drops_oldest_read_first(self) -> None:
        with mock.patch.object(agent_exchange_store, "MAX_KEPT_MESSAGES", 3):
            first = self.store.send_message("alpha", "beta", "m1", "b")
            self.store.send_message("alpha", "beta", "m2", "b")
            self.store.read_messages("beta")  # m1 and m2 are read now
            self.store.send_message("alpha", "beta", "m3", "b")
            self.store.send_message("alpha", "beta", "m4", "b")
        subjects = [m["subject"] for m in self.store.read_messages("beta", include_read=True)]
        self.assertEqual(subjects, ["m2", "m3", "m4"])
        self.assertNotIn(first, [m["id"] for m in self.store.latest_messages()])


if __name__ == "__main__":
    unittest.main()
