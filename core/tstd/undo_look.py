"""One look at a project for the undo store: find what changed and take it in (TD-5585).

:class:`Look` compares the disk with the index, keeps each new content in the
pack, and says who may have made each change. It writes nothing to the index:
the store enters the whole look in one transaction, or none of it.
"""

from __future__ import annotations

import contextlib
import os
import stat
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field

from . import undo_big
from .undo_index import Known, Row, State
from .undo_pack import (
    BIG,
    FOLDER,
    LINK,
    NOT_KEPT,
    OBJECTS,
    SAMPLE_BYTES,
    SMALL,
    shrinks,
)
from .undo_place import WINDOWS, Place, look_at, reach, split
from .undo_room import Held, Off
from .undo_scan import (
    RACY_NS,
    UNSURE,
    Unreadable,
    Walk,
    changed_at,
    online_only,
    read_piece,
    read_whole,
    stamp_of,
)
from .undo_tools import hides, under
from .undo_who import Call, booking

#: The stamp of a folder. Its own times move with everything in it.
_FOLDER = "folder"

#: How often a path is looked at again that turned into something else meanwhile.
_TRIES = 3


class _Turned(Exception):
    """The path is not what it was a moment ago: a file for a link, or the other way round."""


@dataclass
class _Found:
    """One path that is not as it was."""

    path: bytes
    before: State | None
    after: State | None
    at: int | None  # when it changed, by the disk's clock


