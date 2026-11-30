"""The audit store's connection: opened, its structure checked, set aside when changed.

TD-5420, review rounds 3 and 4. :class:`GuardedStore` is the base of
:class:`tstd.audit.AuditStore`. Its structure (:mod:`tstd.audit_structure`)
is checked when it opens, after migrations, and again before a write or a
verification whenever ``PRAGMA schema_version`` moved since the last check
or the file at the path is not the one open, and whenever a write fails.
Each chained insert is also read back by its rowid.

A file that is not the database TST Desk made is set aside
(:mod:`tstd.audit_tamper`): as ``tampered`` when SQLite opens it with a
different structure, as ``damaged`` when SQLite cannot read it (garbage
renamed over it, a malformed page). A write that fails "malformed" is
first tried once more on a reopened connection, since a table rebuilt
behind this connection's back reads that way from its stale schema. A new
database is started at once and the whole pending write goes into it, so
recording never stops and its rows stay consistent with each other. The
whole of it (detect, rename, note, reopen, retry) runs under one
process-wide lock. A folder a newer version wrote is not checked: the
daemon keeps that log in memory (UPGRADE-02).

If the new database cannot be used either (the old one could not be moved,
or it differs too), this run records in memory, and Doctor says so.
"""

from __future__ import annotations

import contextlib
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import TypeVar

from .audit_chain import Chain, ChainReport
from .audit_conn import cannot_write, connect, is_corrupt, is_memory, open_read_only, said
from .audit_insert import ChainTx
from .audit_spend import unreadable_files
from .audit_structure import StructureMismatch, schema_cookie, structure_problem
from .audit_tamper import (
    UNMOVED,
    Kind,
    TamperNote,
    file_identity,
    read_notes,
    record_note,
    set_aside_kept,
)
from .data_version import read_only
from .logging import get_logger

log = get_logger("tstd.audit_guard")

_T = TypeVar("_T")
MEMORY = Path(":memory:")
IN_MEMORY_WHY = "a new audit.db could not be started either, so this run records in memory only"
#: Held for the whole of a set-aside, by every store in the process (review round 4).
SET_ASIDE_LOCK = threading.RLock()
_Failure = sqlite3.Error | StructureMismatch


def _closed(conn: sqlite3.Connection) -> bool:
    try:
        conn.total_changes  # noqa: B018 - raises on a closed connection
    except sqlite3.ProgrammingError:
        return True
    return False


def _opens_as_sqlite(path: Path) -> bool:
    try:
        open_read_only(path).close()
    except sqlite3.Error:
        return False
    return True


