"""Big files in the undo store: cloned, linked, or copied (TD-5585).

Reading and packing a video before every command would take longer than the
command. So a file of :data:`BIG_BYTES` or more is

1. **cloned** where the disk can do it (macOS, btrfs, xfs): at once, no room
   taken, and safe from everything that happens to the original; else
2. **linked**: a second name for the same file, at once and for nothing. That
   covers a file that is deleted, moved or replaced, not one that is written
   over in place. Behind the scenes a **full copy** is made then, as long as a
   tenth of the disk stays free; it takes the link's place.
3. Where neither is possible (another disk, FAT), it is copied before the
   command runs, under the same condition.

A link that was written over before its copy was done holds the new content.
Its size or time tells, and the content counts as lost: named, never put back.
"""

from __future__ import annotations

import contextlib
import ctypes
import errno
import hashlib
import os
import shutil
import sys
import threading
from collections import deque
from collections.abc import Callable
from pathlib import Path

from .logging import get_logger
from .undo_pack import BIG, Pack, writing
from .undo_scan import WINDOWS, Unreadable

if sys.platform != "win32":
    import fcntl

log = get_logger(__name__)

#: From here on a file is not packed.
BIG_BYTES = 16 * 1024 * 1024
#: Full copies are made only while this part of the disk stays free.
KEEP_FREE = 0.1

_CHUNK = 1 << 20
#: Linux ``FICLONE``: share the blocks of another file (btrfs, xfs, bcachefs).
_FICLONE = 0x40049409


def room_for(folder: Path, size: int) -> bool:
    """Whether a tenth of the disk is still free with *size* bytes more on it."""
    usage = shutil.disk_usage(folder)
    return usage.free - size >= usage.total * KEEP_FREE


