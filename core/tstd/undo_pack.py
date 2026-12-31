"""Where the undo store keeps contents: one pack for each repository (TD-5585).

A small file goes into ``small/<n>``: compressed, one behind the other, each
content once, found by its hash in ``pack.db``. Every chat and helper with its
own copy of the repository shares the pack, so a second copy costs next to
nothing. Big files are :mod:`tstd.undo_big`'s.

**Killed at any moment.** Bytes are written first and entered in the database
afterwards, so what a kill leaves behind is bytes that nothing names. They are
cut off when the pack is opened next.

**A full disk.** What was written halfway is cut off, nothing is entered, and
the error goes to the caller. A whole pack stays whole.

**Never wrong bytes.** A content is checked against its hash whenever it is
read. One that fails (a broken disk, a power cut) is lost, and its entry goes:
the same content is taken in anew where it still is.

**Gone is gone.** A content that nothing names any more is written over with
zeros at once, though its room may be given back later: it may be a password.

Blocking, and safe from several threads.
"""

from __future__ import annotations

import contextlib
import hashlib
import itertools
import os
import sqlite3
import threading
import uuid
import zlib
from collections.abc import Iterator
from pathlib import Path

from .sqlite_close import close_by
from .undo_place import owner_only

#: What stands for a content in the index: the first byte says what follows.
SMALL, BIG, LINK, FOLDER, NOT_KEPT = b"s", b"b", b"l", b"d", b"x"
#: The objects of a repository as a whole (:mod:`tstd.undo_objects`).
OBJECTS = b"o"

#: A new file is begun once the last one has this size. Freeing up rewrites
#: one file at a time, so this is also the room that it needs.
SEGMENT_BYTES = 64 * 1024 * 1024
#: Written and entered in one go. A first look that is cut off keeps what
#: was entered so far.
BATCH_BYTES = 8 * 1024 * 1024
#: A piece out of the middle tells whether packing a file is worth its time.
SAMPLE_BYTES = 16 * 1024

_SCHEMA = """
create table if not exists meta(k text primary key, v text) without rowid;
create table if not exists small(
  hash blob primary key, seg int not null, at int not null, len int not null, plain int not null
) without rowid;
create table if not exists dead(seg int not null, at int not null, len int not null);
create table if not exists big(
  id integer primary key autoincrement, file int not null, state text not null,
  size int not null, ino text not null, sure text not null, mtime int not null, hash blob
);
create index if not exists big_ino on big(ino);
create index if not exists big_hash on big(hash);
create table if not exists put_back(
  id int not null, ino text not null, sure text not null, size int not null, mtime int not null
);
create table if not exists folders(name text primary key, path blob not null) without rowid;
"""


def connect(path: Path) -> sqlite3.Connection:
    """A database for one owner at a time: the caller holds its own lock around it."""
    # Made here and not by sqlite, which lets others read it. Its -wal and -shm get its rights.
    with contextlib.suppress(FileExistsError):
        os.close(owner_only(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL))
    db = sqlite3.connect(path, isolation_level=None, check_same_thread=False, timeout=10)
    try:
        db.execute("pragma journal_mode=wal")
        # A commit survives a kill of this process without waiting for the
        # disk. After a power cut the last commits may be missing, never half.
        db.execute("pragma synchronous=normal")
    except BaseException:
        db.close()
        raise
    return db


@contextlib.contextmanager
def writing(db: sqlite3.Connection) -> Iterator[None]:
    """One transaction: all of it or nothing."""
    db.execute("begin immediate")
    try:
        yield
        db.execute("commit")
    except BaseException:
        with contextlib.suppress(sqlite3.Error):  # a full disk may have ended it already
            db.execute("rollback")
        raise


def disk_use(folder: Path) -> int:
    """Bytes on the disk that only *folder* holds: a second name of a living file costs none.

    A clone counts in full, though it shares its blocks until the original changes.
    """
    total = 0
    for here, _folders, names in os.walk(folder):
        for name in names:
            with contextlib.suppress(OSError):
                st = os.lstat(os.path.join(here, name))
                if st.st_nlink == 1:
                    total += st.st_blocks * 512 if hasattr(st, "st_blocks") else st.st_size
    return total


def digest(data: bytes) -> bytes:
    return hashlib.blake2b(data, digest_size=20).digest()


def shrinks(piece: bytes) -> bool:
    """Whether packing takes something off; it doesn't for a photo or an archive."""
    return len(zlib.compress(piece, 1)) < 0.95 * len(piece)


