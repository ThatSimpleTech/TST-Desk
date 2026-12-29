"""Closing a database without waiting for the disk (TD-5603).

SQLite empties its write-ahead log into the database when the last connection to
it closes, and waits twice for the disk while it does. A quit closes the audit log,
the search file, and two databases for each project with undo, one after the other:
with a busy disk that alone took longer than the whole quit may take, and the engine
was killed in the middle of it.

Nothing needs that work. What is committed is in the log, as it is after a kill, and
the next start reads it from there and empties the log in its own time.
"""

from __future__ import annotations

import contextlib
import sqlite3
from pathlib import Path

from .data_version import read_only


def close_with_log(db: sqlite3.Connection, path: Path) -> None:
    """Close *db*, the last connection to the database at *path*, and leave its log beside it.

    The last to close is a connection that may only read. It can't empty the log into the
    database, so SQLite leaves both as they are. Closed the usual way when that can't be.
    """
    last: sqlite3.Connection | None = None
    # A newer version's folder (UPGRADE-02): not even a file beside the database is made there.
    if read_only() is None and path.with_name(path.name + "-wal").exists():
        with contextlib.suppress(sqlite3.Error):
            last = _reader(path)
    try:
        db.close()
    finally:
        if last is not None:
            last.close()


def _reader(path: Path) -> sqlite3.Connection:
    last = sqlite3.connect(
        f"{path.absolute().as_uri()}?mode=ro", uri=True, check_same_thread=False, timeout=0
    )
    try:
        # It writes nothing, so it needn't wait for the disk before it finds that out.
        last.execute("PRAGMA synchronous=OFF")
        last.execute("SELECT count(*) FROM sqlite_master").fetchone()  # opens the log
    except BaseException:
        last.close()
        raise
    return last


__all__ = ["close_with_log"]
