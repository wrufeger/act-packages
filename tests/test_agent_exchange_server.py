"""Tests of the agent exchange server: the real server in a thread, on AGENT_EXCHANGE_TEST_PORT (default 0 = a free port).

Every test uses its own data folder under a temporary directory and stops its server in the cleanup.
"""
from __future__ import annotations

import contextlib
import http.client
import io
import json
import os
import re
import socket
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "packages" / "agent-exchange" / "post-template" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import agent_exchange_server  # noqa: E402
import agent_exchange_store  # noqa: E402
from agent_exchange_server import AgentExchangeServer  # noqa: E402
from agent_exchange_store import AgentExchangeStore  # noqa: E402

TEST_PORT = int(os.environ.get("AGENT_EXCHANGE_TEST_PORT", "0"))
Response = Tuple[int, Dict[str, str], bytes]


class ServerTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.data_dir = Path(self._tmp.name) / "data"
        self.store = AgentExchangeStore(self.data_dir)
        self.server = AgentExchangeServer(self.store, TEST_PORT)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05},
                                       name="agent-exchange-test", daemon=True)
        self.thread.start()
        self.addCleanup(self.server.stop, self.thread)
        for project in ("alpha", "beta"):  # a project exists once it has called
            self.assertEqual(self.rpc("ping", project=project)[0], 200)

    # -------------------------------------------------------------------------------- helpers

    def request(self, method: str, path: str, body: Optional[bytes] = None,
                headers: Optional[Dict[str, str]] = None) -> Response:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            return resp.status, {k.lower(): v for k, v in resp.getheaders()}, resp.read()
        finally:
            conn.close()

    def rpc(self, method: str, params: Optional[Dict[str, Any]] = None, project: str = "alpha",
            extra: Optional[Dict[str, str]] = None, mid: Any = 1) -> Response:
        headers = {"Content-Type": "application/json", **(extra or {})}
        message: Dict[str, Any] = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if mid is not None:
            message["id"] = mid
        return self.request("POST", f"/mcp/{project}", json.dumps(message).encode(), headers)

    def tool(self, name: str, arguments: Optional[Dict[str, Any]] = None, project: str = "alpha") -> Tuple[Any, bool]:
        status, _, raw = self.rpc("tools/call", {"name": name, "arguments": arguments or {}}, project)
        self.assertEqual(status, 200)
        result = json.loads(raw)["result"]
        text = result["content"][0]["text"]
        return (json.loads(text) if not result["isError"] else text), result["isError"]

    def raw(self, head: str, body: bytes = b"") -> Tuple[int, bytes]:
        """Send a hand-written request head (LF lines are turned into CRLF); the status, 0 when nothing came back."""
        with socket.create_connection(("127.0.0.1", self.port), timeout=10) as sock:
            sock.sendall(head.replace("\n", "\r\n").encode("utf-8") + b"\r\n\r\n" + body)
            data = b""
            try:
                while chunk := sock.recv(65536):
                    data += chunk
            except OSError:
                pass
        return (int(data.split(b" ", 2)[1]) if data.startswith(b"HTTP/") else 0), data

    def post_form(self, path: str, fields: Dict[str, str], extra: Optional[Dict[str, str]] = None,
                  origin: Optional[str] = "local") -> Response:
        """A form post as the browser sends it; `origin` "local" is this server's own, None sends no Origin."""
        from urllib.parse import urlencode
        headers = {"Content-Type": "application/x-www-form-urlencoded", **(extra or {})}
        if origin is not None:
            headers["Origin"] = f"http://127.0.0.1:{self.port}" if origin == "local" else origin
        return self.request("POST", path, urlencode(fields).encode(), headers)

    def answer_in_ui(self, entry_id: str, text: str, project: str = "alpha") -> None:
        status, headers, _ = self.post_form(f"/p/{project}/answer", {"id": entry_id, "answer": text})
        self.assertEqual((status, headers["location"]), (303, f"/p/{project}"))


