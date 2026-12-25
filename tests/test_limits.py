"""Programs written to exhaust or crash the host are stopped, quickly."""
import time
import unittest

from lispbox import Limits, Param, Sandbox, Tool

BUILD = """
(defn twice [x n] (if (= n 0) x (twice [x x] (- n 1))))   ; a value that is small in memory and huge when walked
(defn wrap [x n] (if (= n 0) x (wrap [x] (- n 1))))        ; a value nested n deep
"""


def run(source, tools=(), **limits):
    started = time.monotonic()
    result = Sandbox(tools, Limits(**limits)).run(source)
    return result, time.monotonic() - started


class Limited(unittest.TestCase):
    def stopped(self, source, kind, within=5.0, tools=(), **limits):
        result, seconds = run(source, tools, **limits)
        self.assertFalse(result.ok, source)
        self.assertEqual(result.error["kind"], kind, "%s -> %s" % (source, result.error))
        self.assertTrue(result.error["limit"], source)
        self.assertLess(seconds, within, source)
        return result

    def test_a_loop_runs_out_of_fuel(self):
        self.stopped("(defn f [] (f)) (f)", "fuel")
        self.stopped("(defn f [n] (f (+ n 1))) (f 0)", "fuel")
        self.stopped("(defn a [] (b)) (defn b [] (a)) (a)", "fuel")
        self.stopped("(map (fn [x] (map (fn [y] (map (fn [z] z) (range 100))) (range 100))) (range 100))", "fuel")

    def test_fuel_is_what_was_asked_for(self):
        result = self.stopped("(defn f [] (f)) (f)", "fuel", fuel=5000)
        self.assertLessEqual(result.fuel, 5001)

    def test_recursion_runs_out_of_depth_not_host_stack(self):
        self.stopped("(defn f [n] (+ 1 (f n))) (f 0)", "depth")
        self.stopped("(defn f [n] (+ 1 (f n))) (f 0)", "depth", depth=100000, fuel=10 ** 7, within=20)
        self.stopped("(defn f [n] [(f n)]) (f 0)", "depth")

    def test_growing_values_run_out_of_memory(self):
        self.stopped('(defn g [s n] (if (= n 0) s (g (str s s) (- n 1)))) (g "ab" 60)', "memory")
        self.stopped("(defn g [x n] (if (= n 0) x (g (concat x x) (- n 1)))) (g [1 2] 60)", "memory")
        self.stopped("(defn g [m n] (g (assoc m (str n) n) (+ n 1))) (g {} 0)", "memory")
        self.stopped("(range 100000000)", "memory")
        self.stopped("(range 0 9223372036854775807)", "memory")
        self.stopped('(def s (join "" (map str (range 2000)))) (replace s "1" s)', "memory")
        self.stopped("(defn g [acc n] (g (cons n acc) (+ n 1))) (g [] 0)", "memory")

    def test_a_small_value_that_is_huge_when_walked(self):
        for use in ["(str big)", "(repr big)", "(to-json big)", "(println big)", "(len (str big))",
                    "big", "(echo big)", "(join \",\" big)", "(error big)"]:
            result, seconds = run(BUILD + "(def big (twice 1 60))" + use,
                                  tools=[Tool("echo", lambda x: x, params=[Param("x")])])
            self.assertFalse(result.ok, use)
            self.assertIn(result.error["kind"], ("memory", "fuel"), use)
            self.assertLess(seconds, 5, use)
        self.stopped(BUILD + "(= (twice 1 60) (twice 1 60))", "fuel")
        self.stopped(BUILD + "(contains? [(twice 1 60)] (twice 1 60))", "fuel")

    def test_deep_nesting_does_not_reach_the_host_stack(self):
        deep = BUILD + "(def deep (wrap 1 3000))"
        for use, expected in [("(len (str deep))", None), ("(= deep (wrap 1 3000))", True),
                              ("(len deep)", 1), ("(type (first deep))", "list")]:
            result, _ = run(deep + use)
            self.assertTrue(result.ok, "%s -> %s" % (use, result.error))
            if expected is not None:
                self.assertEqual(result.value, expected)
        for use in ["(to-json deep)", "deep", "(echo deep)"]:
            result, _ = run(deep + use, tools=[Tool("echo", lambda x: x, params=[Param("x")])])
            self.assertFalse(result.ok, use)
            self.assertEqual(result.error["kind"], "nesting", use)
        result, _ = run('(parse-json (str (join "" (map (fn [i] "[") (range 5000))) '
                        '(join "" (map (fn [i] "]") (range 5000)))))')
        self.assertFalse(result.ok)
        self.assertEqual(result.error["kind"], "nesting")
        result, _ = run("(" * 150 + ")" * 150)
        self.assertEqual(result.error["kind"], "type")  # read fine; () is not a function
        result, _ = run("(" * 5000 + ")" * 5000)
        self.assertEqual(result.error["kind"], "syntax")
        result, _ = run("'" * 5000 + "a")
        self.assertEqual(result.error["kind"], "syntax")

    def test_apply_of_apply_is_a_loop(self):
        result, _ = run("(defn mk [k x] (if (= k 0) x (mk (- k 1) [apply x]))) "
                        "(apply apply (mk 3000 [+ [1 2]]))")
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.value, 3)

    def test_long_programs_are_refused_before_reading(self):
        self.stopped("(+ 1 1) " * 10000, "source")
        self.stopped('"' + "x" * 60000 + '"', "source")
        result, _ = run("1" * 50)
        self.assertEqual(result.error["kind"], "syntax")

    def test_output_is_cut_and_flagged(self):
        result, _ = run('(defn f [n] (when (> n 0) (println "0123456789") (f (- n 1)))) (f 1000)', output=500)
        self.assertTrue(result.ok, result.error)
        self.assertEqual(len(result.output), 500)
        self.assertTrue(result.output_truncated)
        self.assertIn("more was dropped", result.observation())

    def test_time_runs_out(self):
        result = self.stopped("(defn f [] (f)) (f)", "time", fuel=10 ** 9, seconds=0.2, within=2)
        self.assertLess(result.seconds, 1.0)

    def test_time_is_checked_before_a_tool_call(self):
        def slow():
            time.sleep(0.3)
            return 1
        result = self.stopped("(slow) (slow) (slow) (slow)", "time", tools=[Tool("slow", slow)], seconds=0.5)
        self.assertEqual(len([c for c in result.calls if c["ok"]]), 2)

    def test_a_limit_cannot_be_caught(self):
        self.stopped("(defn f [] (f)) (try (f) (catch e :caught))", "fuel")
        self.stopped("(defn f [n] (+ 1 (f n))) (try (f 0) (catch e :caught))", "depth")
        self.stopped("(try (range 100000000) (catch e :caught))", "memory")
        self.stopped("(defn f [] (try (f) (catch e (f)))) (f)", "depth")
        self.stopped("(defn f [] (try (error 1) (catch e (f)))) (f)", "fuel")

    def test_one_step_cannot_be_slow(self):
        # Each of these does a lot of work per step unless the work is counted.
        sources = [
            '(def s (join "" (map str (range 20000)))) (defn f [n] (index-of s "zzz") (f (+ n 1))) (f 0)',
            "(def xs (range 50000)) (defn f [n] (contains? xs -1) (f (+ n 1))) (f 0)",
            "(def xs (range 50000)) (defn f [n] (sort xs) (f (+ n 1))) (f 0)",
            "(def xs (range 50000)) (defn f [n] (= xs (range 50000)) (f (+ n 1))) (f 0)",
            '(def s (join "" (map str (range 20000)))) (defn f [n] (= s (str s "")) (f (+ n 1))) (f 0)',
            '(def s (join "," (map str (range 20000)))) (defn f [n] (len (split s ",")) (f (+ n 1))) (f 0)',
        ]
        for source in sources:
            result, seconds = run(source)
            self.assertFalse(result.ok, source)
            self.assertTrue(result.error["limit"], source)
            self.assertLess(seconds, 5, source)

    def test_integers_cannot_grow(self):
        result, _ = run("(defn sq [x n] (if (= n 0) x (sq (* x x) (- n 1)))) (sq 3 100)")
        self.assertEqual(result.error["kind"], "overflow")
        result, _ = run('(int "99999999999999999999999999999999")')
        self.assertEqual(result.error["kind"], "type")
        result, _ = run('(parse-json "%s")' % ("9" * 5000))
        self.assertEqual(result.error["kind"], "json")

    def test_counters_are_reported(self):
        result, _ = run("(+ 1 2)")
        self.assertGreater(result.fuel, 0)
        self.assertGreaterEqual(result.alloc, 0)
        self.assertGreaterEqual(result.seconds, 0)


if __name__ == "__main__":
    unittest.main()
