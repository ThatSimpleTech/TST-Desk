"""Reading the undo store: what changed between two points, and files as they were (TD-5585)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import partial
from typing import Literal

from .undo_git import head
from .undo_index import Index, Row, State
from .undo_pack import BIG, FOLDER, LINK, NOT_KEPT, SMALL
from .undo_paths import shown
from .undo_room import Held
from .undo_scan import in_git
from .undo_who import By, by, by_command, chats_of, together

How = Literal["added", "changed", "removed"]


class PointGone(LookupError):
    """There is no such point: it was freed up, or the store can't be read."""


@dataclass(frozen=True)
class Change:
    """One file that differs between two points, or a folder that has other rights.

    ``by`` is one word for all that happened to it in between, ``parts`` the
    word of each change, oldest first. ``lost`` says why the older state can't
    be given back (``overwritten``, ``room``, ``read``, ``online``,
    ``changing``, ``between``, ``gone``), or is None. "." is the project's own
    folder. ``command`` says that something else than a file tool may have had
    a part in it, and ``chats`` which other chats.
    """

    path: str
    how: How
    by: By
    parts: tuple[By, ...] = ()
    lost: str | None = None
    command: bool = False
    chats: tuple[str, ...] = ()


@dataclass(frozen=True)
class Step:
    """One change of one file with its bytes before and after, to take single changes out.

    ``whole`` is False when one of the two is no small file (it wasn't there,
    is big, or was not kept): then there is nothing to merge.
    """

    point: int
    by: By
    before: bytes
    after: bytes
    whole: bool


@dataclass(frozen=True)
class Kept:
    """What was at a path at a point, without its content. ``lost`` as in :class:`Change`."""

    kind: Literal["file", "link", "folder"]
    mode: int
    size: int
    lost: str | None


@dataclass(frozen=True)
class GitState:
    """A repository of the project at two points. ``folder`` is "" for the project's own."""

    folder: str
    by: By
    branch: tuple[str | None, str | None]
    commit: tuple[str | None, str | None]


def as_file(state: State | None) -> State | None:
    """A folder is no file: where one lies, no file does."""
    return None if state is None or state.obj == FOLDER else state


def of_git(row: Row) -> bool:
    """Whether a change is one of a repository, and not of a file of the project's."""
    own = row.path == b".git" or row.path.endswith(b"/.git")
    return in_git(row.path) or (own and (_is_folder(row.before) or _is_folder(row.after)))


def _is_folder(state: State | None) -> bool:
    return state is not None and state.obj == FOLDER


def _named(path: str) -> bytes:
    return b"" if path == "." else os.fsencode(path)


def repository(path: bytes) -> bytes:
    """The ``.git`` folder that *path* lies in."""
    before, _, _ = (b"/" + path + b"/").partition(b"/.git/")
    return before[1:] + b"/.git" if before else b".git"


