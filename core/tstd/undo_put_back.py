"""Putting files of a project back as they were at a point (TD-5585).

The files as they are now are kept first, as a point of its own: what a person
typed meanwhile is never gone, and a putting back can be taken back itself. If
that isn't possible, nothing is put back.

What is about to be written stands in the index before the first file moves.
Killed in the middle, the next look knows the files that were put back for
what they are, and the same call again does the rest.

A file that changes between that point and its turn stays as it is, and is
named. So is one whose older content is lost, and one whose present content
could not be kept: what lies there is its only copy.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from functools import partial
from typing import ParamSpec

from .undo_back import (
    Changed,
    make_folder,
    put,
    remove,
    remove_folder,
    remove_tree,
    set_mode,
    set_rights,
    write_bytes,
    write_link,
)
from .undo_git import branch_ref, other_copies
from .undo_index import State
from .undo_pack import BIG, FOLDER, LINK, NOT_KEPT
from .undo_scan import in_git, look_at
from .undo_view import View
from .undo_who import by

_P = ParamSpec("_P")


@dataclass(frozen=True)
class PutBack:
    """What a putting back did. The paths of each list are in order.

    ``before`` is the point with the files as they were just before, so that
    ``put_back(…, to=before)`` takes it back; ``after`` the one behind it, None
    when it could not be taken. ``not_done`` says why for each file that was
    asked for and stayed: ``changed`` meanwhile, ``only_copy`` (see above),
    ``in_use`` (a new repository that has other copies by now), one of the
    words of ``Change.lost``, or what the system said.
    """

    before: int
    after: int | None
    written: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()
    not_done: Mapping[str, str] = field(default_factory=dict)
    git: tuple[str, ...] = ()


class Putting:
    """One putting back, under the store's lock."""

    def __init__(self, top: bytes, view: View, session: str, to: int) -> None:
        self.top, self.view, self.session, self.to = top, view, session, to
        self.index, self.held = view.index, view.held
        self.written: list[bytes] = []
        self.removed: list[bytes] = []
        self.failed: dict[bytes, str] = {}
        self.folders: list[bytes] = []
        self.git: list[bytes] = []
        self.plan: dict[bytes, State | None] = {}
        self.stay: dict[bytes, bytes] = {}  # branches of other copies, and their commits

    # ── What there is to do ──────────────────────────────────────────────

    def ask(self, paths: Iterable[bytes], merged: Mapping[bytes, bytes]) -> None:
        for path in paths:
            if path not in merged:
                self._want(path, self.index.at(self.to, path))
        texts = {path: self.held.pack.keep(data) for path, data in merged.items()}
        self.held.pack.flush()
        for path, obj in texts.items():
            old = self.index.at(self.to, path) or self.index.now_at(path)
            self._want(path, State(obj, old.mode if old else 0o644))

    def ask_git(self, folders: Iterable[bytes]) -> None:
        """The whole ``.git`` of each folder: half of an older state would be no state.

        But for what other copies of the repository need, where other chats may
        be at work: what git keeps for a copy that is there stays as it is, and
        so does the branch that the copy stands on.
        """
        changed = {row.path for row in self.index.changes(self.to) if in_git(row.path)}
        for folder in folders:
            git = folder + b"/.git" if folder else b".git"
            mine = [p for p in changed if p.startswith(git + b"/")]
            if not mine:
                continue
            copies = other_copies(self.top + b"/" + git)
            if copies and self.index.at(self.to, git) is None:
                self.failed[git] = "in_use"  # the repository was made since, and copied
                continue
            self.git.append(git)
            own = branch_ref(partial(self.view.content_at, self.to), git)
            for ref, commit in copies.values():
                if ref is not None and commit is not None and ref != own:
                    self.stay[git + b"/" + ref] = commit
            for path in mine:
                part = path[len(git) + 1 :].split(b"/")
                if path not in self.stay and not (
                    part[0] == b"worktrees" and part[1:2] and (part[1] in copies)
                ):
                    self._want(path, self.index.at(self.to, path))

    def _want(self, path: bytes, wanted: State | None) -> None:
        now = self.index.now_at(path)
        if wanted == (State(now.obj, now.mode) if now else None) or path in self.plan:
            return
        if wanted is not None and (why := self.view.why_lost(wanted)):
            self.failed[path] = why
            return
        if now is not None and now.obj[:1] == NOT_KEPT:
            self.failed[path] = "only_copy"
            return
        self.plan[path] = wanted

    # ── Doing it ─────────────────────────────────────────────────────────

    def run(self) -> None:
        with self.index.writing():
            self.index.put_back_begins(self.session, self.plan.items())
        os.makedirs(self.top, exist_ok=True)  # a command may have deleted the project itself
        for ref, commit in self.stay.items():
            self._try(ref, self._pin, ref, commit)
        for git in self.git:
            if self.index.at(self.to, git) is not None:
                self._try(git, self._objects_back, git)
        folders = [p for p, s in self.plan.items() if s is not None and s.obj == FOLDER]
        files = {p: s for p, s in self.plan.items() if s is not None and s.obj != FOLDER}
        # What goes makes room first: a folder may stand where a file was.
        for path in sorted(self.plan.keys() - files.keys(), reverse=True):
            self._try(path, self._remove, path)
        self._folders_away()
        folders = sorted({*folders, *self._folders_to_mend()})
        for path in folders:
            self._try(path, make_folder, self.top, path, self._folder_mode)
        for path, wanted in sorted(files.items()):
            self._try(path, self._write, path, wanted)
        for path in reversed(folders):  # last: a folder may forbid writing into it
            self._try(path, set_rights, self.top, path, self._folder_mode(path))
            self.folders.append(path)

    def _try(
        self, path: bytes, do: Callable[_P, object], *args: _P.args, **kwargs: _P.kwargs
    ) -> None:
        try:
            do(*args, **kwargs)
        except Changed:
            self.failed[path] = "changed"
        except OSError as e:
            self.failed[path] = e.strerror or str(e)
        except sqlite3.Error as e:
            self.failed[path] = str(e)

    def _stamp(self, path: bytes) -> str | None:
        known = self.index.now_at(path)
        return None if known is None or known.obj == FOLDER else known.stamp

    def _remove(self, path: bytes) -> None:
        known = self.index.now_at(path)
        if known is None or known.obj == FOLDER:
            return  # a folder goes in _folders_away, if it is empty then
        remove(self.top, path, known.stamp)
        self.removed.append(path)

    def _write(self, path: bytes, wanted: State) -> None:
        known = self.index.now_at(path)
        if known is not None and known.obj == wanted.obj and wanted.obj[:1] != LINK:
            set_mode(self.top, path, known.stamp, wanted.mode)
            self.written.append(path)
            return
        make_folder(self.top, path.rpartition(b"/")[0], self._folder_mode)
        kind, rest = wanted.obj[:1], wanted.obj[1:]
        fill: Callable[[bytes], bool] | None
        if kind == BIG:
            fill = partial(self.held.big.put, int(rest))
        else:
            data = self.view.content(wanted)
            fill = data if data is None else (write_link if kind == LINK else write_bytes)(data)
        if fill is not None and put(self.top, path, self._stamp(path), fill, wanted.mode):
            self.written.append(path)
        else:
            self.failed[path] = "gone"

    def _folder_mode(self, path: bytes) -> int | None:
        state = self.index.at(self.to, path)
        return state.mode if state is not None and state.obj == FOLDER else None

    def _folders_away(self) -> None:
        """Take away folders that weren't there then and are empty now.

        Those are the ones above a file that went, and those this chat made.
        """
        away = {p for p, was in self._folders_of_this_chat() if was is None}
        for path in self.removed:
            cut = path.rfind(b"/")
            while cut > 0:
                away.add(path[:cut])
                cut = path.rfind(b"/", 0, cut)
        for git in self.git:
            if self.index.at(self.to, git) is None:  # the repository was made since
                remove_tree(self.top, git)
                away.add(git.rpartition(b"/")[0] or git)
        for path in sorted(away, reverse=True):
            if self._folder_mode(path) is None and remove_folder(self.top, path):
                self.folders.append(path)

    def _folders_to_mend(self) -> list[bytes]:
        """Folders whose rights this chat changed, and empty ones it took away: no file
        brings those back."""
        found = []
        for path, was in self._folders_of_this_chat():
            now = self.index.now_at(path)
            if was is not None and (now is None or (now.obj == FOLDER and now.mode != was.mode)):
                found.append(path)
        return found

    def _folders_of_this_chat(self) -> list[tuple[bytes, State | None]]:
        """The folders that this chat made or removed since, and what they were then."""
        found = {}
        for row in self.index.changes(self.to):
            folder = any(s is not None and s.obj == FOLDER for s in (row.before, row.after))
            if folder and not in_git(row.path) and by(row.booked, self.session) == "this":
                was = self.index.at(self.to, row.path)
                found[row.path] = was if was is not None and was.obj == FOLDER else None
        return list(found.items())

    def _pin(self, ref: bytes, commit: bytes) -> None:
        """Give a branch a file of its own, which counts more than git's list of branches."""
        if look_at(self.top, ref) is None:
            make_folder(self.top, ref.rpartition(b"/")[0], self._folder_mode)
            put(self.top, ref, None, write_bytes(commit + b"\n"), 0o644)

    def _objects_back(self, git: bytes) -> None:
        with self.held.git_lock:
            for objects in self.held.git.stores_in(self.top + b"/" + git):
                self.held.git.bring_back(objects)

    def touched(self) -> list[bytes]:
        return [*self.written, *self.removed, *self.folders]

    def result(self, before: int, after: int | None) -> PutBack:
        """What was done; the files of a repository are named by its folder only."""

        def shown(paths: Iterable[bytes]) -> tuple[str, ...]:
            return tuple(sorted(os.fsdecode(p) for p in paths if not in_git(p)))

        return PutBack(
            before=before,
            after=after,
            written=shown(self.written),
            removed=shown(self.removed),
            not_done={os.fsdecode(p): why for p, why in sorted(self.failed.items())},
            git=tuple(os.fsdecode(git[: -len(b"/.git")]) for git in self.git),
        )


__all__ = ["PutBack", "Putting"]
