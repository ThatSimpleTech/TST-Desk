"""Putting files back on the disk, for the undo store (TD-5585).

A file is written beside its place under a name of its own and then renamed
over it, so a kill leaves the old file or the new one, never half of one. The
folder it lies in is held open meanwhile, and the way there never leads through
a link (:mod:`tstd.undo_place`): a command may have put a link where a folder
was, and what lies behind it is not the project's.

Nothing that isn't meant is taken away: a folder goes only when it is empty,
and a file that changed since it was last looked at stays (:class:`Changed`).
That holds up to the moment itself: what lay there is moved aside, not written
over, and goes a moment later, when it still is what the last look had found.
"""

from __future__ import annotations

import contextlib
import errno
import os
import secrets
import stat
import time
from collections import deque
from collections.abc import Callable
from functools import partial
from typing import NamedTuple

from .undo_place import WINDOWS, Place, look_at, reach, split
from .undo_scan import HALF, UNSURE, stamp_of
from .undo_swap import move_where_nothing_is, swap

#: Writes a content to a path where nothing is yet; says whether it could.
Fill = Callable[[bytes], bool]


class InTheWay(OSError):
    """A folder that isn't empty, or a file or link where a folder must be."""


class Changed(Exception):
    """The file is not as the last look found it."""


def still(stamp: str, st: os.stat_result) -> bool:
    """The change time is left out: a second name for the file, made or dropped, moves it."""
    was, now = stamp.removeprefix(UNSURE).split(":"), stamp_of(st).split(":")
    return was[:2] == now[:2] and was[3:] == now[3:]


def check_still(place: Place, name: bytes, stamp: str | None) -> os.stat_result | None:
    """What lies at *name*; Changed when it isn't the file with *stamp* (None: nothing)."""
    st = place.lstat(name)
    if st is None:
        if stamp is not None:
            raise Changed
        return None
    if stat.S_ISDIR(st.st_mode):
        return st
    if stamp is None or (stamp and not still(stamp, st)):
        raise Changed
    return st


def _is_known(stamp: str | None, st: os.stat_result | None) -> bool:
    """Whether this is what the last look had found; an empty stamp stands for no telling."""
    return st is None or (stamp is not None and (not stamp or still(stamp, st)))


def put_in(place: Place, name: bytes, half: bytes, stamp: str | None) -> bool:
    """Give *half* the name *name*, unless somebody saved a file there since the check.
    Whether *half* is now the name of what lay there."""
    try:
        if stamp is None:
            if not move_where_nothing_is(place.fd, half, place.fd, name):
                place.replace(name, half)
            return False
        ours = place.lstat(half)
        if not swap(place.fd, name, half):  # not on this disk: the check just before counts
            place.replace(name, half)
            return False
    except (FileExistsError, FileNotFoundError):
        raise Changed from None
    if not _is_known(stamp, place.lstat(half)):
        _swap_back(place, name, half, ours)
        raise Changed
    return True


def _same_file(ours: os.stat_result, now: os.stat_result) -> bool:
    """Whether *now* is still the exact file *ours*, neither replaced nor written into."""
    return (
        now.st_dev == ours.st_dev
        and now.st_ino == ours.st_ino
        and now.st_mtime_ns == ours.st_mtime_ns
        and now.st_size == ours.st_size
    )


def _swap_back(place: Place, name: bytes, half: bytes, ours: os.stat_result | None) -> None:
    """What *half* names lies at *name* again; *ours* is the file we put at *name*."""
    try:
        if ours is not None:
            now = place.lstat(name)
            if now is not None and not _same_file(ours, now):
                return  # a newer save is already at *name*: keep it untouched
        swap(place.fd, name, half)
        back = place.lstat(half)
        if ours is not None and back is not None and not _same_file(ours, back):
            swap(place.fd, name, half)  # saved once more meanwhile: that one stays
    except FileNotFoundError:
        place.replace(name, half)


def _put_again(frm: Place, aside: bytes, place: Place, name: bytes) -> None:
    """What was moved aside has its name again, unless a newer one has it."""
    try:
        if not move_where_nothing_is(frm.fd, aside, place.fd, name):
            frm.move(aside, place, name)
    except FileExistsError:  # saved once more meanwhile: that one stays
        frm.unlink(aside)


