"""Random programs and random text. Whatever goes in, a Result comes out:
the host never sees an exception, and no run takes long."""
import random
import time
import unittest

from lispbox import Limits, Param, Sandbox, Tool
from lispbox.builtins import BUILTINS
from lispbox.interp import SPECIAL

NAMES = sorted(n for n in BUILTINS if not n.startswith("%")) + sorted(SPECIAL) + ["x", "y", "f", "g", "xs", "echo", "&", "else"]
ATOMS = ["0", "1", "-1", "2", "3.5", "1e308", "-0.0", "9223372036854775807", "-9223372036854775808",
         '""', '"a"', '"a,b c\\nd"', '"[1, {\\"k\\": null}]"', "nil", "true", "false", ":k", ":else",
         "[]", "{}", "[1 2 3]", '{:k 1 :j [2]}', "'sym", "'(a b)", "x", "y", "xs", "f", "g",
         # the ways a program gets big or never ends
         "(f x)", "(f 1)", "(g)", "(defn f [x] (f x))", "(defn f [x] [(f x)])", "(defn g [] (g))",
         "(defn f [x] (f (str x x)))", "(defn f [x] (f (concat [x] [x])))", "(range 5000)",
         "(def xs (range 300))", "(def xs [xs xs xs])", "(map f xs)", "(reduce f 0 xs)"]
PIECES = ["(", ")", "[", "]", "{", "}", "'", '"', ";", "\n", " ", ",", "\\", ":", "&", "\0", "\ud800", "é", "🙂"]


def tree(rng, depth):
    """A program that is well-formed more often than not."""
    if depth <= 0 or rng.random() < 0.25:
        return rng.choice(ATOMS)
    kind = rng.random()
    if kind < 0.12:
        return "(def %s %s)" % (rng.choice("xyfg"), tree(rng, depth - 1))
    if kind < 0.24:
        return "(fn [%s] %s)" % (" ".join(rng.sample(["x", "y", "xs", "&", "f"], rng.randint(0, 3))), tree(rng, depth - 1))
    if kind < 0.34:
        return "(let [x %s y %s] %s)" % (tree(rng, depth - 1), tree(rng, depth - 1), tree(rng, depth - 1))
    if kind < 0.42:
        return "(try %s (catch x %s))" % (tree(rng, depth - 1), tree(rng, depth - 1))
    if kind < 0.50:
        return "(defn f [x] %s)" % tree(rng, depth - 1)
    if kind < 0.56:
        return "[%s]" % " ".join(tree(rng, depth - 1) for _ in range(rng.randint(0, 3)))
    if kind < 0.62:
        return "(%s %s)" % (rng.choice("fg"), tree(rng, depth - 1))
    head = rng.choice(NAMES) if rng.random() < 0.9 else tree(rng, depth - 1)
    return "(%s %s)" % (head, " ".join(tree(rng, depth - 1) for _ in range(rng.randint(0, 4))))


def soup(rng):
    """Text that is mostly not a program at all."""
    return "".join(rng.choice(PIECES + NAMES + ATOMS) + rng.choice(["", " "]) for _ in range(rng.randint(1, 60)))


class Fuzz(unittest.TestCase):
    def check(self, sources):
        limits = Limits(fuel=3000, alloc=60000, depth=60, output=2000, seconds=5, tool_calls=5)
        box = Sandbox([Tool("echo", lambda x=None: x, params=[Param("x", "any", optional=True)])], limits)
        kinds = {}
        slowest = 0.0
        for source in sources:
            started = time.monotonic()
            session = box.session()
            for _ in range(2):  # twice, so definitions left by the first run are used by the second
                try:
                    result = session.run(source)
                except Exception as err:  # the property under test
                    self.fail("%r raised %r" % (source, err))
                self.assertIs(type(result.ok), bool)
                if result.ok:
                    self.assertIsNone(result.error)
                    kinds["ok"] = kinds.get("ok", 0) + 1
                else:
                    self.assertIsNone(result.value)
                    self.assertEqual(sorted(result.error), ["kind", "limit", "message"])
                    kinds[result.error["kind"]] = kinds.get(result.error["kind"], 0) + 1
                self.assertLessEqual(result.fuel, limits.fuel + 600)
                self.assertLessEqual(len(result.output), limits.output)
                self.assertLessEqual(len(result.calls), limits.tool_calls)
                result.observation().encode("utf-8")  # what an agent would be sent can always be written
            slowest = max(slowest, time.monotonic() - started)
        self.assertLess(slowest, 2.0)
        return kinds

    def test_random_programs(self):
        rng = random.Random(20261224)
        kinds = self.check([" ".join(tree(rng, rng.randint(1, 6)) for _ in range(rng.randint(1, 4))) for _ in range(6000)])
        # The generator has to reach the interesting outcomes to mean anything.
        for kind in ["ok", "type", "args", "unbound", "syntax", "fuel", "depth", "memory"]:
            self.assertGreater(kinds.get(kind, 0), 0, "no program ended as %r: %r" % (kind, kinds))
        self.assertGreater(kinds["ok"], 500, kinds)

    def test_random_text(self):
        rng = random.Random(42)
        kinds = self.check([soup(rng) for _ in range(6000)])
        self.assertGreater(kinds.get("syntax", 0), 1000, kinds)

    def test_every_builtin_with_every_kind_of_argument(self):
        values = ["nil", "true", "0", "-1", "2.5", '""', '"ab"', "[]", "[1 \"a\"]", "{}", "{:a 1}", "'s", "inc", "echo", "(fn [& a] a)"]
        rng = random.Random(7)
        sources = []
        for name in NAMES:
            if name in SPECIAL or name in ("&", "else", "x", "y", "f", "g", "xs"):
                continue
            for value in values:
                sources.append("(%s %s)" % (name, value))
            for _ in range(60):
                sources.append("(%s %s)" % (name, " ".join(rng.choice(values) for _ in range(rng.randint(0, 4)))))
        self.check(sources)


if __name__ == "__main__":
    unittest.main()
