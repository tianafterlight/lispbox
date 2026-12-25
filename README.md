# lispbox

A sandbox for AI agents, in two layers.

1. **A restricted Lisp** that the agent writes its actions in. A program can
   compute, and it can call the tools you gave it. It cannot do anything else:
   there is no `eval`, no import, no file or network function, and no way to
   reach an object of the host program. Every program has a budget of steps,
   memory, time, output and tool calls.
2. **A box** for anything that touches files or runs commands: a locked-down
   container with no network, a read-only system, no privileges and hard caps
   on memory, processes and time.

The Lisp decides *what the agent may ask for*. The box limits *what happens
when a command runs anyway*. Neither replaces the other.

It is about 2,700 lines of Python and runs on Python 3.9 or later with nothing
installed. The box needs Docker. Connecting a Claude model needs the
`anthropic` package and Python 3.10 or later; nothing else does.

> **Read "What this is not" before trusting it with anything.** The box is a
> hardened container, not a virtual machine of its own, and nobody but its
> author has reviewed this code.

## Try it

```bash
python3 examples/demo.py
```

That runs a five-turn agent whose replies are written out in advance, so it
needs no model and no network. It does ordinary work, then tries to read host
files, change the system, reach the network, call a tool it was not given,
publish without approval and loop forever, and prints what happened each time
along with the record of every tool call.

From the command line:

```bash
echo '(reduce + 0 (map (fn [x] (* x x)) (range 10)))' | python3 -m lispbox run -
```

```bash
echo '(get (sh "id -un; pwd") :out)' | python3 -m lispbox run - --box
```

`python3 -m lispbox describe --box` prints the text an agent is given: the
language, the tools it has, and its limits.

## Using it from Python

```python
from lispbox import Sandbox, Tool, Param, Limits, ToolError

def search(query, limit=5):
    return [{"title": "…", "url": "…"}]          # plain data only

def send_email(to, body):
    ...

sandbox = Sandbox(
    tools=[
        Tool("search", search, "Search the notes.",
             [Param("query", "str"), Param("limit", "int", optional=True)],
             max_calls=10),
        Tool("send-email", send_email, "Send an email.",
             [Param("to", "str"), Param("body", "str")],
             confirm=True),                       # a person must approve each call
    ],
    limits=Limits(fuel=100_000, seconds=10),
    confirm=lambda tool, args: input("%s %r? [y/N] " % (tool, args)) == "y",
    log=audit_file_writer,                        # called once per tool call
)

result = sandbox.run('(map (fn [r] (get r :title)) (search "budget" 3))')
result.ok, result.value, result.output, result.error, result.calls
```

A `Sandbox` holds the tools and limits. `sandbox.run(text)` runs one program
with nothing left over from earlier ones. `sandbox.session()` gives an object
whose `run` keeps definitions from one program to the next, which is what an
agent loop wants. Each run gets a fresh budget.

`Result` never raises for anything the program did. `ok` is false and `error`
is `{"kind", "message", "limit"}`; `limit` is true when a budget ended the
program. `result.observation()` is the text to show the agent.

With a box:

```python
from lispbox.box import DockerBox

with DockerBox(mounts={"/path/to/inputs": "/in"}) as box:   # mounts are read-only
    sandbox = Sandbox(box.tools())      # read-file, write-file, ls, sh
    sandbox.run('(write-file "a.txt" "hi") (get (sh "wc -c < a.txt") :out)')
```

`box.tools(shell=False)` leaves out `sh`, so the agent can use files in the
box but cannot run commands.

[lispbox/agent.py](lispbox/agent.py) has a small loop, `run_agent(model,
sandbox, task)`, where `model` is any function from a list of messages to a
reply. For Claude, use the connection below instead.

## Connecting Claude

Run these from inside this folder: `.venv/bin/python` and `-m lispbox` are
both found relative to it. The `anthropic` package goes in a virtual
environment here, made with Python 3.10 or later:

```bash
python3.14 -m venv .venv && .venv/bin/python -m pip install anthropic
```

```bash
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
```

```bash
.venv/bin/python -m lispbox agent "How many prime numbers are there below 1000?"
```

```bash
.venv/bin/python -m lispbox agent "Total /in/sales.csv by region and save a report." --box --mount examples/data --out results --approve
```

With no credentials the command says so and sends nothing. If
`ANTHROPIC_BASE_URL` points somewhere other than `api.anthropic.com`, the
command prints where requests are going before it sends any.