def clone(source: bytes, target: bytes) -> bool:
    """Make *target* a clone of *source*, or leave nothing and say False."""
    if sys.platform == "darwin":
        made = ctypes.CDLL(None, use_errno=True).clonefile
        made.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32]
        made.restype = ctypes.c_int
        return bool(made(source, target, 1) == 0)  # 1: a link is not followed
    if sys.platform != "linux":
        return False
    src = os.open(source, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        dst = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            fcntl.ioctl(dst, _FICLONE, src)
        except OSError:
            os.unlink(target)
            return False
        finally:
            os.close(dst)
    finally:
        os.close(src)
    return True


def second_name(source: bytes, target: bytes) -> None:
    """A hard link. One to a link is not wanted; Windows knows no difference to ask for."""
    if WINDOWS:
        os.link(source, target)
    else:
        os.link(source, target, follow_symlinks=False)


def _ino(st: os.stat_result) -> str:
    """Which file this is, whatever its name; empty where the disk doesn't say."""
    return f"{st.st_dev}:{st.st_ino}" if st.st_ino else ""


class BigFiles:
    """The big files of one pack. ``pack.lock`` guards the table, not the copying.

    File ``<n>`` holds a content whatever its state: ``link`` while it is a
    second name of the project's file, ``whole`` once nothing outside the
    store can change it. A copy keeps the original's time, so that one put in
    the link's place just before a kill still passes for the link.
    """

    def __init__(self, pack: Pack) -> None:
        self.pack = pack
        self.folder = pack.folder / "big"
        self.closing = threading.Event()
        self.told_room = False
        self._copying: int | None = None  # the file whose copy is being made, until it is dropped
        for path in self.folder.glob("*.half"):  # a copy that a kill cut off
            path.unlink()
        self._sweep()

    def _sweep(self) -> None:
        """Remove files that no row names: a kill came before they were entered, or they went."""
        known = {str(f) for (f,) in self.pack.db.execute("select distinct file from big")}
        for path in self.folder.iterdir():
            if path.name.isdigit() and path.name not in known:
                path.unlink()

    def _file(self, number: int) -> Path:
        return self.folder / str(number)

    # ── Keeping ──────────────────────────────────────────────────────────

    def keep(self, full: bytes, st: os.stat_result, stopped: Callable[[], bool]) -> bytes:
        """Take the file *full* in as it is now. Raises :class:`Unreadable` when it can't be."""
        with self.pack.lock:
            known = self._known(st)
            if known is not None:
                return BIG + str(known).encode()
            db = self.pack.db
            last = db.execute("select max(seq) from sqlite_sequence where name='big'").fetchone()[0]
            number = 1 + (last or 0)
            target = self._file(number)
            try:
                state, hashed, st = self._take(full, st, target, stopped)
                with writing(db):
                    db.execute(
                        "insert into big values(?,?,?,?,?,?,?)",
                        (number, number, state, st.st_size, _ino(st), st.st_mtime_ns, hashed),
                    )
            except BaseException:
                with contextlib.suppress(OSError):
                    target.unlink()
                raise
        return BIG + str(number).encode()

    def _known(self, st: os.stat_result) -> int | None:
        """This very file, taken in before: it was moved, or only its rights changed."""
        if not _ino(st):
            return None
        rows = self.pack.db.execute(
            "select id from big where ino=? and size=? and mtime=? order by id desc",
            (_ino(st), st.st_size, st.st_mtime_ns),
        ).fetchall()
        return next((n for (n,) in rows if self.why_lost(n) is None), None)

    def _take(
        self, full: bytes, st: os.stat_result, target: Path, stopped: Callable[[], bool]
    ) -> tuple[str, bytes | None, os.stat_result]:
        try:
            if clone(full, os.fsencode(target)):
                now = os.lstat(full)
                if not _same(now, st):  # written to since the look: the next one takes it anew
                    raise Unreadable("changing")
                return "whole", None, now
        except FileNotFoundError:
            raise
        except OSError as e:
            if e.errno == errno.ENOSPC:
                raise
        try:
            second_name(full, os.fsencode(target))
            return "link", None, os.lstat(target)
        except FileNotFoundError:
            raise
        except (OSError, NotImplementedError):
            pass  # another disk, a file of somebody else's, a disk without links
        if not room_for(self.folder, st.st_size):
            raise Unreadable("room")
        hashed = _copy(full, target, st, stopped)
        if hashed is None:
            raise Unreadable("changing")
        return "whole", hashed, st

    # ── Using ────────────────────────────────────────────────────────────

    def _row(self, number: int) -> tuple[int, str, int, int, bytes | None] | None:
        row: tuple[int, str, int, int, bytes | None] | None = self.pack.db.execute(
            "select file, state, size, mtime, hash from big where id=?", (number,)
        ).fetchone()
        return row

    def why_lost(self, number: int) -> str | None:
        """None when the content is there; else ``overwritten`` or ``gone``."""
        with self.pack.lock:
            row = self._row(number)
        if row is None:
            return "gone"
        file, state, size, mtime, _hash = row
        try:
            st = os.lstat(self._file(file))
        except OSError:
            return "gone"
        if st.st_size != size or (state == "link" and st.st_mtime_ns != mtime):
            return "overwritten"
        return None

    def size(self, number: int) -> int:
        with self.pack.lock:
            row = self._row(number)
        return row[2] if row else 0

    def read(self, number: int) -> bytes | None:
        """The whole content in memory: look at :meth:`size` first."""
        with self.pack.lock:
            row = self._row(number)
            if row is None or self.why_lost(number) is not None:
                return None
            return self._file(row[0]).read_bytes()

    def put(self, number: int, target: bytes) -> bool:
        """Make *target* (which isn't there yet) this content; False when it is lost.

        Cloned, else linked: that takes no room, so it works on a full disk
        too. The kept file is a link again then, and is copied anew.
        """
        with self.pack.lock:
            row = self._row(number)
            if row is None or self.why_lost(number) is not None:
                return False
            file, state, size, _mtime, hashed = row
            source = self._file(file)
            if clone(os.fsencode(source), target):
                return True
            st = os.stat(source)
            if state != "link":
                with writing(self.pack.db):
                    self.pack.db.execute(
                        "update big set state='link', ino=?, mtime=? where file=?",
                        (_ino(st), st.st_mtime_ns, file),
                    )
            try:
                second_name(os.fsencode(source), target)
                return True
            except (OSError, NotImplementedError):
                log.debug("undo: no link", extra={"extra_fields": {"size": size}})
        made = _copy(os.fsencode(source), Path(os.fsdecode(target)), st, lambda: False)
        if made is not None and hashed is not None and made != hashed:
            os.unlink(target)  # the disk gave other bytes back than it was given
            return False
        return made is not None

    # ── The copy behind the scenes ───────────────────────────────────────

    def links(self) -> list[int]:
        with self.pack.lock:
            rows = self.pack.db.execute("select distinct file from big where state='link'")
            return [n for (n,) in rows]

    def copy(self, file: int, stopped: Callable[[], bool]) -> str:
        """Make the full copy of a linked file: ``done``, ``room``, ``stopped`` or ``lost``."""
        source = self._file(file)
        with self.pack.lock:
            row = self.pack.db.execute(
                "select size, mtime from big where file=? and state='link'", (file,)
            ).fetchone()
            if row is None:
                return "done"
            try:
                st = os.lstat(source)
            except OSError:
                return "lost"
            if (st.st_size, st.st_mtime_ns) != row:
                return "lost"
            if st.st_nlink == 1:  # the project's own name for it is gone: it is ours alone
                self._whole(file, file, None)
                return "done"
        if not room_for(self.folder, st.st_size):
            return "room"
        half = self.folder / f"{file}.half"
        self._copying = file

        def over() -> bool:
            return stopped() or self._copying is None

        try:
            hashed = _copy(os.fsencode(source), half, st, over)
        except OSError as e:
            return "room" if e.errno == errno.ENOSPC else "lost"
        if hashed is None:
            return "stopped" if over() else "lost"
        with self.pack.lock:
            still = self.pack.db.execute(
                "select 1 from big where file=? and state='link'", (file,)
            ).fetchone()
            twin = self.pack.db.execute(
                "select file from big where hash=? and size=? and state='whole'",
                (hashed, st.st_size),
            ).fetchone()
            if still is None:  # freed up meanwhile
                half.unlink()
            elif twin is not None:  # another copy of the repository has the same file
                self._whole(file, twin[0], hashed)
                source.unlink()
                half.unlink()
            else:
                os.replace(half, source)
                self._whole(file, file, hashed)
        return "done"

    def _whole(self, file: int, now_in: int, hashed: bytes | None) -> None:
        with writing(self.pack.db):
            self.pack.db.execute(
                "update big set state='whole', hash=?, file=? where file=?", (hashed, now_in, file)
            )

    def drop(self, live: set[int]) -> None:
        """Keep the big files in *live* only."""
        with self.pack.lock:
            rows = self.pack.db.execute("select id from big").fetchall()
            with writing(self.pack.db):
                self.pack.db.executemany(
                    "delete from big where id=?", [(n,) for (n,) in rows if n not in live]
                )
            if self._copying not in self.links():
                self._copying = None  # it ends at its next piece, and leaves nothing
            self._sweep()


def _same(a: os.stat_result, b: os.stat_result) -> bool:
    return (a.st_size, a.st_mtime_ns) == (b.st_size, b.st_mtime_ns)


def _copy(
    source: bytes, target: Path, st: os.stat_result, stopped: Callable[[], bool]
) -> bytes | None:
    """Copy *source* byte for byte and return the hash; None when it isn't *st* any more.

    Nothing is left of a copy that failed or was stopped.
    """
    hashed = hashlib.blake2b(digest_size=20)
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(source, flags)
    try:
        with open(target, "wb", buffering=0) as out:
            while chunk := os.read(fd, _CHUNK):
                if stopped():
                    break
                hashed.update(chunk)
                view = memoryview(chunk)
                while view:
                    view = view[out.write(view) :]
            else:
                if _same(os.fstat(fd), st):
                    os.chmod(target, 0o600)
                    os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns))
                    return hashed.digest()
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(target)
        raise
    finally:
        os.close(fd)
    with contextlib.suppress(OSError):
        os.unlink(target)
    return None


