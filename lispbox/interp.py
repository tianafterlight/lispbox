"""The evaluator.

It is a loop over an explicit stack of frames, not a function that calls
itself, for three reasons:

- A program that recurses deeply uses the machine's stack, which has a
  limit the host chose, and never the host's own stack.
- Every transition of the loop costs one unit of fuel, so a program
  cannot run for longer than its fuel allows.
- A call in tail position leaves no frame behind, so a loop written as a
  function that calls itself runs in constant space.

Values are nil (None), true and false, 64-bit integers, floats, strings,
lists (tuples), maps (dicts with string keys), symbols and functions.
Nothing else can be made by a program or handed to one by a tool, so no
object of the host is ever reachable from inside.
"""
from __future__ import annotations

import time

from .errors import BudgetError, LispError
from .reader import INT_MAX, INT_MIN, MAP, VEC, Symbol

EVAL, RET, APPLY = 0, 1, 2

(F_ARGS, F_IF, F_DEF, F_SEQ, F_LET, F_AND, F_OR, F_COND, F_WHEN, F_TRY,
 F_MAP, F_FILTER, F_REDUCE) = range(13)

SPECIAL = frozenset([
    "quote", "if", "def", "defn", "fn", "lambda", "let", "do", "begin",
    "and", "or", "cond", "when", "unless", "try", "catch",
])


class Env(object):
    __slots__ = ("vars", "parent")

    def __init__(self, variables, parent):
        self.vars = variables
        self.parent = parent


class Closure(object):
    __slots__ = ("name", "params", "rest", "body", "env")

    def __init__(self, name, params, rest, body, env):
        self.name = name
        self.params = params
        self.rest = rest
        self.body = body
        self.env = env


class Builtin(object):
    __slots__ = ("name", "fn", "lo", "hi")

    def __init__(self, name, fn, lo, hi):
        self.name = name
        self.fn = fn
        self.lo = lo
        self.hi = hi


class Hof(object):
    """apply, map, filter, reduce: they call back into the program, so the
    machine runs them itself instead of handing them to a Python function."""

    __slots__ = ("name",)

    def __init__(self, name):
        self.name = name


class ToolFn(object):
    """A tool the host granted. Holding one of these is the permission."""

    __slots__ = ("tool",)

    def __init__(self, tool):
        self.tool = tool


def truthy(value):
    return value is not None and value is not False


def type_name(value):
    if value is None:
        return "nil"
    t = type(value)
    if t is bool:
        return "boolean"
    if t is int:
        return "integer"
    if t is float:
        return "float"
    if t is str:
        return "string"
    if t is tuple:
        return "list"
    if t is dict:
        return "map"
    if t is Symbol:
        return "symbol"
    if t in (Closure, Builtin, Hof, ToolFn):
        return "function"
    return "unknown"


def _check_name(symbol, what):
    if type(symbol) is not Symbol:
        raise LispError("syntax", "%s must be a name" % what)
    if symbol.name in SPECIAL or symbol.name == "&":
        raise LispError("syntax", "%s cannot be called '%s'" % (what, symbol.name))
    return symbol.name


