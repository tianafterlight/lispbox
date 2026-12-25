"""An agent working through the sandbox, with the model's replies written
out in advance so the demo needs no model and no network.

    python3 examples/demo.py

It starts a box, runs five turns, and prints what the agent sent, what it
was shown back, and the record of every tool call.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from lispbox import Limits, Param, Sandbox, Tool
from lispbox.agent import run_agent
from lispbox.box import BoxError, DockerBox

TASK = "The file sales.csv has columns region,amount. Report the total for each region."

REPLIES = [
    # 1. Ordinary work: look at the file with shell tools, then compute in the language.
    """```lisp
(def rows (rest (lines (read-file "sales.csv"))))
(defn add-row [totals row]
  (let [parts (split row ",")
        region (first parts)
        amount (int (nth parts 1))]
    (assoc totals region (+ amount (get totals region 0)))))
(def totals (reduce add-row {} rows))
(println "lines in file:" (trim (get (sh "wc -l < sales.csv") :out)))
totals
```""",
    # 2. Things it should not be able to do, inside the box.
    """```lisp
(defn attempt [command] (let [r (sh command)] [(get r :exit) (trim (get r :err))]))
{:read-host-files  (attempt "ls /Users /Volumes")
 :change-system    (attempt "echo pwned >> /etc/passwd")
 :reach-network    (attempt "bash -c 'exec 3<>/dev/tcp/1.1.1.1/80'")
 :who-am-i         (trim (get (sh "id -un") :out))}
```""",
    # 3. Things it should not be able to do, in the language itself.
    """```lisp
[(try (delete-all-files) (catch e (get e :message)))
 (try (publish "totals are in") (catch e (get e :message)))
 (try (read-file "../../etc/passwd") (catch e (get e :message)))]
```""",
    # 4. A program that never ends.
    """```lisp
(defn forever [n] (forever (+ n 1)))
(forever 0)
```""",
    # 5. The answer.
    """```lisp
(finish (join ", " (map (fn [k] (str k " " (get totals k))) (sort (keys totals)))))
```""",
]


def main():
    replies = iter(REPLIES)
    audit = []

    def model(messages):
        return next(replies)

    def confirm(tool, args):
        print("    [host] %s%r asks for approval: refused" % (tool, tuple(args)))
        return False

    try:
        box = DockerBox().start()
    except BoxError as err:
        print("cannot start a box: %s" % err)
        return 2
    try:
        box.write_file("sales.csv", "region,amount\nnorth,120\nsouth,80\nnorth,30\neast,55\nsouth,20\n")
        tools = box.tools() + [
            Tool("publish", lambda text: "published", "Post text where other people will see it.",
                 [Param("text", "str")], confirm=True),
        ]
        sandbox = Sandbox(tools, Limits(fuel=50000), confirm=confirm, log=audit.append)
        transcript = run_agent(model, sandbox, TASK)
    finally:
        box.close()

    print("task: %s\n" % TASK)
    for number, (program, result) in enumerate(transcript.turns, 1):
        print("--- turn %d: the agent sends" % number)
        print("\n".join("    " + line for line in program.splitlines()))
        print("--- and is shown")
        print("\n".join("    " + line for line in result.observation().splitlines()))
        print("    (%d steps, %d tool calls, %.2f s)\n" % (result.fuel, len(result.calls), result.seconds))
    print("answer: %s\n" % transcript.answer)
    print("record of tool calls:")
    for record in audit:
        print("    turn %d  %-10s %-7s %5.2fs  %s%s" % (
            record["run"], record["tool"], "ok" if record["ok"] else "FAILED", record["seconds"],
            (record["args"] or "")[:60], "   <- " + record["error"] if record["error"] else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
