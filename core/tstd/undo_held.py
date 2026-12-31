"""Whose words would go with a file that an undo takes away or writes over (TD-5585).

The undo knows who changed a path. It doesn't see that the agent moved a file,
copied it, or put it into another one: at its new place it is the agent's own,
though the person's words are in it. So before a plan is shown, each file that
goes back by itself is asked what would go with it, and it stays as it is when

- that is a line which somebody else wrote since the message, or which nobody
  knows for certain to be this chat's, and no file has it afterwards; or
- it is the text of a file that is gone from its own place and doesn't come
  back there by itself: at least half of it.

What others wrote and then took out themselves counts as well: the agent's
copy may be the last one there is. So does what they wrote before the message
and a restore since has brought back.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from .undo_index import Row, State
from .undo_pack import BIG, SMALL
from .undo_steps import OWN, Words, words_of
from .undo_view import View, as_file, named, of_git
from .undo_who import By, by, chats_of

_NONE: Words = frozenset()


@dataclass(frozen=True)
class Outcome:
    """What becomes of a file without a tick: it stays, or gets the content it had at the
    point, or *text*, or what lay there before the look *before*. And who changed it."""

    path: str
    stays: bool
    text: bytes | None = None
    before: int | None = None
    by: tuple[By, ...] = ()
    chats: tuple[str, ...] = ()


@dataclass(frozen=True)
class _File:
    """The same with what lies there now, and what will."""

    file: Outcome
    now: State | None
    then: State | None

    @property
    def path(self) -> str:
        return self.file.path

    @property
    def goes(self) -> bool:
        """Whether anything that lies there now can go."""
        other = self.file.text is not None or self.now != self.then
        return not self.file.stays and self.now is not None and other


@dataclass
class Whose:
    """Who else has a part in a file, and which chats."""

    by: set[By] = field(default_factory=set)
    chats: set[str] = field(default_factory=set)


def held_for_others(view: View, a: int, b: int, plan: Sequence[Outcome]) -> dict[str, Whose]:
    """The files of *plan* that would take something of others away, with who that is."""
    chat = view.chat_of(a, b)
    rows = [row for row in view.index.changes(a, b) if not of_git(row)]
    theirs = [row for row in rows if by(row.booked, chat) not in OWN]
    # The one that is being undone doesn't count: its "Undo" gives everything as before it.
    restores = view.index.put_backs() - {view.index.put_back_from(a)}
    brought = [row for row in rows if row.point in restores and row.after is not None]
    if not theirs and not brought and not any(f.stays for f in plan):
        return {}
    files = [_File(f, _at(view, b, f.path), _then(view, a, f)) for f in plan]
    return _Search(view, chat).held(files, theirs, brought)


def _at(view: View, point: int, path: str) -> State | None:
    return as_file(view.index.at(point, named(path)))


def _then(view: View, a: int, file: Outcome) -> State | None:
    if file.before is not None:
        return as_file(view.index.before(file.before, named(file.path)))
    return _at(view, a, file.path)


class _Search:
    def __init__(self, view: View, chat: str) -> None:
        self.view, self.chat = view, chat
        self._big: list[int] = []

    def held(self, plan: list[_File], theirs: list[Row], brought: list[Row]) -> dict[str, Whose]:
        going = [f for f in plan if f.goes]
        goes = {f.path: self._now(f) - self._after(f) for f in going}
        at_stake = frozenset().union(*goes.values())
        written = self._written([*self._older(brought, at_stake), *theirs], at_stake)
        missing = [(f.file, gone) for f in plan if (gone := self._missing(f, at_stake))]
        if not written and not missing:
            return {}
        wanted = at_stake & (written.keys() | frozenset().union(*(gone for _, gone in missing)))
        there = Counter(w for f in plan for w in (self._after(f) & wanted))
        found: dict[str, Whose] = {}
        while flipped := self._next(going, goes, there, written, missing, found):
            file, whose = flipped
            found[file.path] = whose
            there.subtract(self._after(file) & wanted)
            there.update(self._now(file) & wanted)
        return found

    def _next(
        self,
        going: list[_File],
        goes: Mapping[str, Words],
        there: Counter[int],
        written: Mapping[int, Whose],
        missing: list[tuple[Outcome, Words]],
        found: Mapping[str, Whose],
    ) -> tuple[_File, Whose] | None:
        for file in going:
            if file.path in found:
                continue
            lost = {w for w in goes[file.path] if there[w] <= 0}
            whose = Whose()
            for word in lost:
                if word in written:
                    whose.by |= written[word].by
                    whose.chats |= written[word].chats
            for source, gone in missing:
                if gone & lost and 2 * len(gone & goes[file.path]) >= len(gone):
                    whose.by |= set(source.by)
                    whose.chats |= set(source.chats)
            if whose.by:
                return file, whose
        return None

    def _older(self, brought: list[Row], at_stake: Words) -> list[Row]:
        """What others wrote before a restore, when it brought back a line at stake."""
        if not any(self._new(row) & at_stake for row in brought):
            return []
        rows = self.view.index.changes(0, brought[-1].point)
        return [r for r in rows if not of_git(r) and by(r.booked, self.chat) not in OWN]

    def _new(self, row: Row) -> Words:
        """The lines that a change put into its file."""
        return self._words(as_file(row.after)) - self._words(as_file(row.before))

    def _written(self, theirs: list[Row], at_stake: Words) -> dict[int, Whose]:
        """Who wrote the lines at stake."""
        written: dict[int, Whose] = {}
        for row in theirs:
            for word in self._new(row) & at_stake:
                whose = written.setdefault(word, Whose())
                whose.by.add(by(row.booked, self.chat))
                whose.chats |= chats_of(row.booked) - {self.chat}
        return written

    def _missing(self, file: _File, at_stake: Words) -> Words:
        """What was in a file that stays as it is, and isn't now; nothing if none is at stake."""
        if not file.file.stays:
            return _NONE
        gone = self._words(file.then) - self._now(file)
        return gone if gone & at_stake else _NONE

    def _now(self, file: _File) -> Words:
        return self._words(file.now)

    def _after(self, file: _File) -> Words:
        if file.file.stays:
            return self._now(file)
        text = file.file.text
        return words_of(text) if text is not None else self._words(file.then)

    def _words(self, state: State | None) -> Words:
        """What the content consists of: its lines, or itself when it is no text."""
        if state is None or state.obj[:1] not in (SMALL, BIG):
            return _NONE
        if state.obj[:1] == BIG:
            return frozenset({hash(("big", self._same_as(int(state.obj[1:]))))})
        content = self.view.content(state)
        return words_of(content) if content is not None else _NONE

    def _same_as(self, number: int) -> int:
        """One number for all big files of the same content: a copy has one of its own."""
        same = next((n for n in self._big if self.view.held.big.same(n, number)), None)
        if same is None:
            self._big.append(number)
        return number if same is None else same


__all__ = ["Outcome", "Whose", "held_for_others"]
