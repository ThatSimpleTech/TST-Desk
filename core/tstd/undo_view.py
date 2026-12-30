"""Reading the undo store: what changed between two points, and files as they were (TD-5585)."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Sequence, Set
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Literal

from .held_folder import put
from .own_files import without_own_lines
from .undo_git import head
from .undo_index import Index, Row, State
from .undo_pack import BIG, FOLDER, LINK, NOT_KEPT, SMALL
from .undo_paths import shown
from .undo_room import Held
from .undo_scan import in_git
from .undo_steps import Step, threw_away
from .undo_who import HAND, By, by, by_command, chats_of, doubted, together

How = Literal["added", "changed", "removed"]
Kind = Literal["file", "link", "folder"]


class PointGone(LookupError):
    """There is no such point: it was freed up, or the store can't be read."""


@dataclass(frozen=True)
class Change:
    """One file that differs between two points, or a folder that has other rights.

    ``by`` is one word for all that happened to it in between, ``parts`` the
    word of each change, oldest first; what a putting back made undone is left out.
    ``as_it_was``: it doesn't differ, but somebody else had changed it in between
    and this chat took that away again. ``lost`` says why the older state can't
    be given back (``overwritten``, ``room``, ``read``, ``online``,
    ``changing``, ``between``, ``gone``), or is None. "." is the project's own
    folder. ``command`` says that something else than a file tool may have had
    a part in it, and ``chats`` which other chats. ``mark`` is the same for the
    same change only: rights and contents, before and after.
    """

    path: str
    how: How
    by: By
    parts: tuple[By, ...] = ()
    lost: str | None = None
    command: bool = False
    chats: tuple[str, ...] = ()
    kind: Kind = "file"
    mark: str = ""
    as_it_was: bool = False


@dataclass(frozen=True)
class Kept:
    """What was at a path at a point, without its content. ``lost`` as in :class:`Change`."""

    kind: Kind
    mode: int
    size: int
    lost: str | None


@dataclass(frozen=True)
class GitState:
    """A repository of the project at two points. ``folder`` is "" for the project's own.

    ``only_index`` says that no more than the file with what is staged differs.
    Git writes it anew when somebody only looks at the repository.
    """

    folder: str
    by: By
    branch: tuple[str | None, str | None]
    commit: tuple[str | None, str | None]
    only_index: bool = False


def as_file(state: State | None) -> State | None:
    """A folder is no file: where one lies, no file does."""
    return None if state is None or state.obj == FOLDER else state


def of_git(row: Row) -> bool:
    """Whether a change is one of a repository, and not of a file of the project's."""
    own = row.path == b".git" or row.path.endswith(b"/.git")
    return in_git(row.path) or (own and (_is_folder(row.before) or _is_folder(row.after)))


def _is_folder(state: State | None) -> bool:
    return state is not None and state.obj == FOLDER


def _kind(state: State | None) -> Kind:
    obj = state.obj[:1] if state is not None else b""
    return "folder" if obj == FOLDER else "link" if obj == LINK else "file"


def _mark(before: State | None, after: State | None) -> str:
    said = repr([None if s is None else (s.obj, s.mode) for s in (before, after)])
    return hashlib.sha256(said.encode()).hexdigest()[:20]


#: What git notes for itself. Its objects are not here: they stand as changed when some are gone.
_GITS_OWN = (b"logs", b"COMMIT_EDITMSG", b"ORIG_HEAD", b"FETCH_HEAD", b"gc.log")


def _tells_nothing(path: bytes) -> bool:
    """Whether a file of a repository can differ without a person seeing a difference.

    So can the branches that the app keeps its checkpoints on.
    """
    inside = path[len(repository(path)) + 1 :]
    own = (inside + b"/").startswith(b"refs/heads/tst/")
    return own or inside.split(b"/", 1)[0] in _GITS_OWN


def _took_from_others(parts: Sequence[By]) -> bool:
    """Whether this chat, or maybe it, came after somebody else."""
    first = next((i for i, part in enumerate(parts) if part in ("hand", "other_chat")), None)
    return first is not None and any(p in ("this", "running", "unsure") for p in parts[first:])