def _worth_packing(data: bytes) -> bool:
    return len(data) < 16 * SAMPLE_BYTES or shrinks(data[len(data) // 2 :][:SAMPLE_BYTES])


class Pack:
    """The small files of one repository, and the database that big ones share."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.lock = threading.RLock()
        (folder / "small").mkdir(parents=True, exist_ok=True)
        (folder / "big").mkdir(exist_ok=True)
        self.db = connect(folder / "pack.db")
        try:
            self.db.executescript(_SCHEMA)
            self.db.execute("insert or ignore into meta values('id', ?)", (uuid.uuid4().hex,))
            #: Another one after the pack was lost and made anew: an index that
            #: names contents of the old one must not look for them here.
            self.id: str = self.db.execute("select v from meta where k='id'").fetchone()[0]
            self._cut_back()
        except BaseException:
            self.db.close()
            raise
        self._fd: int | None = None
        self._buffer = bytearray()
        self._waiting: dict[bytes, tuple[int, int, int, int]] = {}

    def _cut_back(self) -> None:
        """Drop what a kill or a power cut left between the bytes and the database."""
        self._wipe()
        ends = dict(self.db.execute("select seg, max(at + len) from small group by seg"))
        there = self._segments()
        for seg, path in there.items():
            if seg not in ends:
                path.unlink()
            elif path.stat().st_size > ends[seg]:
                os.truncate(path, ends[seg])
        for seg in ends:
            size = there[seg].stat().st_size if seg in there else 0
            if size < ends[seg]:  # the bytes never reached the disk
                self.db.execute("delete from small where seg=? and at + len > ?", (seg, size))
        self._seg = max(ends, default=1)
        self._end = min(ends.get(self._seg, 0), self._size(self._seg))

    def _segments(self) -> dict[int, Path]:
        return {int(p.name): p for p in (self.folder / "small").iterdir() if p.name.isdigit()}

    def _size(self, seg: int) -> int:
        try:
            return self._path(seg).stat().st_size
        except FileNotFoundError:
            return 0

    def _path(self, seg: int) -> Path:
        return self.folder / "small" / f"{seg:06d}"

    # ── Keeping ──────────────────────────────────────────────────────────

    def keep(self, data: bytes) -> bytes:
        """Take *data* in and return its name. Entered for good by :meth:`flush`."""
        name = digest(data)
        with self.lock:
            if name not in self._waiting and not self.has(name):
                packed = zlib.compress(data, 1) if _worth_packing(data) else data
                if len(packed) < len(data):
                    self._put(name, packed, plain=False)
                else:
                    self._put(name, data, plain=True)
        return SMALL + name

    def _put(self, name: bytes, body: bytes, *, plain: bool) -> None:
        at = self._end + len(self._buffer)
        self._waiting[name] = (self._seg, at, len(body), int(plain))
        self._buffer += body
        if len(self._buffer) >= BATCH_BYTES:
            self.flush()

    def has(self, name: bytes) -> bool:
        row = self.db.execute("select 1 from small where hash=?", (name,)).fetchone()
        return row is not None

    def sound(self, name: bytes) -> bool:
        """Whether the content can be read, and is right."""
        with self.lock:
            return name in self._waiting or self._body(name) is not None

    def flush(self) -> None:
        """Write what waits, then enter it. On an error nothing of it was kept."""
        with self.lock:
            if not self._waiting:
                return
            waiting, self._waiting = self._waiting, {}
            body, self._buffer = bytes(self._buffer), bytearray()
            try:
                self._append(body)
                with writing(self.db):
                    self.db.executemany(
                        "insert or replace into small values(?,?,?,?,?)",
                        [(name, *where) for name, where in waiting.items()],
                    )
            except BaseException:
                self._close_segment()
                with contextlib.suppress(OSError):
                    os.truncate(self._path(self._seg), self._end)
                raise
            self._end += len(body)
            if self._end >= SEGMENT_BYTES:
                self._close_segment()
                self._seg, self._end = self._seg + 1, 0

    def _append(self, body: bytes) -> None:
        if self._fd is None:
            flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_BINARY", 0)
            self._fd = os.open(self._path(self._seg), flags, 0o600)
        os.lseek(self._fd, self._end, os.SEEK_SET)
        view = memoryview(body)
        while view:
            view = view[os.write(self._fd, view) :]

    def drop_waiting(self) -> None:
        """Forget what was taken in since the last :meth:`flush`: its look failed."""
        with self.lock:
            self._waiting, self._buffer = {}, bytearray()

    def _close_segment(self) -> None:
        fd, self._fd = self._fd, None
        if fd is not None:
            os.close(fd)

    # ── Reading ──────────────────────────────────────────────────────────

    def read(self, name: bytes) -> bytes | None:
        """The content called *name*, or None when it is lost."""
        with self.lock:
            self.flush()
            found = self._body(name)
        return found[0] if found else None

    def _body(self, name: bytes) -> tuple[bytes, bytes, bool] | None:
        """The content, as it lies in the pack, and whether it lies there plain."""
        row = self.db.execute(
            "select seg, at, len, plain from small where hash=?", (name,)
        ).fetchone()
        if row is None:
            return None
        seg, at, length, plain = row
        try:
            with open(self._path(seg), "rb") as handle:
                handle.seek(at)
                body = handle.read(length)
            data = body if plain else zlib.decompress(body)
        except (FileNotFoundError, zlib.error):
            data = None
        except OSError:  # it may pass: too many open files, say
            return None
        if data is not None and digest(data) == name:
            return data, body, bool(plain)
        self.db.execute("delete from small where hash=?", (name,))
        return None

    # ── Freeing up ───────────────────────────────────────────────────────

    def drop_small(self, live: set[bytes], *, thorough: bool = True) -> None:
        """Keep the contents in *live* only.

        A file without a live content goes. One with a dead content is written
        anew: its live ones go to the end of the pack, are entered there, and
        only then the old file goes. Not *thorough*, that is done only for one
        that is more than half dead.
        """
        with self.lock:
            self.flush()
            dead = [n for (n,) in self.db.execute("select hash from small") if n not in live]
            with writing(self.db):
                self.db.executemany(
                    "insert into dead select seg, at, len from small where hash=?",
                    [(n,) for n in dead],
                )
                self.db.executemany("delete from small where hash=?", [(n,) for n in dead])
            alive = dict(self.db.execute("select seg, sum(len) from small group by seg"))
            for seg, path in sorted(self._segments().items()):
                size = path.stat().st_size
                if seg in alive and alive[seg] * (1 if thorough else 2) >= size:
                    continue
                if seg == self._seg:
                    self._close_segment()
                    self._seg, self._end = self._seg + 1, 0
                if seg in alive:
                    self._move(seg)
                path.unlink()
            self._wipe()

    def _wipe(self) -> None:
        """Write zeros over what was dropped. After a kill the next opening does it."""
        there = self._segments()
        rows = self.db.execute("select seg, at, len from dead order by seg, at").fetchall()
        for seg, group in itertools.groupby(rows, key=lambda row: row[0]):
            if seg not in there:
                continue
            with open(there[seg], "r+b") as handle:
                size = there[seg].stat().st_size
                for _seg, at, length in group:
                    handle.seek(at)
                    handle.write(bytes(max(0, min(length, size - at))))
        if rows:
            self.db.execute("delete from dead")

    def _move(self, seg: int) -> None:
        """Copy what lives in *seg* to the end. Each entry moves with its bytes or not at all."""
        rows = self.db.execute("select hash from small where seg=? order by at", (seg,)).fetchall()
        for (name,) in rows:
            found = self._body(name)
            if found is not None:
                self._put(name, found[1], plain=found[2])
        self.flush()
        self.db.execute("delete from small where seg=?", (seg,))  # what could not be read

    def held(self) -> int:
        return disk_use(self.folder)

    def shrink(self) -> None:
        """Give the room of what was dropped from the database back to the disk."""
        with self.lock:
            self.db.execute("vacuum")
            self.db.execute("pragma wal_checkpoint(truncate)")

    def note_folder(self, name: str, path: bytes) -> None:
        self.db.execute("insert or replace into folders values(?,?)", (name, path))

    def close(self, *, until: float | None = None) -> None:
        with self.lock:
            self._waiting, self._buffer = {}, bytearray()
            self._close_segment()
            if until is not None:
                close_by(self.db, self.folder / "pack.db", until)
            self.db.close()


__all__ = [
    "BIG",
    "FOLDER",
    "LINK",
    "NOT_KEPT",
    "OBJECTS",
    "SAMPLE_BYTES",
    "SMALL",
    "Pack",
    "connect",
    "digest",
    "disk_use",
    "shrinks",
    "writing",
]
