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

A photo or an archive of :data:`PLAIN_BYTES` or more goes the same way: packing
takes nothing off it. It is copied however full the disk is, as the pack would.

A file that is put back is never made one with another file of the project: the
kept file is linked only while nobody else has a name for it, else copied.
"""

from __future__ import annotations

import contextlib
import errno
import os
import shutil
import threading
from collections.abc import Callable
from pathlib import Path

from .logging import get_logger
from .undo_clone import (
    clone,
    equal,
    full_copy,
    ino_of,
    open_file,
    same_state,
    second_name,
    sure_at,
    sure_of,
)
from .undo_pack import BIG, Pack, writing
from .undo_scan import Unreadable, push_out

log = get_logger(__name__)

#: From here on a file is not packed.
BIG_BYTES = 16 * 1024 * 1024
#: From here on one that packing would not make smaller isn't either.
PLAIN_BYTES = 1024 * 1024
#: Full copies are made only while this part of the disk stays free.
KEEP_FREE = 0.1


def room_for(folder: Path, size: int) -> bool:
    """Whether a tenth of the disk is still free with *size* bytes more on it."""
    usage = shutil.disk_usage(folder)
    return usage.free - size >= usage.total * KEEP_FREE


def _fits(folder: Path, size: int) -> bool:
    return size < BIG_BYTES or room_for(folder, size)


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
            known = self._known(full, st)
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
                        "insert into big values(?,?,?,?,?,?,?,?)",
                        (
                            *(number, number, state, st.st_size),
                            *(ino_of(st), sure_at(full), st.st_mtime_ns, hashed),
                        ),
                    )
            except BaseException:
                with contextlib.suppress(OSError):
                    target.unlink()
                raise
        return BIG + str(number).encode()

    def _known(self, full: bytes, st: os.stat_result) -> int | None:
        """This very file, taken in before: it was moved, or only its rights changed.

        The number of a file that is gone is given to a new one. While the
        store holds a link that can't be; else the file must be the same for
        certain (:func:`_sure`).
        """
        ino = ino_of(st)
        if not ino:
            return None
        sure = sure_at(full)
        which = (ino, st.st_size, st.st_mtime_ns)
        for number, was in self.pack.db.execute(
            "select id, sure from put_back where ino=? and size=? and mtime=?", which
        ).fetchall():
            if was == sure and self.why_lost(number) is None:
                return int(number)
        rows = self.pack.db.execute(
            "select id, file, sure from big where ino=? and size=? and mtime=? order by id desc",
            which,
        ).fetchall()
        for number, file, was in rows:
            if self.why_lost(number) is None and (was == sure or self._is(file, st)):
                return int(number)
        return None

    def _is(self, file: int, st: os.stat_result) -> bool:
        """Whether the kept *file* is a second name of the one with *st*."""
        try:
            return os.path.samestat(os.lstat(self._file(file)), st)
        except OSError:
            return False

    def _take(
        self, full: bytes, st: os.stat_result, target: Path, stopped: Callable[[], bool]
    ) -> tuple[str, bytes | None, os.stat_result]:
        try:
            if clone(full, os.fsencode(target)):
                now = os.lstat(full)
                if not same_state(now, st):  # written to since the look: the next one takes it anew
                    raise Unreadable("changing")
                return "whole", None, now
        except FileNotFoundError:
            raise
        except OSError as e:
            if e.errno == errno.ENOSPC:
                raise
        try:
            second_name(full, os.fsencode(target))
            self._push_out(target)
            return "link", None, os.lstat(target)
        except FileNotFoundError:
            raise
        except (OSError, NotImplementedError):
            pass  # another disk, a file of somebody else's, a disk without links
        if not _fits(self.folder, st.st_size):
            raise Unreadable("room")
        hashed = full_copy(full, target, st, stopped)
        if hashed is None:
            raise Unreadable("changing")
        return "whole", hashed, st

    @staticmethod
    def _push_out(target: Path) -> None:
        """From here on every write into the linked file moves its time."""
        with contextlib.suppress(OSError):  # it may not be readable, and is linked all the same
            fd = open_file(os.fsencode(target))
            try:
                push_out(fd)
            finally:
                os.close(fd)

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

    def mark(self, number: int) -> str:
        """Size and time, as they stand for a content that isn't kept."""
        with self.pack.lock:
            row = self._row(number)
        return f"{row[2]}:{row[3]}" if row else "0:0"

    def same(self, a: int, b: int) -> bool:
        """Whether two contents are equal: a file that was made anew has a new number."""
        with self.pack.lock:
            one, two = self._row(a), self._row(b)
            if one is None or two is None or one[2] != two[2]:
                return False
            if one[0] == two[0]:
                return True
            if one[4] is not None and two[4] is not None:
                return one[4] == two[4]
            if self.why_lost(a) or self.why_lost(b):
                return False
            return equal(self._file(one[0]), self._file(two[0]))

    def read(self, number: int) -> bytes | None:
        """The whole content in memory: look at :meth:`size` first."""
        with self.pack.lock:
            row = self._row(number)
            if row is None or self.why_lost(number) is not None:
                return None
            return self._file(row[0]).read_bytes()

    def copy_out(self, number: int, target: Path) -> bool:
        """A copy of this content at *target*, where nothing is yet, that shares nothing with
        the kept file. False when it is lost."""
        with self.pack.lock:
            row = self._row(number)
            if row is None or self.why_lost(number) is not None:
                return False
            source = os.fsencode(self._file(row[0]))
            if clone(source, os.fsencode(target)):
                return True
            return full_copy(source, target, os.stat(source), lambda: False) is not None

    def put(self, number: int, target: bytes) -> bool:
        """Make *target* (which isn't there yet) this content; False when it is lost.

        Cloned, else linked: that takes no room, so it works on a full disk
        too. The kept file is a link again then, and is copied anew. When a
        file of the project is linked to it already, it is copied at once: the
        two would be one file, and writing into one would change the other.
        """
        with self.pack.lock:
            row = self._row(number)
            if row is None or self.why_lost(number) is not None:
                return False
            file, state, size, _mtime, hashed = row
            source = self._file(file)
            if not (clone(os.fsencode(source), target) or self._link(file, state, target)):
                st = os.stat(source)
                made = full_copy(os.fsencode(source), Path(os.fsdecode(target)), st, lambda: False)
                if made is None:
                    return False
                if hashed is not None and made != hashed:
                    os.unlink(target)  # the disk gave other bytes back than it was given
                    return False
            st = os.lstat(target)
            with writing(self.pack.db):  # so that the next look knows it, after a kill too
                self.pack.db.execute(
                    "insert into put_back values(?,?,?,?,?)",
                    (number, ino_of(st), sure_at(target), size, st.st_mtime_ns),
                )
        return True

    def _link(self, file: int, state: str, target: bytes) -> bool:
        source = self._file(file)
        st = os.stat(source)
        if st.st_nlink != 1:
            return False
        if state != "link":  # before there is a second name: a kill may come between
            self._state(file, "link", ino_of(st), sure_at(os.fsencode(source)), st.st_mtime_ns)
        try:
            second_name(os.fsencode(source), target)
            return True
        except (OSError, NotImplementedError) as e:
            log.debug("undo: no link", extra={"extra_fields": {"why": type(e).__name__}})
        if state != "link":
            self._state(file, state, "", "", st.st_mtime_ns)
        return False

    def _state(self, file: int, state: str, ino: str, sure: str, mtime: int) -> None:
        with writing(self.pack.db):
            self.pack.db.execute(
                "update big set state=?, ino=?, sure=?, mtime=? where file=?",
                (state, ino, sure, mtime, file),
            )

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
        if not _fits(self.folder, st.st_size):
            return "room"
        half = self.folder / f"{file}.half"
        self._copying = file

        def over() -> bool:
            return stopped() or self._copying is None

        try:
            hashed = full_copy(os.fsencode(source), half, st, over)
            original = open_file(os.fsencode(source)) if hashed is not None else None
        except OSError as e:
            return "room" if e.errno == errno.ENOSPC else "lost"
        if original is None:
            return "stopped" if over() else "lost"
        try:
            self._take_place(file, half, hashed, st.st_size, original)
        finally:
            os.close(original)
        return "done"

    def _take_place(
        self, file: int, half: Path, hashed: bytes | None, size: int, original: int
    ) -> None:
        """Put the copy *half* in the link's place. *original* is the project's file, open."""
        source = self._file(file)
        with self.pack.lock:
            still = self.pack.db.execute(
                "select 1 from big where file=? and state='link'", (file,)
            ).fetchone()
            twin = self.pack.db.execute(
                "select file from big where hash=? and size=? and state='whole'",
                (hashed, size),
            ).fetchone()
            if still is None:  # freed up meanwhile
                half.unlink()
            elif twin is not None:  # another copy of the repository has the same file
                self._whole(file, twin[0], hashed, sure_of(original))
                source.unlink()
                half.unlink()
            else:
                os.replace(half, source)
                self._whole(file, file, hashed, sure_of(original))

    def _whole(self, file: int, now_in: int, hashed: bytes | None, sure: str) -> None:
        with writing(self.pack.db):
            self.pack.db.execute(
                "update big set state='whole', hash=?, file=?, sure=? where file=?",
                (hashed, now_in, sure, file),
            )

    def drop(self, live: set[int]) -> None:
        """Keep the big files in *live* only."""
        with self.pack.lock:
            rows = self.pack.db.execute("select id from big").fetchall()
            self.forget({n for (n,) in rows} - live)

    def forget(self, numbers: set[int]) -> None:
        with self.pack.lock:
            with writing(self.pack.db):
                self.pack.db.executemany("delete from big where id=?", [(n,) for n in numbers])
                self.pack.db.execute("delete from put_back where id not in (select id from big)")
            if self._copying not in self.links():
                self._copying = None  # it ends at its next piece, and leaves nothing
            self._sweep()


__all__ = [
    "BIG_BYTES",
    "KEEP_FREE",
    "PLAIN_BYTES",
    "BigFiles",
    "clone",
    "room_for",
    "second_name",
]
