"""Putting files back on the disk, for the undo store (TD-5585).

A file is written beside its place under a name of its own and then renamed
over it, so a kill leaves the old file or the new one, never half of one. The
folder it lies in is held open meanwhile, and the way there never leads through
a link (:mod:`tstd.undo_place`): a command may have put a link where a folder
was, and what lies behind it is not the project's.

Nothing that isn't meant is taken away: a folder goes only when it is empty,
and a file that changed since it was last looked at stays (:class:`Changed`).
"""

from __future__ import annotations

import contextlib
import os
import secrets
import stat
from collections.abc import Callable
from functools import partial

from .undo_place import WINDOWS, Place, reach, split
from .undo_scan import HALF, UNSURE, stamp_of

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


def _check(place: Place, name: bytes, stamp: str | None) -> os.stat_result | None:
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
            st = _check(place, name, stamp)
            if st is None:
                return
            if stat.S_ISDIR(st.st_mode):
                raise InTheWay("a folder is in the way")
            if WINDOWS and not st.st_mode & stat.S_IWRITE:  # Windows keeps a read-only file
                place.set_mode(name, stat.S_IWRITE)
            place.unlink(name)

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
            st = _check(place, name, stamp)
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
        with self.folder(folder, make=True) as place:
            try:
                if not fill(place.path(half)):
                    return False
                made = place.lstat(half)
                if mode is not None and made is not None and stat.S_ISREG(made.st_mode):
                    place.set_mode(half, mode)
                st = _check(place, name, stamp)
                if st is not None and stat.S_ISDIR(st.st_mode):
                    try:
                        place.rmdir(name)
                    except OSError:
                        raise InTheWay("a folder that isn't empty is in the way") from None
                elif st is not None and WINDOWS and not st.st_mode & stat.S_IWRITE:
                    place.set_mode(name, stat.S_IWRITE)
                place.replace(name, half)
            finally:
                with contextlib.suppress(OSError):
                    place.unlink(half)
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
