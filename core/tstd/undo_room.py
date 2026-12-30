"""What the undo stores of one data folder share (TD-5585).

``<data>/undo/`` holds ``folders/<key>/``, one index for each folder that a
chat worked in, and ``packs/<key>/``, the contents, one for each repository: a
chat or helper with its own copy finds most contents there already.

A key is a hash of the folder's real path. Which pack a folder uses is written
down when it is first looked at, and stays: a folder that becomes a repository
later keeps its history.

One engine at a time works in it. The engine's own lock on the data folder
sees to that already; this one holds where that isn't taken (``tst run`` in a
test, an older engine that is still closing). Whoever comes second has no undo.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
import sqlite3
import threading
from collections.abc import Iterator
from pathlib import Path

from .data_dir_lock import DataDirLock
from .logging import get_logger
from .undo_big import BigFiles
from .undo_copier import Copier
from .undo_git import repository_of
from .undo_index import Index, NewerIndex
from .undo_objects import GitObjects
from .undo_pack import BIG, SMALL, Pack, connect
from .undo_place import write_own
from .undo_who import Board

log = get_logger(__name__)

FOLDER_NAME = "undo"


class Off(Exception):
    """Nothing can be kept now; the text says why, for a person."""


def real(path: Path) -> bytes:
    """One spelling for one folder, whatever links lead to it."""
    return os.fsencode(os.path.realpath(path))


def key_of(folder: bytes) -> str:
    return hashlib.sha256(os.path.normcase(folder)).hexdigest()[:24]


class Gate:
    """Many looks at once, or one tidying up: it must not drop what a look is about to name."""

    def __init__(self) -> None:
        self._changed = threading.Condition()
        self._looks = 0
        self._tidying = False

    @contextlib.contextmanager
    def looking(self) -> Iterator[None]:
        with self._changed:
            self._changed.wait_for(lambda: not self._tidying)
            self._looks += 1
        try:
            yield
        finally:
            with self._changed:
                self._looks -= 1
                self._changed.notify_all()

    @contextlib.contextmanager
    def tidying(self) -> Iterator[None]:
        with self._changed:
            self._changed.wait_for(lambda: not self._tidying)
            self._tidying = True
            self._changed.wait_for(lambda: self._looks == 0)
        try:
            yield
        finally:
            with self._changed:
                self._tidying = False
                self._changed.notify_all()


class Held:
    """One pack that is open, with everything in it."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.pack = Pack(folder)
        try:
            self.big = BigFiles(self.pack)
        except BaseException:
            self.pack.close()
            raise
        self.git = GitObjects(folder / "git")
        self.git_lock = threading.Lock()
        self.gate = Gate()
        self.users: set[str] = set()


