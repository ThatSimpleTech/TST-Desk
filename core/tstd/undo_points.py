"""Taking points: the half of the undo store that looks at a project and books changes (TD-5585).

:class:`Points` opens a folder's index and pack, takes a look for each point,
and enters it. :mod:`tstd.undo_store` adds reading, putting back and freeing up.
"""

from __future__ import annotations

import contextlib
import errno
import os
import shutil
import sqlite3
import threading
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

from .logging import get_logger
from .undo_between import drop_between
from .undo_index import Index, NewerIndex
from .undo_look import Look
from .undo_pack import SMALL
from .undo_paths import below
from .undo_place import reach, split
from .undo_room import Held, Off, Room, key_of, real
from .undo_slow import Slowness
from .undo_who import Call, booking

log = get_logger(__name__)

#: The words of ``kind`` that say something about a call.
_BEGINS, _ENDS = "before", ("after", "job_end")
_GOES_ON, _TURN = "background", "turn"
PUT_BACK, PUT_BACK_DONE = "put_back", "put_back_done"

_FULL = "the disk is full"

#: What ends a point without ending the work.
FAILS = (OSError, sqlite3.Error, Off, NewerIndex)


class Points:
    """The open store of one folder, and the calls that run in it."""

    def __init__(self, room: Room, folder: bytes) -> None:
        self.room = room
        self.top = folder
        self.key = key_of(folder)
        self.lock = threading.RLock()
        self.watch = room.board.add(folder, folder)
        self._index: Index | None = None
        self._held: Held | None = None
        self._pack = ""
        self._cut_off: list[tuple[str, str]] = []
        self._why_off: str | None = None
        self._free = 0  # room on the disk before the last look
        self._too_little: int | None = None  # the same, before one that filled the disk
        self._slowness = Slowness()
        self._stop = threading.Event()

    @property
    def folder(self) -> Path:
        """The project's real path."""
        return Path(os.fsdecode(self.top))

    @property
    def slow(self) -> bool:
        """The last look at everything took too long, and none is taken for a command now."""
        return self._slowness.now

    # ── Opening and closing ──────────────────────────────────────────────

    def _open(self) -> tuple[Index, Held]:
        """The index and the pack, opened at first use. Under ``lock``."""
        if self._index is not None and self._held is not None:
            return self._index, self._held
        self.room.enter()
        self._pack = self.room.pack_for(self.key, self.top)
        held = self.room.hold(self._pack, self.key)
        try:
            index = self.room.index(self.key)
            try:
                if index.get("pack") != held.pack.id:
                    # New, or the pack was lost: nothing the index names is there.
                    index.forget_all()
                    index.note("pack", held.pack.id)
                    index.note("path", self.top.hex())
                held.pack.note_folder(self.key, self.top)
                self._take_up(index)
            except BaseException:
                index.close()
                raise
        except BaseException:
            self.room.let_go(self._pack, self.key)
            raise
        self._index, self._held = index, held
        self.room.board.add(self.top, self._pack.encode())
        return index, held

    def _take_up(self, index: Index) -> None:
        """Calls that were open when an engine ended.

        Nobody knows for how long they went on, nor what the person did since:
        nothing is theirs for certain. No word of their end will come, so they
        count for the time up to the next whole look and no longer.
        """
        with self.room.board.lock:
            for session, call_id, paths, running in index.open_calls():
                if self.watch.find(session, call_id) is None:
                    call = Call(session, call_id, paths, running, cut=True, top=self.top)
                    self.watch.since.append((call, False))
                    self._cut_off.append((session, call_id))

    def _let_go(self) -> None:
        index, self._index, held, self._held = self._index, None, self._held, None
        if index is not None:
            index.close(until=self.room.closes_until)
        if held is not None:
            self.room.let_go(self._pack, self.key)

    def close(self) -> None:
        """Let go of the files. A look under way ends without a point; a later one opens again."""
        self._stop.set()
        with self.lock:
            self._stop.clear()
            self._slowness = Slowness()
            self._let_go()

    def why_off(self) -> str | None:
        """Why the last point could not be taken, for a person; None when it was."""
        return self._why_off

    def _failed(self, error: Exception) -> str:
        """Nothing could be kept just now: from here to the next look nobody knows who did what."""
        self._why_off = why = _words(error)
        with self.room.board.lock:
            self.watch.gap = True
        log.warning("no undo point", extra={"extra_fields": {"why": why}})
        if why == _FULL:
            self._give_back()
        self._mend(error)
        return why

    def _give_back(self) -> None:
        """The disk is full: drop what the look has taken in so far, which no index names."""
        if self._too_little is None:
            self._too_little = self._free
        if self._held is not None:
            with contextlib.suppress(OSError, sqlite3.Error):
                self.room.tidy(self._held)

    def _check_room(self, kind: str) -> None:
        """Don't fill the disk for every command anew: once for each message is enough, or
        when there is clearly more room (a tenth) than at the look that failed."""
        self._free = shutil.disk_usage(self.room.folder).free
        if self._too_little is None:
            return
        if kind != _TURN and self._free < 1.1 * self._too_little:
            raise OSError(errno.ENOSPC, _FULL)

    def _mend(self, error: Exception) -> None:
        """Let go of a broken database: whoever opens it next checks it, and makes it anew."""
        if isinstance(error, sqlite3.DatabaseError) and not isinstance(
            error, sqlite3.OperationalError
        ):
            self.room.suspect(self.key, self._pack)
            self._let_go()

    # ── Points ───────────────────────────────────────────────────────────

    def point(
        self,
        session_id: str,
        seq: int,
        kind: str,
        call_id: str,
        paths: Sequence[str | os.PathLike[str]] | None = None,
        wrote: Mapping[str, bytes] | None = None,
    ) -> int | None:
        """Look at the project and keep what is new. The point's number, or None: ``why_off``.

        *paths* are for a file tool, which knows what it writes: only those are
        looked at then. Give them before and after it. *wrote* gives the
        :func:`~tstd.undo_pack.digest` of what it wrote into each, after it.

        In a folder that is ``slow`` a call without paths gets a point at which
        nothing was looked at: what it did is not covered.
        """
        arrived = time.time_ns()
        call = self._returned(session_id, call_id, kind, arrived)
        with self.lock:
            named = None if paths is None else below(self.top, paths)
            if kind == _BEGINS:
                call = Call(session_id, call_id, named, look_began=arrived, top=self.top)
            elif call is None and kind in (*_ENDS, _GOES_ON):
                call = Call(session_id, call_id, named, ended=arrived, cut=True, top=self.top)
                self._announce(call)
            try:
                number = self._look(
                    session_id, seq, kind, call_id, call, named, self._digests(wrote)
                )
                self._why_off = self._too_little = None
                if call is not None and kind == _BEGINS:
                    call.point = number
            except FAILS as e:
                number = None
                self._failed(e)
                if call is not None:
                    call.cut = True
            self._book(kind, call)
            return number

    def _digests(self, wrote: Mapping[str, bytes] | None) -> dict[bytes, bytes]:
        found = {}
        for path, digest in (wrote or {}).items():
            found.update(dict.fromkeys(below(self.top, [path]) or (), SMALL + digest))
        return found

    def _returned(self, session: str, call_id: str, kind: str, now: int) -> Call | None:
        """The call this point belongs to. When it returned is noted before any waiting."""
        if kind not in (*_ENDS, _GOES_ON):
            return None
        with self.room.board.lock:
            call = self.watch.find(session, call_id)
            if call is not None and kind in _ENDS:
                call.ended = now
            return call

    def _announce(self, call: Call, *, here: bool = True) -> None:
        """Tell this folder's watch, and those of the folders near it, that *call* begins."""
        with self.room.board.lock:
            if here:
                self.watch.begin(call)
            for watch, git_only in self.room.board.neighbours(self.top):
                watch.begin(call, git_only)

    def _over(self, call: Call) -> None:
        with self.room.board.lock:
            for watch, _ in [(self.watch, False), *self.room.board.neighbours(self.top)]:
                watch.end(call)

    def _book(self, kind: str, call: Call | None) -> None:
        """What the point means for the open calls, whether or not a look was possible."""
        if call is None:
            return
        if kind == _BEGINS:
            call.began = time.time_ns()
            self._announce(call)
            return
        if kind == _GOES_ON:
            with self.room.board.lock:
                call.running = True
            return
        self._over(call)

    def _look(
        self,
        session: str,
        seq: int,
        kind: str,
        call_id: str,
        call: Call | None,
        named: frozenset[bytes] | None,
        wrote: Mapping[bytes, bytes] | None = None,
    ) -> int:
        index, held = self._open()
        self._check_room(kind)
        if call is not None and kind != _BEGINS:
            named = self._paths_of(call, named)
        ended = call if kind in _ENDS and named is not None else None
        if kind == _TURN:
            self._slowness.turn_begins()
        was_slow = self.slow
        if named is None and was_slow:
            named = frozenset()
        sure = (ended, wrote) if ended is not None and wrote and not ended.cut else None
        between: set[int] = set()
        with held.gate.looking():
            began = time.time_ns()
            look = self._find(index, held, named, ended is not None, (session, seq))
            whole = look.left is not None
            putting_back = index.putting_back()
            with index.writing():
                point = index.add_point(session, seq, kind, call_id)
                with self.room.board.lock:
                    booked = [c for c, _ in self.watch.since]
                    changes = look.rows(
                        point,
                        lambda path: self.watch.suspects(path, ended),
                        lambda chat: index.by_hand_since(index.last_turn(chat), booking(())),
                        putting_back,
                        gap=self.watch.gap and ended is None,
                        unseen=ended is None and (was_slow or (whole and index.get("slow") == "")),
                        wrote=sure,
                    )
                index.enter(look.took, look.gone, look.left, changes)
                if sure is not None:
                    for path, obj in sure[1].items():
                        index.rebook(sure[0].point, path, obj, booking([sure[0]]))
                between = drop_between(index, held, point, changes)
                index.enter_lost(point, look.lost)
                if whole:
                    index.note("looked", "1")
                    self._note_slow(index, point)
                    index.note("dropped", str(held.git.dropped()))
                    for cut in self._cut_off:
                        index.close_call(*cut)
                if whole or kind == PUT_BACK_DONE:
                    index.put_back_ended()
                if kind == _BEGINS:
                    index.open_call(session, call_id, named)
                elif kind == _GOES_ON:
                    index.running_call(session, call_id)
                elif kind in _ENDS:
                    index.close_call(session, call_id)
            if whole:
                self._cut_off.clear()
                with self.room.board.lock:
                    if call is not None and kind in _ENDS:
                        self.watch.end(call)  # over before this look began
                    self.watch.looked(booked, began)
            elif ended is not None:
                with self.room.board.lock:
                    self.watch.seen(ended)
            if putting_back:
                self._sweep(look.halves)
        if between:
            self.room.drop_big(held, between)
        self.room.copier.add(held.big)
        return point

    def _note_slow(self, index: Index, point: int) -> None:
        """Whether commands are covered, for :meth:`UndoStore.not_covered`.

        Empty: they aren't. A number: they weren't up to that point.
        """
        if self.slow:
            index.note("slow", "")
        elif index.get("slow") == "":
            index.note("slow", str(point))

    def _find(
        self,
        index: Index,
        held: Held,
        named: frozenset[bytes] | None,
        after_a_tool: bool,
        turn: tuple[str, int],
    ) -> Look:
        """Look at the disk, and have every new content in the pack before the index names it."""
        look = Look(self.top, held, self._stop)
        first = index.get("looked") is None
        began = time.monotonic()
        try:
            if named is None or first:
                look.whole(
                    index.now(),
                    first,
                    index.left_out(),
                    self._not_into(),
                    index.get("dropped") != str(held.git.dropped()),
                )
                self._slowness.looked(turn, time.monotonic() - began - look.taking)
            else:
                look.named(named, index.now_at, {} if after_a_tool else index.left_out())
            held.pack.flush()
        except BaseException:
            held.pack.drop_waiting()
            raise
        return look

    def _paths_of(self, call: Call, named: frozenset[bytes] | None) -> frozenset[bytes] | None:
        """What a file tool that is ending may have changed: what it named before or names now."""
        if call.paths is None:
            return None
        if named is not None:
            call.paths |= named
        elif any(os.path.isdir(self.top + b"/" + path) for path in call.paths):
            # It made a folder of a path it named: everything has to be looked at.
            with self.room.board.lock:
                call.paths = None
        return call.paths

    def _not_into(self) -> frozenset[bytes]:
        """The app's data folder, which a project may hold: the home folder does."""
        return frozenset({os.path.normcase(real(self.room.data_dir))})

    def _sweep(self, halves: Sequence[bytes]) -> None:
        for path in halves:
            folder, name = split(path)
            with contextlib.suppress(OSError), reach(self.top, folder) as place:
                place.unlink(name)


def _words(error: Exception) -> str:
    full = isinstance(error, OSError) and error.errno in (errno.ENOSPC, errno.EDQUOT)
    if full or getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL:
        return _FULL
    if isinstance(error, NewerIndex):
        return "a newer TST Desk wrote the undo folder"
    if isinstance(error, OSError):
        return error.strerror or str(error)
    return str(error) or type(error).__name__


__all__ = ["FAILS", "PUT_BACK", "PUT_BACK_DONE", "Points"]