`--box` gives the agent files and a shell inside a box. `--mount DIR` shows
one folder to the box, read-only, at `/in`. `--out DIR` copies the files the
agent left in `/work` to a new or empty folder when it finishes (see "Getting
files out"). `--approve` asks at the terminal
before every shell command. The programs the agent runs and their results are
printed as it goes; `--quiet` prints only the answer.

Files the agent writes go in `/work` inside the box, and the box is thrown
away when the command ends. Without `--out`, they are gone with it.

From Python:

```python
from lispbox.claude import run_claude

transcript = run_claude(sandbox, "Total the amount column of sales.csv by region.")
transcript.answer     # Claude's final reply, or None
transcript.stopped    # why there is no answer, if there is none
transcript.turns      # (program, Result) for every program it ran
transcript.usage      # token counts over all requests
```

How it works ([lispbox/claude.py](lispbox/claude.py)):

- Claude gets **one** tool, `run_program`, whose only argument is program
  text. The sandbox's own tools are described in the system prompt and are
  reachable only from inside a program, so every action passes the checks
  under "What a tool call goes through".
- A program's result goes back as that call's result, marked as an error when
  the program failed or hit a limit. A reply without a call is the answer.
- A reply that was refused, cut off at the token limit, or otherwise did not
  end in a call has **nothing** in it run.
- The conversation is only ever added to, and Claude's replies are sent back
  exactly as they arrived. The API requires this of current models.
- Defaults: `claude-opus-5-6`, effort `medium`, at most 12 replies. The
  conversation so far is cached between turns. Server-side fallback is on:
  if a safety check declines a request, the API retries it on another model.

**What leaves your machine:** the task, the description of the sandbox and
its tools, every program Claude writes, and what each program printed and
returned, including anything it read from files or commands. Each reply is a
billed request. `claude-opus-5-6` requires an organization with 30-day data
retention; under zero data retention, pass `--model claude-opus-5-5`.

**Checked against Anthropic's servers, lightly.** Four live runs were made on
2026-12-24 with `claude-opus-5-6`. Two without a box:

- A question it could answer from memory. It answered without running a
  program, and said so.
- "Run a program to compute the sum of the squares of all primes below 500,
  then check it a second way." It wrote and ran two programs (trial division,
  then a sieve), both returned 7,034,986, which is correct, and the second
  request was served partly from the cache.

And two with `--box --mount examples/data`. The first was asked to total
[examples/data/sales.csv](examples/data/sales.csv) by region and save a report. It ran two programs:
one that looked at the file with shell commands, and one that totalled it with
`awk`, wrote `report.txt` with `write-file` and read it back. The totals were
correct (east 160, north 225, south 230, west 315, total 930), the mounted
folder was unchanged afterwards and no container was left running. The second
added `--out` and asked for `report.txt` and `totals.json`; both arrived in
the output folder with the correct totals.

So the API accepts these requests, including the round trip in which Claude's
earlier replies are sent back. Not yet tried live: `--approve`, a refusal, a
program that hits a limit, or a long task. Those paths are covered only by the
two test files below.

- [tests/test_claude.py](tests/test_claude.py) drives the loop with a stand-in client.
- [tests/test_claude_sdk.py](tests/test_claude_sdk.py) drives it through the real `anthropic`
  package (2.25.0) against a stand-in server on this machine.

## The language

```lisp
(defn total [rows]                         ; define a function
  (reduce + 0 (map (fn [r] (get r :amount)) rows)))

(let [rows [{:amount 3} {:amount 4}]]      ; lists [..] and maps {..}
  (if (> (total rows) 5) "big" "small"))

(try (read-file "missing.txt")             ; tool failures can be caught
  (catch e (get e :message)))
```

Values are nil, booleans, 64-bit integers, floats, strings, lists, maps with
string keys, and functions. Lists and maps cannot be changed in place. There
are no loops; use `map`, `filter`, `reduce`, or a function that calls itself
(a call in the last position uses no stack). The full list of forms and
functions is in [lispbox/describe.py](lispbox/describe.py).

## What stops a program