class GuardedStore:
    """Owns the connection and its :class:`Chain`; see the module docstring."""

    _conn: sqlite3.Connection
    _chain: Chain

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        # Where rows go: the path, or memory once a new file could not be used.
        self._live = db_path
        self._cookie: int | None = None
        self._identity: tuple[int, int] | None = None
        # Sessions this store recorded or saw, so a new database holds the
        # rows their later inserts refer to (sessions is a foreign key).
        self._known_sessions: dict[str, tuple[str, float]] = {}
        self._open()
        self._ensure_structure(force=True)

    def _apply_migrations(self, conn: sqlite3.Connection) -> None:
        raise NotImplementedError

    def _connect(self) -> sqlite3.Connection:
        conn = connect(self._live)
        try:
            self._apply_migrations(conn)
        except BaseException:
            conn.close()
            raise
        return conn

    def _adopt(self, conn: sqlite3.Connection) -> None:
        memory = is_memory(self._live)
        self._conn = conn
        self._chain = Chain(conn, None if memory else self._db_path.parent)
        self._identity = None if memory else file_identity(self._live)
        self._cookie = None

    def _open(self) -> None:
        """Open the path with no usable connection held (at start, or after a set-aside)."""
        # The file a failed open was trying is the one to set aside.
        self._identity = None if is_memory(self._live) else file_identity(self._live)
        self._adopt(self._connect())

    def _reopen(self) -> None:
        """Open what is at the path now; the old connection stays until the new one works.

        Review round 5: closing first left a closed handle when the open hit
        a lock, and the next write's "closed database" set a healthy file
        aside. A lock or an unopenable path keeps the old connection and
        identity, so the next write tries again.
        """
        target = None if is_memory(self._live) else file_identity(self._live)
        try:
            conn = self._connect()
        except sqlite3.Error as exc:
            if not cannot_write(exc):
                # The file at the path is what failed: it is the one to set aside.
                self._identity = target
            raise
        old = self._conn
        self._adopt(conn)
        with contextlib.suppress(sqlite3.Error):
            old.close()
        self._carry_sessions()

    def _guarded(self) -> bool:
        return not is_memory(self._live) and read_only() is None

    def _problem(self) -> str | None:
        why = structure_problem(self._conn)
        if why is None:
            return None
        from .audit import MIGRATIONS

        try:
            claimed = self._conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
        except sqlite3.Error:
            return why
        if claimed and isinstance(claimed[0], int) and claimed[0] > len(MIGRATIONS):
            # Only data_version.json says a newer version wrote the folder;
            # a row in the file claiming it is not believed.
            why += f" (it claims schema version {claimed[0]}, newer than this build's)"
        return why

    def _ensure_structure(self, force: bool = False) -> None:
        """Check the structure if it may have changed; set the file aside if it is not ours."""
        if not self._guarded():
            return
        try:
            if file_identity(self._live) != self._identity or _closed(self._conn):
                # Another opener set it aside, it was removed, or something
                # else is at the path now: open what is there. A closed
                # handle is opened again, never taken for a changed file.
                force = True
                self._reopen()
            cookie = schema_cookie(self._conn)
            if not force and cookie == self._cookie:
                return
            why = self._problem()
        except sqlite3.Error as exc:
            if cannot_write(exc):
                raise
            self._recover(exc)
            return
        if why is None:
            self._cookie = cookie
            return
        self._recover(StructureMismatch(why))

    def _follow(self) -> _Failure | None:
        """Reopen what is at the path now and check it; what is wrong with it, if anything."""
        try:
            self._reopen()
            why = self._problem()
        except sqlite3.Error as exc:
            if cannot_write(exc):
                raise
            return exc
        if why is not None:
            return StructureMismatch(why)
        self._cookie = schema_cookie(self._conn)
        return None

    def _verdict(self, failure: _Failure) -> tuple[Kind, str]:
        """What ``failure`` says about the file; re-raises it when it says nothing about it.

        A lock or an unwritable folder is not a changed file, and an insert
        that fails while the structure is intact is a real conflict.
        """
        if isinstance(failure, StructureMismatch):
            return "tampered", failure.why
        if cannot_write(failure):
            raise failure
        if is_corrupt(failure):
            return "damaged", f"SQLite cannot read it as a database ({said(failure)})"
        try:
            # An insert that fails may be the structure (a unique index, a
            # sequence at its ceiling).
            why = self._problem()
        except sqlite3.Error as exc:
            if cannot_write(exc):
                raise failure from exc
            if not _opens_as_sqlite(self._live):
                return "damaged", f"SQLite cannot read it as a database ({said(exc)})"
            return "tampered", f"its structure could not be read ({said(exc)})"
        if why is None:
            raise failure
        return "tampered", why

    def _recover(self, failure: _Failure) -> None:
        """Set the file aside for ``failure`` and go on in a new one, unless another opener did."""
        with SET_ASIDE_LOCK:
            if file_identity(self._live) != self._identity:
                moved = self._follow()
                if moved is None:
                    return
                failure = moved
            self._replace(*self._verdict(failure))

    def _replace(self, kind: Kind, why: str) -> None:
        """Set the database aside as evidence and go on in a new one. Hold the lock."""
        with contextlib.suppress(sqlite3.Error):
            self._conn.close()
        if self._identity is not None and file_identity(self._live) == self._identity:
            kept = set_aside_kept(self._live, kind)
            if kept is None:
                why = f"{UNMOVED}: {why}"
            record_note(self._db_path.parent, kept.name if kept is not None else "", why)
        try:
            self._open()
            usable = self._problem() is None
        except (sqlite3.Error, OSError) as exc:
            log.warning(
                "a new audit log could not be opened", extra={"extra_fields": {"error": str(exc)}}
            )
            usable = False
        if not usable:
            with contextlib.suppress(sqlite3.Error, AttributeError):
                self._conn.close()
            log.warning("a new audit log could not be started; this run records in memory")
            self._live = MEMORY
            self._open()
        else:
            self._cookie = schema_cookie(self._conn)
        self._carry_sessions()

    def _carry_sessions(self) -> None:
        for session_id, (workspace, started_at) in self._known_sessions.items():
            try:
                with self._chain.transaction() as tx:
                    found = self._conn.execute(
                        "SELECT 1 FROM sessions WHERE session_id = ?", (session_id,)
                    ).fetchone()
                    if found is None:
                        tx.insert(
                            "sessions",
                            {
                                "session_id": session_id,
                                "workspace_path": workspace,
                                "started_at": started_at,
                            },
                        )
            except (sqlite3.Error, StructureMismatch) as exc:
                log.warning(
                    "a session was not carried into the new audit log",
                    extra={"extra_fields": {"error": str(exc)}},
                )

    def _transact(self, fn: Callable[[ChainTx], _T]) -> _T:
        with self._chain.transaction() as tx:
            return fn(tx)

    def _write(self, fn: Callable[[ChainTx], _T]) -> _T:
        """Run ``fn`` in one chained transaction, in a new database if this one is not ours.

        ``fn`` is the whole writer op (a turn and its model calls are one),
        so when it is run again in a new database every id it hands out is
        that database's.
        """
        self._ensure_structure()
        used = self._conn
        try:
            return self._transact(fn)
        except (sqlite3.Error, StructureMismatch) as exc:
            if not self._guarded():
                raise
            failure: _Failure = exc
        with SET_ASIDE_LOCK:
            if self._conn is not used:
                # Another thread already moved this store on: write there.
                try:
                    return self._transact(fn)
                except (sqlite3.Error, StructureMismatch) as exc:
                    if not self._guarded():
                        raise
                    failure = exc
            if file_identity(self._live) != self._identity or is_corrupt(failure):
                # Another opener moved the file, or this connection's schema
                # is stale (a table rebuilt behind its back, with the schema
                # version put back, reads as malformed): open what is at the
                # path now, check it, and try once more.
                moved = self._follow()
                if moved is None:
                    try:
                        return self._transact(fn)
                    except (sqlite3.Error, StructureMismatch) as exc:
                        failure = exc
                else:
                    failure = moved
            self._replace(*self._verdict(failure))
            return self._transact(fn)

    def verify_chain(self) -> ChainReport:
        """Check the whole chain and name the first row that does not hold.

        The structure is checked first, and every audit.db set aside in
        this folder is reported, with each kept file that cannot be read.
        Can take a while on a large log and may wait on the keychain: call
        it from a worker thread.
        """
        self._ensure_structure()
        report = self._chain.verify()
        if is_memory(self._db_path):
            return report
        folder = self._db_path.parent
        notes = read_notes(folder)
        if is_memory(self._live):
            notes += (TamperNote("", IN_MEMORY_WHY, ""),)
        unreadable = tuple(unreadable_files(folder, live_too=is_memory(self._live)))
        return replace(report, set_aside=notes, unreadable=unreadable)
