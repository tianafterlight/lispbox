"""python3 -m lispbox run program.lisp [--box] [--image NAME] [--json]
python3 -m lispbox describe [--box]
python3 -m lispbox agent "the task" [--box] [--mount DIR] [--out DIR] [--approve] [--model NAME]"""
from __future__ import annotations

import argparse
import json
import sys

from .box import BoxError, DockerBox, prepare_dest
from .sandbox import Limits, Sandbox


def _ask(tool, args):
    """Approval at the terminal. Anything but y is a no."""
    shown = json.dumps(args, ensure_ascii=False)
    print("  the agent wants to call %s %s" % (tool, shown if len(shown) <= 300 else shown[:300] + "..."), file=sys.stderr)
    try:
        return input("  allow? [y/N] ").strip().lower() == "y"
    except EOFError:
        return False


def _copy_out(box, dest):
    """Copy what is left in the box's /work to dest and say what happened."""
    try:
        copied, skipped = box.export(dest)
    except BoxError as err:
        print("lispbox: the files could not be copied out: %s" % err, file=sys.stderr)
        return
    print("lispbox: copied %d file%s (%d bytes) to %s" % (
        len(copied), "" if len(copied) == 1 else "s", sum(size for _, size in copied), dest), file=sys.stderr)
    for name, _ in copied[:20]:
        print("    " + name, file=sys.stderr)
    if len(copied) > 20:
        print("    ... and %d more" % (len(copied) - 20), file=sys.stderr)
    for name, reason in skipped[:20]:
        print("    not copied: %s (%s)" % (name, reason), file=sys.stderr)


def _agent(args, sandbox):
    from .claude import ModelUnavailable, destination, explain, make_client, run_claude

    def on_turn(program, result):
        print("--- program", file=sys.stderr)
        print("\n".join("    " + line for line in program.splitlines()), file=sys.stderr)
        print("--- result", file=sys.stderr)
        print("\n".join("    " + line for line in result.observation().splitlines()), file=sys.stderr)

    try:
        client = make_client()
        host = destination(client)
        if host != "api.anthropic.com":
            # The task and everything the programs return go wherever this points.
            print("lispbox: note: requests go to %s, not api.anthropic.com (ANTHROPIC_BASE_URL is set)" % host,
                  file=sys.stderr)
        transcript = run_claude(sandbox, args.program, model=args.model, effort=args.effort, client=client,
                                max_turns=args.turns, on_turn=None if args.quiet else on_turn)
    except ModelUnavailable as err:
        print("lispbox: %s" % err, file=sys.stderr)
        return 3
    except Exception as err:
        known = explain(err)
        if known is None:
            raise
        print("lispbox: %s" % known, file=sys.stderr)
        return 3
    usage = transcript.usage
    cached = usage.get("cache_read_input_tokens", 0)
    sent = usage.get("input_tokens", 0) + cached + usage.get("cache_creation_input_tokens", 0)
    print("(%d programs run; %d tokens in, of which %d read from cache; %d out; answered by %s)" % (
        len(transcript.turns), sent, cached, usage.get("output_tokens", 0), transcript.model), file=sys.stderr)
    if transcript.answer is None:
        print("lispbox: no answer: %s" % transcript.stopped, file=sys.stderr)
        return 1
    print(transcript.answer)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="lispbox", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=["run", "describe", "agent"])
    parser.add_argument("program", nargs="?", help="run: a file, or - for standard input. agent: the task, in quotes")
    parser.add_argument("--box", action="store_true",
                        help="start a box and grant read-file, write-file, ls and sh inside it")
    parser.add_argument("--no-shell", action="store_true", help="with --box, do not grant sh")
    parser.add_argument("--image", default="debian:trixie", help="image for the box; it must already be on this machine")
    parser.add_argument("--network", action="store_true", help="give the box unfiltered network access")
    parser.add_argument("--mount", metavar="DIR", help="with --box, show this folder to the box, read-only, at /in")
    parser.add_argument("--out", metavar="DIR",
                        help="with --box, copy the files left in /work to this new or empty folder at the end")
    parser.add_argument("--fuel", type=int, default=Limits().fuel)
    parser.add_argument("--seconds", type=float, default=Limits().seconds)
    parser.add_argument("--json", action="store_true", help="run: print the whole result as JSON")
    parser.add_argument("--approve", action="store_true", help="agent: ask at the terminal before every sh call")
    parser.add_argument("--model", default="claude-opus-5-6", help="agent: the Claude model")
    parser.add_argument("--effort", default="medium", choices=["low", "medium", "high", "xhigh", "max"],
                        help="agent: how hard the model thinks")
    parser.add_argument("--turns", type=int, default=12, help="agent: most replies the model gets; each is a billed request")
    parser.add_argument("--quiet", action="store_true", help="agent: print only the answer")
    args = parser.parse_args(argv)

    limits = Limits(fuel=args.fuel, seconds=args.seconds)
    box = None
    try:
        tools = []
        if (args.mount or args.out) and not args.box:
            parser.error("--mount and --out need --box")
        if args.box:
            if args.out:
                prepare_dest(args.out)  # before anything is started or billed
            box = DockerBox(args.image, network=args.network,
                            mounts={args.mount: "/in"} if args.mount else None).start()
            tools = box.tools(shell=not args.no_shell)
            for tool in tools:
                if tool.name == "sh" and args.approve:
                    tool.confirm = True
                if tool.name == "write-file" and args.out:
                    tool.doc += " Files left under /work when you finish are copied out for the user."
        sandbox = Sandbox(tools, limits, confirm=_ask if args.approve else None)
        if args.action == "describe":
            print(sandbox.describe())
            return 0
        if args.action == "agent":
            if not args.program:
                parser.error("agent needs the task, in quotes")
            return _agent(args, sandbox)
        if not args.program:
            parser.error("run needs a program file, or - for standard input")
        source = sys.stdin.read() if args.program == "-" else open(args.program, encoding="utf-8").read()
        result = sandbox.run(source)
        if args.json:
            print(json.dumps(result.as_dict(), ensure_ascii=False, indent=2, default=str))
        else:
            print(result.observation(max_chars=100000))
        return 0 if result.ok else 1
    except BoxError as err:
        print("lispbox: %s" % err, file=sys.stderr)
        return 2
    finally:
        if box is not None:
            if args.out and args.action != "describe" and box.name is not None:
                _copy_out(box, args.out)
            box.close()


if __name__ == "__main__":
    sys.exit(main())
