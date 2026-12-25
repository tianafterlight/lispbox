"""The language does what its description says."""
import unittest

from lispbox import Limits, Sandbox


def run(source, **limits):
    return Sandbox(limits=Limits(**limits)).run(source)


class Language(unittest.TestCase):
    def value(self, source, expected):
        result = run(source)
        self.assertTrue(result.ok, "%s -> %s" % (source, result.error))
        self.assertEqual(result.value, expected, source)

    def error(self, source, kind):
        result = run(source)
        self.assertFalse(result.ok, source)
        self.assertEqual(result.error["kind"], kind, "%s -> %s" % (source, result.error))
        self.assertFalse(result.error["limit"])

    def test_values(self):
        self.value("1", 1)
        self.value("-2.5", -2.5)
        self.value('"a\\nb"', "a\nb")
        self.value("nil", None)
        self.value("[true false]", [True, False])
        self.value(":name", "name")
        self.value('{:a 1 "b" [2]}', {"a": 1, "b": [2]})
        self.value("'(a b [c] {:k v})", ["a", "b", ["c"], {"k": "v"}])
        self.value("", None)
        self.value("; only a comment", None)
        self.value("[1, 2, 3]", [1, 2, 3])

    def test_arithmetic(self):
        self.value("(+ 1 2 3)", 6)
        self.value("(- 10 3 2)", 5)
        self.value("(- 4)", -4)
        self.value("(* 2 3.5)", 7.0)
        self.value("(/ 7 2)", 3.5)
        self.value("(quot -7 2)", -3)
        self.value("(mod -7 2)", 1)
        self.value("(< 1 2 3)", True)
        self.value("(< 1 3 2)", False)
        self.value('(< "a" "b")', True)
        self.value("(= 1 1.0)", True)
        self.value("(= true 1)", False)
        self.value("(= [1 {:a [2]}] [1 {:a [2]}])", True)
        self.value("(not= [1] [2])", True)
        self.value("[(min 3 1 2) (max 3 1 2) (abs -3) (inc 1) (dec 1)]", [1, 3, 3, 2, 0])
        self.value('[(int "42") (int 3.9) (int -3.9) (float "1.5") (float 2)]', [42, 3, -3, 1.5, 2.0])
        self.error("(/ 1 0)", "math")
        self.error("(quot 1 0)", "math")
        self.error('(+ 1 "2")', "type")
        self.error("(+ 1 true)", "type")
        self.error('(int "abc")', "type")

    def test_integers_are_64_bit(self):
        self.value("9223372036854775807", 9223372036854775807)
        self.error("(+ 9223372036854775807 1)", "overflow")
        self.error("(* 4611686018427387904 2)", "overflow")
        self.error("(- -9223372036854775808)", "overflow")
        self.error("(quot -9223372036854775808 -1)", "overflow")
        self.error("9223372036854775808", "syntax")
        self.error("(int 1e30)", "overflow")

    def test_truth(self):
        self.value("(if 0 :yes :no)", "yes")
        self.value('(if "" :yes :no)', "yes")
        self.value("(if [] :yes :no)", "yes")
        self.value("(if nil :yes :no)", "no")
        self.value("(if false :yes)", None)
        self.value("[(and) (and 1 2) (and 1 nil 3) (or) (or nil false) (or nil 2 3)]",
                   [True, 2, None, None, False, 2])
        self.value("(not nil)", True)

    def test_forms(self):
        self.value("(def x 2) (def y (* x 3)) y", 6)
        self.value("(let [a 1 b (+ a 1)] (* a b))", 2)
        self.value("(let ((a 1) (b 2)) (+ a b))", 3)
        self.value("(let [] 5)", 5)
        self.value("(do 1 2 3)", 3)
        self.value("(cond false 1 nil 2 :else 3)", 3)
        self.value("(cond false 1 else 3)", 3)
        self.value("(cond false 1)", None)
        self.value("(when true 1 2)", 2)
        self.value("(when false 1)", None)
        self.value("(unless false 1)", 1)
        self.value("((fn [a & more] [a more]) 1 2 3)", [1, [2, 3]])
        self.value("((lambda (a b) (- a b)) 5 3)", 2)
        self.value("(defn add [a b] (+ a b)) (add 1 2)", 3)
        self.value("(defn make [n] (fn [x] (+ x n))) ((make 10) 5)", 15)
        self.value("(def n 1) (defn f [] n) (def n 2) (f)", 2)
        self.value("(let [x 1] (let [x 2] x))", 2)

    def test_syntax_errors(self):
        for source in ["(", ")", "(]", '"abc', "(if)", "(def)", "(def 1 2)", "(let [a] a)", "(fn)",
                       "(cond 1)", "(quote)", "(try 1)", "(catch e 1)", "{:a}", "'", "(def if 1)",
                       "(fn [a a] a)", "(fn [& a b] a)", "1e5x", "(let [if 1] 1)", ":"]:
            self.error(source, "syntax")

    def test_nothing_runs_if_any_of_it_does_not_parse(self):
        result = run('(println "ran") (def x')
        self.assertFalse(result.ok)
        self.assertEqual(result.output, "")

    def test_unknown_names(self):
        for name in ["x", "eval", "exec", "open", "import", "__import__", "os", "sys", "getattr",
                     "globals", "require", "load", "read-file", "sh", "system", "slurp", "."]:
            self.error("(%s 1)" % name, "unbound")
        self.error('(. "x" __class__)', "unbound")
        self.error("(1 2)", "type")
        self.error('("abc" 0)', "type")

    def test_wrong_number_of_arguments(self):
        self.error("(defn f [a] a) (f)", "args")
        self.error("(defn f [a] a) (f 1 2)", "args")
        self.error("((fn [a & r] a))", "args")
        self.error("(first)", "args")
        self.error("(first [1] [2])", "args")
        self.error("(map inc)", "args")

    def test_lists(self):
        self.value("(cons 1 [2 3])", [1, 2, 3])
        self.value("(append [1] 2 3)", [1, 2, 3])
        self.value("(concat [1] [] [2 3])", [1, 2, 3])
        self.value("[(first [1 2]) (first []) (rest [1 2]) (rest []) (last [1 2])]", [1, None, [2], [], 2])
        self.value("[(nth [1 2] 1) (nth [1 2] 5 :none)]", [2, "none"])
        self.error("(nth [1 2] 5)", "range")
        self.value('[(len [1 2]) (len "abc") (len {:a 1}) (len nil) (empty? []) (empty? [1])]',
                   [2, 3, 1, 0, True, False])
        self.value("(reverse [1 2 3])", [3, 2, 1])
        self.value("[(take 2 [1 2 3]) (drop 2 [1 2 3]) (take 9 [1]) (drop 9 [1])]", [[1, 2], [3], [1], []])
        self.value("[(range 3) (range 1 4) (range 0 10 5) (range 3 0 -1) (range 0)]",
                   [[0, 1, 2], [1, 2, 3], [0, 5], [3, 2, 1], []])
        self.value('[(sort [3 1 2]) (sort ["b" "a"])]', [[1, 2, 3], ["a", "b"]])
        self.error('(sort [1 "a"])', "type")
        self.value('[(contains? [1 [2]] [2]) (contains? {:a 1} :a) (contains? "abc" "bc")]', [True, True, True])
        self.value('[(index-of [5 6] 6) (index-of [5] 9) (index-of "abc" "c")]', [1, None, 2])
        self.value("(map (fn [x] (* x x)) [1 2 3])", [1, 4, 9])
        self.value("(map inc [1 2])", [2, 3])
        self.value("(filter (fn [x] (> x 1)) [1 2 3])", [2, 3])
        self.value("(reduce + 0 [1 2 3])", 6)
        self.value("(reduce (fn [acc x] (cons x acc)) [] [1 2 3])", [3, 2, 1])
        self.value("(apply + [1 2 3])", 6)
        self.value("(map (fn [x] (map inc x)) [[1] [2 3]])", [[2], [3, 4]])
        self.value("(map inc [])", [])

    def test_maps(self):
        self.value("(get {:a 1} :a)", 1)
        self.value("(get {:a 1} :b 0)", 0)
        self.value("(get [5 6] 1)", 6)
        self.value("(get nil :a :d)", "d")
        self.value("(assoc {:a 1} :b 2 :a 3)", {"a": 3, "b": 2})
        self.value("(dissoc {:a 1 :b 2} :a)", {"b": 2})
        self.value("(merge {:a 1} {:a 2 :b 3})", {"a": 2, "b": 3})
        self.value("[(keys {:a 1 :b 2}) (vals {:a 1 :b 2})]", [["a", "b"], [1, 2]])
        self.value("(def m {:a 1}) (assoc m :b 2) m", {"a": 1})
        self.error("{1 2}", "type")

    def test_strings(self):
        self.value('(str "a" 1 nil true [1 "b"] 1.5)', 'a1niltrue(1 "b")1.5')
        self.value('(repr "a\\"b")', '"a\\"b"')
        self.value('[(substr "hello" 1 3) (substr "hello" 3) (substr "hi" 5 9)]', ["el", "lo", ""])
        self.value('[(split "a,b,,c" ",") (lines "a\\nb\\n") (words "  a  b ")]',
                   [["a", "b", "", "c"], ["a", "b"], ["a", "b"]])
        self.value('[(join ", " [1 "b"]) (join ["x" "y"] "-")]', ["1, b", "x-y"])
        self.value('[(trim "  a ") (upper "aB") (lower "aB")]', ["a", "AB", "ab"])
        self.value('[(starts-with? "abc" "ab") (ends-with? "abc" "bc") (replace "aXbX" "X" "--")]',
                   [True, True, "a--b--"])
        self.value('(parse-json "{\\"a\\": [1, 2.5, null, true, \\"x\\"]}")', {"a": [1, 2.5, None, True, "x"]})
        self.value('(to-json {:a [1 nil "x"]})', '{"a": [1, null, "x"]}')
        self.value('(parse-json (to-json [1 {:k "v"}]))', [1, {"k": "v"}])
        self.error('(parse-json "{oops")', "json")
        self.error('(split "abc" "")', "args")
        self.value('[(type 1) (type 1.0) (type "s") (type []) (type {}) (type nil) (type true) (type inc)]',
                   ["integer", "float", "string", "list", "map", "nil", "boolean", "function"])

    def test_errors_can_be_caught(self):
        self.value('(try (error "bad" 1) (catch e e))', {"kind": "user", "message": "bad 1"})
        self.value("(try (/ 1 0) (catch e (get e :kind)))", "math")
        self.value("(try (nope) (catch e (get e :kind)))", "unbound")
        self.value("(try 1 2 (catch e 3))", 2)
        self.value("(try (try (error \"in\") (catch e (error \"out\"))) (catch e (get e :message)))", "out")
        self.value("(defn f [] (error \"deep\")) (try (+ 1 (f)) (catch e :caught))", "caught")
        self.value("(map (fn [x] (try (quot 10 x) (catch e :inf))) [1 0 5])", [10, "inf", 2])
        self.error('(try (error "a") (catch e (error "b")))', "user")

    def test_output(self):
        result = run('(print "a" 1) (println [1 "b"]) (println) 7')
        self.assertEqual(result.output, 'a 1(1 "b")\n\n')
        self.assertEqual(result.value, 7)

    def test_a_tail_call_uses_no_stack(self):
        self.value("(defn count-down [n] (if (= n 0) :done (count-down (- n 1)))) (count-down 5000)", "done")
        self.value("(defn ev? [n] (if (= n 0) true (od? (- n 1)))) "
                   "(defn od? [n] (if (= n 0) false (ev? (- n 1)))) (ev? 4000)", True)
        self.value("(defn f [n acc] (cond (= n 0) acc :else (f (- n 1) (+ acc n)))) (f 3000 0)", 4501500)
        self.value("(defn f [n] (when (> n 0) (f (- n 1)))) (f 3000)", None)
        self.value("(defn f [n] (and true (or false (do (let [m (- n 1)] (if (> m 0) (f m) :end)))))) (f 3000)", "end")

    def test_functions_are_shown_not_returned(self):
        self.value("inc", "<fn inc>")
        self.value("(defn f [] 1) [f map (fn [] 1)]", ["<fn f>", "<fn map>", "<fn anonymous>"])

    def test_a_session_keeps_definitions_and_a_run_does_not(self):
        box = Sandbox()
        session = box.session()
        session.run("(defn double [x] (* 2 x)) (def base 10)")
        self.assertEqual(session.run("(double base)").value, 20)
        self.assertFalse(box.run("(double 1)").ok)
        other = box.session()
        self.assertFalse(other.run("base").ok)

    def test_a_program_cannot_spoil_the_builtins_for_another_session(self):
        box = Sandbox()
        first = box.session()
        self.assertTrue(first.run("(def + -) (def map nil)").ok)
        self.assertEqual(first.run("(+ 5 3)").value, 2)
        self.assertEqual(box.run("(+ 5 3)").value, 8)
        self.assertEqual(box.run("(map inc [1])").value, [2])


if __name__ == "__main__":
    unittest.main()
