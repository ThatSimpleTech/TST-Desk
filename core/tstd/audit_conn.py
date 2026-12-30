"""Opening one connection to an audit database (TD-901, TD-5403, TD-5420)."""

from __future__ import annotations

import contextlib
import os
import sqlite3
import stat
import time
from pathlib import Path

from .data_version import read_only
from .logging import redact_secrets
from .sqlite_look import from_a_copy, has_log

#: How long a running audit store waits on a lock once open and migrated
#: (TD-5420, review round 10). Opening and migrating wait sqlite3's usual
#: 5 s for another opener; a running write waits 1 s, is kept and retried,
#: and a write already blocked when TST Desk quits fits the shutdown budget.
RUNNING_WAIT_MS = 1000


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


def connect(db_path: Path, wait_ms: int | None = None) -> sqlite3.Connection:
    """A WAL connection with foreign keys on; the file and its WAL files owner-only.

    ``wait_ms`` bounds every lock wait while opening, sqlite3's own and the
    WAL switch's, when not sqlite3's 5 s: a store closing must not wait 5 s
    to reconnect (review round 11).
    """
    memory = is_memory(db_path)
    if not memory:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        _create_owner_only(db_path)
    # check_same_thread=False: the TD-902 writer drives the store via
    # asyncio.to_thread, whose worker pool is not one fixed thread.
    # Safety comes from the writer's single drain task serializing
    # every call, not from sqlite's thread affinity.
    wait = 5.0 if wait_ms is None else wait_ms / 1000
    conn = sqlite3.connect(db_path, check_same_thread=False, timeout=wait)
    _wal(conn, wait)
    if not memory:
        # Owner-only (LIVE-08: it was 0644), with its WAL and shared-memory
        # files, which exist only once WAL is on. A file made by an older
        # version is narrowed here too.
        for suffix in ("", "-wal", "-shm"):
            with contextlib.suppress(OSError):
                os.chmod(db_path.with_name(db_path.name + suffix), 0o600)
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def open_read_only(path: Path) -> sqlite3.Connection:
    """``path`` opened read-only: nothing is migrated, written, checkpointed or created.

    ``mode=ro`` when a ``-wal`` is beside it, so its rows are read too. With
    none, ``mode=ro`` alone made SQLite create ``-wal`` and ``-shm`` beside a
    newer version's audit.db (UPGRADE-02: nothing there may change) or a
    kept copy; ``immutable=1`` creates nothing and there is no WAL to miss.
    Raises ``sqlite3.Error`` when it cannot be opened or is not a database.
    """
    path = Path(path).resolve()
    if not is_regular(path):
        # A FIFO would block the open; a directory holds no database (round 7).
        raise sqlite3.DatabaseError("unable to open database file: not a regular file")
    if read_only() is not None and has_log(path):
        return from_a_copy(path)  # not even a file beside it there (TD-5603)
    wal = path.with_name(path.name + "-wal").exists()
    uri = path.as_uri() + ("?mode=ro" if wal else "?mode=ro&immutable=1")
    conn = sqlite3.connect(uri, uri=True, timeout=5)
    try:
        conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
    except BaseException:
        conn.close()
        raise
    return conn


def is_regular(path: Path) -> bool:
    """``path`` is a regular file (followed through a link)."""
    try:
        return stat.S_ISREG(os.stat(path).st_mode)
    except OSError:
        return False


def opens_as_sqlite(path: Path) -> bool:
    try:
        open_read_only(path).close()
    except sqlite3.Error:
        return False
    return True


def is_closed(conn: sqlite3.Connection) -> bool:
    try:
        conn.total_changes  # noqa: B018 - raises on a closed connection
    except sqlite3.ProgrammingError:
        return True
    return False


def said(exc: BaseException | str) -> str:
    """What SQLite said, scrubbed and shown short: it can quote names and text from the file.

    Scrubbed before it is cut (TD-5421 review): cut first, a token quoted at
    the cut lost the tail its pattern needs, and its first part got out.
    """
    text = redact_secrets(str(exc) or type(exc).__name__)
    return text if len(text) <= 120 else text[:117] + "..."


def cannot_write(exc: sqlite3.Error) -> bool:
    """The log could not be written now; it is not changed or damaged, so it is not set aside.

    A lock held past the wait (another process writing for a long time) is
    one of these (TD-5403 review): this run keeps its log in memory. So is
    a connection already closed (review round 5): that is the handle, not
    the file.
    """
    text = str(exc).lower()
    if isinstance(exc, sqlite3.ProgrammingError):
        return "closed" in text
    return (
        "readonly" in text
        or "read-only" in text
        or "unable to open" in text
        or "database is locked" in text
    )


#: SQLITE_CORRUPT and SQLITE_NOTADB, the primary result codes of a damaged file.
_CORRUPT_CODES = (11, 26)


def is_corrupt(exc: BaseException) -> bool:
    """SQLite says the file is malformed or not a database at all."""
    if not isinstance(exc, sqlite3.DatabaseError):
        return False
    code = getattr(exc, "sqlite_errorcode", None)
    if isinstance(code, int) and code & 0xFF in _CORRUPT_CODES:
        return True
    text = str(exc).lower()
    return "malformed" in text or "not a database" in text or "corrupt" in text