class View:
    """The answers of one store. The caller holds its lock, and the pack's gate."""

    def __init__(self, index: Index, held: Held) -> None:
        self.index = index
        self.held = held

    def chat_of(self, *points: int) -> str:
        """The chat that the first point belongs to; each of them must be there."""
        chats = [self.index.session_of(point) for point in points]
        if None in chats:
            raise PointGone(points[chats.index(None)])
        return chats[0] or ""

    def changed(self, a: int, b: int) -> list[Change]:
        chat = self.chat_of(a, b)
        grouped: dict[bytes, list[Row]] = {}
        for row in self.index.changes(a, b):
            if not of_git(row):
                grouped.setdefault(row.path, []).append(row)
        found = []
        for path, rows in sorted(grouped.items()):
            before, after = rows[0].before, rows[-1].after
            if not (_is_folder(before) and _is_folder(after)):  # else its rights may differ
                rows = [r._replace(before=as_file(r.before), after=as_file(r.after)) for r in rows]
                before, after = rows[0].before, rows[-1].after
            if before == after or self._same_big(before, after):
                continue
            rows = [r for r in rows if r.before != r.after]
            parts = tuple(by(r.booked, chat) for r in rows)
            how: How = "added" if before is None else "removed" if after is None else "changed"
            how = how if path else "changed"  # the project's own folder: a link lies there now
            others = {c for r in rows for c in chats_of(r.booked)} - {chat}
            found.append(
                Change(
                    *(shown(path), how, together(parts), parts, self.why_lost(before)),
                    command=any(by_command(r.booked) for r in rows),
                    chats=tuple(sorted(others)),
                )
            )
        return found

    def _same_big(self, a: State | None, b: State | None) -> bool:
        """A big file that was made anew with the same content is no other file."""
        if a is None or b is None or not a.obj[:1] == b.obj[:1] == BIG or a.mode != b.mode:
            return False
        return self.held.big.same(int(a.obj[1:]), int(b.obj[1:]))

    def read(self, point: int, path: str) -> bytes | None:
        self.chat_of(point)
        return self.content_at(point, _named(path))

    def look(self, point: int, path: str) -> Kept | None:
        self.chat_of(point)
        state = self.index.at(point, _named(path))
        if state is None:
            return None
        kind, rest, size = state.obj[:1], state.obj[1:], 0
        if kind == BIG:
            size = self.held.big.size(int(rest))
        elif kind == NOT_KEPT:
            size = int(rest.split(b" ")[1].split(b":")[0])
        elif kind != FOLDER:
            size = len(self.content(state) or b"")
        return Kept(
            kind="folder" if kind == FOLDER else "link" if kind == LINK else "file",
            mode=state.mode,
            size=size,
            lost=self.why_lost(state),
        )

    def steps(self, a: int, b: int, path: str) -> list[Step]:
        chat = self.chat_of(a, b)
        found = []
        for row in self.index.changes(a, b, _named(path)):
            before, after = (
                self.content(s) if s and s.obj[:1] == SMALL else None
                for s in (row.before, row.after)
            )
            whole = before is not None and after is not None
            who = by(row.booked, chat)
            found.append(Step(row.point, who, before or b"", after or b"", whole))
        return found

    def git_states(self, a: int, b: int) -> list[GitState]:
        chat = self.chat_of(a, b)
        words: dict[bytes, list[By]] = {}
        for row in self.index.changes(a, b):
            if of_git(row):
                words.setdefault(repository(row.path), []).append(by(row.booked, chat))
        found = []
        for git, parts in sorted(words.items()):
            branch_a, commit_a = head(partial(self.content_at, a), git)
            branch_b, commit_b = head(partial(self.content_at, b), git)
            found.append(
                GitState(
                    folder=os.fsdecode(git[: -len(b"/.git")]) if git != b".git" else "",
                    by=together(parts),
                    branch=(branch_a, branch_b),
                    commit=(commit_a, commit_b),
                )
            )
        return found

    def content_at(self, point: int, path: bytes) -> bytes | None:
        return self.content(as_file(self.index.at(point, path)))

    def content(self, state: State | None) -> bytes | None:
        """The bytes of a file, or where a link leads; None when there are none or they are lost."""
        if state is None:
            return None
        kind, rest = state.obj[:1], state.obj[1:]
        if kind == SMALL:
            return self.held.pack.read(rest)
        if kind == BIG:
            return self.held.big.read(int(rest))
        return rest if kind == LINK else None

    def why_lost(self, state: State | None) -> str | None:
        if state is None:
            return None
        kind, rest = state.obj[:1], state.obj[1:]
        if kind == BIG:
            return self.held.big.why_lost(int(rest))
        if kind == SMALL:
            return None if self.held.pack.sound(rest) else "gone"
        return rest.split(b" ")[0].decode() if kind == NOT_KEPT else None


__all__ = [
    "Change",
    "GitState",
    "How",
    "Kept",
    "PointGone",
    "Step",
    "View",
    "as_file",
    "of_git",
    "repository",
]
