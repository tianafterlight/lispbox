"""The reader: program text to data.

Lists are Python tuples, so a program cannot change one after it is made.
The reader does not call itself for nested lists, so deep nesting in the
input cannot overflow the host's stack; it is refused at MAX_DEPTH.
"""
from __future__ import annotations

from .errors import LispError

MAX_DEPTH = 200
INT_MIN, INT_MAX = -(1 << 63), (1 << 63) - 1


class Symbol(object):
    """A name in a program. Not a string, so the two cannot be confused."""

    __slots__ = ("name",)

    def __init__(self, name):
        self.name = name

    def __eq__(self, other):
        return type(other) is Symbol and other.name == self.name

    def __ne__(self, other):
        return not self.__eq__(other)

    def __hash__(self):
        return hash(("symbol", self.name))

    def __repr__(self):
        return self.name


QUOTE = Symbol("quote")
VEC = Symbol("%vec")  # [a b c] reads as (%vec a b c), which makes a list
MAP = Symbol("%map")  # {:k v} reads as (%map "k" v), which makes a map

_DELIMS = "()[]{}'\";"
_DIGITS = "0123456789"
_CLOSER = {"(": ")", "[": "]", "{": "}"}
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "0": "\0"}


def _syntax(message, line):
    return LispError("syntax", "line %d: %s" % (line, message))


def _atom(token, line):
    if token == "nil":
        return None
    if token == "true":
        return True
    if token == "false":
        return False
    first = token[0]
    if first == ":":
        if len(token) == 1:
            raise _syntax("':' alone is not a keyword", line)
        return token[1:]  # a keyword is its own name, as a string
    if first in _DIGITS or (first in "+-." and len(token) > 1 and (token[1] in _DIGITS or token[1] == ".")):
        if len(token) > 40:
            raise _syntax("number is too long", line)
        body = token[1:] if first in "+-" else token
        if all(ch in _DIGITS for ch in body):
            value = int(token)
            if not INT_MIN <= value <= INT_MAX:
                raise _syntax("integer does not fit in 64 bits: %s" % token, line)
            return value
        if "_" not in token and token.isascii():  # float() would accept 1_000 and other scripts' digits
            try:
                return float(token)
            except ValueError:
                pass
        raise _syntax("not a number: %s" % token, line)
    return Symbol(token)


def read_all(text):
    """Every form in the text, in order. Raises LispError('syntax')."""
    forms = []
    stack = []  # open brackets: [opener, items, line]; a pending quote: ["'", None, line]
    i, n, line = 0, len(text), 1

    def emit(datum):
        while stack and stack[-1][0] == "'":
            stack.pop()
            datum = (QUOTE, datum)
        if stack:
            stack[-1][1].append(datum)
        else:
            forms.append(datum)

    while i < n:
        c = text[i]
        if c == "\n":
            line += 1
            i += 1
        elif c.isspace() or c == ",":  # a comma is space, as in Clojure
            i += 1
        elif c == ";":
            while i < n and text[i] != "\n":
                i += 1
        elif c in "([{":
            if len(stack) >= MAX_DEPTH:
                raise _syntax("nested more than %d deep" % MAX_DEPTH, line)
            stack.append([c, [], line])
            i += 1
        elif c in ")]}":
            if not stack or stack[-1][0] == "'":
                raise _syntax("unexpected %s" % c, line)
            opener, items, opened = stack.pop()
            if _CLOSER[opener] != c:
                raise _syntax("%s opened on line %d is closed by %s" % (opener, opened, c), line)
            quoted = any(entry[0] == "'" for entry in stack)
            if opener == "(":
                datum = tuple(items)
            elif opener == "[":
                datum = tuple(items) if quoted else (VEC,) + tuple(items)
            else:
                if len(items) % 2:
                    raise _syntax("a map needs a value for every key", line)
                if quoted:
                    datum = {}
                    for k in range(0, len(items), 2):
                        if type(items[k]) is not str:
                            raise _syntax("a quoted map needs string or keyword keys", line)
                        datum[items[k]] = items[k + 1]
                else:
                    datum = (MAP,) + tuple(items)
            emit(datum)
            i += 1
        elif c == "'":
            if len(stack) >= MAX_DEPTH:
                raise _syntax("nested more than %d deep" % MAX_DEPTH, line)
            stack.append(["'", None, line])
            i += 1
        elif c == '"':
            start_line = line
            i += 1
            parts = []
            while True:
                if i >= n:
                    raise _syntax("string is never closed", start_line)
                c = text[i]
                if c == '"':
                    i += 1
                    break
                if c == "\\":
                    i += 1
                    if i >= n:
                        raise _syntax("string is never closed", start_line)
                    escape = text[i]
                    if escape not in _ESCAPES:
                        raise _syntax("unknown escape \\%s" % escape, line)
                    parts.append(_ESCAPES[escape])
                else:
                    if c == "\n":
                        line += 1
                    parts.append(c)
                i += 1
            emit("".join(parts))
        else:
            j = i
            while j < n and not text[j].isspace() and text[j] != "," and text[j] not in _DELIMS:
                j += 1
            emit(_atom(text[i:j], line))
            i = j

    if stack:
        opener, _, opened = stack[-1]
        if opener == "'":
            raise _syntax("quote with nothing after it", opened)
        raise _syntax("%s is never closed" % opener, opened)
    return forms
