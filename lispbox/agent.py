"""A loop that lets a model work through the sandbox.

`model` is any function that takes the conversation so far, a list of
{"role": "system" | "user" | "assistant", "content": text}, and returns
the model's next reply as text. Nothing here talks to a model provider:
you supply that function.

Each turn the reply is read as a program, run, and what happened is sent
back as the next user message. The model ends the loop by calling
(finish "its answer").
"""
from __future__ import annotations

import re

from .sandbox import Param, Tool

_FENCE = re.compile(r"```[A-Za-z0-9_-]*[ \t]*\n(.*?)```", re.S)

PROTOCOL = """\
Reply with one program and nothing else. You will be shown what it
printed and returned, or the error, and can then send another program.
Definitions made with def and defn stay available in later programs.
When you have the answer, call (finish "the answer") as the last thing.
"""


def extract_program(reply):
    """The program in a reply: the first fenced block if there is one,
    otherwise the whole reply."""
    found = _FENCE.search(reply)
    return (found.group(1) if found else reply).strip()


class Transcript(object):
    def __init__(self):
        self.answer = None       # what the model passed to finish, or None
        self.finished = False
        self.turns = []          # (program, Result) pairs, in order
        self.messages = []
        self.stopped = None      # why the loop ended without an answer, if it did
        self.usage = {}          # token counts, when the model reports them
        self.model = None        # the model that answered last, when it says


def run_agent(model, sandbox, task, max_turns=6):
    transcript = Transcript()

    def finish(answer):
        transcript.answer = answer
        transcript.finished = True
        return None

    finishing = sandbox.with_tools(Tool(
        "finish", finish, "End the task and report your answer.", [Param("answer", "any")]))
    session = finishing.session()
    messages = [
        {"role": "system", "content": finishing.describe() + "\n" + PROTOCOL},
        {"role": "user", "content": task},
    ]
    transcript.messages = messages
    for _ in range(max_turns):
        reply = model(list(messages))
        if type(reply) is not str:
            raise TypeError("the model function must return text")
        messages.append({"role": "assistant", "content": reply})
        program = extract_program(reply)
        result = session.run(program)
        transcript.turns.append((program, result))
        if transcript.finished:
            break
        messages.append({"role": "user", "content": result.observation()})
    return transcript
