"""The functions every program starts with.

None of them reads or writes anything outside the program's own values.
Anything that touches the world is a tool, and tools are granted by the
host one at a time (see sandbox.py).

Each function here either works in time proportional to the size of its
arguments, which the machine has already charged for, or counts its own
work as it goes. Each one counts the memory of what it returns before it
builds it.
"""
from __future__ import annotations

import json
import math

from .errors import LispError
from .interp import Builtin, Closure, Hof, ToolFn, truthy, type_name
from .reader import INT_MAX, INT_MIN, MAP, VEC, Symbol

MAX_NESTING = 64

BUILTINS = {}


def builtin(name, lo, hi=-1):
    def register(fn):
        BUILTINS[name] = Builtin(name, fn, lo, lo if hi == -1 else hi)
        return fn
    return register


def wrong(who, wanted, got):
    return LispError("type", "%s needs %s, not %s" % (who, wanted, describe_kind(got)))


def describe_kind(value):
    name = type_name(value)
    return name if name == "nil" else ("an " if name[0] in "aeiou" else "a ") + name


def num(x, who):
    if type(x) is int or type(x) is float:
        return x
    raise wrong(who, "a number", x)


def integer(x, who):
    if type(x) is int:
        return x
    raise wrong(who, "an integer", x)


def string(x, who):
    if type(x) is str:
        return x
    raise wrong(who, "a string", x)


def lst(x, who):
    if type(x) is tuple:
        return x
    raise wrong(who, "a list", x)


def mapping(x, who):
    if type(x) is dict:
        return x
    raise wrong(who, "a map", x)


def fit(r):
    if type(r) is int and not INT_MIN <= r <= INT_MAX:
        raise LispError("overflow", "the integer does not fit in 64 bits")
    return r


# ---- comparing and printing: these walk a whole value, so they count ------

def deep_equal(m, a, b):
    todo = [(a, b)]
    while todo:
        m.charge(1)
        x, y = todo.pop()
        if x is y:
            continue
        tx, ty = type(x), type(y)
        if (tx is int or tx is float) and (ty is int or ty is float):
            if x != y:
                return False
        elif tx is not ty:
            return False
        elif tx is tuple:
            if len(x) != len(y):
                return False
            todo.extend(zip(x, y))
        elif tx is dict:
            if len(x) != len(y):
                return False
            for key, value in x.items():
                if key not in y:
                    return False
                todo.append((value, y[key]))
        elif x != y:
            return False
    return True


def show(m, value, readable, depth=0):
    """A value as text. readable=True puts strings in quotes."""
    if value is None:
        return "nil"
    t = type(value)
    if t is bool:
        return "true" if value else "false"
    if t is int:
        return str(value)
    if t is float:
        return repr(value)
    if t is str:
        m.alloc(len(value) + 2)
        return json.dumps(value, ensure_ascii=False) if readable else value
    if t is Symbol:
        return value.name
    if t is tuple or t is dict:
        if depth >= MAX_NESTING:
            return "..."
        m.alloc(2 * len(value) + 2)
        if t is tuple:
            return "(" + " ".join([show(m, x, True, depth + 1) for x in value]) + ")"
        return "{" + " ".join(["%s %s" % (json.dumps(k, ensure_ascii=False), show(m, v, True, depth + 1))
                               for k, v in value.items()]) + "}"
    if t is Closure:
        return "<fn %s>" % (value.name or "anonymous")
    if t is Builtin or t is Hof:
        return "<fn %s>" % value.name
    if t is ToolFn:
        return "<tool %s>" % value.tool.name
    return "<unknown>"