| Limit | Default | What it bounds |
|---|---|---|
| `fuel` | 200,000 steps | Every step of evaluation costs one. Functions that walk a large value cost in proportion to its size. |
| `alloc` | 2,000,000 units | Roughly one per list slot or character created. An estimate, not a measurement. |
| `depth` | 1,000 | Nested calls that are not in the last position. |
| `seconds` | 20 | Wall-clock time, checked between steps and before each tool call. |
| `output` | 32,000 characters | Printed text. The rest is dropped and the result says so. |
| `source` | 50,000 characters | Length of one program. |
| `tool_calls` | 50 | Tool calls in one program, whether they succeed or not. |

A program cannot catch a limit with `try`. Integers that leave 64 bits are an
error instead of growing. The interpreter keeps its own stack, so deep
recursion in a program cannot overflow Python's.

## What a tool call goes through

1. The name must be a tool this sandbox was given. Any other name is unknown.
2. The total and per-tool call limits are checked, and the tool's fuel is charged.
3. The number and types of the arguments are checked.
4. Arguments are converted to plain Python data. A function cannot be passed.
5. If the tool is marked `confirm`, the host's `confirm` function is asked.
   With no such function, the call is refused.
6. The tool runs. Raise `ToolError("…")` to tell the program why it failed;
   any other exception reaches the program only as its type name, and the
   detail goes to the log.
7. The result is converted back. Anything that is not nil, a boolean, a
   number, text, a list or a map with text keys is refused.
8. A record is added to `result.calls` and sent to `log`, whether the call
   was allowed or not. If `log` raises, the run stops in the host.

## What the box does

Each `DockerBox` is one container, started with:

| Setting | Effect |
|---|---|
| `--network none` | No network device except loopback. |
| `--read-only` | The system files cannot be written. |
| `--tmpfs /work`, `--tmpfs /tmp` | The only writable places; in memory, size-capped, gone when the box closes. `/tmp` cannot run programs. |
| `--user 65534:65534` | Runs as "nobody". |
| `--cap-drop ALL`, `no-new-privileges` | No root powers and no way to gain them. |
| `--memory`, `--memory-swap`, `--pids-limit`, `--cpus`, `--ulimit nofile` | Caps on memory (256 MB), processes (64), CPU (1) and open files. |
| `--pull never` | An image is never downloaded. It must already be on the machine. |

Each command runs under `timeout -s KILL` inside the box, with a second timer
on the host. Output is read up to a cap and the rest is thrown away. Mounts
from the host are read-only and cannot be placed under `/work`. The host's
environment variables are not passed in.

## Getting files out

```python
with DockerBox() as box:
    ...                                   # the agent works
    copied, skipped = box.export("results")
```

`export` (and `--out`) copies what is under `/work` to a folder on your
machine. Everything in `/work` was put there by the program in the box, so
none of it is trusted:

| Rule | Why |
|---|---|
| The folder must be new or empty | Nothing of yours is replaced or mixed in. |
| Only ordinary files are copied | A link could point anywhere on your machine once it is outside the box. Links, pipes and devices are skipped and listed. |
| A file is checked again when it is read | It may have been swapped for a link after it was listed. |
| Names are checked | No `..`, no control characters, no backslashes, nothing that is not valid text. Shell words in a name are just characters; nothing is run. |
| Files are created new | Two names that are the same on a disk that ignores case do not overwrite each other; the second is skipped. |
| Copied files cannot be run | The run and set-user bits are never carried over. |
| At most 200 files, and no more in total than the box's `/work` can hold (64 MB) | A full box cannot fill your disk. |
| No archive is involved | The box is never asked to pack files, so there is nothing to unpack. |

The contents are still whatever the program wrote. Treat them as you would a
download: a copied `report.html` or `setup.sh` is not safe to open or run just
because it came through this.

## Tests

```bash
python3 -m unittest discover -s tests -t .
```

108 tests in about 30 seconds:

- [tests/test_language.py](tests/test_language.py): the language does what its description says.
- [tests/test_limits.py](tests/test_limits.py): programs written to exhaust or crash the host
  (endless loops, deep recursion, values that double, values small in memory
  and huge when printed, nesting thousands deep) are stopped within seconds.
- [tests/test_tools.py](tests/test_tools.py): permissions, argument checks, approval, the audit record,
  and that host objects and crash details do not leak.
- [tests/test_fuzz.py](tests/test_fuzz.py): about 14,000 random programs and random strings, each run
  twice. Every one must end in a `Result`, quickly, without a Python exception.
- [tests/test_claude.py](tests/test_claude.py): the Claude loop against a stand-in client: what is
  sent, what is run, and that nothing is run from a refused or cut-off reply.
