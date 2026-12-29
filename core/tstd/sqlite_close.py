"""Closing a database at a quit, however busy the disk is (TD-5603).

SQLite empties its write-ahead log into the database when the last connection to
it closes, and waits for the disk while it does. A quit closes the audit log, the
search file, and two databases for each project with undo, one after the other: with a
busy disk that alone took longer than the whole quit may take, and the engine was
killed in the middle of it.

So a quit has a moment until which it empties the logs. After it they stay beside their
databases. Nothing is missing then: what is committed is in the log, as it is after a kill,
and the next start reads it from there and empties the log in its own time.
"""

from __future__ import annotations

import contextlib
import os
import sqlite3
import time
from pathlib import Path

from .data_version import read_only


def close_by(db: sqlite3.Connection, path: Path, until: float) -> None:
    """Close *db*, the last connection to the database at *path*. Its log is emptied when
    the disk answers before *until* (``time.monotonic``), and else stays beside it.

    The last to close is then a connection that may only read. It can't empty the log into
    the database, so SQLite leaves both as they are. Closed the usual way when that can't be.
    """
    log = path.with_name(path.name + "-wal")
    last: sqlite3.Connection | None = None
    # A newer version's folder (UPGRADE-02): not even a file beside the database is made there.
    if read_only() is None and log.exists() and not _answers(log, until):
        with contextlib.suppress(sqlite3.Error):
            last = _reader(path)
    try:
        db.close()
    finally:
        if last is not None:
            last.close()


def _answers(log: Path, until: float) -> bool:
    """Whether the disk has the log before *until*: the first of the waits, which makes the
    next one short. SQLite holds no lock on this file that opening it here could end."""
    if time.monotonic() >= until:
        return False
    with contextlib.suppress(OSError), log.open("rb+") as file:
        os.fsync(file.fileno())
    return time.monotonic() < until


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


__all__ = ["close_by"]