def named(path: str) -> bytes:
    """*path* as the index has it."""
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

    def changed(self, a: int, b: int, *, undone: bool = False) -> list[Change]:
        """What differs. *undone* names as well what somebody else wrote into a file, or
        a whole file of theirs, that this chat took away again: such a file is as it was."""
        chat = self.chat_of(a, b)
        put_back = self.index.put_backs()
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
            rows = self._settled([r for r in rows if r.before != r.after], put_back, chat)
            parts = tuple(by(r.booked, chat) for r in rows)
            lay = before or after
            as_it_was = before == after or self._same_big(before, after)
            if as_it_was:
                if not (undone and _took_from_others(parts)) or _is_folder(before):
                    continue
                lay = next(s for r in reversed(rows) for s in (r.after, r.before) if s is not None)
            how: How = "removed" if after is None else "added" if before is None else "changed"
            how = how if path else "changed"  # the project's own folder: a link lies there now
            others = {c for r in rows for c in chats_of(r.booked)} - {chat}
            found.append(
                Change(
                    *(shown(path), how, together(parts), parts, self.why_lost(before)),
                    command=any(by_command(r.booked) for r in rows),
                    chats=tuple(sorted(others)),
                    kind=_kind(lay) if path else "folder",
                    mark=_mark(before, after),
                    as_it_was=as_it_was,
                )
            )
        return found

    def _same_big(self, a: State | None, b: State | None) -> bool:
        """A big file that was made anew with the same content is no other file."""
        if a is None or b is None or not a.obj[:1] == b.obj[:1] == BIG or a.mode != b.mode:
            return False
        return self.held.big.same(int(a.obj[1:]), int(b.obj[1:]))

    def read(self, point: int, path: str, *, before: bool = False) -> bytes | None:
        self.chat_of(point)
        at = self.index.before if before else self.index.at
        return self.content(as_file(at(point, named(path))))

    def lay_out(self, point: int, path: str, target: Path) -> bool:
        self.chat_of(point)
        state = as_file(self.index.at(point, named(path)))
        if state is not None and state.obj[:1] == BIG:
            return self.held.big.copy_out(int(state.obj[1:]), target)
        content = self.content(state) if state is not None and state.obj[:1] == SMALL else None
        if content is not None:
            put(target.parent, target.name, content)
        return content is not None

    def look(self, point: int, path: str, *, before: bool = False) -> Kept | None:
        self.chat_of(point)
        at = self.index.before if before else self.index.at
        state = at(point, named(path))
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
            kind=_kind(state),
            mode=state.mode,
            size=size,
            lost=self.why_lost(state),
        )

    def steps(self, a: int, b: int, path: str) -> list[Step]:
        chat = self.chat_of(a, b)
        rows = [
            r._replace(before=as_file(r.before), after=as_file(r.after))
            for r in self.index.changes(a, b, named(path))
        ]
        rows = [r for r in rows if r.before != r.after]
        return [self._step(r, chat) for r in self._settled(rows, self.index.put_backs(), chat)]

    def _settled(self, rows: Sequence[Row], put_back: Set[int], chat: str) -> list[Row]:
        """*rows* of one path less what a putting back made undone.

        It gave the path a state again that it had before: what lay between is over, the
        putting back with it. That was the person's choice, whoever wrote it. But what the
        chat had taken out before, and what isn't back either, they never got to see.
        """
        kept: list[Row] = []
        for row in rows:
            kept.append(row)
            if row.point not in put_back:
                continue
            for i in range(len(kept) - 2, -1, -1):
                if kept[i].before == row.after:
                    if threw_away([self._step(r, chat) for r in kept[i:]]):
                        del kept[i:]
                    break
        return kept

    def _step(self, row: Row, chat: str) -> Step:
        before, after = (
            self.content(s) if s and s.obj[:1] == SMALL else None for s in (row.before, row.after)
        )
        return Step(
            *(row.point, by(row.booked, chat), before, after),
            stands=(row.before and row.before.obj, row.after and row.after.obj),
            made=row.before is None,
            gone=row.after is None,
            alone=self._is_alone(row, chat),
        )

    def _is_alone(self, row: Row, chat: str) -> bool:
        if chats_of(row.booked) != {chat}:
            return False
        return not doubted(row.booked) or self.index.typed_before(row.point, row.path, chat, HAND)

    def git_states(self, a: int, b: int) -> list[GitState]:
        chat = self.chat_of(a, b)
        rows: dict[bytes, list[Row]] = {}
        for row in self.index.changes(a, b):
            if of_git(row) and not _tells_nothing(row.path) and not self._is_the_apps(row):
                rows.setdefault(row.path, []).append(row)
        words: dict[bytes, list[By]] = {}
        files: dict[bytes, set[bytes]] = {}
        for path, of_path in rows.items():
            if of_path[0].before != of_path[-1].after:
                git = repository(path)
                words.setdefault(git, []).extend(by(r.booked, chat) for r in of_path)
                files.setdefault(git, set()).add(path)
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
                    only_index=files[git] == {git + b"/index"},
                )
            )
        return found

    def _is_the_apps(self, row: Row) -> bool:
        """Whether no more came than the app's own lines in the list of what git leaves out."""
        if not row.path.endswith(b"/info/exclude"):
            return False
        said = []
        for state in (as_file(row.before), as_file(row.after)):
            content = self.content(state) if state is not None else b""
            if content is None:  # nobody can say any more what stood there
                return False
            said.append(without_own_lines(content))
        return said[0] == said[1]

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
    "Kind",
    "PointGone",
    "View",
    "as_file",
    "named",
    "of_git",
    "repository",
]
