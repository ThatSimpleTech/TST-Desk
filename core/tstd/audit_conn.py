"""Opening one connection to an audit database (TD-901, TD-5403, TD-5420)."""

from __future__ import annotations

import contextlib
import os
import sqlite3
import time
from pathlib import Path


def is_memory(db_path: Path) -> bool:
    return str(db_path) == ":memory:"


def _wal(conn: sqlite3.Connection, wait: float = 5.0) -> None:
    """Switch to WAL, waiting for a second opener as sqlite's busy wait would.

    The journal-mode switch on a new file answers "database is locked" at
    once instead of waiting, so two openers racing on a fresh audit.db had
    one fail (TD-5403 review). It is retried for the connect timeout.
    """
    deadline = time.monotonic() + wait
    while True:
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            return
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc) or time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


def _create_owner_only(db_path: Path) -> None:
    """Make a new audit.db 0600 before sqlite opens it (TD-5420).

    SQLite gives its ``-wal`` and ``-shm`` files the database file's mode, so
    they are owner-only from their first byte too. An existing file is left
    for the chmod after opening.
    """
    with contextlib.suppress(FileExistsError):
        os.close(os.open(db_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))


def connect(db_path: Path) -> sqlite3.Connection:
    """A WAL connection with foreign keys on; the file and its WAL files owner-only."""
    memory = is_memory(db_path)
    if not memory:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        _create_owner_only(db_path)
    # check_same_thread=False: the TD-902 writer drives the store via
    # asyncio.to_thread, whose worker pool is not one fixed thread.
    # Safety comes from the writer's single drain task serializing
    # every call, not from sqlite's thread affinity.
    conn = sqlite3.connect(db_path, check_same_thread=False)
    _wal(conn)
    if not memory:
        # Owner-only (LIVE-08: it was 0644), with its WAL and shared-memory
        # files, which exist only once WAL is on. A file made by an older
        # version is narrowed here too.
        for suffix in ("", "-wal", "-shm"):
            with contextlib.suppress(OSError):
                os.chmod(db_path.with_name(db_path.name + suffix), 0o600)
    conn.execute("PRAGMA foreign_keys=ON")
    return conn
