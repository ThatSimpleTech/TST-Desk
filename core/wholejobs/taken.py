"""A recording as it was taken: its facts, its messages with their times, its calls.

What the clock had a hand in is found here, for ``pages`` and ``unasked`` to leave it out or to
tell it apart. What that is, and why, stands in ``steady.py``.
"""

from __future__ import annotations

import json
from bisect import bisect_left, bisect_right
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from functools import cached_property
from itertools import pairwise
from pathlib import Path
from typing import Any

from .replay import opened
from .steady import CLOCK_ASKS_AFTER_S, MESSAGES_JOINED, Span
from .window import ASIDE, ASIDE_ANSWER

#: The questions of a window for which the engine asks the server which models it has.
_FOR_MODELS = {
    *("list_endpoint_models", "add_model", "test_model", "refresh_model_cards"),
    *("scan_local_servers", "set_api_key", "validate_api_key"),
}
#: Seconds after such a question in which the engine's own question is its doing.
_ASKED_S = 5.0


@dataclass(frozen=True)
class Row:
    """A line of a window's file: when, from ``window`` or ``engine`` or about the line, what."""

    at: float
    who: str
    message: Any
    #: Of a question of the window's: the kind of message that answers it.
    asks_for: str = ""
    #: Whether it told a window what had been in its chat before.
    replayed: bool = False

    @property
    def kind(self) -> str:
        """The message's type, or nothing when it has none."""
        return str(self.message.get("type", "")) if isinstance(self.message, dict) else ""


class Taken:
    """One recording, read once."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.facts: dict[str, Any] = json.loads((folder / "job.json").read_text("utf-8"))
        self.calls = list(_rows(folder / "model/calls.jsonl"))
        #: By the window's number.
        self.windows: dict[str, list[Row]] = {
            path.stem: list(_one_by_one(_rows(path)))
            for path in sorted((folder / "windows").glob("*.jsonl"))
        }

    @cached_property
    def span(self) -> Span | None:
        """When the job ran; None for a recording that does not say it."""
        if "began" not in self.facts:
            return None
        began = datetime.fromisoformat(self.facts["began"]).timestamp()
        return Span(began, began + float(self.facts["seconds"]))

    # -- the messages of a chat ----------------------------------------------------------

    @cached_property
    def _chats(self) -> dict[str, list[dict[str, Any]]]:
        """What is known of each chat's numbered messages, from all windows and its own file."""
        found: dict[str, dict[int, dict[str, Any]]] = {}
        logs = (self.folder / "after/data/sessions").glob("*/events.jsonl")
        for message in [
            *(row.message for rows in self.windows.values() for row in rows),
            *(message for path in logs for message in _rows(path)),
        ]:
            if isinstance(message, dict) and {"ts", "seq", "session_id"} <= set(message):
                found.setdefault(message["session_id"], {}).setdefault(message["seq"], message)
        return {chat: [seqs[n] for n in sorted(seqs)] for chat, seqs in found.items()}

    @cached_property
    def _pieces(self) -> dict[str, list[int]]:
        """The numbers of the messages that only go on with the one before them."""
        found = {}
        for chat, messages in self._chats.items():
            pairs = pairwise(messages)
            if cut := [m["seq"] for before, m in pairs if goes_on(before, m)]:
                found[chat] = cut
        return found

    def count(self, chat: object, number: Any) -> Any:
        """A number that counts the chat's messages, as if none had been cut in pieces."""
        cut = self._pieces.get(str(chat))
        return number - bisect_right(cut, number) if cut and isinstance(number, int) else number

    @cached_property
    def _turns(self) -> dict[str, list[float]]:
        """When each chat began, and when its turns ended."""
        return {
            chat: sorted(m["ts"] for m in [messages[0], *messages[1:]] if m is messages[0]
                         or m["type"] == "turn_complete")
            for chat, messages in self._chats.items()
        }  # fmt: skip

    def too_long(self, message: Mapping[str, Any]) -> str:
        """What to say of a turn that is told to be longer than the chat had for it, or nothing."""
        if message.get("type") != "turn_complete" or "ts" not in message:
            return ""
        times = self._turns[message["session_id"]]
        since = times[max(0, bisect_left(times, message["ts"]) - 1)]
        took = message.get("duration")
        if not isinstance(took, (int, float)) or took <= message["ts"] - since + 1:
            return ""
        return f"{took} s, more than there were since the turn before"

    # -- the engine's own question for the models ---------------------------------------------

    @cached_property
    def starts(self) -> list[float]:
        """When the engine was started, each time."""
        return [float(run["started_at"]) for run in self.facts.get("engine_runs", [])]

    def _start(self, at: float) -> float:
        """The last start before this moment."""
        return self.starts[max(0, bisect_right(self.starts, at) - 1)] if self.starts else 0.0

    @cached_property
    def _asked(self) -> list[float]:
        """When a window asked for something the engine has to ask the server for."""
        rows = [r for found in self.windows.values() for r in found]
        return sorted(r.at for r in rows if r.who == "window" and r.kind in _FOR_MODELS)

    @staticmethod
    def lists(rows: Sequence[Row]) -> tuple[Any, Any]:
        """The answer to a window's last question for the list of chats, and the list before it."""
        before = last = None
        for i in [i for i, row in enumerate(rows) if row.kind == "list_sessions"]:
            answers = (row.message for row in rows[i:] if row.kind == "session_list")
            if answer := next(answers, None):
                last = answer
                earlier = [row.message for row in rows[:i] if row.kind == "session_list"]
                before = earlier[-1] if earlier else None
        return before, last

    @staticmethod
    def answers(rows: Sequence[Row], kind: str) -> list[tuple[int, int]]:
        """Each question of the window's for this kind, and its answer, by their places.

        They are told from what came unasked as ``Window.ask`` does it: the answer is the last of
        its kind before that to the question aside.
        """
        found = []
        for i in [i for i, row in enumerate(rows) if row.asks_for == kind]:
            after = range(i + 1, len(rows))
            aside = next((n for n in after if _is_aside(rows[n])), len(rows))
            fit = [n for n in after if rows[n].kind == kind]
            if fit:
                found.append((i, max((n for n in fit if n < aside), default=fit[0])))
        return found

    def by_the_clock(self, call: Mapping[str, Any]) -> bool:
        """Whether no window's question led to this call for the list of models."""
        if "get" not in call or call["at"] - self._start(call["at"]) < CLOCK_ASKS_AFTER_S:
            return False
        i = bisect_right(self._asked, call["at"])
        return not i or call["at"] - self._asked[i - 1] > _ASKED_S

    @cached_property
    def clock_asked(self) -> list[float]:
        """When the engine asked for the models by itself."""
        return [float(call["at"]) for call in self.calls if self.by_the_clock(call)]

    def before_the_clock(self, row: Row) -> Any:
        """The message, with the models' cards as they were before the engine asked by itself."""
        if row.kind != "setup_state" or row.who != "engine":
            return row.message
        found = [at for at in self.clock_asked if self._start(row.at) < at < row.at]
        if not found or bisect_right(self._asked, row.at) > bisect_right(self._asked, found[0]):
            return row.message
        states = [r for rows in self.windows.values() for r in rows if r.kind == "setup_state"]
        before = [r for r in states if self._start(row.at) < r.at < found[0]]
        return _with_cards(row.message, max(before, key=lambda r: r.at).message if before else None)


