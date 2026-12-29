"""The one write path of the audit store: every op lands whole, is kept, or is counted.

TD-5420, review rounds 7 and 8. :meth:`KeepingStore._write` is the only
way rows are written, session attaches included. When any lock or busy
error (or an unwritable folder) is raised anywhere in it (opening the path
afresh, checking its structure, the reopen inside a write, the
transaction), the whole op is kept in memory (:mod:`tstd.audit_pending`)
and the error raised. Kept ops are written, oldest first, before the next
write, before a spend read (which counts the ones still kept), before a
verification, and at close, while TST Desk runs.

Round 8 withdrew round 7's file of kept ops (``audit.pending.jsonl``): a
forged line in it was signed with the real key. Nothing reads or writes
it now; one a development build left is not touched. Close is bounded:
from :meth:`KeepingStore.begin_closing` on, SQLite waits
:data:`CLOSE_WAIT_MS` on a lock, not the running wait
(:data:`tstd.audit_conn.RUNNING_WAIT_MS`, 1 s; 5 s while opening and
migrating, review round 10), and once a lock is met the ops still to come
are kept without waiting again. Close tries the kept
ops once; what still cannot be written is lost, and how many (no row data)
goes into the note (:func:`tstd.audit_tamper.record_lost_at_quit`), so the
next start's Doctor fails naming them.

A write that fails for any other reason (SQLITE_FULL, an I/O error) is
not a lock, a changed file or a damaged one: it is counted lost, so
Doctor fails, and raised. A refused conflict (IntegrityError) is raised,
not counted: nothing was meant to be written.

A kept op is never dropped for a missing parent: each op writes its
session's start row first when the file has none (a new file after a
set-aside, or another opener's), from what this store knows of the
session or the details the op carries.
"""

from __future__ import annotations

import contextlib
import sqlite3
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

from .audit_chain import ChainReport
from .audit_conn import cannot_write, is_corrupt, is_memory, said
from .audit_guard import SET_ASIDE_LOCK, GuardedStore, _Failure
from .audit_hash import lenient_text
from .audit_insert import ChainTx
from .audit_ops import RowsOp, SessionOp, WriteOp, kept_spend, kept_tables
from .audit_pending import PendingWrites
from .audit_structure import StructureMismatch
from .audit_tamper import record_lost_at_quit
from .logging import get_logger
from .sqlite_close import close_by

log = get_logger("tstd.audit_keep")

#: How long SQLite waits on a lock once closing has begun, so close() stays
#: well inside the shutdown budget (``shutdown_budget.SHUTDOWN_BUDGET_SECONDS``).
CLOSE_WAIT_MS = 300


def cannot_yet(exc: BaseException) -> bool:
    """The op cannot land now (a lock, busy, an unwritable folder); it can later."""
    if isinstance(exc, OSError):
        return True
    return isinstance(exc, sqlite3.Error) and cannot_write(exc)


