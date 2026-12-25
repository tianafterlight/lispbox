"""The Claude loop through the real anthropic package, talking to a
stand-in server on this machine.

This checks what tests/test_claude.py cannot: that the installed package
accepts every argument the loop passes, what it actually puts on the
wire, that it reads replies into the objects the loop expects, and that
Claude's earlier replies go back unchanged. It needs no network beyond
127.0.0.1 and no credentials. It does not show that Anthropic's servers
accept these requests; only a live run does.

Skipped, with the reason, when the anthropic package is not installed.
"""
import importlib.util
import json
import os
import socketserver
import tempfile
import threading
import unittest
from unittest import mock
from http.server import BaseHTTPRequestHandler, HTTPServer

from lispbox import Sandbox
from lispbox.claude import ModelUnavailable, destination, explain, make_client, run_claude

HAVE = importlib.util.find_spec("anthropic") is not None

THINKING = {"type": "thinking", "thinking": "", "signature": "c2lnbmF0dXJl"}


def message(stop_reason, content, **more):
    body = {"id": "msg_01", "type": "message", "role": "assistant", "model": "claude-opus-5-6",
            "content": content, "stop_reason": stop_reason, "stop_sequence": None,
            "usage": {"input_tokens": 120, "output_tokens": 30, "cache_read_input_tokens": 80,
                      "cache_creation_input_tokens": 0}}
    body.update(more)
    return 200, body


def error(status, kind, text):
    return status, {"type": "error", "error": {"type": kind, "message": text}}


class Local(HTTPServer):
    """An HTTPServer that does not look up this machine's name when it
    starts. That lookup can take half a minute and the name is not used."""

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


