"""The audit store's connection: opened, its structure checked, set aside when changed.

TD-5420, review rounds 3 to 6. :class:`GuardedStore` is the base of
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

Round 6: the file at the path is the log. A connection whose file is no
longer the one at the path (by device and inode, stat'ed when it was
opened) is closed, never written through or judged; the path is opened
afresh and judged by its own content. A lock then keeps the write for the
next one (:mod:`tstd.audit_pending`).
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
from .audit_conn import (
    cannot_write,
    connect,
    is_closed,
    is_corrupt,
    is_memory,
    opens_as_sqlite,
    said,
)
from .audit_insert import ChainTx
from .audit_pending import PendingWrites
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


def _unopened(failure: sqlite3.Error, path: Path) -> tuple[Kind, str]:
    """What a file that failed to open twice is, judged by its own content."""
    if not is_corrupt(failure) and opens_as_sqlite(path):
        return "tampered", f"it opens as SQLite but not as this build's audit log ({said(failure)})"
    return "damaged", f"SQLite cannot read it as a database ({said(failure)})"


class GuardedStore:
    """Owns the connection and its :class:`Chain`; see the module docstring."""

    _conn: sqlite3.Connection
    _chain: Chain

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        # Where rows go: the path, or memory once a new file could not be used.
        self._live = db_path
        self._cookie: int | None = None
        # The file the connection has open (device, inode), stat'ed when it was opened.
        self._identity: tuple[int, int] | None = None
        # Sessions this store recorded or saw, so a new database holds the
        # rows their later inserts refer to (sessions is a foreign key).
        self._known_sessions: dict[str, tuple[str, float]] = {}
        # Writes a lock on the path kept from landing: written first next time.
        self._pending = PendingWrites()
        self._open()
        self._ensure_structure(force=True)

    def _apply_migrations(self, conn: sqlite3.Connection) -> None:
        raise NotImplementedError

    def _connect(self) -> tuple[sqlite3.Connection, tuple[int, int] | None]:
        """A migrated connection to the path, and the file it has open.

        The path is stat'ed before SQLite opens it: if another file is put
        there in between, the two differ and the next check opens the path
        again, rather than taking the other file for the one open.
        """
        memory = is_memory(self._live)
        before = None if memory else file_identity(self._live)
        conn = connect(self._live)
        try:
            self._apply_migrations(conn)
        except BaseException:
            conn.close()
            raise
        if memory:
            return conn, None
        return conn, before if before is not None else file_identity(self._live)

    def _adopt(self, conn: sqlite3.Connection, identity: tuple[int, int] | None) -> None:
        self._conn = conn
        self._chain = Chain(conn, None if is_memory(self._live) else self._db_path.parent)
        self._identity = identity
        self._cookie = None

    def _open(self) -> None:
        self._adopt(*self._connect())

    def _current(self) -> bool:
        """The connection is open, on the file at the path now."""
        if is_memory(self._live):
            return not is_closed(self._conn)
        return file_identity(self._live) == self._identity and not is_closed(self._conn)

    def _drop(self) -> None:
        with contextlib.suppress(sqlite3.Error):
            self._conn.close()

    def _try_connect(self) -> sqlite3.Error | None:
        try:
            self._adopt(*self._connect())
        except sqlite3.Error as exc:
            if cannot_write(exc):
                raise
            return exc
        return None

    def _open_path(self) -> None:
        """Open the file at the path afresh and judge it by its own content. Hold the lock.

        Review round 6: the connection held before is closed first. Its file
        is no longer the log (moved, replaced, or its handle closed), so
        nothing is written through it and it is never judged: round 5 kept
        it after a failed reopen, and the next write went into an unlinked
        or kept file. A failed open is tried once more, so one passing
        error is not a changed file; if it fails again, that file is set
        aside, ``tampered`` when it opens as SQLite, ``damaged`` when not.
        A lock raises with no connection open: the next write tries again.
        """
        self._drop()
        failure = self._try_connect()
        if failure is not None:
            # The file this attempt opens is the one judged, and set aside.
            target = file_identity(self._live)
            failure = self._try_connect()
        if failure is not None:
            self._replace(*_unopened(failure, self._live), target)
            return
        try:
            why = self._problem()
        except sqlite3.Error as exc:
            if cannot_write(exc):
                raise
            self._replace(*self._verdict(exc), self._identity)
            return
        if why is not None:
            self._replace("tampered", why, self._identity)
            return
        self._cookie = schema_cookie(self._conn)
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
            if not self._current():
                # Another opener set it aside, it was removed, something else
                # is at the path now, or the handle was closed: open the path.
                with SET_ASIDE_LOCK:
                    if not self._current():
                        self._open_path()
                return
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
            if not opens_as_sqlite(self._live):
                return "damaged", f"SQLite cannot read it as a database ({said(exc)})"
            return "tampered", f"its structure could not be read ({said(exc)})"
        if why is None:
            raise failure
        return "tampered", why

    def _recover(self, failure: _Failure) -> None:
        """Set the file aside for ``failure`` and go on in a new one, unless another opener did.

        ``failure`` is the open connection's: it is only believed while that
        connection's file is still the one at the path.
        """
        with SET_ASIDE_LOCK:
            if not self._current():
                self._open_path()
                return
            self._replace(*self._verdict(failure), self._identity)

    def _replace(self, kind: Kind, why: str, identity: tuple[int, int] | None) -> None:
        """Set the file ``identity`` aside as evidence and go on in a new one. Hold the lock.

        It is renamed only while it is still the file at the path.
        """
        self._drop()
        if identity is not None and file_identity(self._live) == identity:
            kept = set_aside_kept(self._live, kind)
            if kept is None:
                why = f"{UNMOVED}: {why}"
            record_note(self._db_path.parent, kept.name if kept is not None else "", why)
        self._start_new()

    def _start_new(self) -> None:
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
        that database's. When the path is locked while it is being opened
        afresh, ``fn`` is kept and written first on the next write (review
        round 6), and the lock is raised; it is written nowhere else.
        """
        try:
            self._ensure_structure()
        except sqlite3.Error as exc:
            if self._guarded() and cannot_write(exc):
                self._pending.keep(fn)
            raise
        if len(self._pending):
            self._pending.land(self._write_one, fn)
        return self._write_one(fn)

    def _write_one(self, fn: Callable[[ChainTx], _T]) -> _T:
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
            if not self._current() or is_corrupt(failure):
                # Another opener moved the file, or this connection's schema
                # is stale (a table rebuilt behind its back, with the schema
                # version put back, reads as malformed): open what is at the
                # path afresh, judge it, and try once more.
                self._open_path()
                try:
                    return self._transact(fn)
                except (sqlite3.Error, StructureMismatch) as exc:
                    if not self._guarded():
                        raise
                    failure = exc
            self._replace(*self._verdict(failure), self._identity)
            return self._transact(fn)

    def _discard_pending(self) -> None:
        self._pending.discard()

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