class Copier:
    """One thread that turns links into full copies, one file at a time, at low priority."""

    def __init__(self) -> None:
        self._queue: deque[tuple[BigFiles, int]] = deque()
        self._changed = threading.Condition()
        self._now: BigFiles | None = None
        self._thread: threading.Thread | None = None

    def add(self, big: BigFiles) -> None:
        """See to every link of *big* that has no copy yet."""
        links = big.links()
        if not links or big.closing.is_set():
            return
        with self._changed:
            known = {n for b, n in self._queue if b is big}
            self._queue.extend((big, n) for n in links if n not in known)
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="undo-copies", daemon=True)
                self._thread.start()

    def forget(self, big: BigFiles) -> None:
        """Copy nothing more for *big*, and return once the copy under way has let go."""
        big.closing.set()
        with self._changed:
            self._queue = deque((b, n) for b, n in self._queue if b is not big)
            self._changed.wait_for(lambda: self._now is not big)

    def settle(self, timeout: float | None = None) -> bool:
        """Wait until every copy is made; False when the time ran out first."""
        with self._changed:
            return self._changed.wait_for(lambda: self._thread is None, timeout)

    def _run(self) -> None:
        if sys.platform == "linux":  # there a thread has a priority of its own
            with contextlib.suppress(OSError):
                os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 10)
        while True:
            with self._changed:
                self._now = None
                if not self._queue:
                    self._thread = None
                self._changed.notify_all()
                if self._thread is None:
                    return
                big, number = self._queue.popleft()
                self._now = big
            try:
                ended = big.copy(number, big.closing.is_set)
            except Exception as e:  # a copy must never end the thread, nor the engine
                ended = f"{type(e).__name__}: {e}"
            if ended == "room" and big.told_room:  # it is tried again after each look
                continue
            big.told_room = ended == "room"
            if ended not in ("done", "stopped"):
                log.info("undo copy", extra={"extra_fields": {"file": number, "ended": ended}})


__all__ = ["BIG_BYTES", "KEEP_FREE", "BigFiles", "Copier", "clone", "room_for", "second_name"]
