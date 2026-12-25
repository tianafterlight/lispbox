"""What the host uses: limits, tools, and running a program.

    box = Sandbox(tools=[Tool("add-note", add_note, params=[Param("text", "str")])])
    result = box.run('(add-note "hello")')

A program can call a tool only if the host passed it in here. There is no
other way to reach one: the program has no import, no eval, no attribute
access and no way to name anything that was not put in its environment.
"""
from __future__ import annotations

import json
import re
import time

from .builtins import BUILTINS, clean_text, from_host, to_host
from .errors import BudgetError, LispError, ToolError
from .interp import SPECIAL, Env, Machine, ToolFn, type_name
from .reader import read_all

_NAME = re.compile(r"^[a-z][a-z0-9?!*<>=/+-]*$")
_TYPES = {
    "str": (str,), "int": (int,), "num": (int, float), "bool": (bool,),
    "list": (tuple,), "map": (dict,), "any": None,
}


class Limits(object):
    """What one run of a program may use. Every field is a hard stop."""

    def __init__(self, fuel=200000, alloc=2000000, depth=1000, output=32000,
                 seconds=20.0, source=50000, tool_calls=50):
        self.fuel = fuel              # steps of the evaluator
        self.alloc = alloc            # units of memory allocated in total (roughly a character or a list slot each)
        self.depth = depth            # nested calls that are not in tail position
        self.output = output          # characters printed; more is dropped and flagged
        self.seconds = seconds        # wall-clock time, checked between steps and before each tool call
        self.source = source          # characters of program text
        self.tool_calls = tool_calls  # tool calls in one run, over all tools

    def as_dict(self):
        return dict(self.__dict__)


class Param(object):
    def __init__(self, name, type="any", optional=False):
        if type not in _TYPES:
            raise ValueError("unknown parameter type %r; use one of %s" % (type, ", ".join(sorted(_TYPES))))
        self.name = name
        self.type = type
        self.optional = optional


class Tool(object):
    """One thing the program is allowed to do to the world.

    fn       called with plain Python data (None, bool, int, float, str,
             list, dict) and must return the same kinds of data.
    params   checked before fn is called. Optional ones come last.
    max_calls  how many times one run may call it; None for no limit of
             its own (Limits.tool_calls still applies).
    fuel     what each call costs the program, on top of its steps.
    confirm  if true, the host's confirm function is asked before every
             call and may refuse.
    """

    def __init__(self, name, fn, doc="", params=(), max_calls=None, fuel=100, confirm=False):
        if not _NAME.match(name):
            raise ValueError("tool name %r must look like a-lisp-name" % name)
        params = tuple(params)
        seen_optional = False
        for p in params:
            if seen_optional and not p.optional:
                raise ValueError("tool %s: required parameters must come before optional ones" % name)
            seen_optional = seen_optional or p.optional
        self.name = name
        self.fn = fn
        self.doc = doc
        self.params = params
        self.max_calls = max_calls
        self.fuel = fuel
        self.confirm = confirm

    def signature(self):
        parts = [self.name]
        for p in self.params:
            text = "%s:%s" % (p.name, p.type)
            parts.append("[%s]" % text if p.optional else text)
        return "(" + " ".join(parts) + ")"


class Result(object):
    """What came back from one run."""

    def __init__(self, ok, value, error, output, output_truncated, calls, fuel, alloc, seconds):
        self.ok = ok                    # True if the program ran to its end
        self.value = value              # the last form's value, as plain data
        self.error = error              # None, or {"kind", "message", "limit"}
        self.output = output            # what it printed
        self.output_truncated = output_truncated
        self.calls = calls              # one record per tool call, in order
        self.fuel = fuel
        self.alloc = alloc
        self.seconds = seconds

    def as_dict(self):
        return dict(self.__dict__)

    def observation(self, max_chars=4000):
        """The run as text an agent can read on its next turn."""
        lines = []
        if self.output:
            lines.append("output:\n" + self.output + (" [more was dropped]" if self.output_truncated else ""))
        if self.ok:
            lines.append("value: " + json.dumps(self.value, ensure_ascii=False, default=str))
        else:
            lines.append("%s: %s" % ("stopped at a limit" if self.error["limit"] else "error",
                                     self.error["message"]))
        refused = [c for c in self.calls if not c["ok"]]
        if refused and self.ok:
            lines.append("tool calls that failed: " + "; ".join(
                ["%s: %s" % (c["tool"], c["error"]) for c in refused]))
        text = "\n".join(lines)
        return text if len(text) <= max_chars else text[:max_chars] + "\n[cut off at %d characters]" % max_chars


def _preview(data, limit=200):
    text = json.dumps(data, ensure_ascii=False, default=str)
    return text if len(text) <= limit else text[:limit] + "..."


