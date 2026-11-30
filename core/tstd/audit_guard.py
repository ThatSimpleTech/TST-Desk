"""The audit store's connection: opened, its structure checked, set aside when changed.

TD-5420, review round 3. :class:`GuardedStore` is the base of
:class:`tstd.audit.AuditStore`. Its structure (:mod:`tstd.audit_structure`)
is checked when it opens, after migrations, and again before a write or a
verification whenever ``PRAGMA schema_version`` moved since the last check,
or whenever an insert fails. Each chained insert is also read back by its
rowid. Any difference sets the database aside (:mod:`tstd.audit_tamper`)
and a new one is started at once; the pending write goes into it, so
recording never stops. A folder a newer version wrote is not checked: the
daemon keeps that log in memory (UPGRADE-02).

If the new database cannot be used either (the old one could not be moved,
or it differs too), this run records in memory, and Doctor says so.
"""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import TypeVar

from .audit_chain import Chain, ChainReport
from .audit_conn import connect, is_memory
from .audit_insert import ChainTx
from .audit_structure import StructureMismatch, schema_cookie, structure_problem
from .audit_tamper import (
    TamperNote,
    file_identity,
    read_notes,
    record_note,
    set_aside_tampered,
)
from .data_version import read_only
from .logging import get_logger

log = get_logger("tstd.audit_guard")

_T = TypeVar("_T")
MEMORY = Path(":memory:")
IN_MEMORY_WHY = "a new audit.db could not be started either, so this run records in memory only"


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

    def _open(self) -> None:
        conn = connect(self._live)
        try:
            self._apply_migrations(conn)
        except BaseException:
            conn.close()
            raise
        self._conn = conn
        memory = is_memory(self._live)
        self._chain = Chain(conn, None if memory else self._db_path.parent)
        self._identity = None if memory else file_identity(self._live)
        self._cookie = None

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
        """Check the structure if it may have changed; set the file aside if it did."""
        if not self._guarded():
            return
        if file_identity(self._live) != self._identity:
            # Another opener set it aside (or it was removed): use what is there now.
            self._conn.close()
            self._open()
            self._carry_sessions()
            force = True
        cookie = schema_cookie(self._conn)
        if not force and cookie == self._cookie:
            return
        why = self._problem()
        if why is None:
            self._cookie = cookie
            return
        self._replace(why)

    def _replace(self, why: str) -> None:
        """Set the database aside as evidence and go on in a new one."""
        self._conn.close()
        if self._identity is not None and file_identity(self._live) == self._identity:
            kept = set_aside_tampered(self._live)
            if kept is None:
                why = f"audit.db, which could not be moved, so it was left in place: {why}"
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
            with contextlib.suppress(sqlite3.Error):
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

    def _write(self, fn: Callable[[ChainTx], _T]) -> _T:
        """Run ``fn`` in one chained transaction, in a new database if this one changed."""
        self._ensure_structure()
        try:
            with self._chain.transaction() as tx:
                return fn(tx)
        except StructureMismatch as exc:
            if not self._guarded():
                raise
            why = exc.why
        except sqlite3.Error:
            if not self._guarded():
                raise
            # An insert that fails may be the structure (a unique index, a
            # sequence at its ceiling); a real conflict re-raises.
            found = self._problem()
            if found is None:
                raise
            why = found
        self._replace(why)
        with self._chain.transaction() as tx:
            return fn(tx)

    def verify_chain(self) -> ChainReport:
        """Check the whole chain and name the first row that does not hold.

        The structure is checked first, and every audit.db set aside in
        this folder is reported. Can take a while on a large log and may
        wait on the keychain: call it from a worker thread.
        """
        self._ensure_structure()
        report = self._chain.verify()
        if is_memory(self._db_path):
            return report
        notes = read_notes(self._db_path.parent)
        if is_memory(self._live):
            notes += (TamperNote("", IN_MEMORY_WHY, ""),)
        return replace(report, set_aside=notes)
