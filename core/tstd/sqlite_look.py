"""Reading a database that SQLite's log still belongs to, with no file made beside it (TD-5603).

A quit with a busy disk leaves the log (``sqlite_close.py``). SQLite reads a log only with a
file of its own beside it, also for a connection that may only read. In the folder of a newer
version nothing may change (UPGRADE-02), so there the two are read from a copy.
"""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
from pathlib import Path


def has_log(path: Path) -> bool:
    """Whether the log of the database at *path* holds anything."""
    try:
        return path.with_name(path.name + "-wal").stat().st_size > 0
    except OSError:
        return False


def from_a_copy(path: Path) -> sqlite3.Connection:
    """The database at *path* with what its log holds, in memory. Any thread may use it.

    Raises:
        sqlite3.Error: It is no database, or the copy could not be made.
    """
    memory = sqlite3.connect(":memory:", check_same_thread=False)
    try:
        with tempfile.TemporaryDirectory(prefix="tst-look-") as folder:
            copy = Path(folder) / "copy.db"
            shutil.copyfile(path, copy)
            shutil.copyfile(path.with_name(path.name + "-wal"), Path(folder) / "copy.db-wal")
            source = sqlite3.connect(copy)
            try:
                source.execute("PRAGMA synchronous=OFF")
                source.backup(memory)
            finally:
                source.close()
    except BaseException as e:
        memory.close()
        if isinstance(e, OSError):
            raise sqlite3.OperationalError(f"unable to copy the database: {e}") from e
        raise
    return memory


__all__ = ["from_a_copy", "has_log"]