class KeepingStore(GuardedStore):
    """:class:`GuardedStore` with the keep-and-replay write path; see the module docstring."""

    def __init__(self, db_path: Path) -> None:
        self._pending = PendingWrites()
        self._write_lock = threading.RLock()
        # Set by begin_closing; ``_lost_at_close`` is how many were lost before it.
        self._closing = False
        self._locked_at_close = False
        self._lost_at_close = 0
        self._waits_short: sqlite3.Connection | None = None
        # The error the last kept op raised, so the writer can tell kept from lost.
        self._kept_error: BaseException | None = None
        super().__init__(db_path)

    def _folder(self) -> Path | None:
        return None if is_memory(self._db_path) else self._db_path.parent

    # ── Writing ────────────────────────────────────────────────────────

    def _write(self, op: WriteOp) -> int | None:
        """Land the kept ops, then ``op``; keep ``op`` behind them if anything cannot land yet."""
        with self._write_lock:
            if self._locked_at_close:
                # Closing, and audit.db was locked: close tries once more.
                quitting = sqlite3.OperationalError("database is locked (TST Desk is quitting)")
                # Past the cap the op is lost, not kept: the writer must say so (round 11).
                self._kept_error = quitting if self._pending.keep(op) else None
                raise quitting
            self._short_wait()
            try:
                self._land()
                self._ensure_structure()
                return self._write_one(op)
            except BaseException as exc:
                if self._guarded() and cannot_yet(exc):
                    self._kept_error = exc if self._pending.keep(op) else None
                    self._locked_at_close = self._closing
                elif isinstance(exc, Exception) and not isinstance(exc, sqlite3.IntegrityError):
                    self._pending.lose(1, f"an audit write could not be recorded: {said(exc)}")
                raise

    def was_kept(self, exc: BaseException) -> bool:
        """``exc`` is what the last write raised when it was kept for retry, not lost."""
        return self._kept_error is exc

    def _write_rows(self, op: RowsOp) -> int:
        rowid = self._write(op)
        if rowid is None:
            raise RuntimeError("an audit write of rows returned no rowid")
        return rowid

    def _apply(self, tx: ChainTx, op: WriteOp) -> int | None:
        """``op``'s rows, in the transaction ``tx``; the first row's rowid."""
        if isinstance(op, SessionOp):
            self._apply_session(tx, op)
            return None
        self._ensure_parent(tx, op)
        ids: list[int] = []
        for insert in op.inserts:
            values = {**insert.values, **{col: ids[i] for col, i in insert.refs.items()}}
            ids.append(tx.insert(insert.table, values))
        return ids[0] if ids else None

    def _session_in_file(self, session_id: str) -> tuple[bool, tuple[str, float] | None]:
        """Whether this file has the chat's start row, and its values if they can be read.

        A row edited past reading (a start time of 'x', a path that is not
        UTF-8) is there: it stands as the evidence, Doctor names it, and the
        chat's later writes go on rather than all being lost (review round 15).
        """
        with lenient_text(self._conn):
            row = self._conn.execute(
                "SELECT workspace_path, started_at FROM sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        if row is None:
            return False, None
        path, started = row
        if not isinstance(path, str) or isinstance(started, bytes | str) or started is None:
            return True, None
        try:
            path.encode("utf-8")  # read leniently: not UTF-8 holds lone surrogates
            return True, (path, float(started))
        except (TypeError, ValueError, OverflowError):
            return True, None

    def _apply_session(self, tx: ChainTx, op: SessionOp) -> None:
        """Insert the start row once; an existing row that matches stands, one that differs raises.

        In a file with no row for it, an attach writes the start this store
        already knows for that workspace, not the attach's own clock.
        """
        sid = op.session_id
        mine = (op.workspace, op.started_at)
        found, existing = self._session_in_file(sid)
        if found and existing is None:
            return  # a start row edited past reading stands (review round 15)
        if existing is not None:
            self._known_sessions[sid] = existing
            if existing == mine or (op.attach and existing[0] == op.workspace):
                return
            values = mine  # conflicts: IntegrityError, and nothing is committed
        else:
            known = self._known_sessions.get(sid)
            values = known if op.attach and known and known[0] == op.workspace else mine
            self._known_sessions[sid] = values
        tx.insert("sessions", _session_values(sid, values))

    def _ensure_parent(self, tx: ChainTx, op: RowsOp) -> None:
        """Write the session's start row first when this file has none (review round 7)."""
        sid = op.session_id
        if sid is None:
            return
        details = self._known_sessions.get(sid) or op.session
        if details is None or self._session_in_file(sid)[0]:
            return
        tx.insert("sessions", _session_values(sid, details))

    def _transact(self, op: WriteOp) -> int | None:
        with self._chain.transaction() as tx:
            return self._apply(tx, op)

    def _write_one(self, op: WriteOp) -> int | None:
        """``op`` in one chained transaction, in a new database if this one is not ours.

        The whole op runs again in a new database, so every id it hands out
        is that database's. A lock anywhere in here raises to :meth:`_write`,
        which keeps ``op``.
        """
        used = self._conn
        try:
            return self._transact(op)
        except (sqlite3.Error, StructureMismatch) as exc:
            if not self._guarded():
                raise
            failure: _Failure = exc
        with SET_ASIDE_LOCK:
            if self._conn is not used:
                # Another thread already moved this store on: write there.
                try:
                    return self._transact(op)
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
                    return self._transact(op)
                except (sqlite3.Error, StructureMismatch) as exc:
                    if not self._guarded():
                        raise
                    failure = exc
            self._replace(*self._verdict(failure), self._identity)
            return self._transact(op)

    # ── Kept ops ───────────────────────────────────────────────────────

    def _land(self) -> None:
        """Write every kept op, oldest first; a lock raises with the rest still kept.

        An op that fails otherwise can never be written (its session is
        unknown, it conflicts, the disk is full): it is counted, so Doctor
        fails, and the ops after it go on.
        """
        while (op := self._pending.head()) is not None:
            try:
                self._ensure_structure()
                self._write_one(op)
            except Exception as exc:
                if cannot_yet(exc):
                    raise
                self._pending.lose(1, f"a kept audit write could not be recorded: {said(exc)}")
            self._pending.done(op)

    def _land_kept(self) -> None:
        with self._write_lock:
            try:
                self._land()
            except Exception as exc:
                if not cannot_yet(exc):
                    raise

    def _kept_spend(self) -> sqlite3.Connection | None:
        return kept_spend(self._pending)

    def _kept_rows(self) -> sqlite3.Connection | None:
        return kept_tables(self._pending, self._next_rowids()) if len(self._pending) else None

    def _next_rowids(self) -> dict[str, int]:
        """The row number each chained table's next insert gets in the open file.

        AUTOINCREMENT gives one past both the newest row and the sequence.
        Unreadable (the file is locked or changed), the kept rows number from
        1, as before: a page may then show a landed row twice, never skip it.
        """
        from .audit_schema import DATA_COLUMNS, ROWID_ALIAS

        try:
            seqs = {
                str(name): seq
                for name, seq in self._conn.execute("SELECT name, seq FROM sqlite_sequence")
                if isinstance(seq, int)
            }
            out: dict[str, int] = {}
            for table in DATA_COLUMNS:
                if ROWID_ALIAS.get(table) != "id":
                    continue  # sessions and allowed_calls take no number of their own
                newest = self._conn.execute(f"SELECT MAX(rowid) FROM {table}").fetchone()[0]
                newest = newest if isinstance(newest, int) else 0
                out[table] = max(newest, seqs.get(table, 0)) + 1
            return out
        except sqlite3.Error:
            return {}

    # ── Closing ────────────────────────────────────────────────────────

    def begin_closing(self) -> None:
        """From now on wait briefly on a lock; what is lost from here is lost at quit.

        Any thread: it only sets flags; the writer applies the short wait to
        its connection itself (:meth:`_short_wait`).
        """
        if not self._closing:
            self._lost_at_close = self._pending.lost
            self._busy_ms = CLOSE_WAIT_MS
            self._closing = True

    def _short_wait(self) -> None:
        """Once closing, the open connection waits :data:`CLOSE_WAIT_MS` on a lock."""
        if not self._closing or self._waits_short is self._conn:
            return
        with contextlib.suppress(sqlite3.Error):
            self._conn.execute(f"PRAGMA busy_timeout={CLOSE_WAIT_MS}")
        self._waits_short = self._conn

    def _close_keeping(self, until: float | None = None) -> None:
        """Try the kept ops once, briefly; count and note the rest as lost; close.

        Never raises, and returns within a few short waits.
        """
        self.begin_closing()
        with self._write_lock:
            self._short_wait()
            self._land_kept()
            left = len(self._pending.clear())
            if left:
                self._pending.lose(left, "kept audit writes could not be saved at quit")
            lost = self._pending.lost - self._lost_at_close
            folder = self._folder()
            if lost and folder is not None:
                record_lost_at_quit(folder, lost)
            if until is not None:
                with contextlib.suppress(sqlite3.Error):
                    close_by(self._conn, self._live, until)
            self._drop()

    def verify_chain(self) -> ChainReport:
        """As :meth:`GuardedStore.verify_chain`, after the kept ops land, saying how many wait."""
        self._land_kept()
        report = super().verify_chain()
        return replace(report, waiting=len(self._pending), lost=self._pending.lost)


def _session_values(session_id: str, details: tuple[str, float]) -> dict[str, Any]:
    return {"session_id": session_id, "workspace_path": details[0], "started_at": details[1]}
