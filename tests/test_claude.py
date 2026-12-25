"""The Claude loop, driven by a stand-in for the Anthropic client.

These tests need no network, no credentials and no anthropic package. The
stand-in returns replies shaped as the API documents them, so what is
tested is this project's side of the conversation: what it sends, what it
runs, and what it refuses to run. Whether the real API accepts these
requests is not tested here.
"""
import importlib.util
import unittest
from types import SimpleNamespace as NS

from lispbox import Limits, Param, Sandbox, Tool
from lispbox.claude import FALLBACK_BETA, ModelUnavailable, RUN_PROGRAM, make_client, run_claude


def thinking():
    return NS(type="thinking", thinking="", signature="opaque-signature")


def text(words):
    return NS(type="text", text=words)


def call(ident, source, name="run_program"):
    return NS(type="tool_use", id=ident, name=name, input={"source": source})


def reply(stop_reason, *content, **more):
    usage = NS(input_tokens=100, output_tokens=20, cache_read_input_tokens=50, cache_creation_input_tokens=None)
    return NS(content=list(content), stop_reason=stop_reason, usage=usage, model="claude-opus-5-6",
              stop_details=more.get("stop_details"))


class StandIn(object):
    """Has the one method the loop uses: client.beta.messages.create."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []
        self.beta = NS(messages=NS(create=self.create))

    def create(self, **request):
        request["messages"] = list(request["messages"])  # as it was when sent
        self.requests.append(request)
        if not self.replies:
            raise AssertionError("the loop asked for more replies than the test supplied")
        return self.replies.pop(0)


class Claude(unittest.TestCase):
    def test_a_program_is_run_and_its_result_goes_back(self):
        first = reply("tool_use", thinking(), text("Let me compute."), call("toolu_1", "(+ 1 2)"))
        client = StandIn([first, reply("end_turn", thinking(), text("The total is 3."))])
        transcript = run_claude(Sandbox(), "Add 1 and 2.", client=client)
        self.assertTrue(transcript.finished)
        self.assertEqual(transcript.answer, "The total is 3.")
        self.assertIsNone(transcript.stopped)
        self.assertEqual([program for program, _ in transcript.turns], ["(+ 1 2)"])
        self.assertEqual(len(client.requests), 2)
        sent = client.requests[1]["messages"]
        self.assertEqual(sent[0], {"role": "user", "content": "Add 1 and 2."})
        self.assertEqual(sent[1]["role"], "assistant")
        self.assertIs(sent[1]["content"], first.content)  # the reply itself, thinking included, untouched
        self.assertEqual(sent[2], {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "toolu_1", "content": "value: 3", "is_error": False}]})

    def test_what_every_request_carries(self):
        client = StandIn([reply("tool_use", call("t1", "1")), reply("end_turn", text("done"))])
        box = Sandbox([Tool("lookup", lambda key: key, "Look a key up.", [Param("key", "str")], max_calls=3)])
        run_claude(box, "task", client=client, effort="high", model="claude-sonnet-5-6", max_tokens=9000)
        for request in client.requests:
            self.assertEqual(request["model"], "claude-sonnet-5-6")
            self.assertEqual(request["max_tokens"], 9000)
            self.assertEqual(request["tools"], [RUN_PROGRAM])
            self.assertEqual(request["thinking"], {"type": "adaptive"})
            self.assertEqual(request["output_config"], {"effort": "high"})
            self.assertEqual(request["betas"], [FALLBACK_BETA])
            self.assertEqual(request["fallbacks"], "default")
            self.assertEqual(request["cache_control"], {"type": "ephemeral"})
            self.assertNotIn("tool_choice", request)   # forcing a call is rejected by current models
            self.assertNotIn("temperature", request)
            self.assertIn("(lookup key:str)", request["system"])
            self.assertIn("at most 3 per program", request["system"])
            self.assertIn("run_program", request["system"])
        # the same text every turn, or the cache is thrown away each time
        self.assertEqual(client.requests[0]["system"], client.requests[1]["system"])
        self.assertEqual(run_claude.__defaults__[0], "claude-opus-5-6")
        self.assertIs(RUN_PROGRAM["strict"], True)
        self.assertIs(RUN_PROGRAM["input_schema"]["additionalProperties"], False)

    def test_the_conversation_only_grows(self):
        client = StandIn([reply("tool_use", thinking(), call("t1", "(def x 2)")),
                          reply("tool_use", thinking(), call("t2", "(* x 21)")),
                          reply("end_turn", text("42"))])
        transcript = run_claude(Sandbox(), "task", client=client)
        self.assertEqual(transcript.answer, "42")
        self.assertEqual(transcript.turns[1][1].value, 42)  # x was kept from the first program
        earlier = []
        for request in client.requests:
            now = request["messages"]
            self.assertGreater(len(now), len(earlier))
            for before, after in zip(earlier, now):
                self.assertIs(before, after)  # nothing sent before was changed or replaced
            earlier = now

    def test_a_failing_program_is_reported_as_an_error_and_the_loop_goes_on(self):
        client = StandIn([reply("tool_use", call("t1", "(/ 1 0)")),
                          reply("tool_use", call("t2", "(defn f [] (f)) (f)")),
                          reply("tool_use", call("t3", "(open \"/etc/passwd\")")),
                          reply("end_turn", text("I could not."))])
        transcript = run_claude(Sandbox(limits=Limits(fuel=2000)), "task", client=client)
        results = [request["messages"][-1]["content"][0] for request in client.requests[1:]]
        self.assertEqual([r["is_error"] for r in results], [True, True, True])
        self.assertIn("error:", results[0]["content"])
        self.assertIn("stopped at a limit", results[1]["content"])
        self.assertIn("unknown name: open", results[2]["content"])
        self.assertEqual(transcript.answer, "I could not.")

    def test_several_calls_in_one_reply_are_answered_in_one_message(self):
        client = StandIn([reply("tool_use", call("a", "(def n 5)"), text("and"), call("b", "(* n n)")),
                          reply("end_turn", text("25"))])
        run_claude(Sandbox(), "task", client=client)
        sent = client.requests[1]["messages"]
        self.assertEqual(len(sent), 3)
        self.assertEqual([(r["tool_use_id"], r["content"], r["is_error"]) for r in sent[2]["content"]],
                         [("a", "value: null", False), ("b", "value: 25", False)])

    def test_nothing_is_run_from_a_reply_that_did_not_end_in_a_call(self):
        ran = []
        box = Sandbox([Tool("fire", lambda: ran.append(1))])
        for stop, details, expected in [
            ("refusal", NS(type="refusal", category="cyber", explanation="..."), "refusal (cyber)"),
            ("refusal", None, "refusal"),
            ("max_tokens", None, "max_tokens"),
            ("schema_enforcement_failed", None, "schema_enforcement_failed"),
            ("pause_turn", None, "pause_turn"),
        ]:
            client = StandIn([reply(stop, text("partial"), call("t1", "(fire)"), stop_details=details)])
            transcript = run_claude(box, "task", client=client)
            self.assertEqual(transcript.stopped, expected)
            self.assertIsNone(transcript.answer)
            self.assertFalse(transcript.finished)
            self.assertEqual(transcript.turns, [])
            self.assertEqual(len(client.requests), 1)
        self.assertEqual(ran, [])

    def test_a_call_that_is_not_a_program_is_answered_with_an_error(self):
        ran = []
        box = Sandbox([Tool("fire", lambda: ran.append(1))])
        odd = [call("t1", "(fire)", name="bash"),
               NS(type="tool_use", id="t2", name="run_program", input={"source": 5}),
               NS(type="tool_use", id="t3", name="run_program", input={}),
               NS(type="tool_use", id="t4", name="run_program", input="(fire)")]
        client = StandIn([reply("tool_use", *odd), reply("end_turn", text("ok"))])
        transcript = run_claude(box, "task", client=client)
        results = client.requests[1]["messages"][-1]["content"]
        self.assertEqual([r["tool_use_id"] for r in results], ["t1", "t2", "t3", "t4"])
        self.assertTrue(all(r["is_error"] for r in results))
        self.assertEqual(ran, [])
        self.assertEqual(transcript.turns, [])

    def test_the_turn_limit_ends_the_loop(self):
        client = StandIn([reply("tool_use", call("t%d" % i, "1")) for i in range(10)])
        transcript = run_claude(Sandbox(), "task", client=client, max_turns=3)
        self.assertEqual(len(client.requests), 3)
        self.assertEqual(transcript.stopped, "turns ran out")
        self.assertIsNone(transcript.answer)

    def test_permissions_and_the_record_still_apply(self):
        log, asked = [], []

        def confirm(name, args):
            asked.append((name, args))
            return False

        box = Sandbox([Tool("send", lambda to: "sent", params=[Param("to", "str")], confirm=True),
                       Tool("note", lambda s: None, params=[Param("s", "str")])],
                      confirm=confirm, log=log.append)
        client = StandIn([reply("tool_use", call("t1", '(note "a") (send "x@example.com")')),
                          reply("end_turn", text("It was refused."))])
        seen = []
        run_claude(box, "task", client=client, on_turn=lambda program, result: seen.append(result))
        self.assertEqual(asked, [("send", ["x@example.com"])])
        self.assertEqual([(r["tool"], r["ok"]) for r in log], [("note", True), ("send", False)])
        result = client.requests[1]["messages"][-1]["content"][0]
        self.assertTrue(result["is_error"])
        self.assertIn("send was not approved", result["content"])
        self.assertEqual(len(seen), 1)

    def test_tokens_are_added_up(self):
        client = StandIn([reply("tool_use", call("t1", "1")), reply("end_turn", text("x"))])
        transcript = run_claude(Sandbox(), "task", client=client)
        self.assertEqual(transcript.usage, {"input_tokens": 200, "output_tokens": 40, "cache_read_input_tokens": 100})
        self.assertEqual(transcript.model, "claude-opus-5-6")

    def test_an_answer_in_several_parts_is_joined(self):
        client = StandIn([reply("end_turn", thinking(), text("One."), text("Two."))])
        self.assertEqual(run_claude(Sandbox(), "task", client=client).answer, "One.\nTwo.")

    @unittest.skipIf(importlib.util.find_spec("anthropic"), "the anthropic package is installed")
    def test_without_the_package_the_message_says_what_to_do(self):
        with self.assertRaises(ModelUnavailable) as caught:
            make_client()
        self.assertIn("pip install anthropic", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
