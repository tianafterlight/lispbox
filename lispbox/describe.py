"""The text that tells an agent what it can write."""
from __future__ import annotations

LANGUAGE = """\
You write programs in a small Lisp. A program is one or more forms; the
value of the last one is returned to you, along with anything printed.

Values: nil, true, false, integers (64-bit), floats, "strings", lists
[1 2 3], maps {:name "x" :n 1} (keys are strings; :name is the string
"name"), and functions. Only nil and false count as false. Lists and maps
cannot be changed; functions return new ones.

Forms:
  (def name value)              (defn name [a b] body...)
  (fn [a b & rest] body...)     (let [a 1 b (+ a 1)] body...)
  (if test then else)           (cond test1 result1 test2 result2 :else result)
  (when test body...)           (unless test body...)
  (do a b c)                    (and a b)  (or a b)
  (try body... (catch e handler...))   ; e is {:kind "..." :message "..."}
  (quote x) or 'x

Functions:
  numbers   + - * / quot mod < > <= >= = not= min max abs inc dec int float
  lists     list cons append concat first rest last nth len empty? reverse
            take drop range sort contains? index-of map filter reduce apply
  maps      get assoc dissoc merge keys vals contains?
  strings   str repr substr split lines words join trim upper lower
            starts-with? ends-with? replace index-of parse-json to-json
  other     not nil? type number? int? float? string? list? map? bool? fn?
            print println error

There are no loops: use map, filter, reduce, or a function that calls
itself (a call in the last position of a function uses no extra space).
There is no way to read files, run commands or reach the network except
through the tools listed below. A name that is not listed does not exist.
"""


def describe(sandbox):
    lines = [LANGUAGE]
    if sandbox.tools:
        lines.append("Tools you may call:")
        for tool in sandbox.tools.values():
            notes = []
            if tool.max_calls is not None:
                notes.append("at most %d per program" % tool.max_calls)
            if tool.confirm:
                notes.append("each call needs approval")
            lines.append("  %s%s" % (tool.signature(), "   ; " + ", ".join(notes) if notes else ""))
            if tool.doc:
                lines.append("      " + tool.doc)
    else:
        lines.append("No tools are available: programs can only compute.")
    limits = sandbox.limits
    lines.append("")
    lines.append("Limits for each program: %d steps, %d tool calls, %g seconds, %d characters of output."
                 % (limits.fuel, limits.tool_calls, limits.seconds, limits.output))
    lines.append("A tool that fails raises an error you can catch with try. Reaching a limit ends the program.")
    return "\n".join(lines)