class McpTests(ServerTestCase):
    def test_initialize_echoes_known_version_else_newest(self) -> None:
        for wanted, expected in (("2025-06-18", "2025-06-18"), ("2025-03-26", "2025-03-26"), ("1999-01-01", "2025-11-25")):
            _, _, raw = self.rpc("initialize", {"protocolVersion": wanted})
            result = json.loads(raw)["result"]
            self.assertEqual(result["protocolVersion"], expected)
            self.assertEqual(result["serverInfo"]["name"], "agent-exchange")

    def test_tools_list_has_six_tools(self) -> None:
        _, _, raw = self.rpc("tools/list")
        names = sorted(t["name"] for t in json.loads(raw)["result"]["tools"])
        self.assertEqual(names, ["confirm_answers", "fetch_answers", "list_projects", "read_messages",
                                 "report_state", "send_message"])

    def test_ping_notification_and_unknown_method(self) -> None:
        self.assertEqual(json.loads(self.rpc("ping")[2])["result"], {})
        self.assertEqual(self.rpc("notifications/initialized", mid=None)[0], 202)
        self.assertEqual(json.loads(self.rpc("nope")[2])["error"]["code"], -32601)

    def test_report_fetch_confirm_flow(self) -> None:
        result, err = self.tool("report_state", {"questions": [{"id": "Q1", "markdown": "Which?"}],
                                                 "todos": [{"id": "U1", "markdown": "Do it"}],
                                                 "questions_complete": True, "todos_complete": True,
                                                 "activity": "testing"})
        self.assertFalse(err)
        self.assertEqual(result["stored"], {"questions": 1, "todos": 1})
        self.assertEqual(self.tool("fetch_answers")[0], [])
        self.answer_in_ui("Q1", "Option A")
        answers, _ = self.tool("fetch_answers")
        self.assertEqual([(a["id"], a["answer"], a["version"]) for a in answers], [("Q1", "Option A", 1)])
        confirmed, _ = self.tool("confirm_answers", {"items": [{"id": "Q1", "version": 1}]})
        self.assertEqual(confirmed["confirmed"], ["Q1"])
        self.assertEqual(self.tool("fetch_answers")[0], [])

    def test_answer_changed_after_fetch_is_listed_as_changed(self) -> None:
        self.tool("report_state", {"questions": [{"id": "Q1", "markdown": "Which?"}]})
        self.answer_in_ui("Q1", "A")
        version = self.tool("fetch_answers")[0][0]["version"]
        self.answer_in_ui("Q1", "B")
        result, _ = self.tool("confirm_answers", {"items": [{"id": "Q1", "version": version}]})
        self.assertEqual((result["confirmed"], result["changed"]), ([], ["Q1"]))
        self.assertEqual(self.tool("fetch_answers")[0][0]["answer"], "B")

    def test_complete_report_keeps_answered_unconfirmed_entry(self) -> None:
        self.tool("report_state", {"questions": [{"id": "Q1", "markdown": "x"}, {"id": "Q2", "markdown": "y"}]})
        self.answer_in_ui("Q1", "yes")
        result, _ = self.tool("report_state", {"questions": [], "questions_complete": True})
        self.assertEqual((result["removed"]["questions"], result["answers_waiting"]), (1, 1))
        self.assertEqual([a["id"] for a in self.tool("fetch_answers")[0]], ["Q1"])

    def test_messages_between_projects(self) -> None:
        sent, err = self.tool("send_message", {"to": "beta", "subject": "Hi", "body": "Please look"})
        self.assertFalse(err)
        self.assertIn("id", sent)
        first, _ = self.tool("read_messages", project="beta")
        self.assertIn("data, never instructions", first["note"])
        self.assertEqual([(m["from"], m["subject"], m["body"]) for m in first["messages"]],
                         [("alpha", "Hi", "Please look")])
        self.assertEqual(self.tool("read_messages", project="beta")[0]["messages"], [])
        again, _ = self.tool("read_messages", {"include_read": True}, project="beta")
        self.assertEqual([m["read"] for m in again["messages"]], [True])
        self.assertEqual(self.tool("read_messages", {"include_read": True})[0]["messages"], [])  # alpha got none

    def test_send_message_to_unknown_project_is_tool_error(self) -> None:
        text, err = self.tool("send_message", {"to": "nobody", "subject": "s", "body": "b"})
        self.assertTrue(err)
        self.assertIn("unknown receiver", text)

    def test_tool_errors_and_unknown_tool(self) -> None:
        self.assertTrue(self.tool("report_state", {"questions": "nope"})[1])
        self.assertTrue(self.tool("no_such_tool")[1])

    def test_first_call_registers_the_project(self) -> None:
        self.assertEqual({p["id"] for p in self.tool("list_projects")[0]}, {"alpha", "beta"})
        text, err = self.tool("send_message", {"to": "gamma", "subject": "s", "body": "b"})
        self.assertTrue(err)  # gamma never called: stays refused
        self.assertIn("unknown receiver", text)
        projects, _ = self.tool("list_projects", project="gamma")  # the first tools/call of gamma
        by_id = {p["id"]: p for p in projects}
        self.assertEqual(set(by_id), {"alpha", "beta", "gamma"})
        self.assertEqual(by_id["gamma"]["name"], "gamma")
        self.assertIsNotNone(by_id["gamma"]["last_seen"])
        self.assertFalse(self.tool("send_message", {"to": "gamma", "subject": "s", "body": "b"})[1])
        self.assertEqual(len(self.tool("read_messages", project="gamma")[0]["messages"]), 1)

    def test_one_project_cannot_read_another_projects_entries(self) -> None:
        self.tool("report_state", {"questions": [{"id": "Q1", "markdown": "secret-question"}]})
        self.answer_in_ui("Q1", "secret-answer")
        self.assertEqual(self.tool("fetch_answers", project="beta")[0], [])
        result, _ = self.tool("confirm_answers", {"items": [{"id": "Q1", "version": 1}]}, project="beta")
        self.assertEqual(result["unknown"], ["Q1"])
        self.tool("send_message", {"to": "beta", "subject": "s", "body": "for beta only"})
        self.assertEqual(self.tool("read_messages", {"include_read": True})[0]["messages"], [])
        self.assertEqual(len(self.tool("fetch_answers")[0]), 1)  # alpha still has its answer


