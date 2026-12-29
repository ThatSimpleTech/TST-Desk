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

from .app_goal import says_a_job, words_of
from .branch_log import branch_events
from .check_commands import read_line
from .look_only import part_looks
from .protocol import DaemonEvent, ToolCall, TurnComplete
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

    def line(self, *, changed: bool, acted: bool = False) -> str | None:
        """What the ending says of them; *changed* when the turn did change files, *acted*
        when it clicked or typed in a program, where the app sees no change."""
        said: list[str] = []
        if self._changes:
            count = len(self._changes)
            what = "1 change was" if count == 1 else f"{count} changes were"
            why = f"{what} sent back because no goal was written"
            nothing = f"Nothing was changed{' in the files' if acted else ''}: {why}"
            said.append(why if changed else nothing)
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
    """Whether the turn before ended in words with a call that came back unrun. When the
    message says no job by itself ("OK, do it"), a turn that only answered a question, with
    no call at all, does not come in between (TD-5580)."""
    if not any(isinstance(event, TurnComplete) and event.not_run for event in events):
        return False
    now: list[DaemonEvent] = []
    ends = 0
    for event in reversed(branch_events(events)):
        if isinstance(event, TurnComplete):
            ends += 1
            if event.not_run is not None:
                return True
            if ends == 1 and says_a_job(words_of(reversed(now))):
                return False
        elif ends and isinstance(event, ToolCall):
            return False
        elif not ends:
            now.append(event)
    return False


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
#: The same without the mark: "Please tell me which color you want."
_TELL_ME = re.compile(
    r"\b(?:tell\s+me|let\s+me\s+know|specify|confirm)\s+(?:first\s+)?"
    r"(?:which|what(?!\s+you\s+think)|who(?:se)?|where|when|whether|how\s+(?:many|much|long|often))\b"
    r"|^\W*(?:please\s+)?(?:choose|pick|select)\s+(?:one|between|which|a|an|your)\b"
    r"|\bI\s+(?:first\s+)?need\s+(?:to\s+know|you\s+to\s+(?:tell|say|choose|pick|decide|confirm))\b"
    r"|\b(?:dime|d[i\u00ed]game|ind[i\u00ed]came|av[i\u00ed]same|conf[i\u00ed]rmame)\s+(?:primero\s+)?"
    r"(?:qu[e\u00e9](?!\s+(?:te|le)\s+parece)|cu[a\u00e1]l(?:es)?|qui[e\u00e9]n|d[o\u00f3]nde|"
    r"cu[a\u00e1]ndo|cu[a\u00e1]nt[oa]s?|si)\b"
    r"|^\W*(?:por\s+favor\W+)?(?:elige|elija|escoge|escoja)\b"
    r"|\bnecesito\s+(?:saber|que\s+me\s+(?:diga|confirme|indique)s?)\b",
    re.IGNORECASE,
)
#: "Ready? Then I go on." asks nothing: the agent goes on by itself.
_GOES_ON = re.compile(
    r"(?:\A|[.!\n]\s*)\W*(?:ready|all\s+set|ok(?:ay)?|alright|list[oa]s?|vale)\?\s+"
    r"(?:(?:then|so|now|entonces|pues)\W+)?"
    r"(?:I(?:'ll|\u2019ll|\s+will)?\s+(?:go\s+on|start|begin|continue|build|carry\s+on)|let(?:'|\u2019)s\s+"
    r"(?:go|start|begin|build)|here\s+(?:I|we)\s+go|sigo|empiezo|contin[u\u00fa]o|vamos)\b[^?\n]*\Z",
    re.IGNORECASE,
)
#: Where a sentence ends: not at the dots of "e.g. classic".
_SENTENCES = re.compile(r"[.!\u2026\u3002\uff01]+(?=\s+[^\sa-z]|\s*$)|[\u3002\uff01]|\n\s*\n")


def asks_the_person(text: str) -> bool:
    """Whether a reply ends in a question, or in words that ask for an answer: at most a
    list of answers to choose from and one more sentence come after it."""
    text = _IN_CODE.sub("code", text)
    if _GOES_ON.search(text):
        return False
    if any(_TELL_ME.search(part) for part in _parts(text)[-2:]):
        return True
    found = _QUESTION.match(text)
    return found is not None and len(_parts(found.group(1))) <= 1


def _parts(text: str) -> list[str]:
    """The sentences of *text*, without a list of answers."""
    parts = _SENTENCES.split(_OPTION.sub("", text))
    return [part for part in parts if any(sign.isalnum() for sign in part)]
