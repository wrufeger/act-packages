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

    def save_json(self, path: str, fields: Dict[str, str]) -> Tuple[int, Any]:
        """A form post as the page script sends it: Accept JSON; returns the status and the decoded body."""
        status, _, raw = self.post_form(path, fields, extra={"Accept": "application/json"})
        return status, json.loads(raw)

    def save_json_with(self, path: str, fields: Dict[str, str], extra: Optional[Dict[str, str]] = None,
                       origin: Optional[str] = "local") -> Tuple[int, Any]:
        status, _, raw = self.post_form(path, fields, {"Accept": "application/json", **(extra or {})}, origin)
        return status, json.loads(raw)

    def live(self, path: str) -> Dict[str, Dict[str, str]]:
        """The entries of a live endpoint by key."""
        status, headers, raw = self.request("GET", path)
        self.assertEqual(status, 200)
        self.assertTrue(headers["content-type"].startswith("application/json"))
        return {e["key"]: e for e in json.loads(raw)["entries"]}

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
            for method, body in (("POST", b'{"jsonrpc":"2.0","id":1,"method":"ping"}'), ("GET", None),
                                 ("PUT", b"{}"), ("DELETE", None)):
                status, _, raw = self.request(method, path, body, {"Content-Type": "application/json"})
                self.assertEqual((path, method, status), (path, method, 404))
                self.assertIn(b"/mcp/<project-id>", raw)
                if method != "GET":  # a JSON caller gets a JSON-RPC error
                    self.assertEqual(json.loads(raw)["error"]["message"], agent_exchange_server.MCP_FORM)
        self.assertEqual({p["id"] for p in self.store.list_projects()}, {"alpha", "beta"})  # nothing registered
        self.assertEqual(self.rpc("ping", project="a" * 64)[0], 200)  # the longest valid id

    def test_post_to_other_paths_is_404_with_the_mcp_hint(self) -> None:
        for path in ("/", "/MCP/alpha", "/messages", "/p/alpha", "/app.js", "/nothing"):
            status, _, raw = self.request("POST", path, b"{}", {"Content-Type": "application/json"})
            self.assertEqual((path, status), (path, 404))
            self.assertEqual(json.loads(raw)["error"]["message"], agent_exchange_server.MCP_FORM)
            status, headers, raw = self.post_form(path, {"a": "b"}, origin=None)  # no Origin: still 404, not 403
            self.assertEqual((path, status), (path, 404))
            self.assertTrue(headers["content-type"].startswith("text/plain"))
            self.assertIn(b"/mcp/<project-id>", raw)
        self.assertEqual({p["id"] for p in self.store.list_projects()}, {"alpha", "beta"})

    def test_project_limit_is_403_and_registers_nothing(self) -> None:
        for number in range(agent_exchange_store.MAX_PROJECTS - 2):
            self.store.register_project(f"p{number}")
        self.assertEqual(len(self.store.list_projects()), 100)
        status, _, raw = self.rpc("ping", project="one-too-many")
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(raw)["error"]["message"],
                         "project limit reached (100 projects); remove one with --remove-project <id>")
        self.assertEqual(len(self.store.list_projects()), 100)
        self.assertFalse(self.store.project_exists("one-too-many"))
        self.assertEqual(self.rpc("ping", project="alpha")[0], 200)  # a known project still works
        self.assertTrue(self.store.remove_project("p0"))
        self.assertEqual(self.rpc("ping", project="one-too-many")[0], 200)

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
        for method in ("PUT", "DELETE"):  # no project id: not found, like POST and GET
            self.assertEqual(self.request(method, "/mcp")[0], 404)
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
            if kwargs["origin"] is None:  # a foreign Origin is refused by the guard
                status, body = self.save_json_with("/p/alpha/answer", fields, **kwargs)  # type: ignore[arg-type]
                self.assertEqual((kwargs, status, body["ok"]), (kwargs, 403, False))  # the same refusal as JSON
                self.assertTrue(body["error"].startswith("forbidden"))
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
        self.assertEqual(headers["content-security-policy"],
                         "default-src 'none'; style-src 'unsafe-inline'; script-src 'self'; connect-src 'self'; "
                         "form-action 'self'; frame-ancestors 'none'")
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
        # the same errors for the page script: the status of the form path, a JSON body
        for path, fields in (("/p/alpha/answer", {"id": "Q99", "answer": "x"}), ("/p/alpha/todo", {"id": "Q1"}),
                             ("/p/nobody/answer", {"id": "Q1", "answer": "x"})):
            status, body = self.save_json(path, fields)
            self.assertEqual((path, status, body["ok"]), (path, 400, False))
            self.assertIn("no such", body["error"])
        status, headers, raw = self.request("POST", "/p/alpha/answer", b"{}", {
            "Origin": f"http://127.0.0.1:{self.port}", "Content-Type": "application/json",
            "Accept": "application/json"})
        self.assertEqual((status, json.loads(raw)["ok"]), (415, False))
        status, body = self.save_json("/p/alpha/todo", {"id": "U1", "done": "1", "note": "n"})
        self.assertEqual((status, body["ok"], body["version"]), (200, True, 2))

    def test_markdown_is_escaped(self) -> None:
        evil = '<script>alert("x")</script> & <img src=x onerror=y> [l](http://evil.example)'
        self.tool("report_state", {"questions": [{"id": "Q2", "markdown": evil}]})
        self.tool("send_message", {"to": "beta", "subject": "<b>subj</b>", "body": "<script>m()</script>"})
        for path in ("/p/alpha", "/messages", "/", "/live/p/alpha"):
            raw = self.request("GET", path)[2].decode()
            self.assertNotIn("<script>", raw)
            self.assertNotIn("<img", raw)
            self.assertNotIn("<b>subj", raw)
            self.assertNotIn("<a ", raw.replace('<a href="/', ""))  # no anchor but the page's own links
        page = self.request("GET", "/p/alpha")[2].decode()
        self.assertIn("&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt; &amp; &lt;img", page)
        self.assertIn("l (http://evil.example)", page)
        for text in re.findall(r"<script[^>]*>", page):  # the only script tag loads the page script
            self.assertEqual(text, '<script src="/app.js" defer>')

    def test_pages_have_no_inline_script_or_handler(self) -> None:
        self.tool("send_message", {"to": "beta", "subject": "s", "body": "b"})
        for path in ("/", "/p/alpha", "/messages"):
            raw = self.request("GET", path)[2].decode()
            self.assertEqual(re.findall(r"<script[^>]*>[^<]*</script>", raw), ['<script src="/app.js" defer></script>'])
            self.assertIsNone(re.search(r"\son[a-z]+=", raw), path)
            self.assertIn("data-live=", raw)
            self.assertIn("server not reachable", raw)

    def test_question_text_is_rendered_with_badges_and_without_answer_label(self) -> None:
        markdown = ("---\nid: Q1\ncreated: 2026-12-13T10:20:30\nsecret: hidden-key\n---\n# Title\n\n- **one**\n- two\n\n"
                    "```\n**kept** <b>\n```\n\n**Answer:**\nthe label and this are cut")
        self.tool("report_state", {"questions": [{"id": "Q1", "markdown": markdown}]})
        page = self.request("GET", "/p/alpha")[2].decode()
        self.assertIn('<span class="badge">Q1</span><span class="badge">2026-12-13 10:20</span>', page)
        self.assertIn("<h3>Title</h3><ul><li><strong>one</strong></li><li>two</li></ul>", page)
        self.assertIn("<pre><code>**kept** &lt;b&gt;</code></pre>", page)
        for hidden in ("hidden-key", "the label and this are cut", "secret"):
            self.assertNotIn(hidden, page)
        self.assertIn('<span class="badge">U1</span></div>', page)  # no front matter: the reported id, no date

    def test_app_js_and_its_headers(self) -> None:
        status, headers, raw = self.request("GET", "/app.js")
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "text/javascript; charset=utf-8")
        self.assertEqual(headers["x-content-type-options"], "nosniff")
        self.assertEqual(headers["cache-control"], "no-store")
        self.assertIn(b"saving", raw)
        self.assertEqual(self.request("GET", "/app.js", headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(self.request("GET", "/app.js", headers={"Origin": "http://evil.example"})[0], 403)

    def test_live_endpoints_are_guarded_and_send_no_cors_headers(self) -> None:
        for path in ("/live/projects", "/live/p/alpha", "/live/messages", "/app.js", "/"):
            status, headers, _ = self.request("GET", path)
            self.assertEqual(status, 200)
            self.assertFalse([h for h in headers if h.startswith("access-control-")], path)
            self.assertEqual(self.request("GET", path, headers={"Host": "evil.example"})[0], 403)
            self.assertEqual(self.request("GET", path, headers={"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.request("GET", "/live/p/nobody")[0], 404)
        self.assertEqual(self.request("GET", "/live/p/alpha/more")[0], 404)

    def test_live_project_entries_follow_the_server(self) -> None:
        first = self.live("/live/p/alpha")
        self.assertEqual(list(first), ["question:Q1", "todo:U1"])  # server order: questions, then todos
        self.assertIn('data-key="question:Q1" data-rev="' + first["question:Q1"]["rev"] + '"',
                      first["question:Q1"]["html"])
        self.assertIn("Plain question", first["question:Q1"]["html"])
        self.tool("report_state", {"questions": [{"id": "Q2", "markdown": "New one"}]})  # a new entry appears
        second = self.live("/live/p/alpha")
        self.assertEqual(list(second), ["question:Q1", "question:Q2", "todo:U1"])
        self.assertEqual(second["question:Q1"]["rev"], first["question:Q1"]["rev"])  # unchanged: same rev
        self.answer_in_ui("Q1", "mine")  # the rev changes after a save, and the badge shows up
        third = self.live("/live/p/alpha")
        self.assertNotEqual(third["question:Q1"]["rev"], second["question:Q1"]["rev"])
        self.assertIn("waiting for the project (version 1)", third["question:Q1"]["html"])
        self.assertEqual(third["question:Q2"]["rev"], second["question:Q2"]["rev"])
        self.tool("confirm_answers", {"items": [{"id": "Q1", "version": 1}]})  # confirmed: gone
        self.assertEqual(list(self.live("/live/p/alpha")), ["question:Q2", "todo:U1"])

    def test_live_rev_changes_with_each_part(self) -> None:
        revs = [self.live("/live/p/alpha")["todo:U1"]["rev"]]
        self.save_json("/p/alpha/todo", {"id": "U1", "note": "n"})
        revs.append(self.live("/live/p/alpha")["todo:U1"]["rev"])
        self.save_json("/p/alpha/todo", {"id": "U1", "note": "n", "done": "1"})
        revs.append(self.live("/live/p/alpha")["todo:U1"]["rev"])
        self.save_json("/p/alpha/todo", {"id": "U1", "note": "n2", "done": "1"})
        revs.append(self.live("/live/p/alpha")["todo:U1"]["rev"])
        self.tool("report_state", {"todos": [{"id": "U1", "markdown": "rewritten"}]})  # answered: text stays
        self.assertEqual(self.live("/live/p/alpha")["todo:U1"]["rev"], revs[-1])
        self.assertEqual(len(set(revs)), 4)

    def test_live_index_and_messages(self) -> None:
        rows = self.live("/live/projects")
        self.assertEqual(list(rows), ["project:alpha", "project:beta"])
        self.assertTrue(rows["project:alpha"]["html"].startswith("<tr "))
        self.tool("report_state", {"activity": "now busy"})
        changed = self.live("/live/projects")
        self.assertNotEqual(changed["project:alpha"]["rev"], rows["project:alpha"]["rev"])
        self.assertEqual(changed["project:beta"]["rev"], rows["project:beta"]["rev"])
        self.assertIn("now busy", changed["project:alpha"]["html"])
        self.assertEqual(self.live("/live/messages"), {})
        self.tool("send_message", {"to": "beta", "subject": "Hi", "body": "<b>x</b>"})
        before = self.live("/live/messages")
        self.assertEqual(len(before), 1)
        (key, message), = before.items()
        self.assertTrue(key.startswith("message:"))
        self.assertNotIn("<b>x", message["html"])
        self.tool("read_messages", project="beta")  # marked read: the rev changes
        self.assertNotEqual(self.live("/live/messages")[key]["rev"], message["rev"])

    def test_json_save_returns_version_and_the_rev_a_poll_shows(self) -> None:
        status, body = self.save_json("/p/alpha/answer", {"id": "Q1", "answer": "  first  "})
        self.assertEqual((status, body["ok"], body["version"]), (200, True, 1))
        self.assertEqual(body["rev"], self.live("/live/p/alpha")["question:Q1"]["rev"])
        status, body = self.save_json("/p/alpha/answer", {"id": "Q1", "answer": "first"})  # same text
        self.assertEqual((status, body["version"]), (200, 1))
        status, body = self.save_json("/p/alpha/answer", {"id": "Q1", "answer": "second"})
        self.assertEqual((status, body["version"]), (200, 2))
        self.assertEqual(body["rev"], self.live("/live/p/alpha")["question:Q1"]["rev"])
        status, headers, _ = self.post_form("/p/alpha/answer", {"id": "Q1", "answer": "third"},
                                            {"Accept": "text/html"})  # no JSON asked: the redirect as before
        self.assertEqual((status, headers["location"]), (303, "/p/alpha"))
        self.assertEqual(self.save_json("/p/alpha/answer", {"id": "Q99", "answer": "x"})[0], 400)
        self.assertEqual(agent_exchange_server.ui._text_parts.cache_info().maxsize, 128)

    def test_empty_answer_withdraws_the_entry(self) -> None:
        self.save_json("/p/alpha/answer", {"id": "Q1", "answer": "yes"})
        self.save_json("/p/alpha/todo", {"id": "U1", "done": "1", "note": ""})
        self.assertEqual({a["id"] for a in self.tool("fetch_answers")[0]}, {"Q1", "U1"})  # ready at once
        status, body = self.save_json("/p/alpha/answer", {"id": "Q1", "answer": "  \n "})
        self.assertEqual((status, body["version"]), (200, 2))
        status, body = self.save_json("/p/alpha/todo", {"id": "U1", "note": " "})  # unchecked, empty note
        self.assertEqual((status, body["version"]), (200, 2))
        self.assertEqual(self.tool("fetch_answers")[0], [])
        entries = self.live("/live/p/alpha")
        for key in ("question:Q1", "todo:U1"):
            self.assertNotIn("waiting for the project", entries[key]["html"])
        confirmed, _ = self.tool("confirm_answers", {"items": [{"id": "Q1", "version": 1}]})
        self.assertEqual(confirmed["changed"], ["Q1"])  # the fetched version is stale: the entry stays

    def test_answered_entry_shows_waiting_and_new_version(self) -> None:
        self.answer_in_ui("Q1", "first")
        page = self.request("GET", "/p/alpha")[2].decode()
        self.assertIn("waiting for the project (version 1)", page)
        self.answer_in_ui("Q1", "second")
        page = self.request("GET", "/p/alpha")[2].decode()
        self.assertIn("waiting for the project (version 2)", page)

    def test_unknown_path_is_404(self) -> None:
        self.assertEqual(self.request("GET", "/nothing")[0], 404)


QUESTION = ("---\nid: Q5\n---\n# Choose\n\n1. **Topic** (mehrere möglich)\n   - a) one (Empfehlung)\n   - b) two\n"
            "   - c) three (E)\n2. **Way?**\n   - a) left\n   - b) right\n\n**Antwort:**\n")


class OptionsUiTests(ServerTestCase):
    """Lettered options of a question as radio buttons and checkboxes, and the answer text built from them."""

    def setUp(self) -> None:
        super().setUp()
        self.tool("report_state", {"questions": [{"id": "Q5", "markdown": QUESTION},
                                                 {"id": "Q6", "markdown": "Plain question"}],
                                   "todos": [{"id": "U5", "markdown": "1. **Topic**\n   - a) one\n   - b) two"}]})
        agent_exchange_server.ui._detect.cache_clear()
        self.addCleanup(agent_exchange_server.ui._detect.cache_clear)
        self.fingerprint = agent_exchange_server.options.detect(QUESTION).fingerprint

    def post_pairs(self, pairs: list, accept_json: bool = False, entry: str = "Q5") -> Tuple[int, Dict[str, str], bytes]:
        from urllib.parse import urlencode
        headers = {"Content-Type": "application/x-www-form-urlencoded", "Origin": f"http://127.0.0.1:{self.port}"}
        if accept_json:
            headers["Accept"] = "application/json"
        body = urlencode([("id", entry), ("options", self.fingerprint)] + pairs).encode()
        return self.request("POST", "/p/alpha/answer", body, headers)

    def answer(self) -> str:
        return self.store.get_entry("alpha", "Q5")["answer"]  # type: ignore[index]

    def page(self) -> str:
        return self.request("GET", "/p/alpha")[2].decode()

    def entry_html(self, key: str = "question:Q5") -> str:
        return self.live("/live/p/alpha")[key]["html"]

    def test_post_composes_the_answer_as_json_and_as_redirect(self) -> None:
        pairs = [("pick-0", "a"), ("pick-0", "c"), ("pick-1", "b"), ("answer", "  because  ")]
        status, _, raw = self.post_pairs(pairs, accept_json=True)
        body = json.loads(raw)
        self.assertEqual((status, body["ok"], body["version"]), (200, True, 1))
        self.assertEqual(self.answer(), "1 a, c\n2b\n\nbecause")
        self.assertEqual(body["rev"], self.live("/live/p/alpha")["question:Q5"]["rev"])
        self.assertEqual(self.tool("fetch_answers")[0][0]["answer"], "1 a, c\n2b\n\nbecause")
        status, headers, _ = self.post_pairs([("pick-1", "a")])  # no JSON asked: the redirect as before
        self.assertEqual((status, headers["location"]), (303, "/p/alpha"))
        self.assertEqual(self.answer(), "2a")
        status, _, raw = self.post_pairs([("answer", "only text")], accept_json=True)  # no pick: just the text
        self.assertEqual((status, self.answer()), (200, "only text"))
        status, _, raw = self.post_pairs([], accept_json=True)  # nothing: the question is unanswered again
        self.assertEqual((status, self.answer(), self.tool("fetch_answers")[0]), (200, "", []))

    def test_changed_question_is_a_409_and_saves_nothing(self) -> None:
        self.tool("report_state", {"questions": [{"id": "Q5", "markdown": QUESTION.replace("c) three (E)", "d) three")}]})
        status, _, raw = self.post_pairs([("pick-0", "a")], accept_json=True)
        self.assertEqual((status, json.loads(raw)), (409, {"ok": False, "error": "the question changed; reload the page"}))
        status, headers, raw = self.post_pairs([("pick-0", "a")])
        self.assertEqual((status, headers["content-type"].split(";")[0]), (409, "text/plain"))
        self.assertEqual((self.answer(), self.tool("fetch_answers")[0]), ("", []))
        status, _, raw = self.post_pairs([("pick-0", "a")], accept_json=True, entry="Q6")  # no options in that text
        self.assertEqual(status, 409)
        self.assertEqual(self.post_pairs([("pick-0", "a")], entry="Q99")[0], 400)  # no such entry, as always
        self.assertEqual(self.post_pairs([("pick-0", "a")], entry="U5")[0], 400)  # a todo has no options

    def test_unknown_letter_group_and_two_radio_values_are_a_400(self) -> None:
        for pairs in ([("pick-0", "z")], [("pick-1", "c")], [("pick-1", "a"), ("pick-1", "b")], [("pick-2", "a")],
                      [("pick-x", "a")], [("pick-0", "")], [("pick--1", "a")]):
            status, _, raw = self.post_pairs(pairs, accept_json=True)
            self.assertEqual((pairs, status, json.loads(raw)["ok"]), (pairs, 400, False))
        self.assertEqual(self.post_pairs([("pick-1", "a"), ("pick-1", "b")])[0], 400)
        self.assertEqual((self.answer(), self.tool("fetch_answers")[0]), ("", []))
        self.assertEqual(self.post_pairs([("pick-0", "a"), ("pick-0", "a")])[0], 303)  # twice the same: once

    def test_a_post_with_options_and_a_foreign_origin_is_refused(self) -> None:
        from urllib.parse import urlencode
        body = urlencode([("id", "Q5"), ("options", self.fingerprint), ("pick-0", "a")]).encode()
        for origin in ("http://evil.example", "null"):
            headers = {"Content-Type": "application/x-www-form-urlencoded", "Origin": origin}
            self.assertEqual(self.request("POST", "/p/alpha/answer", body, headers)[0], 403, origin)
            status, _, raw = self.request("POST", "/p/alpha/answer", body, {**headers, "Accept": "application/json"})
            self.assertTrue(raw.startswith(b"forbidden"), origin)  # the guard answers before any JSON is made
        self.assertEqual((self.answer(), self.tool("fetch_answers")[0]), ("", []))

    def test_a_group_without_label_is_titled_options_with_its_key_when_it_has_one(self) -> None:
        self.tool("report_state", {"questions": [{"id": "Q9", "markdown": "# T\n\n- **L1:** a) x · b) y"},
                                                 {"id": "Q10", "markdown": "# T\n\n- a) x\n- b) y"}]})
        self.assertIn("<legend>Options L1</legend>", self.entry_html("question:Q9"))
        self.assertIn("<legend>Options</legend>", self.entry_html("question:Q10"))

    def test_a_form_without_options_behaves_as_before(self) -> None:
        status, body = self.save_json("/p/alpha/answer", {"id": "Q5", "answer": "1a\n2b raw"})
        self.assertEqual((status, body["ok"], self.answer()), (200, True, "1a\n2b raw"))
        status, body = self.save_json("/p/alpha/answer", {"id": "Q5", "answer": "x" * 60000})
        self.assertEqual((status, body["ok"]), (400, False))  # the limit of the store, as today
        status, _, raw = self.post_pairs([("pick-0", "a"), ("answer", "x" * 60000)], accept_json=True)
        self.assertEqual((status, json.loads(raw)["ok"]), (400, False))  # the same limit with options

    def test_page_shows_groups_with_recommendations_and_no_preselection(self) -> None:
        html = self.entry_html()
        self.assertEqual(html.count("<fieldset>"), 2)
        self.assertEqual(re.findall(r'<input type="(\w+)" name="(pick-\d)" value="(\w)"', html),
                         [("checkbox", "pick-0", "a"), ("checkbox", "pick-0", "b"), ("checkbox", "pick-0", "c"),
                          ("radio", "pick-1", "a"), ("radio", "pick-1", "b")])  # multiple choice only for group 1
        self.assertNotIn(" checked", html)
        self.assertEqual(html.count('<span class="badge">Recommended</span>'), 2)
        self.assertEqual(html.count("data-recommended"), 2)
        self.assertEqual(html.count("Apply recommendations"), 1)
        self.assertEqual(html.count('data-action="clear"'), 2)
        self.assertIn(f'<input type="hidden" name="options" value="{self.fingerprint}">', html)
        self.assertIn('<textarea name="answer" aria-label="Note (optional)"></textarea>', html)
        self.assertIn("<legend><strong>Way?</strong></legend>", html)
        self.assertIn("<h3>Choose</h3>", html)  # the text outside the groups is rendered as before
        self.assertNotIn("Antwort", html)
        self.assertEqual(re.findall(r"<form[^>]*>", html), ['<form method="post" action="/p/alpha/answer">'])

    def test_page_preselects_what_the_answer_holds(self) -> None:
        self.post_pairs([("pick-0", "a"), ("pick-0", "c"), ("pick-1", "b"), ("answer", "because <b>")])
        html = self.entry_html()
        checked = re.findall(r'name="(pick-\d)" value="(\w)"( checked)?', html)
        self.assertEqual([(n, v) for n, v, c in checked if c], [("pick-0", "a"), ("pick-0", "c"), ("pick-1", "b")])
        self.assertIn('aria-label="Note (optional)">because &lt;b&gt;</textarea>', html)
        self.assertIn("waiting for the project (version 1)", html)
        # an answer that is no selection stays one free text, nothing is preselected
        self.save_json("/p/alpha/answer", {"id": "Q5", "answer": "1a\nsomething else"})
        html = self.entry_html()
        self.assertNotIn(" checked", html)
        self.assertIn('aria-label="Note (optional)">1a\nsomething else</textarea>', html)

    def test_rev_follows_the_selection(self) -> None:
        revs = [self.live("/live/p/alpha")["question:Q5"]["rev"]]
        for pairs in ([("pick-1", "a")], [("pick-1", "b")], [("pick-1", "b"), ("answer", "t")], []):
            self.post_pairs(pairs)
            revs.append(self.live("/live/p/alpha")["question:Q5"]["rev"])
        self.assertEqual(len(set(revs[:4])), 4)

    def test_no_recommendation_no_badge_and_no_button(self) -> None:
        plain = "# T\n\n1. **Topic**\n   - a) one\n   - b) two\n"
        self.tool("report_state", {"questions": [{"id": "Q7", "markdown": plain}]})
        html = self.entry_html("question:Q7")
        self.assertEqual(html.count("<fieldset>"), 1)
        for absent in ("Recommended", "Apply recommendations", "data-recommended"):
            self.assertNotIn(absent, html)
        self.assertIn('data-action="clear"', html)

    def test_question_without_options_and_todos_keep_the_old_form(self) -> None:
        for key, label in (("question:Q6", 'aria-label="Answer"'), ("todo:U5", 'aria-label="Note"')):
            html = self.entry_html(key)
            self.assertIn(label, html)
            for absent in ("<fieldset", 'name="options"', "Note (optional)", 'name="pick-'):
                self.assertNotIn(absent, html)
        self.assertEqual(self.post_form("/p/alpha/todo", {"id": "U5", "done": "1"})[0], 303)

    def test_labels_are_escaped(self) -> None:
        evil = "1. **<script>x()</script>** a) <img src=x onerror=y> · b) [l](http://evil.example)"
        self.tool("report_state", {"questions": [{"id": "Q8", "markdown": "# T\n\n" + evil}]})
        html = self.entry_html("question:Q8")
        self.assertEqual(html.count("<fieldset>"), 1)
        for raw in ("<script>", "<img", "<a "):
            self.assertNotIn(raw, html)
        self.assertIn("&lt;img src=x onerror=y&gt;", html)

    def test_detection_error_falls_back_to_the_plain_form(self) -> None:
        with mock.patch.object(agent_exchange_server.options, "detect", side_effect=RuntimeError("boom")), \
                self.assertLogs("agent_exchange", "WARNING"):
            agent_exchange_server.ui._detect.cache_clear()
            status, _, raw = self.request("GET", "/p/alpha")
            self.assertEqual(status, 200)
            html = self.entry_html()
            self.assertIn('aria-label="Answer"', html)
            self.assertNotIn("<fieldset", html)
            self.assertIn("Topic", html)  # the question text is still shown
            status, _, raw = self.post_pairs([("pick-0", "a")], accept_json=True)  # a stale form: no 500
            self.assertEqual((status, json.loads(raw)["ok"]), (409, False))
        agent_exchange_server.ui._detect.cache_clear()

    def test_app_js_saves_selections_and_handles_the_buttons(self) -> None:
        js = self.request("GET", "/app.js")[2].decode()
        for text in ("'radio'", "data-action", "'clear'", "'recommend'", "input[data-recommended]",
                     "input[name^=\"pick-\"]:checked", "'Accept': 'application/json'"):
            self.assertIn(text.replace('\\"', '"'), js)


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
                self.assertIn("earlier version", err)
                self.assertNotIn("newer version", err)
                self.assertEqual(out, "")

    def test_newer_schema_database_stops_start_and_commands(self) -> None:
        data = self.root / "newdata"
        path = make_old_database(data)
        with contextlib.closing(sqlite3.connect(str(path))) as conn:
            conn.execute("PRAGMA user_version=3")
        before = path.read_bytes()
        with mock.patch.object(agent_exchange_store, "git_worktree_of", return_value=None):
            for argv in (["--list-projects"], ["--remove-project", "x"], []):
                code, out, err = self.run_main(*argv, "--data-dir", str(data))
                self.assertEqual(code, 1)
                self.assertIn(str(data), err)
                self.assertIn("made by a newer version of agent-exchange; update the package", err)
                self.assertNotIn("earlier version", err)
                self.assertEqual(out, "")
        self.assertEqual(path.read_bytes(), before)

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