def goes_on(
    before: Mapping[str, Any],
    message: Mapping[str, Any],
    joined: Mapping[str, tuple[Any, ...]] = MESSAGES_JOINED,
) -> bool:
    """Whether the message is the next piece of the one before it in its chat."""
    kind = message.get("type")
    if kind not in joined or before.get("type") != kind:
        return False
    return all(before.get(name) == message.get(name) for name in joined[str(kind)][0])


def _one_by_one(lines: Iterator[Any]) -> Iterator[Row]:
    """A window's rows, with those apart that came as a chat's past."""
    opening: set[object] = set()
    for line in lines:
        at, who = float(line["at"]), str(line["from"])
        for _, message in opened(line["message"]):
            row = Row(at, who, message, line.get("asks_for", ""))
            chat = message.get("session_id") if isinstance(message, dict) else None
            if (who, row.kind) == ("window", "attach"):
                opening.add(chat)
            elif row.kind == "replay_done":
                opening.discard(chat)
            yield replace(row, replayed=who == "engine" and chat in opening)


def _is_aside(row: Row) -> bool:
    refused = row.kind == "error" and row.message.get("in_reply_to") == ASIDE
    return refused or row.kind == ASIDE_ANSWER


def _with_cards(now: Any, before: Any) -> Any:
    """*now* with every ``card`` and its ``detail`` as in *before*."""
    if isinstance(now, dict) and isinstance(before, dict):
        told = {name: _with_cards(value, before.get(name)) for name, value in now.items()}
        if "card" in now and "card" in before:
            told |= {name: before.get(name) for name in ("card", "detail") if name in now}
        return told
    if isinstance(now, list) and isinstance(before, list) and len(now) == len(before):
        return [_with_cards(a, b) for a, b in zip(now, before, strict=True)]
    return now


def _rows(path: Path) -> Iterator[Any]:
    """The JSON of each line; one that was cut off or damaged is passed over."""
    for line in path.read_text("utf-8").split("\n") if path.is_file() else ():
        try:
            if line:
                yield json.loads(line)
        except ValueError:
            continue