@dataclass
class Look:
    """What one look found. ``changes`` is empty when it was the first."""

    top: bytes
    held: Held
    stop: threading.Event
    took: list[tuple[bytes, Known]] = field(default_factory=list)
    gone: list[bytes] = field(default_factory=list)
    left: dict[bytes, str] | None = None  # None: only some paths were looked at
    lost: dict[bytes, str] = field(default_factory=dict)  # left out last time, and gone now
    halves: list[bytes] = field(default_factory=list)
    changes: list[_Found] = field(default_factory=list)
    taking: float = 0.0  # seconds spent on taking contents in, and not on looking
    _place: Place | None = None  # the folder that the path in hand lies in, when it is open

    # ── Finding ──────────────────────────────────────────────────────────

    def whole(
        self,
        now: dict[bytes, Known],
        first: bool,
        left_out: Mapping[bytes, str],
        not_into: frozenset[bytes],
        rebased: bool = False,
    ) -> None:
        """Look at everything. *now* is used up: what is left in it at the end is gone.

        *left_out* is what the last whole look did not go into. What comes to
        light there now (a folder that may be read again) is met for the first
        time, but was there before: that is no change. *rebased*: kept objects
        of git's were let go of, so what is missing now says nothing.
        """
        walk = Walk(self.top, not_into)
        for path, st in walk:
            old = now.pop(path, None)
            if old is not None and old.stamp and old.stamp == _stamp(st) and _mode(st) == old.mode:
                continue
            self._place = walk.place
            self._compare(path, old, st, first or (old is None and hides(left_out, path)))
        self._place = None
        began = time.monotonic()
        self._objects(walk, now, first or rebased)
        if first or rebased:  # all of them were taken in now
            self.taking += time.monotonic() - began
        for path, old in now.items():
            if not under(walk.left, path):
                self._compare(path, old, None, first)
                continue
            # A file tool may write in a folder that is left out, and a folder
            # may be left out from now on: those are looked at one by one.
            with contextlib.suppress(PermissionError):  # no way to tell: it stays as it was
                self._compare(path, old, look_at(self.top, path), first)
        self.left, self.halves = walk.left, walk.halves
        self.lost = {p: why for p, why in left_out.items() if self._is_gone(p)}

    def _is_gone(self, path: bytes) -> bool:
        assert self.left is not None
        with contextlib.suppress(PermissionError):
            return not under(self.left, path) and look_at(self.top, path) is None
        return False

    def _objects(self, walk: Walk, now: dict[bytes, Known], first: bool) -> None:
        """git's objects: each store of them stands in the index as one path, by its mark."""
        with self.held.git_lock:
            kept = self.held.git.stores_in(self.top)
            for objects in sorted({*walk.object_folders, *kept}):
                old = now.pop(objects, None)
                if objects not in walk.object_folders and under(walk.left, objects):
                    continue
                if objects not in walk.object_folders:
                    if old is not None:  # else a link stands there, or it went long ago
                        self._enter(objects, old, None, first, None)
                    continue
                try:
                    mark = self.held.git.keep(self.top, objects)
                except Unreadable as e:
                    mark = NOT_KEPT + f"{e.why} 0:".encode()
                if mark[:1] == NOT_KEPT:
                    walk.left[objects] = mark[1:].split(b" ")[0].decode()
                self._enter(objects, old, Known(_FOLDER, 0, mark), first, None)

    def named(
        self,
        paths: Iterable[bytes],
        known: Callable[[bytes], Known | None],
        left_out: Mapping[bytes, str],
    ) -> None:
        """Look at *paths* and the folders above them.

        *left_out* as in :meth:`whole`.
        """
        wanted = dict.fromkeys(paths)
        for path in list(wanted):
            cut = path.rfind(b"/")
            while cut > 0:
                wanted[path[:cut]] = None
                cut = path.rfind(b"/", 0, cut)
        for path in wanted:
            old = known(path)
            with contextlib.suppress(PermissionError):
                st = look_at(self.top, path)
                self._compare(path, old, st, old is None and hides(left_out, path))

    def _compare(
        self,
        path: bytes,
        old: Known | None,
        st: os.stat_result | None,
        first: bool,
    ) -> None:
        if self.stop.is_set():
            raise Off("the app is closing")
        began = time.monotonic()
        new = None if st is None else self._take(path, st)
        self.taking += time.monotonic() - began
        if new is not None and st is not None and old is not None and _only_shut(old, new, st):
            new = Known(UNSURE + _stamp(st), new.mode, old.obj)
        self._enter(path, old, new, first, st)

    def _enter(
        self,
        path: bytes,
        old: Known | None,
        new: Known | None,
        first: bool,
        st: os.stat_result | None,
    ) -> None:
        if new is None:
            if old is None:
                return
            self.gone.append(path)
        elif new == old:
            return
        else:
            self.took.append((path, new))
        before = State(old.obj, old.mode) if old else None
        after = State(new.obj, new.mode) if new else None
        if before != after and not first:
            at = changed_at(st) if st is not None and new is not None else self._gone_at(path)
            self.changes.append(_Found(path, before, after, at))

    def _gone_at(self, path: bytes) -> int | None:
        """When a file went: no later than its folder last changed."""
        cut = path.rfind(b"/")
        while cut > 0:
            st = look_at(self.top, path[:cut])
            if st is not None:
                return changed_at(st)
            cut = path.rfind(b"/", 0, cut)
        try:
            return changed_at(os.lstat(self.top))
        except OSError:
            return None

    # ── Taking in ────────────────────────────────────────────────────────

    def _take(self, path: bytes, st: os.stat_result) -> Known | None:
        """Keep what lies at *path*; None for nothing, or for what is no file (a socket)."""
        if stat.S_ISDIR(st.st_mode):
            return Known(_FOLDER, _mode(st), FOLDER)
        folder, name = split(path)
        try:
            if not path:  # the project's folder itself was replaced: nothing of it is read
                return Known(_stamp(st), 0, LINK) if stat.S_ISLNK(st.st_mode) else None
            if self._place is not None:
                return self._take_from(self._place, name, st)
            with reach(self.top, folder) as opened:
                return self._take_from(opened, name, st)
        except (FileNotFoundError, NotADirectoryError):
            return None

    def _take_from(self, place: Place, name: bytes, st: os.stat_result) -> Known | None:
        for _ in range(_TRIES):
            try:
                return self._take_once(place, name, st)
            except _Turned:
                now = place.lstat(name)
                if now is None:
                    return None
                st = now
                if stat.S_ISDIR(st.st_mode):  # the next look goes into it
                    return Known(_FOLDER, _mode(st), FOLDER)
        return _not_kept("changing", st)

    def _take_once(self, place: Place, name: bytes, st: os.stat_result) -> Known | None:
        mode = _mode(st)
        if stat.S_ISLNK(st.st_mode):
            try:
                return Known(_stamp(st), mode, LINK + place.readlink(name))
            except FileNotFoundError:
                raise
            except OSError as e:
                raise _Turned from e
        if not stat.S_ISREG(st.st_mode):
            return None
        try:
            if online_only(st):
                raise Unreadable("online")
            if st.st_size < undo_big.BIG_BYTES and not self._as_big(place, name, st):
                data, now, sure = read_whole(place.at(name), undo_big.BIG_BYTES, place.fd)
                if len(data) < undo_big.BIG_BYTES:
                    stamp = _stamp(now) if sure else UNSURE + _stamp(now)
                    return Known(stamp, mode, self.held.pack.keep(data))
                st = place.lstat(name) or st
            full = place.path(name)
            return Known(_stamp(st), mode, self.held.big.keep(full, st, self.stop.is_set))
        except Unreadable as e:
            now_there = place.lstat(name)
            if now_there is not None and not stat.S_ISREG(now_there.st_mode):
                raise _Turned from e
            return _not_kept(e.why, st)

    @staticmethod
    def _as_big(place: Place, name: bytes, st: os.stat_result) -> bool:
        """Whether a file that isn't big goes the big ones' way: packing takes nothing off it."""
        if st.st_size < undo_big.PLAIN_BYTES:
            return False
        return not shrinks(read_piece(place.at(name), st.st_size // 2, SAMPLE_BYTES, place.fd))

    # ── Booking ──────────────────────────────────────────────────────────

    def rows(
        self,
        point: int,
        suspects: Callable[[bytes], list[Call]],
        typed: Callable[[str], set[bytes]],
        putting_back: dict[bytes, tuple[State | None, str]],
        gap: bool,
        unseen: bool = False,
        wrote: tuple[Call, Mapping[bytes, bytes]] | None = None,
    ) -> list[Row]:
        """The changes with those who may have made them (see :mod:`tstd.undo_who`).

        *typed* gives the paths that the person changed since a chat's last
        message; *putting_back* what a putting back that has just ended, or
        that a kill cut off, wanted; *gap* says that some time went by of which
        nobody knows anything, and *unseen* that calls ran in it which no look
        stood beside. *wrote* is a file tool with what it says it wrote.
        """
        # A disk elsewhere may have a clock of its own. One that is ahead
        # shows itself here, and then says nothing about when a call ended.
        ahead = any(f.at is not None and f.at > time.time_ns() for f in self.changes)
        by_hand: dict[str, set[bytes]] = {}
        putting = next((chat for _, chat in putting_back.values()), None)
        found = []
        for change in self.changes:
            wanted = putting_back.get(change.path)
            if putting is not None and (
                _folder(change) or (wanted is not None and _as_wanted(wanted[0], change.after))
            ):
                calls, doubt = [Call(putting, "")], False
            elif wrote is not None and _holds(change.after, wrote[1].get(change.path)):
                calls, doubt = [wrote[0]], False
            else:
                calls = suspects(change.path)
                doubt = gap or (not ahead and _outside(change.at, calls))
                if not doubt and calls and all(c.paths is None for c in calls):
                    chat = calls[0].session
                    if chat not in by_hand:
                        by_hand[chat] = typed(chat)
                    doubt = change.path in by_hand[chat]
            booked = booking(calls, doubt, unseen)
            found.append(Row(point, change.path, change.before, change.after, booked))
        return found


def _not_kept(why: str, st: os.stat_result) -> Known:
    """What stands for a file that is there and can't be kept.

    The size and time stand with it, so that a change still shows. Without a
    stamp the next look tries to read it again.
    """
    return Known("", _mode(st), NOT_KEPT + f"{why} {st.st_size}:{st.st_mtime_ns}".encode())


def _only_shut(old: Known, new: Known, st: os.stat_result) -> bool:
    """Whether a command only took away the right to read a file: then it holds what it held.

    Nothing but the change time has moved.
    """
    if WINDOWS or not new.obj.startswith(NOT_KEPT + b"read") or old.obj[:1] not in (SMALL, BIG):
        return False
    was, now = (stamp.removeprefix(UNSURE).split(":") for stamp in (old.stamp, _stamp(st)))
    return was[:2] + was[3:] == now[:2] + now[3:]


def _as_wanted(wanted: State | None, now: State | None) -> bool:
    """git's objects are as wanted when those that were gone are there: more do no harm."""
    if wanted is None or now is None:
        return wanted is now
    return wanted == now or wanted.obj[:1] == now.obj[:1] == OBJECTS


def _holds(now: State | None, obj: bytes | None) -> bool:
    return now is not None and obj is not None and now.obj == obj


def _folder(change: _Found) -> bool:
    """A folder that came or went: a putting back makes and removes them as it goes."""
    states = [s for s in (change.before, change.after) if s is not None]
    return all(s.obj == FOLDER for s in states)


def _outside(at: int | None, calls: list[Call]) -> bool:
    """Whether a change was made when none of *calls* ran, though one of them began since.

    A time before the look that came before the call can't be right: that look
    would have seen the change. Such a clock is not believed. And the disk's
    clock may be a tick behind, so the last moment before a call isn't told
    from its first.
    """
    if at is None or not calls or any(c.running for c in calls):
        return False
    if all(c.ended is not None for c in calls) and at > max(c.ended or 0 for c in calls):
        return True
    return min(c.look_began for c in calls) <= at < min(c.began for c in calls) - RACY_NS


def _stamp(st: os.stat_result) -> str:
    return _FOLDER if stat.S_ISDIR(st.st_mode) else stamp_of(st)


def _mode(st: os.stat_result) -> int:
    """A file's rights. Windows has none of these but "read only", and reports the rest."""
    return stat.S_IMODE(st.st_mode) & (stat.S_IWRITE if WINDOWS else 0o7777)


__all__ = ["Look"]