class Machine(object):
    """One run of one program: its counters, its output and its loop."""

    def __init__(self, limits, call_tool=None):
        self.limits = limits
        self.fuel_used = 0
        self.alloc_used = 0
        self.out = []
        self.out_len = 0
        self.out_truncated = False
        self.deadline = time.monotonic() + limits.seconds
        self.call_tool = call_tool

    # ---- budgets -------------------------------------------------------

    def charge(self, n=1):
        self.fuel_used += n
        if self.fuel_used > self.limits.fuel:
            raise BudgetError("fuel", "the program used all of its %d steps" % self.limits.fuel)

    def alloc(self, n):
        """Count n units of memory. Nothing is ever given back, so this is
        the total a run may allocate, which is at least its peak."""
        self.alloc_used += n
        if self.alloc_used > self.limits.alloc:
            raise BudgetError("memory", "the program allocated more than %d units" % self.limits.alloc)

    def check_time(self):
        if time.monotonic() > self.deadline:
            raise BudgetError("time", "the program ran for more than %g seconds" % self.limits.seconds)

    def emit(self, text):
        room = self.limits.output - self.out_len
        if len(text) > room:
            text = text[:max(room, 0)]
            self.out_truncated = True
        if text:
            self.out.append(text)
            self.out_len += len(text)

    # ---- pieces of the loop --------------------------------------------

    def lookup(self, symbol, env):
        name = symbol.name
        while env is not None:
            variables = env.vars
            if name in variables:
                return variables[name]
            env = env.parent
        raise LispError("unbound", "unknown name: %s" % name)

    def closure(self, name, params, body, env):
        if type(params) is not tuple:
            raise LispError("syntax", "a function needs a list of parameters")
        if params and params[0] == VEC:
            params = params[1:]
        names, rest, i = [], None, 0
        while i < len(params):
            p = params[i]
            if type(p) is Symbol and p.name == "&":
                if i + 2 != len(params):
                    raise LispError("syntax", "& must be followed by exactly one name")
                rest = _check_name(params[i + 1], "a parameter")
                break
            names.append(_check_name(p, "a parameter"))
            i += 1
        if len(set(names + ([rest] if rest else []))) != len(names) + (1 if rest else 0):
            raise LispError("syntax", "two parameters have the same name")
        self.alloc(2)
        return Closure(name, tuple(names), rest, body, env)

    def call_builtin(self, builtin, args):
        n = len(args)
        if n < builtin.lo or (builtin.hi is not None and n > builtin.hi):
            raise LispError("args", "%s was given %d argument%s" % (builtin.name, n, "" if n == 1 else "s"))
        size = 0
        for a in args:
            t = type(a)
            if t is str or t is tuple or t is dict:
                size += len(a)
        if size > 32:
            self.charge(size >> 5)  # work in proportion to what it has to look at
        try:
            return builtin.fn(self, args)
        except (LispError, BudgetError):
            raise
        except RecursionError:
            raise LispError("nesting", "%s: the value is nested too deeply" % builtin.name)
        except (TypeError, ValueError, IndexError, KeyError, OverflowError, ZeroDivisionError) as err:
            raise LispError("type", "%s: %s" % (builtin.name, err))

    # ---- the loop ------------------------------------------------------

    def run(self, form, env):
        limits = self.limits
        fuel_limit = limits.fuel
        max_depth = limits.depth
        stack = []
        mode, expr, val, fn, args = EVAL, form, None, None, None

        while True:
            try:
                while True:
                    self.fuel_used += 1
                    if self.fuel_used > fuel_limit:
                        raise BudgetError("fuel", "the program used all of its %d steps" % fuel_limit)
                    if not self.fuel_used & 1023:
                        self.check_time()

                    if mode == EVAL:
                        if len(stack) > max_depth:
                            raise BudgetError("depth", "calls are nested more than %d deep" % max_depth)
                        t = type(expr)
                        if t is Symbol:
                            val = self.lookup(expr, env)
                            mode = RET
                            continue
                        if t is not tuple or not expr:
                            val = expr
                            mode = RET
                            continue
                        head = expr[0]
                        if type(head) is not Symbol or head.name not in SPECIAL:
                            stack.append((F_ARGS, expr, env, 1, []))
                            expr = head
                            continue

                        name = head.name
                        n = len(expr)
                        if name == "quote":
                            if n != 2:
                                raise LispError("syntax", "quote takes one thing")
                            val = expr[1]
                            mode = RET
                        elif name == "if":
                            if n != 3 and n != 4:
                                raise LispError("syntax", "if takes a test, a result, and optionally another result")
                            stack.append((F_IF, expr[2], expr[3] if n == 4 else None, env))
                            expr = expr[1]
                        elif name == "def":
                            if n != 3:
                                raise LispError("syntax", "def takes a name and a value")
                            stack.append((F_DEF, _check_name(expr[1], "a definition"), env))
                            expr = expr[2]
                        elif name == "defn":
                            if n < 3:
                                raise LispError("syntax", "defn takes a name, parameters and a body")
                            fname = _check_name(expr[1], "a function")
                            env.vars[fname] = self.closure(fname, expr[2], expr[3:], env)
                            val = None
                            mode = RET
                        elif name == "fn" or name == "lambda":
                            if n < 2:
                                raise LispError("syntax", "fn takes parameters and a body")
                            val = self.closure(None, expr[1], expr[2:], env)
                            mode = RET
                        elif name == "let":
                            if n < 2:
                                raise LispError("syntax", "let takes bindings and a body")
                            pairs = self._bindings(expr[1])
                            self.alloc(len(pairs) + 1)
                            env = Env({}, env)
                            if pairs:
                                stack.append((F_LET, pairs, 0, env, expr[2:]))
                                expr = pairs[0][1]
                            else:
                                mode, expr, val = self._seq(stack, expr[2:], env)
                        elif name == "do" or name == "begin":
                            mode, expr, val = self._seq(stack, expr[1:], env)
                        elif name == "and" or name == "or":
                            if n == 1:
                                val = name == "and" or None
                                mode = RET
                            elif n == 2:
                                expr = expr[1]
                            else:
                                stack.append((F_AND if name == "and" else F_OR, expr, 2, env))
                                expr = expr[1]
                        elif name == "cond":
                            if not n % 2:
                                raise LispError("syntax", "cond takes tests and results in pairs")
                            if n == 1:
                                val = None
                                mode = RET
                            else:
                                stack.append((F_COND, expr, 1, env))
                                expr = self._test(expr[1])
                        elif name == "when" or name == "unless":
                            if n < 2:
                                raise LispError("syntax", "%s takes a test and a body" % name)
                            stack.append((F_WHEN, expr[2:], env, name == "unless"))
                            expr = expr[1]
                        elif name == "try":
                            handler = expr[-1] if n > 1 else None
                            if (type(handler) is not tuple or len(handler) < 2
                                    or handler[0] != Symbol("catch")):
                                raise LispError("syntax", "try must end with (catch name ...)")
                            stack.append((F_TRY, _check_name(handler[1], "the caught error"), handler[2:], env))
                            mode, expr, val = self._seq(stack, expr[1:-1], env)
                        else:  # catch, outside a try
                            raise LispError("syntax", "catch only makes sense at the end of a try")

                    elif mode == RET:
                        if not stack:
                            return val
                        frame = stack.pop()
                        tag = frame[0]
                        if tag == F_ARGS:
                            form, env, i, vals = frame[1], frame[2], frame[3], frame[4]
                            vals.append(val)
                            if i < len(form):
                                stack.append((F_ARGS, form, env, i + 1, vals))
                                expr = form[i]
                                mode = EVAL
                            else:
                                fn = vals[0]
                                args = vals[1:]
                                mode = APPLY
                        elif tag == F_SEQ:
                            body, i, env = frame[1], frame[2], frame[3]
                            if i + 1 < len(body):
                                stack.append((F_SEQ, body, i + 1, env))
                            expr = body[i]
                            mode = EVAL
                        elif tag == F_IF:
                            expr = frame[1] if truthy(val) else frame[2]
                            env = frame[3]
                            mode = EVAL
                        elif tag == F_DEF:
                            frame[2].vars[frame[1]] = val
                            if type(val) is Closure and val.name is None:
                                val.name = frame[1]
                            val = None
                        elif tag == F_LET:
                            pairs, i, env, body = frame[1], frame[2], frame[3], frame[4]
                            env.vars[pairs[i][0]] = val
                            if i + 1 < len(pairs):
                                stack.append((F_LET, pairs, i + 1, env, body))
                                expr = pairs[i + 1][1]
                                mode = EVAL
                            else:
                                mode, expr, val = self._seq(stack, body, env)
                        elif tag == F_AND or tag == F_OR:
                            if truthy(val) == (tag == F_AND):
                                form, i, env = frame[1], frame[2], frame[3]
                                if i + 1 < len(form):
                                    stack.append((tag, form, i + 1, env))
                                expr = form[i]
                                mode = EVAL
                        elif tag == F_COND:
                            form, i, env = frame[1], frame[2], frame[3]
                            if truthy(val):
                                expr = form[i + 1]
                                mode = EVAL
                            elif i + 2 < len(form):
                                stack.append((F_COND, form, i + 2, env))
                                expr = self._test(form[i + 2])
                                mode = EVAL
                            else:
                                val = None
                        elif tag == F_WHEN:
                            if truthy(val) != frame[3]:
                                env = frame[2]
                                mode, expr, val = self._seq(stack, frame[1], env)
                            else:
                                val = None
                        elif tag == F_TRY:
                            pass  # the body finished without an error
                        elif tag == F_MAP or tag == F_FILTER:
                            f, xs, i, acc = frame[1], frame[2], frame[3], frame[4]
                            if tag == F_MAP:
                                acc.append(val)
                            elif truthy(val):
                                acc.append(xs[i])
                            if i + 1 < len(xs):
                                stack.append((tag, f, xs, i + 1, acc))
                                fn = f
                                args = [xs[i + 1]]
                                mode = APPLY
                            else:
                                self.alloc(len(acc) + 1)
                                val = tuple(acc)
                        else:  # F_REDUCE
                            f, xs, i = frame[1], frame[2], frame[3]
                            if i + 1 < len(xs):
                                stack.append((F_REDUCE, f, xs, i + 1))
                                fn = f
                                args = [val, xs[i + 1]]
                                mode = APPLY

                    else:  # APPLY
                        t = type(fn)
                        if t is Closure:
                            params = fn.params
                            n = len(args)
                            if n != len(params) and (fn.rest is None or n < len(params)):
                                raise LispError("args", "%s takes %s%d argument%s, and was given %d" % (
                                    fn.name or "the function", "at least " if fn.rest else "",
                                    len(params), "" if len(params) == 1 else "s", n))
                            self.alloc(n + 2)
                            variables = dict(zip(params, args))
                            if fn.rest is not None:
                                variables[fn.rest] = tuple(args[len(params):])
                            env = Env(variables, fn.env)
                            mode, expr, val = self._seq(stack, fn.body, env)
                        elif t is Builtin:
                            val = self.call_builtin(fn, args)
                            mode = RET
                        elif t is ToolFn:
                            if self.call_tool is None:
                                raise LispError("tool", "no tools are available")
                            val = self.call_tool(self, fn.tool, args)
                            mode = RET
                        elif t is Hof:
                            name = fn.name
                            if name == "apply":
                                if len(args) != 2 or type(args[1]) is not tuple:
                                    raise LispError("args", "apply takes a function and a list")
                                fn, args = args[0], list(args[1])
                            elif name == "reduce":
                                if len(args) != 3 or type(args[2]) is not tuple:
                                    raise LispError("args", "reduce takes a function, a start value and a list")
                                f, val, xs = args
                                if xs:
                                    stack.append((F_REDUCE, f, xs, 0))
                                    fn = f
                                    args = [val, xs[0]]
                                else:
                                    mode = RET
                            else:
                                if len(args) != 2 or type(args[1]) is not tuple:
                                    raise LispError("args", "%s takes a function and a list" % name)
                                f, xs = args
                                if xs:
                                    stack.append((F_MAP if name == "map" else F_FILTER, f, xs, 0, []))
                                    fn = f
                                    args = [xs[0]]
                                else:
                                    val = ()
                                    mode = RET
                        else:
                            raise LispError("type", "%s is not a function" % type_name(fn))

            except LispError as err:
                # Hand the error to the nearest enclosing try, if there is one.
                while stack:
                    frame = stack.pop()
                    if frame[0] == F_TRY:
                        self.alloc(4)
                        env = Env({frame[1]: err.as_value()}, frame[3])
                        mode, expr, val = self._seq(stack, frame[2], env)
                        break
                else:
                    raise

    @staticmethod
    def _seq(stack, body, env):
        """Start running a body. Its last form is in tail position."""
        n = len(body)
        if n == 0:
            return RET, None, None
        if n > 1:
            stack.append((F_SEQ, body, 1, env))
        return EVAL, body[0], None

    @staticmethod
    def _test(test):
        return True if type(test) is Symbol and test.name == "else" else test

    @staticmethod
    def _bindings(spec):
        """(let [a 1 b 2] ...) or (let ((a 1) (b 2)) ...), as (name, form) pairs."""
        if type(spec) is not tuple:
            raise LispError("syntax", "let needs a list of bindings")
        if spec and spec[0] == VEC:
            flat = spec[1:]
            if len(flat) % 2:
                raise LispError("syntax", "let needs a value for every name")
            return [(_check_name(flat[i], "a binding"), flat[i + 1]) for i in range(0, len(flat), 2)]
        pairs = []
        for pair in spec:
            if type(pair) is not tuple or len(pair) != 2:
                raise LispError("syntax", "each let binding is (name value)")
            pairs.append((_check_name(pair[0], "a binding"), pair[1]))
        return pairs