class Room:
    """The open packs of one data folder, its lock, and the thread that copies big files."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self.folder = data_dir / FOLDER_NAME
        self.lock = threading.RLock()
        self.board = Board()
        self.copier = Copier()
        self._suspect: set[Path] = set()  # databases that gave an error only a broken one gives
        self._packs: dict[str, Held] = {}
        #: The engine ends: until when the databases' logs are emptied (``sqlite_close.py``).
        self.closes_until: float | None = None
        self._mine = DataDirLock(self.folder)

    def enter(self) -> None:
        """Take the folder for this engine. Raises :class:`Off` when another one has it."""
        with self.lock:
            if self._mine.held:
                return
            self.folder.mkdir(parents=True, exist_ok=True)
            os.chmod(self.folder, 0o700)  # it holds copies of files like .env
            if not self._mine.try_acquire():
                raise Off("another TST Desk is using the undo folder")

    def index_folder(self, key: str) -> Path:
        return self.folder / "folders" / key

    def has_index(self, key: str) -> bool:
        return (self.index_folder(key) / "index.db").exists()

    def index(self, key: str) -> Index:
        path = self.index_folder(key) / "index.db"
        self._throw_away_if_broken(path)
        return Index(path)

    def suspect(self, key: str, pack: str) -> None:
        """One of the two is broken: look through both when they are opened next."""
        self._suspect |= {
            self.index_folder(key) / "index.db",
            self.folder / "packs" / pack / "pack.db",
        }

    def _throw_away_if_broken(self, path: Path) -> None:
        """Remove a database that can't be read, so that a new one is made.

        What it named is swept up by whoever opens the rest, and a new pack has
        another ``id``, so no index takes it for the old one.
        """
        thorough = path in self._suspect
        self._suspect.discard(path)
        if not path.exists() or _is_whole(path, thorough=thorough):
            return
        log.warning("broken undo database", extra={"extra_fields": {"file": path.name}})
        for part in list(path.parent.glob(f"{path.name}*")):
            part.unlink()

    def known_folders(self) -> list[bytes]:
        """The real paths of all folders that have an index."""
        found = []
        for path in sorted((self.folder / "folders").glob("*/index.db")):
            with contextlib.suppress(sqlite3.Error, OSError, NewerIndex):
                index = Index(path)
                try:
                    found.append(bytes.fromhex(index.get("path") or ""))
                finally:
                    index.close()
        return [folder for folder in found if folder]

    def pack_for(self, key: str, folder: bytes) -> str:
        """The key of the pack that *folder* uses, chosen and written down at its first look."""
        named = self.index_folder(key) / "pack"
        with contextlib.suppress(OSError):
            return named.read_text(encoding="ascii")
        repository = real(repository_of(Path(os.fsdecode(folder))))
        chosen = key_of(repository)
        if repository.endswith((b"/.git", b"\\.git")):
            first = self.index_folder(key_of(os.path.dirname(repository))) / "pack"
            with contextlib.suppress(OSError):
                chosen = first.read_text(encoding="ascii")
        named.parent.mkdir(parents=True, exist_ok=True)
        half = named.with_suffix(".half")
        write_own(half, chosen.encode("ascii"))
        os.replace(half, named)
        return chosen

    def hold(self, pack: str, user: str) -> Held:
        with self.lock:
            held = self._packs.get(pack)
            if held is None:
                place = self.folder / "packs" / pack
                self._throw_away_if_broken(place / "pack.db")
                held = self._packs[pack] = Held(place)
            held.users.add(user)
            return held

    def let_go(self, pack: str, user: str) -> None:
        with self.lock:
            held = self._packs.get(pack)
            if held is None:
                return
            held.users.discard(user)
            if not held.users:
                del self._packs[pack]
                self.copier.forget(held.big)
                held.pack.close(until=self.closes_until)

    def tidy(self, held: Held, *, thorough: bool = True) -> None:
        """Drop every content of *held* that no folder's index names any more.

        An index that can't be read may name any of them: then all stay. An
        object that git deleted before the oldest point is needed by none.
        *thorough* gives back every byte at the price of writing more anew.
        """
        with held.gate.tidying():
            small: set[bytes] = set()
            big: set[int] = set()
            oldest: list[float] = []
            rows = held.pack.db.execute("select name from folders").fetchall()
            for (key,) in rows:
                path = self.index_folder(key) / "index.db"
                if not path.exists():
                    held.pack.db.execute("delete from folders where name=?", (key,))
                    continue
                try:
                    index = Index(path)
                except (sqlite3.Error, OSError, NewerIndex):
                    return
                try:
                    objects, first = index.objects(), index.first_at()
                finally:
                    index.close()
                oldest += [first] if first is not None else []
                small |= {o[1:] for o in objects if o[:1] == SMALL}
                big |= {int(o[1:]) for o in objects if o[:1] == BIG}
            held.pack.drop_small(small, thorough=thorough)
            held.big.drop(big)
            with held.git_lock:
                held.git.drop(min(oldest, default=None))

    def drop_big(self, held: Held, numbers: set[int]) -> None:
        """Drop these big files of *held*, but for one that a folder's index names after all."""
        with held.gate.tidying():
            rows = held.pack.db.execute("select name from folders").fetchall()
            for (key,) in rows:
                if not self.has_index(key):
                    continue
                try:
                    index = Index(self.index_folder(key) / "index.db")
                except (sqlite3.Error, OSError, NewerIndex):
                    return
                try:
                    numbers = {n for n in numbers if not index.names(BIG + str(n).encode())}
                finally:
                    index.close()
            held.big.forget(numbers)

    def close(self) -> None:
        with self.lock:
            for pack in list(self._packs):
                for user in list(self._packs[pack].users):
                    self.let_go(pack, user)
            self._mine.release()

    def remove_unused(self, pack: str) -> None:
        """Delete a pack that no folder uses any more."""
        with self.lock:
            used = {p.read_text(encoding="ascii") for p in self.folder.glob("folders/*/pack")}
            if pack not in used and pack not in self._packs:
                shutil.rmtree(self.folder / "packs" / pack, ignore_errors=True)


def _is_whole(path: Path, *, thorough: bool) -> bool:
    """Whether *path* is a database that can be read. Busy or full is no sign of the contrary."""
    try:
        with contextlib.closing(connect(path)) as db:
            if thorough:
                return bool(db.execute("pragma quick_check(1)").fetchone()[0] == "ok")
            db.execute("select count(*) from sqlite_master").fetchone()
    except sqlite3.OperationalError:
        return True
    except sqlite3.DatabaseError:
        return False
    return True


__all__ = ["FOLDER_NAME", "Held", "Off", "Room", "key_of", "real"]
