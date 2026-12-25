"""The two ways a program can stop early."""
from __future__ import annotations


class LispError(Exception):
    """A mistake in the program, or a tool that failed.

    The program can catch these with (try ... (catch e ...)).
    """

    def __init__(self, kind, message, **extra):
        Exception.__init__(self, message)
        self.kind = kind
        self.message = message
        self.extra = extra

    def as_value(self):
        value = {"kind": self.kind, "message": self.message}
        value.update(self.extra)
        return value


class BudgetError(Exception):
    """A limit was reached. The program cannot catch this; the run ends."""

    def __init__(self, kind, message):
        Exception.__init__(self, message)
        self.kind = kind
        self.message = message


class ToolError(Exception):
    """Raise this from a tool to hand the program a message it may read.

    Any other exception from a tool is reported to the program by type name
    only, so that details of the host do not leak into the sandbox.
    """