def take_out(place: Place, name: bytes, stamp: str | None, into: Place) -> bytes | None:
    """Move the file at *name* aside, to a new name in the folder *into*, unless somebody
    saved another one there since the check. That name; None when nothing was there."""
    aside = HALF + secrets.token_hex(6).encode()
    try:
        place.move(name, into, aside)
    except FileNotFoundError:
        return None
    if not _is_known(stamp, into.lstat(aside)):
        _put_again(into, aside, place, name)
        raise Changed
    return aside


class _Old(NamedTuple):
    """A file that was there, moved aside until nobody can be writing into it any more."""

    path: bytes
    aside: bytes  # its path until then
    stamp: str
    #: Whether another one has its name now.
    replaced: bool
    size: int
    at: float
    #: The stat of the file *put* installed at *path* (None when removed, not replaced).
    ours: os.stat_result | None = None


#: A program that had just opened the file may write into it for a moment longer.
_MOMENT = 0.005
_MOST_OLD, _MOST_BYTES = 64, 64 << 20


class Hands:
    """One putting back's way to the project's folders.

    A folder that forbids what has to be done in it is opened up on the way,
    and :meth:`done` gives it its rights back. *mode_of* says which rights a
    folder has that must be made anew, or None.
    """

    def __init__(self, top: bytes, mode_of: Callable[[bytes], int | None]) -> None:
        self.top = top
        self.mode_of = mode_of
        self._opened: dict[bytes, int] = {}
        self._old: deque[_Old] = deque()
        self._late: list[bytes] = []

    def _open_up(self, rel: bytes, st: os.stat_result, set_mode: Callable[[int], None]) -> None:
        mode = stat.S_IMODE(st.st_mode)
        if WINDOWS or mode & stat.S_IRWXU == stat.S_IRWXU:
            return
        with contextlib.suppress(OSError):  # not ours: what comes next says so
            set_mode(mode | stat.S_IRWXU)
            self._opened.setdefault(rel, mode)

    def folder(self, path: bytes, *, make: bool = False) -> Place:
        """The folder at *path*, open. *make* it, and those above it, if it isn't there."""
        here, rel = reach(self.top), b""
        self._open_up(b"", here.stat(), here.set_own_mode)
        for part in path.split(b"/") if path else ():
            rel = rel + b"/" + part if rel else part
            with here:
                st = here.lstat(part)
                if st is None and make:
                    here.mkdir(part)
                    mode = self.mode_of(rel)
                    if mode is not None and not WINDOWS:
                        here.set_mode(part, mode | stat.S_IRWXU)
                elif st is not None and not stat.S_ISDIR(st.st_mode):
                    raise InTheWay(f"{os.fsdecode(rel)} is not a folder")
                elif st is not None:
                    self._open_up(rel, st, partial(here.set_mode, part))
                deeper = here.folder(part)
            here = deeper
        return here

    def _hold(
        self,
        path: bytes,
        aside: bytes,
        stamp: str,
        replaced: bool,
        ours: os.stat_result | None = None,
    ) -> None:
        """Let go of what lay at *path* only in a moment: see :meth:`look_again`."""
        st = look_at(self.top, aside)
        if st is None:
            return
        at = time.monotonic()
        self._old.append(_Old(path, aside, stamp, replaced, st.st_size, at, ours))
        while len(self._old) > _MOST_OLD or sum(o.size for o in self._old) > _MOST_BYTES:
            self._let_go(self._old.popleft())

    def look_again(self) -> list[bytes]:
        """Delete what was moved aside. What somebody was still writing into has its name
        again; those are returned."""
        if self._old and (left := self._old[-1].at + _MOMENT - time.monotonic()) > 0:
            time.sleep(left)
        while self._old:
            self._let_go(self._old.popleft())
        late, self._late = self._late, []
        return late

    def _let_go(self, old: _Old) -> None:
        (folder, name), (aside_in, aside) = split(old.path), split(old.aside)
        with contextlib.suppress(OSError), self.folder(aside_in) as held:
            if _is_known(old.stamp, held.lstat(aside)):
                held.unlink(aside)
                return
            self._late.append(old.path)
            if old.replaced:
                _swap_back(held, name, aside, old.ours)
                held.unlink(aside)
                return
            with self.folder(folder, make=True) as place:
                _put_again(held, aside, place, name)

    def done(self) -> None:
        """Shut again what was opened up, the deepest first."""
        for path, mode in sorted(self._opened.items(), reverse=True):
            with contextlib.suppress(OSError):
                self.set_rights(path, mode)
        self._opened.clear()

    # ── One path at a time ───────────────────────────────────────────────

    def remove(self, path: bytes, stamp: str | None) -> None:
        """Take the file or link at *path* away, if it still is the one with *stamp*.

        An empty stamp stands for a file that could not be read: it has none.
        """
        folder, name = split(path)
        try:
            place = self.folder(folder)
        except (FileNotFoundError, InTheWay):  # and the file with it
            if stamp is None:
                return
            raise Changed from None
        with place:
            st = check_still(place, name, stamp)
            if st is None:
                return
            if stat.S_ISDIR(st.st_mode):
                raise InTheWay("a folder is in the way")
            if WINDOWS and not st.st_mode & stat.S_IWRITE:  # Windows keeps a read-only file
                place.set_mode(name, stat.S_IWRITE)
            with self.folder(b"") as top:
                try:
                    aside = take_out(place, name, stamp, top)
                except OSError as e:
                    if e.errno != errno.EXDEV:
                        raise
                    aside = take_out(place, name, stamp, place)  # another disk
                    if aside is not None:
                        place.unlink(aside)
                    return
                if aside is not None:
                    self._hold(path, aside, stamp or "", False)

    def remove_folder(self, path: bytes) -> bool:
        """Take the folder at *path* away if it is empty."""
        folder, name = split(path)
        try:
            with self.folder(folder) as place:
                place.rmdir(name)
        except OSError:
            return False
        self._opened.pop(path, None)
        return True

    def remove_tree(self, path: bytes) -> None:
        """Take the folder at *path* away with all in it: only for what is kept elsewhere."""
        folder, name = split(path)
        with self.folder(folder) as place:
            st = place.lstat(name)
            if st is not None and stat.S_ISDIR(st.st_mode):
                place.rmtree(name)

    def set_mode(self, path: bytes, stamp: str, mode: int) -> None:
        """Give a file its older rights, if it still is the one with *stamp*."""
        folder, name = split(path)
        with self.folder(folder) as place:
            st = check_still(place, name, stamp)
            if st is None or not stat.S_ISREG(st.st_mode):
                raise Changed
            place.set_mode(name, mode)

    def set_rights(self, path: bytes, mode: int | None) -> None:
        """Give the folder at *path* the rights it had. Windows has none for folders."""
        if mode is None or WINDOWS:
            return
        self._opened.pop(path, None)
        if not path:
            with reach(self.top) as here:
                here.set_own_mode(mode)
            return
        folder, name = split(path)
        with self.folder(folder) as place:
            st = place.lstat(name)
            if st is not None and stat.S_ISDIR(st.st_mode):
                place.set_mode(name, mode)

    def put(self, path: bytes, stamp: str | None, fill: Fill, mode: int | None) -> bool:
        """Have *fill* write the file at *path*, if what lies there still has *stamp*."""
        folder, name = split(path)
        half = HALF + secrets.token_hex(6).encode()
        old = False
        with self.folder(folder, make=True) as place:
            try:
                if not fill(place.path(half)):
                    return False
                made = place.lstat(half)
                if mode is not None and made is not None and stat.S_ISREG(made.st_mode):
                    place.set_mode(half, mode)
                    made = place.lstat(half)
                st = check_still(place, name, stamp)
                if st is not None and stat.S_ISDIR(st.st_mode):
                    try:
                        place.rmdir(name)
                    except OSError:
                        raise InTheWay("a folder that isn't empty is in the way") from None
                    stamp = None
                elif st is not None and WINDOWS and not st.st_mode & stat.S_IWRITE:
                    place.set_mode(name, stat.S_IWRITE)
                old = put_in(place, name, half, stamp)
            finally:
                if not old:
                    with contextlib.suppress(OSError):
                        place.unlink(half)
            if old:
                self._hold(path, folder + b"/" + half if folder else half, stamp or "", True, made)
        return True


def write_bytes(data: bytes) -> Fill:
    def fill(target: bytes) -> bool:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(target, flags, 0o600), "wb") as out:
            out.write(data)
        return True

    return fill


def write_link(text: bytes) -> Fill:
    def fill(target: bytes) -> bool:
        os.symlink(text, target)
        return True

    return fill


__all__ = ["Changed", "Fill", "Hands", "InTheWay", "still", "write_bytes", "write_link"]
