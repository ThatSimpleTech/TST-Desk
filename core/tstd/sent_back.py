"""Calls that came back for want of a goal, and what words after them mean (TD-5524).

A change with no goal written comes back unrun. When the model then answers in
words, the turn may be over or the work may still be to do, and the person has to
be able to tell which: a turn that ends with such a call still unrun says so.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .branch_log import branch_events
from .check_commands import read_line
from .look_only import part_looks
from .protocol import DaemonEvent, TurnComplete
from .work_checks import EDIT_TOOLS, shown_command

#: How many commands the line names before it counts the rest.
_NAMED = 5
#: What a line says of its own exit code: no part of what it does.
_CODES = frozenset({"exit", "set"})


class SentBack:
    """The calls of one turn that came back because no goal was written."""

    def __init__(self) -> None:
        self.calls = 0
        self.edits = 0
        # The same change tried again is one change.
        self._changes: set[str] = set()
        self._commands: list[str] = []
        #: One of them is a command that does more than check the work.
        self.did_more = False

    def add(self, name: str, arguments: Mapping[str, Any], root: Path | None) -> None:
        self.calls += 1
        if name in EDIT_TOOLS:
            self.edits += 1
            path = arguments.get("path")
            self._changes.add(str(path) if path else json.dumps(arguments, default=str))
            return
        command = str(arguments.get("command") or "")
        shown = shown_command(command)
        if shown not in self._commands:
            self._commands.append(shown)
        self.did_more = self.did_more or not only_checks(command, root)

    def place(self) -> dict[str, Any]:
        """All of it, for the chat's row."""
        return {name: list(v) if isinstance(v, set) else v for name, v in vars(self).items()}

    @classmethod
    def at(cls, place: Mapping[str, Any]) -> SentBack:
        """The calls that :meth:`place` told of."""
        back = cls()
        vars(back).update({name: place[name] for name in vars(back) if name in place})
        back._changes = set(back._changes)
        return back

    def commands(self) -> str:
        """The commands on one line."""
        more = len(self._commands) - _NAMED
        return "; ".join([*self._commands[:_NAMED], *([f"and {more} more"] if more > 0 else [])])

    def line(self, *, changed: bool) -> str | None:
        """What the ending says of them; *changed* when the turn did change files."""
        said: list[str] = []
        if self._changes:
            count = len(self._changes)
            what = "1 change was" if count == 1 else f"{count} changes were"
            why = f"{what} sent back because no goal was written"
            said.append(why if changed else f"Nothing was changed: {why}")
        if self._commands:
            said.append(f"Not run: {self.commands()}")
        return ". ".join(said) or None


def only_checks(command: str, root: Path | None = None) -> bool:
    """Whether *command* does nothing but test, build, lint or type-check, and look."""
    line = read_line(command, root)
    if line is None or not line.found:
        return False
    return all(
        line.checks.get(k) in line.plain
        or (part.words and part.words[0] in _CODES)
        or (part_looks(part) and not part.writes)
        for k, part in enumerate(line.found)
    )


def last_turn_left_calls_unrun(events: Sequence[DaemonEvent]) -> bool:
    """Whether the turn before ended in words with a call that came back unrun."""
    if not any(isinstance(event, TurnComplete) and event.not_run for event in events):
        return False
    ends = [event for event in branch_events(events) if isinstance(event, TurnComplete)]
    return bool(ends) and ends[-1].not_run is not None


# ── A question to the person ─────────────────────────────────────────────

#: The last question mark that ends a question: not the one of a web address.
_QUESTION = re.compile(r".*(?:[\uff1f\u061f]|\?(?!\w))(.*)\Z", re.DOTALL)
#: An option of a list, with the lines that belong to it.
_OPTION = re.compile(
    r"^[ \t]*(?:[-*+\u2022\u2013]|\(?(?:\d{1,2}|[a-zA-Z])[.)])[ \t]+.*(?:\n[ \t]+\S.*)*$",
    re.MULTILINE,
)
#: Code in the text: `a?.b` asks nothing. Marks that nothing closes hide no question.
_IN_CODE = re.compile(r"(`{3,}|~{3,})(?s:.*?)\1|(`+)[^`\n].*?(?<!`)\2(?!`)")
#: Where a sentence ends: not at the dots of "e.g. classic".
_SENTENCES = re.compile(r"[.!\u2026\u3002\uff01]+(?=\s+[^\sa-z]|\s*$)|[\u3002\uff01]|\n\s*\n")


def asks_the_person(text: str) -> bool:
    """Whether a reply ends in a question: at most a list of answers to choose from
    and one more sentence come after it."""
    found = _QUESTION.match(_IN_CODE.sub("code", text))
    if found is None:
        return False
    after = _SENTENCES.split(_OPTION.sub("", found.group(1)))
    return sum(any(sign.isalnum() for sign in part) for part in after) <= 1
