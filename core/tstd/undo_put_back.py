"""Putting files of a project back as they were at a point (TD-5585).

The files as they are now are kept first, as a point of its own: what a person
typed meanwhile is never gone, and a putting back can be taken back itself. If
that isn't possible, nothing is put back.

What is about to be written stands in the index before the first file moves.
Killed in the middle, the next look knows the files that were put back for
what they are, and the same call again does the rest.

A file that changes between that point and its turn stays as it is, and is
named. So is one whose older content is lost, and one whose present content
could not be kept: what lies there is its only copy. The same holds for a
repository's history.
"""

from __future__ import annotations

import os
import sqlite3
import stat
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from functools import partial
from typing import ParamSpec

from . import undo_big
from .undo_back import Changed, Fill, Hands, still, write_bytes, write_link
from .undo_copies import Copy, copies_of
from .undo_git import branch_ref
from .undo_index import Known, State
from .undo_pack import BIG, FOLDER, LINK, NOT_KEPT, OBJECTS, SMALL
from .undo_paths import shown
from .undo_place import WINDOWS, look_at, reach, split
from .undo_scan import Unreadable, in_git, read_whole
from .undo_tools import under
from .undo_view import View, of_git
from .undo_who import by

_P = ParamSpec("_P")

#: The rights to list a folder and to go into it.
_ENTER = stat.S_IRUSR | stat.S_IXUSR
#: What stands for something that isn't one file.
_FOLDERS = (FOLDER, OBJECTS)


@dataclass(frozen=True)
class PutBack:
    """What a putting back did. The paths of each list are in order.

    ``before`` is the point with the files as they were just before, so that
    ``put_back(…, to=before)`` takes it back; ``after`` the one behind it, None
    when it could not be taken. ``not_done`` says why for each file that was
    asked for and stayed: ``changed`` meanwhile, ``only_copy`` (see above),
    ``in_use`` (a new repository that has other copies by now), one of the
    words of ``Change.lost``, or what the system said. A repository whose
    history is not all back stands there by its ``.git``; ``git`` names only
    those of which everything is as it was.
    """

    before: int
    after: int | None
    written: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()
    not_done: Mapping[str, str] = field(default_factory=dict)
    git: tuple[str, ...] = ()


