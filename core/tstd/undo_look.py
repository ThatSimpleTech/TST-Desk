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
from .undo_pack import FOLDER, LINK, NOT_KEPT
from .undo_room import Held, Off
from .undo_scan import (
    RACY_NS,
    UNSURE,
    WINDOWS,
    Unreadable,
    Walk,
    changed_at,
    hides,
    look_at,
    online_only,
    read_whole,
    stamp_of,
)
from .undo_who import Call, booking

#: The stamp of a folder. Its own times move with everything in it.
_FOLDER = "folder"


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
    halves: list[bytes] = field(default_factory=list)
    changes: list[_Found] = field(default_factory=list)

    # ── Finding ──────────────────────────────────────────────────────────

    def whole(
        self,
        now: dict[bytes, Known],
        first: bool,
        left_out: Mapping[bytes, str],
        not_into: frozenset[bytes],
    ) -> None:
        """Look at everything. *now* is used up: what is left in it at the end is gone.

        *left_out* is what the last whole look did not go into. What comes to
        light there now (a folder that may be read again) is met for the first
        time, but was there before: that is no change.
        """
        walk = Walk(self.top, not_into)
        for path, st in walk:
            old = now.pop(path, None)
            if old is not None and old.stamp and old.stamp == _stamp(st) and _mode(st) == old.mode:
                continue
            self._compare(path, old, st, first or (old is None and hides(left_out, path)))
        for path, old in now.items():
            if not hides(walk.left, path):
                self._compare(path, old, None, first)
                continue
            # A file tool may write in a folder that is left out, and a folder
            # may be left out from now on: those are looked at one by one.
            with contextlib.suppress(PermissionError):  # no way to tell: it stays as it was
                self._compare(path, old, look_at(self.top, path), first)
        for objects in walk.object_folders:
            with self.held.git_lock:
                try:
                    self.held.git.keep(self.top + b"/" + objects)
                except Unreadable as e:
                    walk.left[objects] = e.why
        self.left, self.halves = walk.left, walk.halves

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
        self, path: bytes, old: Known | None, st: os.stat_result | None, first: bool
    ) -> None:
        if self.stop.is_set():
            raise Off("the app is closing")
        new = None if st is None else self._take(path, st)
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
        mode = _mode(st)
        if stat.S_ISDIR(st.st_mode):
            return Known(_FOLDER, mode, FOLDER)
        full = self.top + b"/" + path
        try:
            if stat.S_ISLNK(st.st_mode):
                return Known(_stamp(st), mode, LINK + os.readlink(full))
            if not stat.S_ISREG(st.st_mode):
                return None
            if online_only(st):
                raise Unreadable("online")
            if st.st_size < undo_big.BIG_BYTES:
                data, now, sure = read_whole(full, undo_big.BIG_BYTES)
                if len(data) < undo_big.BIG_BYTES:
                    stamp = _stamp(now) if sure else UNSURE + _stamp(now)
                    return Known(stamp, mode, self.held.pack.keep(data))
                st = os.lstat(full)
            return Known(_stamp(st), mode, self.held.big.keep(full, st, self.stop.is_set))
        except FileNotFoundError:
            return None
        except Unreadable as e:
            # The size and time stand with it, so that a change still shows.
            # Without a stamp the next look tries to read it again.
            obj = NOT_KEPT + f"{e.why} {st.st_size}:{st.st_mtime_ns}".encode()
            return Known("", mode, obj)

    # ── Booking ──────────────────────────────────────────────────────────

    def rows(
        self,
        point: int,
        suspects: Callable[[bytes], list[Call]],
        typed: Callable[[str], set[bytes]],
        putting_back: dict[bytes, tuple[State | None, str]],
        gap: bool,
    ) -> list[Row]:
        """The changes with those who may have made them (see :mod:`tstd.undo_who`).

        *typed* gives the paths that the person changed since a chat's last
        message; *putting_back* what a putting back that has just ended, or
        that a kill cut off, wanted; *gap* says that some time went by of which
        nobody knows anything.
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
                _folder(change) or (wanted is not None and wanted[0] == change.after)
            ):
                calls, doubt = [Call(putting, "")], False
            else:
                calls = suspects(change.path)
                doubt = gap or (not ahead and _outside(change.at, calls))
                if not doubt and calls and calls[0].paths is None:
                    chat = calls[0].session
                    if chat not in by_hand:
                        by_hand[chat] = typed(chat)
                    doubt = change.path in by_hand[chat]
            found.append(
                Row(point, change.path, change.before, change.after, booking(calls, doubt))
            )
        return found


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
    if at is None or not calls or any(c.running or c.paths is not None for c in calls):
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
