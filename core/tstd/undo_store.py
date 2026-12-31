"""Undo for a whole project: the state of its files before and after each call (TD-5585).

The file tools' writes are on the session branch already (TD-705). What a
command, an outside tool or a background program changes is not, nor anything
in a folder without git. Here every such call gets a *point* before and after
it. A point is a look at the project's folder that keeps each new content, so
that each file can be read, or put back, as it was at any point.

- ``point(…)`` takes one. ``kind`` says what it is for: ``before`` and
  ``after`` a call; ``background`` when a call returned and its program goes
  on, ``job_end`` when that ended; ``turn`` for a person's message. Any other
  word is a mark without a call.
- ``changed(a, b)`` lists what differs between two points, and who did it, as
  the chat of point *a* sees it (:mod:`tstd.undo_who`).
- ``read(point, path)`` gives a file as it was, ``put_back(…)`` puts it back.
- ``size()`` and ``free_up()`` are for Settings; :mod:`tstd.undo_upkeep` has
  the same for all projects, and lets points older than :data:`KEEP_DAYS` go.

**One store for each folder**, shared by all its chats; get it with
:meth:`UndoStore.for_project`. Every method blocks and is safe from several
threads: call it through :func:`tstd.data_writes.write_off_loop`.

**It never stops the work.** When nothing can be kept (a full disk, a broken
index) ``point`` gives None, ``why_off()`` says why, and what the call changed
is booked to nobody for certain once looks work again.

**Killed at any moment**, the store is as it was after the last whole look. A
call that was open then stands in the index, and so does a putting back.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import sqlite3
import threading
import time
from collections.abc import Collection, Iterator, Mapping, Sequence
from pathlib import Path

from .undo_held import Outcome, Whose, held_for_others
from .undo_pack import LINK
from .undo_paths import names, shown
from .undo_points import FAILS, PUT_BACK, PUT_BACK_DONE, Points
from .undo_put_back import PutBack, Putting
from .undo_room import Off, Room, real
from .undo_steps import Step
from .undo_tools import said
from .undo_view import Change, GitState, Kept, PointGone, View
from .undo_who import Call

#: Points older than this go (:func:`tstd.undo_upkeep.expire`).
KEEP_DAYS = 30

_rooms: dict[Path, Room] = {}
_stores: dict[tuple[Path, bytes], UndoStore] = {}
_shared = threading.Lock()


class CannotPutBack(RuntimeError):
    """Nothing was put back: the files as they are now could not be kept first."""


class UndoStore(Points):
    """Undo for one folder. See the module's text."""

    @classmethod
    def for_project(cls, data_dir: Path, path: Path, *, as_is: bool = False) -> UndoStore:
        """The one store of the folder *path*. Nothing is written before its first point.

        It stays the store of *path* when a command puts a link there: what lay
        in the folder can come back, and what the link leads to isn't the project.
        With *as_is* the *path* is the real one, found out earlier: a link that
        lies there now is such a one.
        """
        home = Path(os.path.realpath(data_dir))
        folder = os.path.abspath(os.fsencode(path)) if as_is else real(path)
        with _shared:
            store = _stores.get((home, os.path.abspath(os.fsencode(path))))
            store = store or _stores.get((home, folder))
            if store is None:
                room = _rooms.setdefault(home, Room(home))
                store = _stores[(home, folder)] = cls(room, folder)
            return store

    # ── Reading, and putting back ────────────────────────────────────────

    @contextlib.contextmanager
    def _view(self) -> Iterator[View]:
        with self.lock:
            if self._index is None and not self.room.has_index(self.key):
                raise PointGone("nothing is kept for this folder")  # and nothing is made now
            try:
                index, held = self._open()
                with held.gate.looking():
                    yield View(index, held)
            except FAILS as e:
                raise PointGone(self._failed(e)) from e

    def first_point(self, session_id: str, since_seq: int) -> int | None:
        """The chat's first point at or after *since_seq*: how things were before that turn."""
        try:
            with self._view() as view:
                return view.index.first_point(session_id, since_seq)
        except PointGone:
            return None

    def turn_point(self, session_id: str, seq: int) -> int | None:
        """The point of the message with the number *seq* in the chat's log, if it has one."""
        try:
            with self._view() as view:
                return view.index.turn_point(session_id, seq)
        except PointGone:
            return None

    def before_calls(self, session_id: str, calls: Collection[str]) -> int | None:
        """How things were before the first of these calls of the chat's that has points."""
        try:
            with self._view() as view:
                return view.index.before_calls(session_id, calls)
        except PointGone:
            return None

    def changed(self, a: int, b: int, *, undone: bool = False) -> list[Change]:
        """The files that differ between point *a* and the later point *b*, by path.

        *undone*: and those that don't, but which somebody else had changed in
        between, or made, until the chat took that away again.
        """
        with self._view() as view:
            return view.changed(a, b, undone=undone)

    def held_for_others(self, a: int, b: int, plan: Sequence[Outcome]) -> dict[str, Whose]:
        """The files of *plan* with which something of others would go (:mod:`tstd.undo_held`)."""
        with self._view() as view:
            return held_for_others(view, a, b, plan)

    def read(self, point: int, path: str, *, before: bool = False) -> bytes | None:
        """The file as it was at *point*, or just *before* its look; None when none was
        there or it is lost.

        :meth:`look` tells the two apart, and says how big it is.
        """
        with self._view() as view:
            return view.read(point, path, before=before)

    def lay_out(self, point: int, path: str, target: Path) -> bool:
        """Write the file as it was at *point* to *target*, where nothing is yet, as a file of
        its own: what is done to it changes nothing here. False when it is lost."""
        with self._view() as view:
            return view.lay_out(point, path, target)

    def look(self, point: int, path: str, *, before: bool = False) -> Kept | None:
        """What was at *path* at *point*, or just *before* its look; None when nothing was."""
        with self._view() as view:
            return view.look(point, path, before=before)

    def steps(self, a: int, b: int, path: str) -> list[Step]:
        """Each change of one file between two points, oldest first."""
        with self._view() as view:
            return view.steps(a, b, path)

    def git_states(self, a: int, b: int) -> list[GitState]:
        """The repositories in the project whose ``.git`` differs between two points."""
        with self._view() as view:
            return view.git_states(a, b)

    def not_covered(self, since: int | None = None) -> dict[str, str]:
        """What the looks left out, and why: as things are now, and what is gone meanwhile.

        ``tool``: a tool makes it again; ``own``: the app's data; ``read``: it
        can't be read; ``room``: a history that could not be kept; ``link``: the
        project's own folder was replaced by one (it is "." here); ``slow``: the
        project (".") takes too long to look through, so nothing is known of
        what commands did. What is gone, and what commands did while the
        project was too slow, is named as long as there is a point from before,
        or for *since* that point only.
        """
        with self._view() as view:
            left = {**view.index.lost(since), **view.index.left_out()}
            top = view.index.now_at(b"")
            slow = view.index.get("slow")
            if self.slow or slow == "" or (slow is not None and int(slow) > (since or 0)):
                left[b""] = "slow"
            if top is not None and top.obj[:1] == LINK:
                left[b""] = "link"
            return {shown(path): said(why) for path, why in left.items()}

    def put_back(
        self,
        session_id: str,
        seq: int,
        to: int,
        paths: Sequence[str],
        *,
        merged: Mapping[str, bytes] | None = None,
        before: Mapping[str, int] | None = None,
        git: Sequence[str] = (),
        seen: int | None = None,
    ) -> PutBack:
        """Make *paths* what they were at point *to* (:mod:`tstd.undo_put_back`).

        *merged* gives files a content of its own instead: the person's words
        without the agent's. *before* gives them what they were just before the
        look of a later point. *git* names the folders whose whole ``.git`` goes
        back too, "" for the project's own. *seen* is the point that whoever
        chose the paths knew: what changed since then stays.
        """
        wanted = names(paths)
        texts = dict(zip(names(list(merged or {})), (merged or {}).values(), strict=True))
        later = dict(zip(names(list(before or {})), (before or {}).values(), strict=True))
        folders = [os.fsencode(folder) for folder in git]
        with self.lock:
            now = self._put_back_begins(session_id, seq, frozenset([*wanted, *texts, *later]))
            if now is None:
                raise CannotPutBack(self._why_off or "")
            try:
                index, held = self._open()
                with held.gate.looking():
                    view = View(index, held)
                    view.chat_of(to)
                    putting = Putting(self.top, view, session_id, to, seen)
                    putting.ask(wanted, texts, later)
                    putting.ask_git(folders)
                    with self._told(session_id, putting):
                        putting.run()
            except FAILS as e:
                raise CannotPutBack(self._failed(e)) from e
            # git's objects are looked at as a whole only.
            named = None if putting.git else frozenset(putting.touched())
            return putting.result(now, self._after_putting_back(session_id, seq, named))

    def _put_back_begins(self, session: str, seq: int, wanted: frozenset[bytes]) -> int | None:
        if not self.slow:
            return self.point(session, seq, PUT_BACK, "")
        try:
            return self._look(session, seq, PUT_BACK, "", None, wanted)
        except FAILS as e:
            self._failed(e)
            return None

    @contextlib.contextmanager
    def _told(self, session: str, putting: Putting) -> Iterator[None]:
        """The folders near this one know meanwhile that *putting* is at work there."""
        now = time.time_ns()
        call = Call(session, "", putting.named(), look_began=now, began=now, top=self.top)
        self._announce(call, here=False)
        try:
            yield
        finally:
            call.ended = time.time_ns()
            self._over(call)

    def _after_putting_back(
        self, session: str, seq: int, named: frozenset[bytes] | None
    ) -> int | None:
        try:
            return self._look(session, seq, PUT_BACK_DONE, "", None, named)
        except FAILS as e:  # what was put back stands in the index: the next look knows it
            self._failed(e)
            return None

    # ── Room on the disk ─────────────────────────────────────────────────

    def size(self) -> int:
        """Bytes on the disk that go when this project's undo is emptied.

        What a file and its link share isn't counted. Copies of one repository
        share a pack, and each counts it whole.
        """
        with contextlib.suppress(PointGone), self._view() as view:
            return view.index.held() + view.held.pack.held()
        return 0

    def free_up(self, older_than_days: float = 0) -> int:
        """Forget the points older than that, by default all. How many bytes it gave back."""
        with self.lock:
            idle = self._index is None
            if idle and not self.room.has_index(self.key):
                return 0
            try:
                return self._free_up(older_than_days)
            except FAILS as e:
                self._failed(e)
                return 0
            finally:
                if idle:
                    self._let_go()

    def _free_up(self, older_than_days: float) -> int:
        index, held = self._open()
        before = index.held() + held.pack.held()
        if older_than_days > 0:
            if not index.forget_before(time.time() - older_than_days * 86_400):
                return 0
        else:
            index.forget_all()
        self.room.tidy(held, thorough=older_than_days <= 0)
        with contextlib.suppress(sqlite3.Error):  # it needs room itself; the rest is done
            index.shrink()
            held.pack.shrink()
        return max(0, before - index.held() - held.pack.held())

    def is_empty(self) -> bool:
        """Whether no point is kept. False when that can't be read."""
        try:
            with self._view() as view:
                return not view.index.has_points()
        except PointGone:
            return False

    def forget(self) -> None:
        """Delete all that is kept for this folder: its last chat was deleted."""
        with self.lock:
            if self._index is None and not self.room.has_index(self.key):
                return
            try:
                self.room.enter()
            except (OSError, Off) as e:  # another engine's: it is in use there
                self._failed(e)
                return
            self.free_up()
            self._let_go()
            pack = self.room.pack_for(self.key, self.top)
            shutil.rmtree(self.room.index_folder(self.key), ignore_errors=True)
            self.room.remove_unused(pack)


def stores_of(data_dir: Path) -> list[UndoStore]:
    """A store for each folder that has one in *data_dir*, for :mod:`tstd.undo_upkeep`."""
    home = Path(os.path.realpath(data_dir))
    with _shared:
        room = _rooms.setdefault(home, Room(home))
    try:
        room.enter()
    except (OSError, Off):
        return []
    return [UndoStore.for_project(home, Path(os.fsdecode(f))) for f in room.known_folders()]


def close_all(data_dir: Path, *, until: float | None = None) -> None:
    """Let go of every store of a data folder: the engine ends. After *until* SQLite's logs
    stay beside the databases (``sqlite_close.py``)."""
    home = Path(os.path.realpath(data_dir))
    with _shared:
        stores = [_stores.pop(key) for key in list(_stores) if key[0] == home]
        room = _rooms.pop(home, None)
    if room is not None:
        room.closes_until = until
    for store in stores:
        store.close()
    if room is not None:
        room.close()


__all__ = [
    "KEEP_DAYS",
    "CannotPutBack",
    "Change",
    "GitState",
    "Kept",
    "PointGone",
    "PutBack",
    "Step",
    "UndoStore",
    "close_all",
    "stores_of",
]