class Sandbox(object):
    """A set of tools and limits. Programs are run against it.

    confirm(tool_name, args) -> bool is asked before each call of a tool
    made with confirm=True. Without one, such calls are refused.
    log(record) is called once per tool call, allowed or not.
    """

    def __init__(self, tools=(), limits=None, confirm=None, log=None):
        self.limits = limits or Limits()
        self.confirm = confirm
        self.log = log
        self.tools = {}
        for tool in tools:
            if tool.name in SPECIAL or tool.name in BUILTINS or tool.name in self.tools:
                raise ValueError("the name %r is already taken" % tool.name)
            self.tools[tool.name] = tool

    def with_tools(self, *tools):
        return Sandbox(list(self.tools.values()) + list(tools), self.limits, self.confirm, self.log)

    def session(self):
        """Runs that share definitions. Limits apply to each run separately."""
        return Session(self)

    def run(self, source):
        """Run one program on its own, with nothing left from earlier runs."""
        return Session(self).run(source)

    def describe(self):
        """The language and the granted tools, as text to give an agent."""
        from .describe import describe
        return describe(self)


class Session(object):
    def __init__(self, sandbox):
        self.sandbox = sandbox
        variables = dict(BUILTINS)
        for name, tool in sandbox.tools.items():
            variables[name] = ToolFn(tool)
        self.env = Env(variables, None)
        self.runs = 0

    def run(self, source):
        box = self.sandbox
        limits = box.limits
        calls = []
        counts = {}
        started = time.monotonic()
        self.runs += 1

        def call_tool(machine, tool, args):
            return self._call_tool(machine, tool, args, calls, counts)

        machine = Machine(limits, call_tool)
        value, error = None, None
        try:
            if type(source) is not str:
                raise LispError("syntax", "a program must be text")
            if len(source) > limits.source:
                raise BudgetError("source", "the program is longer than %d characters" % limits.source)
            forms = read_all(clean_text(source))  # all of it, before any of it runs
            last = None
            for form in forms:
                last = machine.run(form, self.env)
            value = to_host(machine, last, functions_ok=True)
        except BudgetError as err:
            error = {"kind": err.kind, "message": err.message, "limit": True}
        except LispError as err:
            error = {"kind": err.kind, "message": err.message, "limit": False}
        except RecursionError:
            error = {"kind": "nesting", "message": "a value is nested too deeply", "limit": False}
        return Result(error is None, value if error is None else None, error,
                      "".join(machine.out), machine.out_truncated, calls,
                      machine.fuel_used, machine.alloc_used, time.monotonic() - started)

    def _call_tool(self, machine, tool, args, calls, counts):
        box = self.sandbox
        record = {"n": len(calls) + 1, "run": self.runs, "tool": tool.name, "args": None,
                  "ok": False, "error": None, "seconds": 0.0}
        detail = None  # why a tool crashed: for the host's log only, never for the program
        started = time.monotonic()
        try:
            if len(calls) >= box.limits.tool_calls:
                raise BudgetError("tool-calls", "the program made more than %d tool calls" % box.limits.tool_calls)
            calls.append(record)
            used = counts.get(tool.name, 0)
            if tool.max_calls is not None and used >= tool.max_calls:
                raise LispError("tool", "%s may be called %d time%s in one run" % (
                    tool.name, tool.max_calls, "" if tool.max_calls == 1 else "s"), tool=tool.name)
            counts[tool.name] = used + 1
            machine.charge(tool.fuel)
            machine.check_time()

            required = len([p for p in tool.params if not p.optional])
            if not required <= len(args) <= len(tool.params):
                raise LispError("args", "%s was given %d argument%s; it is called as %s" % (
                    tool.name, len(args), "" if len(args) == 1 else "s", tool.signature()), tool=tool.name)
            for p, a in zip(tool.params, args):
                kinds = _TYPES[p.type]
                if kinds is not None and (type(a) not in kinds):
                    raise LispError("type", "%s: %s must be of type %s, not %s" % (
                        tool.name, p.name, p.type, type_name(a)), tool=tool.name)
            host_args = [to_host(machine, a) for a in args]
            record["args"] = _preview(host_args)

            if tool.confirm:
                allowed = False
                if box.confirm is not None:
                    allowed = box.confirm(tool.name, host_args) is True
                if not allowed:
                    raise LispError("refused", "%s was not approved" % tool.name, tool=tool.name)

            try:
                raw = tool.fn(*host_args)
            except ToolError as err:
                raise LispError("tool", "%s: %s" % (tool.name, err), tool=tool.name)
            except Exception as err:  # the program learns the kind of failure, not its details
                detail = repr(err)[:500]
                raise LispError("tool", "%s failed (%s)" % (tool.name, type(err).__name__), tool=tool.name)
            result = from_host(machine, raw)
            record["ok"] = True
            return result
        except (LispError, BudgetError) as err:
            record["error"] = err.message
            raise
        finally:
            record["seconds"] = round(time.monotonic() - started, 4)
            if box.log is not None:
                # If the log cannot be written, this raises into the host and the
                # run ends there: a call that cannot be recorded is not allowed
                # to look as if it went through normally.
                box.log(dict(record, detail=detail))