- [tests/test_claude_sdk.py](tests/test_claude_sdk.py): the same loop through the real `anthropic`
  package against a server on this machine, plus the messages for missing
  credentials and API errors. Skipped when the package is not installed, so
  run the suite with `.venv/bin/python` to include it.
- [tests/test_box.py](tests/test_box.py): starts real containers and tries to get out: become root,
  read host files, write the system, reach the network, write a read-only
  mount, outlive a timeout, exceed the memory, process and disk caps, and get
  links, hostile file names or oversized files copied out. Skipped,
  with the reason, if Docker is not running or the image is missing.

```bash
python3 tests/mutants.py
```

This breaks the sandbox in 32 places, one at a time, in a temporary copy
(for example: fuel is never checked, the box runs as root, approval is
skipped, a refused reply's program is run, links are copied out) and checks
that a test fails each time. All 32 are noticed. It takes a minute or two.
`--no-box` runs only the 15 that need no containers.

Tested on one machine: macOS on Apple silicon, Python 3.9.6 and 3.14.7, Docker
Desktop 29.7.2, image `debian:trixie`.

## What this is not

- **The box is not a microVM and not WebAssembly.** It is a container, and on
  a Mac it lives inside the single Linux virtual machine that Docker Desktop
  runs for all containers. Containers share that machine's kernel, so a kernel
  bug can let code out of the box and into that virtual machine, and from
  there at other containers. For code you assume is hostile, run each agent in
  its own virtual machine (Firecracker or Kata Containers on Linux) or use
  gVisor. `DockerBox(runtime="…")` passes a runtime name through to Docker
  for this, but none was installed here, so that path is **untested**.
- **Not audited.** One author, one machine, no outside review. The tests show
  that the attacks I thought of fail; they say nothing about the ones I did not.
- **The interpreter runs in your process.** A bug in it, or in Python, is a
  bug in the host. It is written to have no such bug and is fuzzed, which is
  not a proof. The step and memory budgets count work; they do not measure
  real memory, and one very large string operation can use more memory than
  its charge suggests before the budget is checked.
- **A tool is as safe as you wrote it.** The sandbox checks that only granted
  tools are called, with the right kinds of arguments, within limits. It does
  not check what a tool does with them. `sh` runs any command; inside the box
  that is contained, outside it would not be.
- **The network is all or nothing.** `network=True` gives the box unfiltered
  access. There is no list of allowed hosts.
- **Processes can stay behind inside the box.** A command that starts
  something in the background can leave it running after the command ends,
  until the box closes. It still counts against the box's caps.
- **Path checks are on the names only.** `read-file` and `write-file` refuse
  names that leave `/work`, but a program with `sh` can make a link that
  points elsewhere in the box. What it can then read is what "nobody" can read
  inside the container, which is the container's own system files.
- **The Claude connection has had four short live runs and no more.** See
  "Connecting Claude" for what they did and did not cover.
- **It does not stop an agent from being talked into misusing a tool it has.**
  If the agent may send email, text it reads can ask it to send email. Limits,
  approval and the audit record reduce the damage; they do not remove it.
- **Timing and other side channels are not addressed.**

## Files

| File | What it holds |
|---|---|
| [lispbox/reader.py](lispbox/reader.py) | Text to forms. |
| [lispbox/interp.py](lispbox/interp.py) | The evaluator: one loop with its own stack, and the budgets. |
| [lispbox/builtins.py](lispbox/builtins.py) | The built-in functions, and conversion of values to and from the host. |
| [lispbox/sandbox.py](lispbox/sandbox.py) | `Sandbox`, `Session`, `Tool`, `Limits`, `Result`, and the tool-call checks. |
| [lispbox/describe.py](lispbox/describe.py) | The description given to an agent. |
| [lispbox/box.py](lispbox/box.py) | `DockerBox` and the file and shell tools. |
| [lispbox/agent.py](lispbox/agent.py) | A model-agnostic agent loop. |
| [lispbox/claude.py](lispbox/claude.py) | The Claude connection. |
| [lispbox/__main__.py](lispbox/__main__.py) | The command line. |
| [examples/demo.py](examples/demo.py) | The scripted demo. |
| [examples/data/sales.csv](examples/data/sales.csv) | A small sample file for the agent command. |
| [tests/](tests/) | The tests and the break-it check. |

## License

MIT. See [LICENSE](LICENSE).