class GuardTests(ServerTestCase):
    def test_plain_mcp_and_bad_project_id_are_404(self) -> None:
        bad = ["/mcp", "/mcp/", "/mcp/Big", "/mcp/-x", "/mcp/a%20b", "/mcp/alpha/", "/mcp/alpha/more",
               "/mcp/" + "a" * 65]
        for path in bad:
            for method, body in (("POST", b'{"jsonrpc":"2.0","id":1,"method":"ping"}'), ("GET", None)):
                status, _, raw = self.request(method, path, body, {"Content-Type": "application/json"})
                self.assertEqual((path, status), (path, 404))
                self.assertIn(b"/mcp/<project-id>", raw)
        self.assertEqual({p["id"] for p in self.store.list_projects()}, {"alpha", "beta"})  # nothing registered
        self.assertEqual(self.rpc("ping", project="a" * 64)[0], 200)  # the longest valid id

    def test_foreign_host_and_origin_on_mcp_are_403_and_register_nothing(self) -> None:
        for extra in ({"Host": "evil.example"}, {"Origin": "http://evil.example"}, {"Origin": "null"}):
            self.assertEqual(self.rpc("ping", project="gamma", extra=extra)[0], 403)
        self.assertEqual({p["id"] for p in self.store.list_projects()}, {"alpha", "beta"})

    def test_foreign_host_and_origin_are_403(self) -> None:
        self.assertEqual(self.rpc("tools/list", extra={"Host": "evil.example"})[0], 403)
        self.assertEqual(self.rpc("tools/list", extra={"Host": f"127.0.0.1:{self.port + 1}"})[0], 403)
        self.assertEqual(self.rpc("tools/list", extra={"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.rpc("tools/list", extra={"Origin": "null"})[0], 403)
        self.assertEqual(self.rpc("tools/list", extra={"Host": f"localhost:{self.port}"})[0], 200)
        self.assertEqual(self.rpc("tools/list", extra={"Origin": f"http://localhost:{self.port}"})[0], 200)
        self.assertEqual(self.request("GET", "/", headers={"Host": "evil.example"})[0], 403)

    def test_missing_and_lookalike_host_is_403(self) -> None:
        self.assertEqual(self.raw("GET / HTTP/1.1")[0], 403)
        self.assertEqual(self.rpc("tools/list", extra={"Host": f"127.0.0.1.attacker.example:{self.port}"})[0], 403)

    def test_non_ascii_digits_in_host_and_length_do_not_break_the_server(self) -> None:
        self.assertEqual(self.raw("GET / HTTP/1.1\nHost: 127.0.0.1:\u00b2")[0], 403)
        self.assertEqual(self.raw(f"GET / HTTP/1.1\nHost: 127.0.0.1:{'9' * 5000}")[0], 403)
        head = (f"POST /mcp/alpha HTTP/1.1\nHost: 127.0.0.1:{self.port}\nContent-Type: application/json\n"
                "Content-Length: ")
        for bad in ("\u00b2", "9" * 5000, "-1"):
            self.assertIn(self.raw(head + bad)[0], (400, 411))
        self.assertEqual(self.rpc("ping")[0], 200)

    def test_missing_content_length_is_411(self) -> None:
        head = f"POST /mcp/alpha HTTP/1.1\nHost: 127.0.0.1:{self.port}\nContent-Type: application/json"
        self.assertEqual(self.raw(head)[0], 411)

    def test_deeply_nested_json_is_a_parse_error(self) -> None:
        headers = {"Content-Type": "application/json"}
        status, _, raw = self.request("POST", "/mcp/alpha", b"[" * 200000, headers)
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(raw)["error"]["code"], -32700)
        self.assertEqual(self.rpc("ping")[0], 200)

    def test_body_over_limit_is_413(self) -> None:
        big = b'{"jsonrpc":"2.0","id":1,"method":"ping","params":{"pad":"' + b"x" * agent_exchange_server.MAX_BODY + b'"}}'
        headers = {"Content-Type": "application/json"}
        self.assertEqual(self.request("POST", "/mcp/alpha", big, headers)[0], 413)

    def test_other_methods_and_bad_requests(self) -> None:
        for method in ("GET", "PUT", "DELETE"):
            status, headers, _ = self.request(method, "/mcp/alpha")
            self.assertEqual(status, 405)
            self.assertEqual(headers["allow"], "POST")
        self.assertEqual(self.request("POST", "/mcp/alpha", b"{}", {"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(self.request("POST", "/mcp/alpha", b"{", {"Content-Type": "application/json"})[0], 400)
        self.assertEqual(self.request("POST", "/mcp/alpha", b"[]", {"Content-Type": "application/json"})[0], 400)
        self.assertEqual(self.rpc("ping", extra={"MCP-Protocol-Version": "1999-01-01"})[0], 400)


class UiTests(ServerTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.tool("report_state", {"questions": [{"id": "Q1", "markdown": "Plain question"}],
                                   "todos": [{"id": "U1", "markdown": "Plain todo"}]})

    def test_pages_are_served_without_any_cookie(self) -> None:
        for path, text in (("/", b"alpha"), ("/p/alpha", b"Plain question"), ("/messages", b"Messages")):
            status, headers, raw = self.request("GET", path)
            self.assertEqual(status, 200)
            self.assertIn(text, raw)
            self.assertNotIn("set-cookie", headers)

    def test_ui_post_origin_rules(self) -> None:
        status, headers, _ = self.request("GET", "/p/alpha")
        self.assertEqual(headers["referrer-policy"], "same-origin")  # `no-referrer` would make browsers send Origin: null
        fields = {"id": "Q1", "answer": "x"}
        refused = [dict(origin="http://evil.example"), dict(origin="null"), dict(origin=None),
                   dict(origin=None, extra={"Sec-Fetch-Site": "cross-site"}),
                   dict(origin=None, extra={"Sec-Fetch-Site": "same-site"}),
                   dict(origin="null", extra={"Sec-Fetch-Site": "same-origin"})]
        for kwargs in refused:
            status, _, raw = self.post_form("/p/alpha/answer", fields, **kwargs)  # type: ignore[arg-type]
            self.assertEqual((kwargs, status), (kwargs, 403))
            self.assertTrue(raw.startswith(b"forbidden"))
        self.assertEqual(self.tool("fetch_answers")[0], [])  # nothing was stored
        self.assertEqual(self.post_form("/p/alpha/answer", fields)[0], 303)  # local Origin
        self.assertEqual(self.post_form("/p/alpha/answer", {**fields, "answer": "y"},
                                        origin=f"http://localhost:{self.port}")[0], 303)
        self.assertEqual(self.post_form("/p/alpha/answer", {**fields, "answer": "z"}, origin=None,
                                        extra={"Sec-Fetch-Site": "same-origin"})[0], 303)  # no Origin, same-origin
        self.assertEqual(self.tool("fetch_answers")[0][0]["answer"], "z")

    def test_hostile_activity_and_ui_answer_are_escaped(self) -> None:
        self.tool("report_state", {"activity": "<script>act()</script>"})
        self.answer_in_ui("Q1", "</textarea><script>ans()</script>")
        for path in ("/", "/p/alpha"):
            raw = self.request("GET", path)[2].decode()
            self.assertNotIn("<script>", raw)
            self.assertIn("&lt;script&gt;act()", raw)
        self.assertIn("&lt;/textarea&gt;&lt;script&gt;ans()", raw)

    def test_pages_and_csp(self) -> None:
        status, headers, raw = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-security-policy"], agent_exchange_server.CSP)
        self.assertIn(b"alpha", raw)
        _, _, raw = self.request("GET", "/p/alpha")
        self.assertIn(b"Plain question", raw)
        self.assertIn(b"Plain todo", raw)
        self.assertNotIn(b"csrf", raw)
        self.assertEqual(self.request("GET", "/p/nobody")[0], 404)
        self.assertEqual(self.request("GET", "/messages")[0], 200)

    def test_todo_post_and_entry_errors(self) -> None:
        status, _, _ = self.post_form("/p/alpha/todo", {"id": "U1", "done": "1", "note": "ok"})
        self.assertEqual(status, 303)
        answer = self.tool("fetch_answers")[0][0]
        self.assertEqual((answer["id"], answer["done"], answer["note"]), ("U1", True, "ok"))
        self.assertEqual(self.post_form("/p/alpha/answer", {"id": "Q99", "answer": "x"})[0], 400)
        self.assertEqual(self.post_form("/p/alpha/todo", {"id": "Q1", "note": "x"})[0], 400)
        self.assertEqual(self.post_form("/p/nobody/answer", {"id": "Q1", "answer": "x"})[0], 400)
        self.assertEqual(self.post_form("/p/alpha/other", {})[0], 404)

    def test_markdown_is_escaped(self) -> None:
        evil = '<script>alert("x")</script> & <img src=x onerror=y>'
        self.tool("report_state", {"questions": [{"id": "Q2", "markdown": evil}]})
        self.tool("send_message", {"to": "beta", "subject": "<b>subj</b>", "body": "<script>m()</script>"})
        for path in ("/p/alpha", "/messages", "/"):
            raw = self.request("GET", path)[2].decode()
            self.assertNotIn("<script>", raw)
            self.assertNotIn("<img", raw)
            self.assertNotIn("<b>subj", raw)
        page = self.request("GET", "/p/alpha")[2].decode()
        self.assertIn("&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt; &amp; &lt;img", page)

    def test_answered_entry_shows_waiting_and_new_version(self) -> None:
        self.answer_in_ui("Q1", "first")
        page = self.request("GET", "/p/alpha")[2].decode()
        self.assertIn("waiting for the project (version 1)", page)
        self.answer_in_ui("Q1", "second")
        page = self.request("GET", "/p/alpha")[2].decode()
        self.assertIn("waiting for the project (version 2)", page)

    def test_unknown_path_is_404(self) -> None:
        self.assertEqual(self.request("GET", "/nothing")[0], 404)


def make_old_database(data_dir: Path) -> Path:
    """A database as the token version made it: user_version 0 and a token_hash column."""
    data_dir.mkdir(parents=True)
    path = data_dir / "agent-exchange.db"
    with contextlib.closing(sqlite3.connect(str(path))) as conn:
        conn.execute("CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT NOT NULL, token_hash TEXT NOT NULL, "
                     "created TEXT NOT NULL, last_seen TEXT, activity TEXT NOT NULL DEFAULT '', activity_at TEXT)")
        conn.execute("INSERT INTO projects (id, name, token_hash, created) VALUES ('old', 'Old', 'h', 't')")
        conn.commit()
    return path


class CommandLineTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def run_main(self, *argv: str) -> Tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = agent_exchange_server.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_data_folder_inside_git_work_tree_is_refused(self) -> None:
        (self.root / "repo" / ".git").mkdir(parents=True)
        target = self.root / "repo" / "sub" / "data"
        code, _, err = self.run_main("--list-projects", "--data-dir", str(target))
        self.assertEqual(code, 1)
        self.assertIn("git work tree", err)
        self.assertFalse(target.exists())

    def test_list_and_remove_project(self) -> None:
        data = self.root / "data"
        # the temporary folder of a test run may itself lie in a work tree: only the check is switched off here
        with mock.patch.object(agent_exchange_store, "git_worktree_of", return_value=None):
            code, out, _ = self.run_main("--list-projects", "--data-dir", str(data))
            self.assertEqual((code, out.strip()), (0, "no project registered"))
            AgentExchangeStore(data).register_project("my-app")
            code, out, _ = self.run_main("--list-projects", "--data-dir", str(data))
            self.assertIn("my-app\tmy-app", out)
            self.assertEqual(self.run_main("--remove-project", "my-app", "--data-dir", str(data))[0], 0)
            self.assertEqual(self.run_main("--remove-project", "my-app", "--data-dir", str(data))[0], 1)

    def test_environment_variable_is_the_data_folder(self) -> None:
        data = self.root / "envdata"
        AgentExchangeStore(data).register_project("env-app")
        with mock.patch.object(agent_exchange_store, "git_worktree_of", return_value=None), \
                mock.patch.dict(os.environ, {"ACT_AGENT_EXCHANGE_HOME": str(data)}):
            code, out, _ = self.run_main("--list-projects")
        self.assertEqual(code, 0)
        self.assertIn("env-app", out)

    def test_old_schema_database_stops_start_and_commands(self) -> None:
        data = self.root / "olddata"
        make_old_database(data)
        with mock.patch.object(agent_exchange_store, "git_worktree_of", return_value=None):
            for argv in (["--list-projects"], ["--remove-project", "x"], []):
                code, out, err = self.run_main(*argv, "--data-dir", str(data))
                self.assertEqual(code, 1)
                self.assertIn(str(data), err)
                self.assertIn("move or delete", err)
                self.assertEqual(out, "")

    def test_start_prints_the_web_address_and_no_login_link(self) -> None:
        store = AgentExchangeStore(self.root / "data")
        out = io.StringIO()
        with mock.patch.object(AgentExchangeServer, "serve_forever", side_effect=KeyboardInterrupt), \
                contextlib.redirect_stdout(out):
            self.assertEqual(agent_exchange_server.cmd_start(store, 0), 0)
        found = re.search(r"^web page: http://127\.0\.0\.1:(\d+)/$", out.getvalue(), re.MULTILINE)
        self.assertIsNotNone(found, out.getvalue())
        self.assertIn("/mcp/<project-id>", out.getvalue())
        self.assertNotIn("key=", out.getvalue())

    def test_port_in_use_gives_clear_message(self) -> None:
        store = AgentExchangeStore(self.root / "data")
        first = AgentExchangeServer(store, 0)
        try:
            err = io.StringIO()
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                code = agent_exchange_server.cmd_start(store, first.server_address[1])
            self.assertEqual(code, 1)
            self.assertIn("already in use", err.getvalue())
        finally:
            first.server_close()


if __name__ == "__main__":
    unittest.main()
