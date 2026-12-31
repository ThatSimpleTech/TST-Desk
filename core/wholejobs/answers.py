"""What the stand-in model answers: the words a job is written with.

A job lists its answers in the order in which the engine will ask::

    j.model.will(
        call("fs_read", path="notes.txt"),
        say("The file ", "says hello.", asked="hello"),
    )

``asked`` checks the request the answer is for, so that a job goes wrong loudly
when the conversation is not the one it was written for.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from .request import Request


@dataclass(frozen=True)
class Text:
    """One piece of the answer's text."""

    text: str


@dataclass(frozen=True)
class Think:
    """One piece of what a reasoning model thinks aloud."""

    text: str


@dataclass(frozen=True)
class Tool:
    """One tool call; the arguments as the pieces of text they arrive in."""

    name: str
    pieces: tuple[str, ...]


@dataclass(frozen=True)
class Wait:
    """The answer stops here until the job calls ``j.model.go_on(name)``."""

    name: str


@dataclass(frozen=True)
class Pause:
    """The answer stops here for so many seconds."""

    seconds: float


@dataclass(frozen=True)
class Cut:
    """The connection drops here, in the middle of the answer."""


@dataclass(frozen=True)
class Raw:
    """Bytes as they are, for a server that answers in a way of its own."""

    data: bytes


Piece = Text | Think | Tool | Wait | Pause | Cut | Raw
#: Looks at a request: a text that must be in what is new in it, or a function
#: that returns False (or raises) when the request is not the expected one.
Asked = str | Callable[[Request], object]


@dataclass(frozen=True)
class Answer:
    """One answer of the stand-in, whole."""

    pieces: tuple[Piece, ...] = ()
    asked: tuple[Asked, ...] = ()
    #: Why the answer ends; None works it out: ``tool_calls`` or ``stop``.
    finish: str | None = None
    #: Tokens in, out, and read from the cache; None counts them from the request.
    usage: tuple[int, int, int] | None = None
    status: int = 200
    headers: Mapping[str, str] = field(default_factory=dict)
    #: For a refusal: the body of the reply.
    body: bytes = b""

    @property
    def finish_reason(self) -> str:
        """What the last piece says about why the answer ended."""
        if self.finish is not None:
            return self.finish
        return "tool_calls" if any(isinstance(p, Tool) for p in self.pieces) else "stop"


def _asked(asked: Asked | Sequence[Asked]) -> tuple[Asked, ...]:
    if isinstance(asked, str) or callable(asked):
        return (asked,)
    return tuple(asked)


def say(
    *pieces: str | Piece,
    asked: Asked | Sequence[Asked] = (),
    finish: str | None = None,
    usage: tuple[int, int, int] | None = None,
) -> Answer:
    """An answer in words; each argument is one piece of the stream."""
    made = tuple(Text(p) if isinstance(p, str) else p for p in pieces)
    return Answer(made, _asked(asked), finish, usage)


def call(name: str, /, *, asked: Asked | Sequence[Asked] = (), **arguments: Any) -> Answer:
    """One tool call with these arguments."""
    text = json.dumps(arguments, ensure_ascii=False)
    return Answer((Tool(name, (text,)),), _asked(asked))


def call_text(name: str, /, *pieces: str, asked: Asked | Sequence[Asked] = ()) -> Answer:
    """One tool call whose arguments arrive in these pieces of JSON text, right or wrong."""
    return Answer((Tool(name, pieces),), _asked(asked))


def todo(
    *steps: tuple[str, str] | tuple[str, str, str],
    goal: str | None = None,
    asked: Asked | Sequence[Asked] = (),
) -> Answer:
    """The model's list: each step with its status, and a note where it has one.

    ``goal`` heads the list the first time; without it the goal stays as it is.
    """
    keys = ("content", "status", "note")
    tasks = [{"check": "Look at it", **dict(zip(keys, step, strict=False))} for step in steps]
    head = {"goal": {"request": goal, "quality": "It is right", "check": "Look"}} if goal else {}
    return call("task_list", asked=asked, tasks=tasks, **head)


def ending(step: str, check: str, text: str) -> tuple[Answer, ...]:
    """How a model brings a list of one step to its good end; two calls.

    *check* is a command that ran after the last change. The model ticks the step off,
    is asked to compare the work with the goal, and gives its report *text*.
    """
    return (
        todo((step, "done", f"{check} passed")),
        say(f"{text}\n\nGoal: met", asked="Before you end, compare"),
    )


def reviewed(step: str, check: str, text: str) -> tuple[Answer, ...]:
    """The same where a review comes, as when a person looks at the work; four calls.

    The model ticks the step off, says that the check passed and gives its report *text*,
    runs the check once more in the review, and says that the goal is met.
    """
    return (
        todo((step, "done", f"{check} passed")),
        say(f"Yes, {check} passed.\n\n{text}", asked="You marked"),
        call("shell", command=check, asked="Review round 1"),
        say("Goal: met", asked="exit code: 0"),
    )


def together(*answers: Answer) -> Answer:
    """Several of these as one answer: words and calls, or several calls at once."""
    pieces = tuple(p for a in answers for p in a.pieces)
    asked = tuple(q for a in answers for q in a.asked)
    usage = next((a.usage for a in answers if a.usage), None)
    finish = next((a.finish for a in answers if a.finish), None)
    return Answer(pieces, asked, finish, usage)


def think(text: str) -> Think:
    """A piece a reasoning model thinks aloud: ``say(think("Let me see. "), "Yes.")``."""
    return Think(text)


def wait(name: str) -> Wait:
    """Hold the answer here until ``j.model.go_on(name)``."""
    return Wait(name)


def pause(seconds: float) -> Pause:
    """Hold the answer here for so many seconds."""
    return Pause(seconds)


def cut() -> Cut:
    """Drop the connection here."""
    return Cut()


def raw(*data: bytes, asked: Asked | Sequence[Asked] = ()) -> Answer:
    """A stream of exactly these bytes; nothing is added, no ``[DONE]`` either."""
    return Answer(tuple(Raw(d) for d in data), _asked(asked))


def refuse(
    status: int,
    message: str,
    *,
    code: str | None = None,
    headers: Mapping[str, str] | None = None,
    asked: Asked | Sequence[Asked] = (),
) -> Answer:
    """The server refuses the request with this status, in the usual JSON form."""
    body = json.dumps({"error": {"message": message, "code": code or status}}).encode()
    return Answer((), _asked(asked), status=status, headers=dict(headers or {}), body=body)