class Server(object):
    """Answers POSTs with the replies it was given, in order, and keeps
    what it was sent."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.seen = []  # (path, headers, body)
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                outer.seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
                status, reply = outer.replies.pop(0) if outer.replies else error(500, "api_error", "no reply left")
                data = json.dumps(reply).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.send_header("request-id", "req_test")
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self.http = Local(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.http.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def client(self):
        import anthropic
        # A made-up key for a server on this machine. max_retries=0 so an
        # error reply is reported at once.
        return anthropic.Anthropic(base_url="http://127.0.0.1:%d" % self.http.server_address[1],
                                   api_key="not-a-real-key", max_retries=0)

    def close(self):
        self.http.shutdown()
        self.http.server_close()


@unittest.skipUnless(HAVE, "the anthropic package is not installed for this Python")
class ThroughTheLibrary(unittest.TestCase):
    def serve(self, *replies):
        server = Server(replies)
        self.addCleanup(server.close)
        return server

    def test_a_whole_task(self):
        server = self.serve(
            message("tool_use", [THINKING, {"type": "text", "text": "Computing."},
                                 {"type": "tool_use", "id": "toolu_01", "name": "run_program",
                                  "input": {"source": "(def total (reduce + 0 (range 5))) total"}}]),
            message("tool_use", [THINKING, {"type": "tool_use", "id": "toolu_02", "name": "run_program",
                                            "input": {"source": "(/ total 0)"}}]),
            message("end_turn", [THINKING, {"type": "text", "text": "The total is 10."}]))
        transcript = run_claude(Sandbox(), "Add the numbers below 5.", client=server.client())
        self.assertEqual(transcript.answer, "The total is 10.")
        self.assertEqual([r.ok for _, r in transcript.turns], [True, False])
        self.assertEqual(transcript.turns[0][1].value, 10)
        self.assertEqual(transcript.usage["input_tokens"], 360)
        self.assertEqual(transcript.usage["cache_read_input_tokens"], 240)
        self.assertEqual(len(server.seen), 3)

        path, headers, body = server.seen[0]
        self.assertTrue(path.startswith("/v1/messages"), path)
        self.assertIn("server-side-fallback-2026-07-01", headers["anthropic-beta"])
        self.assertNotIn("betas", body)  # the library moves it into the header
        self.assertEqual(body["model"], "claude-opus-5-6")
        self.assertEqual(body["max_tokens"], 16000)
        self.assertEqual(body["fallbacks"], "default")
        self.assertEqual(body["thinking"], {"type": "adaptive"})
        self.assertEqual(body["output_config"], {"effort": "medium"})
        self.assertEqual(body["cache_control"], {"type": "ephemeral"})
        self.assertEqual([t["name"] for t in body["tools"]], ["run_program"])
        self.assertIs(body["tools"][0]["strict"], True)
        self.assertIs(body["tools"][0]["input_schema"]["additionalProperties"], False)
        self.assertIn("run_program", body["system"])
        self.assertEqual(body["messages"], [{"role": "user", "content": "Add the numbers below 5."}])
        self.assertNotIn("stream", {k for k, v in body.items() if v})

        # Second request: the first reply, block for block as the server
        # sent it, then the program's result.
        sent = server.seen[1][2]["messages"]
        self.assertEqual(len(sent), 3)
        self.assertEqual(sent[1]["role"], "assistant")
        self.assertEqual([b["type"] for b in sent[1]["content"]], ["thinking", "text", "tool_use"])
        self.assertEqual(sent[1]["content"][0]["signature"], THINKING["signature"])
        self.assertEqual(sent[1]["content"][0]["thinking"], "")
        self.assertEqual(sent[1]["content"][2]["id"], "toolu_01")
        self.assertEqual(sent[1]["content"][2]["input"], {"source": "(def total (reduce + 0 (range 5))) total"})
        self.assertEqual(sent[2], {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "toolu_01", "content": "value: 10", "is_error": False}]})

        # Third request: everything before is still there, unchanged, and
        # the failed program is marked as an error.
        third = server.seen[2][2]["messages"]
        self.assertEqual(third[:3], sent)
        self.assertEqual(len(third), 5)
        self.assertTrue(third[4]["content"][0]["is_error"])
        self.assertIn("error:", third[4]["content"][0]["content"])
        for _, _, each in server.seen:
            self.assertEqual(each["system"], body["system"])
            self.assertEqual(each["tools"], body["tools"])

    def test_a_refusal_runs_nothing(self):
        server = self.serve(message(
            "refusal", [{"type": "tool_use", "id": "toolu_01", "name": "run_program", "input": {"source": "(+ 1 1)"}}],
            stop_details={"type": "refusal", "category": "cyber", "explanation": "declined"}))
        transcript = run_claude(Sandbox(), "task", client=server.client())
        self.assertEqual(transcript.stopped, "refusal (cyber)")
        self.assertEqual(transcript.turns, [])
        self.assertEqual(len(server.seen), 1)

    def test_errors_become_messages_a_person_can_act_on(self):
        for status, kind, expected in [
            (401, "authentication_error", "ant auth login"),
            (403, "permission_error", "may not use this model"),
            (404, "not_found_error", "does not know this model name"),
            (429, "rate_limit_error", "rate limited"),
            (400, "invalid_request_error", "rejected the request"),
            (529, "overloaded_error", "(529)"),
        ]:
            server = self.serve(error(status, kind, "the detail"))
            with self.assertRaises(Exception) as caught:
                run_claude(Sandbox(), "task", client=server.client())
            known = explain(caught.exception)
            self.assertIsInstance(known, ModelUnavailable, "%s -> %r" % (status, caught.exception))
            self.assertIn(expected, str(known))
            if status in (400, 403, 404, 529):
                self.assertIn("the detail", str(known))  # the server's own words are passed on
            self.assertNotIn("not-a-real-key", str(known))

    def test_a_server_that_is_not_there(self):
        import anthropic
        client = anthropic.Anthropic(base_url="http://127.0.0.1:9", api_key="not-a-real-key", max_retries=0)
        with self.assertRaises(Exception) as caught:
            run_claude(Sandbox(), "task", client=client)
        self.assertIn("could not reach Anthropic", str(explain(caught.exception)))

    def test_with_no_credentials_nothing_is_sent_and_the_message_says_what_to_do(self):
        server = self.serve()
        empty = tempfile.mkdtemp(prefix="lispbox-nocreds-")
        self.addCleanup(os.rmdir, empty)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("ANTHROPIC_", "AWS_", "CLAUDE_"))}
        env.update(HOME=empty, XDG_CONFIG_HOME=empty,
                   ANTHROPIC_BASE_URL="http://127.0.0.1:%d" % server.http.server_address[1])
        with mock.patch.dict(os.environ, env, clear=True):
            client = make_client()
            self.assertEqual(destination(client), "127.0.0.1")
            with self.assertRaises(Exception) as caught:
                run_claude(Sandbox(), "task", client=client)
        known = explain(caught.exception)
        self.assertIsInstance(known, ModelUnavailable, repr(caught.exception))
        self.assertIn("no Anthropic credentials", str(known))
        self.assertEqual(server.seen, [])

    def test_the_destination_is_anthropic_unless_told_otherwise(self):
        import anthropic
        env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_BASE_URL"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(destination(anthropic.Anthropic(api_key="not-a-real-key")), "api.anthropic.com")

    def test_other_errors_are_not_claimed(self):
        self.assertIsNone(explain(ValueError("something else")))
        self.assertIsNone(explain(TypeError("something else")))


if __name__ == "__main__":
    unittest.main()
