"""A program can reach exactly the tools it was given, and every call is recorded."""
import unittest

from lispbox import Limits, Param, Sandbox, Tool, ToolError


class Secret(object):
    """Stands for any object of the host."""
    password = "hunter2"


class Tools(unittest.TestCase):
    def setUp(self):
        self.notes = []
        self.log = []

        def add(text, tag=None):
            self.notes.append((text, tag))
            return {"count": len(self.notes), "tags": [tag]}

        def fail(kind):
            if kind == "told":
                raise ToolError("the disk is full")
            raise RuntimeError("secret path /Users/someone/.ssh/id_rsa")

        self.tools = [
            Tool("add-note", add, "Save a note.", [Param("text", "str"), Param("tag", "str", optional=True)],
                 max_calls=3),
            Tool("fail", fail, params=[Param("kind", "str")]),
            Tool("leak", lambda: Secret()),
            Tool("leak-inside", lambda: {"ok": [1, Secret()]}),
            Tool("leak-bytes", lambda: b"raw"),
            Tool("big-int", lambda: 1 << 80),
            Tool("bad-key", lambda: {1: 2}),
            Tool("echo", lambda x: x, params=[Param("x")]),
            Tool("pay", lambda amount: "paid %d" % amount, params=[Param("amount", "int")], confirm=True),
        ]
        self.box = Sandbox(self.tools, log=self.log.append)

    def test_a_granted_tool_works_and_gets_plain_data(self):
        result = self.box.run('(add-note "hi" "t") (add-note "there")')
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.value, {"count": 2, "tags": [None]})
        self.assertEqual(self.notes, [("hi", "t"), ("there", None)])

    def test_arguments_arrive_as_plain_python(self):
        seen = []
        box = Sandbox([Tool("collect", lambda x: seen.append(x), params=[Param("x")])])
        box.run("(collect [1 2.5 \"s\" nil true {:k [1]} 'sym])")
        self.assertEqual(seen, [[1, 2.5, "s", None, True, {"k": [1]}, "sym"]])
        self.assertEqual([type(v) for v in seen[0]], [int, float, str, type(None), bool, dict, str])

    def test_a_tool_that_was_not_granted_does_not_exist(self):
        result = Sandbox([self.tools[0]]).run('(fail "told")')
        self.assertEqual(result.error["kind"], "unbound")
        self.assertEqual(Sandbox().run('(add-note "x")').error["kind"], "unbound")

    def test_arguments_are_checked_before_the_tool_runs(self):
        for source in ["(add-note 5)", "(add-note)", '(add-note "a" "b" "c")', '(add-note "a" 5)',
                       "(add-note nil)", "(pay 1.5)", "(pay true)"]:
            result = self.box.run(source)
            self.assertFalse(result.ok, source)
            self.assertIn(result.error["kind"], ("type", "args"), source)
        self.assertEqual(self.notes, [])

    def test_a_function_cannot_be_handed_to_a_tool(self):
        reached = []
        box = Sandbox([Tool("hand", reached.append, params=[Param("x")])])
        for source in ["(hand inc)", "(hand [1 (fn [] 1)])", "(hand {:f hand})", "(hand hand)"]:
            result = box.run(source)
            self.assertEqual(result.error["kind"], "type", source)
        self.assertEqual(reached, [], "the tool was called with something that is not plain data")

    def test_only_plain_data_comes_back(self):
        for name in ["leak", "leak-inside", "leak-bytes", "bad-key"]:
            result = self.box.run("(%s)" % name)
            self.assertFalse(result.ok, name)
            self.assertEqual(result.error["kind"], "type", name)
            self.assertNotIn("hunter2", repr(result.as_dict()))
        self.assertEqual(self.box.run("(big-int)").error["kind"], "overflow")
        self.assertEqual(self.box.run("(try (leak) (catch e :refused))").value, "refused")

    def test_a_tool_failure_tells_the_program_only_what_the_tool_chose_to(self):
        result = self.box.run('(try (fail "told") (catch e e))')
        self.assertEqual(result.value, {"kind": "tool", "message": "fail: the disk is full", "tool": "fail"})
        result = self.box.run('(try (fail "crash") (catch e e))')
        self.assertEqual(result.value["message"], "fail failed (RuntimeError)")
        self.assertNotIn("id_rsa", repr(result.as_dict()))
        self.assertIn("id_rsa", self.log[-1]["detail"])  # the host still sees why

    def test_calls_per_tool_are_limited(self):
        result = self.box.run('(map (fn [i] (try (get (add-note "n") :count) (catch e :no))) (range 5))')
        self.assertEqual(result.value, [1, 2, 3, "no", "no"])
        self.assertEqual(len(self.notes), 3)
        self.assertEqual(self.box.run('(get (add-note "again") :count)').value, 4)  # per run

    def test_calls_in_total_are_limited_and_that_cannot_be_caught(self):
        box = Sandbox(self.tools, Limits(tool_calls=4))
        result = box.run("(map (fn [i] (try (echo i) (catch e :no))) (range 10))")
        self.assertFalse(result.ok)
        self.assertEqual(result.error["kind"], "tool-calls")
        self.assertTrue(result.error["limit"])
        self.assertEqual(len(result.calls), 4)

    def test_a_tool_call_costs_fuel(self):
        box = Sandbox([Tool("cheap", lambda: 1, fuel=1), Tool("dear", lambda: 1, fuel=5000)])
        self.assertLess(box.run("(cheap)").fuel, 20)
        self.assertGreater(box.run("(dear)").fuel, 5000)
        self.assertEqual(Sandbox([Tool("dear", lambda: 1, fuel=5000)], Limits(fuel=1000)).run("(dear)").error["kind"], "fuel")

    def test_confirmation(self):
        self.assertEqual(self.box.run("(pay 5)").error["kind"], "refused")  # nobody to ask
        asked = []

        def confirm(name, args):
            asked.append((name, args))
            return args[0] < 100

        box = Sandbox(self.tools, confirm=confirm)
        self.assertEqual(box.run("(pay 5)").value, "paid 5")
        self.assertEqual(box.run("(try (pay 500) (catch e (get e :kind)))").value, "refused")
        self.assertEqual(asked, [("pay", [5]), ("pay", [500])])
        self.assertEqual(Sandbox(self.tools, confirm=lambda n, a: "yes").run("(pay 5)").error["kind"], "refused")

    def test_every_call_is_recorded_allowed_or_not(self):
        result = self.box.run('(add-note "a") (try (fail "told") (catch e nil)) (try (add-note 5) (catch e nil)) '
                              '(try (pay 1) (catch e nil)) (echo [1 2])')
        self.assertTrue(result.ok, result.error)
        self.assertEqual([(c["tool"], c["ok"]) for c in result.calls],
                         [("add-note", True), ("fail", False), ("add-note", False), ("pay", False), ("echo", True)])
        self.assertEqual([c["n"] for c in result.calls], [1, 2, 3, 4, 5])
        self.assertEqual(result.calls[0]["args"], '["a"]')
        self.assertEqual(result.calls[1]["error"], "fail: the disk is full")
        self.assertEqual(len(self.log), 5)
        self.assertEqual([r["tool"] for r in self.log], [c["tool"] for c in result.calls])

    def test_calls_are_recorded_even_when_the_run_fails(self):
        result = self.box.run('(add-note "a") (defn f [] (f)) (f)')
        self.assertFalse(result.ok)
        self.assertEqual(len(result.calls), 1)
        self.assertEqual(self.notes, [("a", None)])

    def test_long_arguments_are_shortened_in_the_record(self):
        result = self.box.run('(echo (join "" (map str (range 2000))))')
        self.assertLess(len(result.calls[0]["args"]), 250)

    def test_if_the_log_cannot_be_written_the_run_stops(self):
        def broken(record):
            raise IOError("log disk gone")
        box = Sandbox(self.tools, log=broken)
        with self.assertRaises(IOError):
            box.run('(try (add-note "a") (catch e nil)) (add-note "b")')
        self.assertEqual(len(self.notes), 1)

    def test_tool_names_cannot_take_over_the_language(self):
        for name in ["if", "map", "+", "list"]:
            with self.assertRaises(ValueError):
                Sandbox([Tool(name, lambda: 1)])
        with self.assertRaises(ValueError):
            Sandbox([Tool("a", lambda: 1), Tool("a", lambda: 2)])
        for name in ["Bad", "has space", "", "(x)", "1st"]:
            with self.assertRaises(ValueError):
                Tool(name, lambda: 1)

    def test_a_tool_is_a_value_the_program_can_pass_on(self):
        result = self.box.run("(map echo [1 2])")
        self.assertEqual(result.value, [1, 2])
        self.assertEqual(self.box.run("(str echo)").value, "<tool echo>")

    def test_the_description_lists_the_tools(self):
        text = self.box.describe()
        self.assertIn("(add-note text:str [tag:str])", text)
        self.assertIn("at most 3 per program", text)
        self.assertIn("each call needs approval", text)
        self.assertIn("No tools are available", Sandbox().describe())

    def test_text_that_cannot_be_printed_is_cleaned_on_the_way_in(self):
        box = Sandbox([Tool("odd", lambda: "a\ud800b")])
        value = box.run("(odd)").value
        value.encode("utf-8")
        self.assertEqual(len(value), 3)
        self.assertTrue(box.run('(len "\ud800")').ok)


if __name__ == "__main__":
    unittest.main()