def to_host(m, value, functions_ok=False, depth=0):
    """A value as plain JSON-like Python data, for a tool or for the host."""
    t = type(value)
    if value is None or t is bool or t is int or t is float:
        return value
    if t is str:
        m.alloc(len(value) // 8 + 1)
        return value
    if t is Symbol:
        return value.name
    if t is tuple or t is dict:
        if depth >= MAX_NESTING:
            raise LispError("nesting", "the value is nested more than %d deep" % MAX_NESTING)
        m.alloc(len(value) + 1)
        if t is tuple:
            return [to_host(m, x, functions_ok, depth + 1) for x in value]
        return {k: to_host(m, v, functions_ok, depth + 1) for k, v in value.items()}
    if functions_ok:
        return show(m, value, True)
    raise LispError("type", "a function cannot be passed out of the program")


def clean_text(text):
    """Text with any half of a surrogate pair replaced. Such text cannot be
    written as UTF-8, and would fail later, in the host, when printed."""
    try:
        text.encode("utf-8")
        return text
    except UnicodeEncodeError:
        return text.encode("utf-8", "replace").decode("utf-8")


def from_host(m, obj, depth=0):
    """Plain data from a tool, as a value. Anything else is refused, which
    is what keeps objects of the host out of the program's reach."""
    t = type(obj)
    if obj is None or t is bool or t is float:
        return obj
    if t is int:
        if not INT_MIN <= obj <= INT_MAX:
            raise LispError("overflow", "an integer from outside does not fit in 64 bits")
        return obj
    if t is str:
        m.alloc(len(obj) + 1)
        return clean_text(obj)
    if t is list or t is tuple or t is dict:
        if depth >= MAX_NESTING:
            raise LispError("nesting", "a value from outside is nested more than %d deep" % MAX_NESTING)
        m.alloc(len(obj) + 1)
        if t is dict:
            out = {}
            for key, value in obj.items():
                if type(key) is not str:
                    raise LispError("type", "a map from outside has a key that is not a string")
                m.alloc(len(key) + 1)
                out[clean_text(key)] = from_host(m, value, depth + 1)
            return out
        return tuple([from_host(m, x, depth + 1) for x in obj])
    raise LispError("type", "a value of an unsupported kind came from outside")


# ---- numbers ---------------------------------------------------------------

@builtin("+", 0, None)
def _add(m, a):
    r = 0
    for x in a:
        r = fit(r + num(x, "+"))
    return r


@builtin("*", 0, None)
def _mul(m, a):
    r = 1
    for x in a:
        r = fit(r * num(x, "*"))
    return r


@builtin("-", 1, None)
def _sub(m, a):
    r = num(a[0], "-")
    if len(a) == 1:
        return fit(-r)
    for x in a[1:]:
        r = fit(r - num(x, "-"))
    return r


@builtin("/", 2, None)
def _div(m, a):
    r = float(num(a[0], "/"))
    for x in a[1:]:
        d = num(x, "/")
        if d == 0:
            raise LispError("math", "division by zero")
        r = r / d
    return r


@builtin("quot", 2)
def _quot(m, a):
    x, y = integer(a[0], "quot"), integer(a[1], "quot")
    if y == 0:
        raise LispError("math", "division by zero")
    q = abs(x) // abs(y)
    return fit(q if (x < 0) == (y < 0) else -q)


@builtin("mod", 2)
def _mod(m, a):
    x, y = integer(a[0], "mod"), integer(a[1], "mod")
    if y == 0:
        raise LispError("math", "division by zero")
    return x % y


def _ordered(name, test):
    @builtin(name, 2, None)
    def compare(m, a):
        kind = type(a[0])
        if kind is not str:
            kind = None
        for i in range(len(a)):
            x = a[i]
            if kind is str:
                string(x, name)
            else:
                num(x, name)
            if i and not test(a[i - 1], x):
                return False
        return True
    return compare


_ordered("<", lambda x, y: x < y)
_ordered(">", lambda x, y: x > y)
_ordered("<=", lambda x, y: x <= y)
_ordered(">=", lambda x, y: x >= y)


@builtin("=", 2, None)
def _eq(m, a):
    for i in range(1, len(a)):
        if not deep_equal(m, a[i - 1], a[i]):
            return False
    return True


@builtin("not=", 2)
def _ne(m, a):
    return not deep_equal(m, a[0], a[1])


@builtin("min", 1, None)
def _min(m, a):
    return min([num(x, "min") for x in a])


@builtin("max", 1, None)
def _max(m, a):
    return max([num(x, "max") for x in a])


@builtin("abs", 1)
def _abs(m, a):
    return fit(abs(num(a[0], "abs")))


@builtin("inc", 1)
def _inc(m, a):
    return fit(num(a[0], "inc") + 1)


@builtin("dec", 1)
def _dec(m, a):
    return fit(num(a[0], "dec") - 1)


@builtin("int", 1)
def _int(m, a):
    x = a[0]
    if type(x) is int:
        return x
    if type(x) is float:
        if math.isnan(x) or math.isinf(x):
            raise LispError("math", "int: %r has no integer value" % x)
        return fit(int(x))
    text = string(x, "int").strip()
    if len(text) > 20 or not text.isascii():
        raise LispError("type", "int: not an integer")
    try:
        return fit(int(text, 10))
    except ValueError:
        raise LispError("type", "int: not an integer")


@builtin("float", 1)
def _float(m, a):
    x = a[0]
    if type(x) is int or type(x) is float:
        return float(x)
    text = string(x, "float").strip()
    if len(text) > 40 or not text.isascii() or "_" in text:
        raise LispError("type", "float: not a number")
    try:
        return float(text)
    except ValueError:
        raise LispError("type", "float: not a number")


# ---- truth and kinds -------------------------------------------------------

@builtin("not", 1)
def _not(m, a):
    return not truthy(a[0])


def _kind(name, kinds):
    @builtin(name, 1)
    def test(m, a):
        return type(a[0]) in kinds
    return test


_kind("number?", (int, float))
_kind("int?", (int,))
_kind("float?", (float,))
_kind("string?", (str,))
_kind("list?", (tuple,))
_kind("map?", (dict,))
_kind("bool?", (bool,))
_kind("symbol?", (Symbol,))
_kind("fn?", (Closure, Builtin, Hof, ToolFn))


@builtin("nil?", 1)
def _nilp(m, a):
    return a[0] is None


@builtin("type", 1)
def _type(m, a):
    return type_name(a[0])


# ---- lists -----------------------------------------------------------------

def _make_list(m, a):
    m.alloc(len(a) + 1)
    return tuple(a)


BUILTINS["list"] = Builtin("list", _make_list, 0, None)
BUILTINS[VEC.name] = Builtin("list", _make_list, 0, None)


@builtin("cons", 2)
def _cons(m, a):
    xs = lst(a[1], "cons")
    m.alloc(len(xs) + 2)
    return (a[0],) + xs


@builtin("append", 1, None)
def _append(m, a):
    xs = lst(a[0], "append")
    m.alloc(len(xs) + len(a))
    return xs + tuple(a[1:])


@builtin("concat", 0, None)
def _concat(m, a):
    m.alloc(sum([len(lst(x, "concat")) for x in a]) + 1)
    out = ()
    for x in a:
        out = out + x
    return out


@builtin("first", 1)
def _first(m, a):
    xs = lst(a[0], "first")
    return xs[0] if xs else None


@builtin("last", 1)
def _last(m, a):
    xs = lst(a[0], "last")
    return xs[-1] if xs else None


@builtin("rest", 1)
def _rest(m, a):
    xs = lst(a[0], "rest")
    m.alloc(len(xs))
    return xs[1:]


@builtin("nth", 2, 3)
def _nth(m, a):
    xs, i = lst(a[0], "nth"), integer(a[1], "nth")
    if 0 <= i < len(xs):
        return xs[i]
    if len(a) == 3:
        return a[2]
    raise LispError("range", "nth: there is no item %d in a list of %d" % (i, len(xs)))


def _len(m, a):
    x = a[0]
    if type(x) in (str, tuple, dict):
        return len(x)
    if x is None:
        return 0
    raise wrong("len", "a string, list or map", x)


BUILTINS["len"] = Builtin("len", _len, 1, 1)
BUILTINS["count"] = Builtin("count", _len, 1, 1)


@builtin("empty?", 1)
def _empty(m, a):
    return _len(m, a) == 0


@builtin("reverse", 1)
def _reverse(m, a):
    xs = lst(a[0], "reverse")
    m.alloc(len(xs) + 1)
    return xs[::-1]


@builtin("take", 2)
def _take(m, a):
    n, xs = integer(a[0], "take"), lst(a[1], "take")
    n = max(0, min(n, len(xs)))
    m.alloc(n + 1)
    return xs[:n]


@builtin("drop", 2)
def _drop(m, a):
    n, xs = integer(a[0], "drop"), lst(a[1], "drop")
    n = max(0, min(n, len(xs)))
    m.alloc(len(xs) - n + 1)
    return xs[n:]


@builtin("range", 1, 3)
def _range(m, a):
    values = [integer(x, "range") for x in a]
    start, stop, step = 0, 0, 1
    if len(values) == 1:
        stop = values[0]
    else:
        start, stop = values[0], values[1]
        if len(values) == 3:
            step = values[2]
    if step == 0:
        raise LispError("math", "range: the step cannot be zero")
    r = range(start, stop, step)
    m.alloc(len(r) + 1)
    m.charge(len(r) >> 5)
    return tuple(r)


@builtin("sort", 1)
def _sort(m, a):
    xs = lst(a[0], "sort")
    kinds = set([type(x) for x in xs])
    if not (kinds <= {int, float} or kinds <= {str}):
        raise LispError("type", "sort needs a list of numbers or a list of strings")
    m.alloc(len(xs) + 1)
    m.charge(len(xs))
    return tuple(sorted(xs))


@builtin("contains?", 2)
def _contains(m, a):
    coll, x = a
    if type(coll) is dict:
        return type(x) is str and x in coll
    if type(coll) is str:
        return string(x, "contains?") in coll
    for item in lst(coll, "contains?"):
        if deep_equal(m, item, x):
            return True
    return False


@builtin("index-of", 2)
def _index_of(m, a):
    coll, x = a
    if type(coll) is str:
        i = coll.find(string(x, "index-of"))
        return None if i < 0 else i
    for i, item in enumerate(lst(coll, "index-of")):
        if deep_equal(m, item, x):
            return i
    return None


# ---- maps ------------------------------------------------------------------

def _make_map(m, a):
    if len(a) % 2:
        raise LispError("args", "a map needs a value for every key")
    m.alloc(len(a) + 1)
    out = {}
    for i in range(0, len(a), 2):
        out[string(a[i], "a map key")] = a[i + 1]
    return out


BUILTINS["hash-map"] = Builtin("hash-map", _make_map, 0, None)
BUILTINS[MAP.name] = Builtin("hash-map", _make_map, 0, None)


@builtin("get", 2, 3)
def _get(m, a):
    coll, key = a[0], a[1]
    default = a[2] if len(a) == 3 else None
    if type(coll) is dict:
        return coll.get(key, default) if type(key) is str else default
    if type(coll) is tuple:
        return coll[key] if type(key) is int and 0 <= key < len(coll) else default
    if coll is None:
        return default
    raise wrong("get", "a map or a list", coll)


@builtin("assoc", 3, None)
def _assoc(m, a):
    source = mapping(a[0], "assoc")
    if not len(a) % 2:
        raise LispError("args", "assoc needs a value for every key")
    m.alloc(len(source) + len(a))
    out = dict(source)
    for i in range(1, len(a), 2):
        out[string(a[i], "a map key")] = a[i + 1]
    return out


@builtin("dissoc", 1, None)
def _dissoc(m, a):
    source = mapping(a[0], "dissoc")
    m.alloc(len(source) + 1)
    out = dict(source)
    for key in a[1:]:
        if type(key) is str:
            out.pop(key, None)
    return out


@builtin("merge", 0, None)
def _merge(m, a):
    m.alloc(sum([len(mapping(x, "merge")) for x in a]) + 1)
    out = {}
    for x in a:
        out.update(x)
    return out


@builtin("keys", 1)
def _keys(m, a):
    source = mapping(a[0], "keys")
    m.alloc(len(source) + 1)
    return tuple(source.keys())


@builtin("vals", 1)
def _vals(m, a):
    source = mapping(a[0], "vals")
    m.alloc(len(source) + 1)
    return tuple(source.values())


# ---- strings ---------------------------------------------------------------

@builtin("str", 0, None)
def _str(m, a):
    parts = [show(m, x, False) for x in a]
    m.alloc(sum([len(p) for p in parts]) + 1)
    return "".join(parts)


@builtin("repr", 1)
def _repr(m, a):
    return show(m, a[0], True)


@builtin("substr", 2, 3)
def _substr(m, a):
    s, start = string(a[0], "substr"), integer(a[1], "substr")
    end = integer(a[2], "substr") if len(a) == 3 else len(s)
    start = max(0, min(start, len(s)))
    end = max(start, min(end, len(s)))
    m.alloc(end - start + 1)
    return s[start:end]


@builtin("split", 2)
def _split(m, a):
    s, sep = string(a[0], "split"), string(a[1], "split")
    if not sep:
        raise LispError("args", "split: the separator cannot be empty")
    m.alloc(len(s) + s.count(sep) + 2)
    return tuple(s.split(sep))


@builtin("lines", 1)
def _lines(m, a):
    s = string(a[0], "lines")
    m.alloc(len(s) + s.count("\n") + 2)
    return tuple(s.splitlines())


@builtin("words", 1)
def _words(m, a):
    s = string(a[0], "words")
    m.alloc(2 * len(s) + 2)
    return tuple(s.split())


@builtin("join", 2)
def _join(m, a):
    sep, xs = a
    if type(sep) is tuple and type(xs) is str:
        sep, xs = xs, sep  # either order
    sep, xs = string(sep, "join"), lst(xs, "join")
    parts = [show(m, x, False) for x in xs]
    m.alloc(sum([len(p) for p in parts]) + len(sep) * len(parts) + 1)
    return sep.join(parts)


@builtin("trim", 1)
def _trim(m, a):
    s = string(a[0], "trim")
    m.alloc(len(s) + 1)
    return s.strip()


@builtin("upper", 1)
def _upper(m, a):
    s = string(a[0], "upper")
    m.alloc(3 * len(s) + 1)
    return s.upper()


@builtin("lower", 1)
def _lower(m, a):
    s = string(a[0], "lower")
    m.alloc(3 * len(s) + 1)
    return s.lower()


@builtin("starts-with?", 2)
def _starts(m, a):
    return string(a[0], "starts-with?").startswith(string(a[1], "starts-with?"))


@builtin("ends-with?", 2)
def _ends(m, a):
    return string(a[0], "ends-with?").endswith(string(a[1], "ends-with?"))


@builtin("replace", 3)
def _replace(m, a):
    s, old, new = [string(x, "replace") for x in a]
    if not old:
        raise LispError("args", "replace: the text to find cannot be empty")
    m.alloc(len(s) + s.count(old) * max(0, len(new) - len(old)) + 1)
    return s.replace(old, new)


def _json_int(text):
    if len(text) > 20:
        raise ValueError("integer too long")
    return int(text)


@builtin("parse-json", 1)
def _parse_json(m, a):
    text = string(a[0], "parse-json")
    try:
        data = json.loads(text, parse_int=_json_int)
    except ValueError:
        raise LispError("json", "parse-json: the text is not JSON")
    return from_host(m, data)


@builtin("to-json", 1)
def _to_json(m, a):
    text = json.dumps(to_host(m, a[0]), ensure_ascii=False)
    m.alloc(len(text) + 1)
    return text


# ---- output and errors -----------------------------------------------------

@builtin("print", 0, None)
def _print(m, a):
    m.emit(" ".join([show(m, x, False) for x in a]))
    return None


@builtin("println", 0, None)
def _println(m, a):
    m.emit(" ".join([show(m, x, False) for x in a]) + "\n")
    return None


@builtin("error", 1, None)
def _error(m, a):
    raise LispError("user", " ".join([show(m, x, False) for x in a]))


for _name in ("apply", "map", "filter", "reduce"):
    BUILTINS[_name] = Hof(_name)