class Putting:
    """One putting back, under the store's lock."""

    def __init__(
        self, top: bytes, view: View, session: str, to: int, seen: int | None = None
    ) -> None:
        self.top, self.view, self.session, self.to = top, view, session, to
        self.index, self.held = view.index, view.held
        self.seen = seen
        #: What changed since whoever chose the files looked: nobody chose that.
        self.newer = {r.path for r in self.index.changes(seen)} if seen is not None else set()
        self.written: list[bytes] = []
        self.removed: list[bytes] = []
        self.failed: dict[bytes, str] = {}
        self.asked: set[bytes] = set()
        self.folders: list[bytes] = []
        self.git: list[bytes] = []
        self.plan: dict[bytes, State | None] = {}
        self.stay: dict[bytes, bytes] = {}  # branches of other copies, and their commits
        self.hands = Hands(top, self._folder_mode)
        #: What git keeps for other copies, and at which point it was whole last (None: now).
        self._theirs: dict[bytes, int | None] = {}

    # ── What there is to do ──────────────────────────────────────────────

    def ask(
        self, paths: Iterable[bytes], merged: Mapping[bytes, bytes], before: Mapping[bytes, int]
    ) -> None:
        for path in paths:
            if path not in merged and path not in before:
                self._want(path, self.index.at(self.to, path))
                self.asked.add(path)
        for path, look in before.items():
            self._want(path, self.index.before(look, path))
        texts = {path: self.held.pack.keep(data) for path, data in merged.items()}
        self.held.pack.flush()
        for path, obj in texts.items():
            mode = self.index.last_mode(self.to, path)
            self._want(path, State(obj, 0o644 if mode is None else mode))

    def ask_git(self, folders: Iterable[bytes]) -> None:
        """The whole ``.git`` of each folder: half of an older state would be no state.

        But for what other copies of the repository need, where other chats may
        be at work: what git keeps for a copy that is there stays as it is, and
        so does the branch that the copy stands on.
        """
        rows = self.index.changes(self.to)
        changed = {row.path for row in rows if of_git(row)}
        newer = self._newer_repositories()
        for folder in folders:
            git = folder + b"/.git" if folder else b".git"
            if git in newer:
                self.failed[git] = "changed"
                continue
            mine = [p for p in changed if p == git or p.startswith(git + b"/")]
            if not mine:
                continue
            copies = copies_of(self.view, self.top, git, rows)
            if self._folder_mode(git) is None and (why := self._must_stay(git, copies)):
                self.failed[git] = why
                continue
            self.git.append(git)
            own = branch_ref(partial(self.view.content_at, self.to), git)
            for copy in copies:
                self._theirs[copy.record] = copy.point
                if copy.ref is not None and copy.commit is not None and copy.ref != own:
                    self.stay[git + b"/" + copy.ref] = copy.commit
                    self._theirs[git + b"/logs/" + copy.ref] = copy.point
            for path in mine:
                if path not in self.stay:
                    self._want_of_git(path)

    def _newer_repositories(self) -> set[bytes]:
        """Those that somebody worked in since: git writing its index anew is no such thing."""
        if self.seen is None or not self.newer:
            return set()
        states = self.view.git_states(self.seen, self.index.last_point())
        folders = [os.fsencode(s.folder) for s in states if not s.only_index]
        return {folder + b"/.git" if folder else b".git" for folder in folders}

    def _must_stay(self, git: bytes, copies: list[Copy]) -> str | None:
        """Why a repository that was made since can't be taken away; None when it can."""
        if copies:
            return "in_use"
        for path in [git, *self.index.below(git)]:
            now = self.index.now_at(path)
            if now is not None and now.obj[:1] == NOT_KEPT:
                return self.view.why_lost(State(now.obj, now.mode))
        return None

    def _want_of_git(self, path: bytes) -> None:
        for theirs, point in self._theirs.items():
            if path == theirs or path.startswith(theirs + b"/"):
                if point is not None:  # it was ruined since
                    self._want(path, self.index.at(point, path))
                return
        self._want(path, self.index.at(self.to, path))

    def _want(self, path: bytes, wanted: State | None) -> None:
        now = self.index.now_at(path)
        if wanted == (State(now.obj, now.mode) if now else None) or path in self.plan:
            return
        if self._is_newer(path, now):
            self.failed[path] = "changed"
            return
        if wanted is not None and (why := self.view.why_lost(wanted)):
            self.failed[path] = why
            return
        if now is not None and not self._is_kept(path, now):
            self.failed[path] = "only_copy"
            return
        self.plan[path] = wanted

    def _is_newer(self, path: bytes, now: Known | None) -> bool:
        if self.seen is None or path not in self.newer or in_git(path):
            return False
        return self.index.at(self.seen, path) != (State(now.obj, now.mode) if now else None)

    def _is_kept(self, path: bytes, now: Known) -> bool:
        """Whether what lies there now can be given back. Taken in again if the pack lost it."""
        if now.obj[:1] == NOT_KEPT:
            return False
        if self.view.why_lost(State(now.obj, now.mode)) is None:
            return True
        if now.obj[:1] != SMALL:
            return False
        folder, name = split(path)
        try:
            with reach(self.top, folder) as place:
                data, _st, _sure = read_whole(place.at(name), undo_big.BIG_BYTES, place.fd)
        except (OSError, Unreadable):
            return False
        kept = self.held.pack.keep(data) == now.obj
        self.held.pack.flush()
        return kept

    # ── Doing it ─────────────────────────────────────────────────────────

    def run(self) -> None:
        with self.index.writing():
            self.index.put_back_begins(self.session, self.plan.items())
        self._try(b"", self._own_folder)
        whole = {p for p, s in self.plan.items() if s is not None and s.obj[:1] in _FOLDERS}
        for path in sorted(whole):  # a link or a file may lie where a folder was
            now = self.index.now_at(path)
            if path and now is not None and now.obj[:1] not in _FOLDERS:
                self._try(path, self._remove, path)
        for ref, commit in self.stay.items():
            self._try(ref, self._pin, ref, commit)
        for git in self.git:
            if self._folder_mode(git) is not None:
                self._try(git, self._objects_back, git)
        files = {p: s for p, s in self.plan.items() if s is not None and p not in whole}
        # What goes makes room first: a folder may stand where a file was.
        for path in sorted(self.plan.keys() - files.keys() - whole, reverse=True):
            self._try(path, self._remove, path)
        self._folders_away()
        folders = {p for p in whole if self._folder_mode(p) is not None}
        folders |= self._folders_taken()
        for path in sorted(folders):
            self._try(path, self._make, path)
        folders |= self._shut(folders)
        for path, wanted in sorted(files.items()):
            self._try(path, self._write, path, wanted)
        for path in self.hands.look_again():
            self.failed[path] = "changed"
            self.written = [p for p in self.written if p != path]
            self.removed = [p for p in self.removed if p != path]
        for path in sorted(folders, reverse=True):  # last: a folder may forbid writing into it
            self._try(path, self.hands.set_rights, path, self._folder_mode(path))
            self.folders.append(path)
        self.hands.done()

    def _try(
        self, path: bytes, do: Callable[_P, object], *args: _P.args, **kwargs: _P.kwargs
    ) -> None:
        try:
            do(*args, **kwargs)
        except Changed:
            self.failed[path] = "changed"
        except Unreadable as e:
            self.failed[path] = e.why
        except OSError as e:
            self.failed[path] = e.strerror or str(e)
        except sqlite3.Error as e:
            self.failed[path] = str(e)

    def _own_folder(self) -> None:
        """The project's folder itself: a command may have deleted it, or put a link there."""
        st, known = look_at(self.top, b""), self.index.now_at(b"")
        if st is not None and stat.S_ISLNK(st.st_mode):
            if known is None or not still(known.stamp, st):
                raise Changed
            os.unlink(self.top)  # what it leads to stays as it is
        os.makedirs(self.top, exist_ok=True)

    def _stamp(self, path: bytes) -> str | None:
        known = self.index.now_at(path)
        return None if known is None or known.obj == FOLDER else known.stamp

    def _make(self, path: bytes) -> None:
        self.hands.folder(path, make=True).close()

    def _remove(self, path: bytes) -> None:
        known = self.index.now_at(path)
        if known is None or known.obj == FOLDER:
            return  # a folder goes in _folders_away, if it is empty then
        if known.obj[:1] == OBJECTS:
            self.hands.remove_tree(path)
        else:
            self.hands.remove(path, known.stamp)
        self.removed.append(path)

    def _write(self, path: bytes, wanted: State) -> None:
        known = self.index.now_at(path)
        if known is not None and known.obj == wanted.obj and wanted.obj[:1] != LINK:
            self.hands.set_mode(path, known.stamp, wanted.mode)
            self.written.append(path)
            return
        fill: Fill
        if wanted.obj[:1] == BIG:
            fill = partial(self.held.big.put, int(wanted.obj[1:]))
        else:
            data = self.view.content(wanted)
            if data is None:
                self.failed[path] = "gone"
                return
            fill = write_link(data) if wanted.obj[:1] == LINK else write_bytes(data)
        if self.hands.put(path, self._stamp(path), fill, wanted.mode):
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
            stays = any(p.startswith(git + b"/") for p in self.failed)
            if self._folder_mode(git) is None and not stays:  # the repository was made since
                self._try(git, self.hands.remove_tree, git)
                away.add(git.rpartition(b"/")[0] or git)
        for path in sorted(away, reverse=True):
            if self._folder_mode(path) is None and self.hands.remove_folder(path):
                self.folders.append(path)

    def _folders_taken(self) -> set[bytes]:
        """Empty folders that this chat took away: no file brings those back."""
        return {
            path
            for path, was in self._folders_of_this_chat()
            if was is not None and self.index.now_at(path) is None
        }

    def _folders_of_this_chat(self) -> list[tuple[bytes, State | None]]:
        """The folders that this chat made or removed since, and what they were then."""
        found = {}
        for row in self.index.changes(self.to):
            folder = any(s is not None and s.obj == FOLDER for s in (row.before, row.after))
            if folder and not of_git(row) and by(row.booked, self.session) == "this":
                was = self.index.at(self.to, row.path)
                found[row.path] = was if was is not None and was.obj == FOLDER else None
        return list(found.items())

    def _shut(self, folders: set[bytes]) -> set[bytes]:
        """Give back the rights of what lies in a folder that could not be entered.

        No look got there since, and nobody else did: what isn't as the index
        says was changed by whoever shut the folder. Files are mended here, the
        folders are returned.
        """
        shut = {}
        for path in folders:
            now = self.index.now_at(path)
            if now is not None and now.mode & _ENTER != _ENTER and not WINDOWS:
                shut[path] = "read"
        found: set[bytes] = set()
        for path, known in sorted(self.index.now().items()) if shut else ():
            if path not in shut and under(shut, path) and not in_git(path):
                self._try(path, self._rights_below, path, known, found)
        return found

    def _rights_below(self, path: bytes, known: Known, found: set[bytes]) -> None:
        was = self.index.at(self.to, path)
        folder, name = split(path)
        with self.hands.folder(folder) as place:
            st = place.lstat(name)
            if was is None or st is None or stat.S_IMODE(st.st_mode) == was.mode:
                return
            if stat.S_ISDIR(st.st_mode) and was.obj == FOLDER:
                found.add(path)
            elif stat.S_ISREG(st.st_mode) and was.obj == known.obj and still(known.stamp, st):
                place.set_mode(name, was.mode)
                self.written.append(path)

    def _pin(self, ref: bytes, commit: bytes) -> None:
        """Give a branch a file of its own, which counts more than git's list of branches."""
        if look_at(self.top, ref) is None:
            self.hands.put(ref, None, write_bytes(commit + b"\n"), 0o644)

    def _objects_back(self, git: bytes) -> None:
        since = self.index.time_of(self.to) or 0.0
        with self.held.git_lock:
            for below in self.held.git.stores_in(self.top + b"/" + git):
                objects = git + b"/" + below
                if self.index.at(self.to, objects) is None:
                    continue
                why = self.held.git.bring_back(
                    self.top, objects, partial(self.hands.folder, make=True), since
                )
                self.failed.pop(objects, None)  # one word for all of it
                if why is not None:
                    self.failed[git] = why

    def named(self) -> frozenset[bytes] | None:
        """What will be touched; None when that isn't known beforehand: all of a ``.git``."""
        return None if self.git else frozenset(self.plan.keys() | self._folders_taken())

    def touched(self) -> list[bytes]:
        return [*self.written, *self.removed, *self.folders]

    def result(self, before: int, after: int | None) -> PutBack:
        """What was done; the files of a repository are named by its folder only."""

        def files(paths: Iterable[bytes]) -> tuple[str, ...]:
            return tuple(sorted(shown(p) for p in paths if not in_git(p)))

        return PutBack(
            before=before,
            after=after,
            written=files([*self.written, *(p for p in self.folders if p in self.asked)]),
            removed=files(self.removed),
            not_done={shown(p): why for p, why in sorted(self.failed.items())},
            git=tuple(
                os.fsdecode(git[: -len(b"/.git")])
                for git in self.git
                if not any((p + b"/").startswith(git + b"/") for p in self.failed)
            ),
        )


__all__ = ["PutBack", "Putting"]
