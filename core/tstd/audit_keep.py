"""The one write path of the audit store: every op lands whole, or is kept (TD-5420, round 7).

Recording never stops: every write op lands, whole and in order, in the
file at the path, or, when it cannot yet, is kept until it can, and
survives a restart. So :meth:`KeepingStore._write` is the only way rows
are written, session attaches included. When any lock or busy error (or
an unwritable folder) is raised anywhere in it (opening the path afresh,
checking its structure, the reopen inside a write, the transaction), the
whole op is kept (:mod:`tstd.audit_pending`) and the error raised. Kept
ops are written, oldest first, before the next write, before a spend read
(which counts the ones still kept), before a verification, and at close;
what still cannot be written at close goes to ``audit.pending.jsonl``,
which the daemon replays first at its next start.

A kept op is never dropped for a missing parent: each op writes its
session's start row first when the file has none (a new file after a
set-aside, or another opener's), from what this store knows of the
session or the details the op carries.
"""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

from .audit_chain import ChainReport
from .audit_conn import cannot_write, is_corrupt, is_memory, said
from .audit_guard import SET_ASIDE_LOCK, GuardedStore, _Failure
from .audit_insert import ChainTx
from .audit_ops import RowsOp, SessionOp, WriteOp, kept_spend
from .audit_pending import (
    PendingWrites,
    read_journal,
    remove_journal,
    waiting_in_journal,
    write_journal,
)
from .audit_structure import StructureMismatch
from .audit_tamper import record_note
from .logging import get_logger

log = get_logger("tstd.audit_keep")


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
        # The ops read from the journal and not yet written; None when it was not read.
        self._from_journal: list[WriteOp] | None = None
        super().__init__(db_path)

    def _folder(self) -> Path | None:
        return None if is_memory(self._db_path) else self._db_path.parent

    # ── Writing ────────────────────────────────────────────────────────

    def _write(self, op: WriteOp) -> int | None:
        """Land the kept ops, then ``op``; keep ``op`` behind them if anything cannot land yet."""
        with self._write_lock:
            try:
                self._land()
                self._ensure_structure()
                return self._write_one(op)
            except BaseException as exc:
                if self._guarded() and cannot_yet(exc):
                    self._pending.keep(op)
                raise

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

    def _session_in_file(self, session_id: str) -> tuple[str, float] | None:
        row = self._conn.execute(
            "SELECT workspace_path, started_at FROM sessions WHERE session_id = ?", (session_id,)
        ).fetchone()
        return None if row is None else (str(row[0]), float(row[1]))

    def _apply_session(self, tx: ChainTx, op: SessionOp) -> None:
        """Insert the start row once; an existing row that matches stands, one that differs raises.

        In a file with no row for it, an attach writes the start this store
        already knows for that workspace, not the attach's own clock.
        """
        sid = op.session_id
        mine = (op.workspace, op.started_at)
        existing = self._session_in_file(sid)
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
        if details is None or self._session_in_file(sid) is not None:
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
        unknown, or it conflicts): it is counted, so Doctor fails, and the
        ops after it go on.
        """
        try:
            while (op := self._pending.head()) is not None:
                try:
                    self._ensure_structure()
                    self._write_one(op)
                except Exception as exc:
                    if cannot_yet(exc):
                        raise
                    self._pending.lose(1, f"a kept audit write could not be recorded: {said(exc)}")
                self._pending.done(op)
        finally:
            self._sync_journal()

    def _land_kept(self) -> None:
        with self._write_lock:
            try:
                self._land()
            except Exception as exc:
                if not cannot_yet(exc):
                    raise

    def _kept_spend(self) -> sqlite3.Connection | None:
        return kept_spend(self._pending)

    def replay_journal(self) -> None:
        """Keep the ops ``audit.pending.jsonl`` holds ahead of any other, and write them.

        Called once by the daemon at start. A run that records in memory
        leaves the journal for a run that has the file.
        """
        folder = self._folder()
        if folder is None or not self._guarded():
            return
        with self._write_lock:
            try:
                ops = read_journal(folder)
            except ValueError as exc:
                log.warning("the audit journal could not be read", extra={"extra_fields": {}})
                record_note(folder, "", f"audit writes kept at the last close were lost: {exc}")
                return
            if ops is None:
                return
            self._pending.keep_first(ops)
            self._from_journal = ops
            self._land_kept()

    def _sync_journal(self) -> None:
        """The journal holds only the ops read from it that are still kept."""
        loaded = self._from_journal
        folder = self._folder()
        if loaded is None or folder is None:
            return
        kept = {id(op) for op in self._pending}
        left = [op for op in loaded if id(op) in kept]
        if len(left) == len(loaded) and left:
            return
        try:
            if left:
                write_journal(folder, left)
            else:
                remove_journal(folder)
        except OSError as exc:
            log.warning(
                "the audit journal could not be updated",
                extra={"extra_fields": {"error": exc.strerror or type(exc).__name__}},
            )
            return
        self._from_journal = left or None

    def _journal_rest(self) -> None:
        """At close: what is still kept goes to the journal, after any journal not read here."""
        ops = self._pending.clear()
        folder = self._folder()
        if not ops:
            return
        if folder is None:
            self._pending.lose(len(ops), "audit writes kept in a memory log were not recorded")
            return
        ops = [self._with_session(op) for op in ops]
        earlier: list[WriteOp] = []
        if self._from_journal is None:
            try:
                earlier = read_journal(folder) or []
            except ValueError as exc:
                record_note(folder, "", f"audit writes kept at an earlier close were lost: {exc}")
        try:
            write_journal(folder, earlier + ops)
        except OSError as exc:
            why = f"{len(ops)} audit writes could not be kept in {folder.name}: " + (
                exc.strerror or type(exc).__name__
            )
            self._pending.lose(len(ops), why)
            record_note(folder, "", why)

    def _with_session(self, op: WriteOp) -> WriteOp:
        if isinstance(op, RowsOp) and op.session is None and op.session_id is not None:
            return replace(op, session=self._known_sessions.get(op.session_id))
        return op

    def _close_keeping(self) -> None:
        """Try to write the kept ops; journal the rest; close the connection."""
        with self._write_lock:
            self._land_kept()
            self._journal_rest()
            self._drop()

    def verify_chain(self) -> ChainReport:
        """As :meth:`GuardedStore.verify_chain`, after the kept ops land, saying how many wait."""
        self._land_kept()
        report = super().verify_chain()
        waiting = len(self._pending)
        folder = self._folder()
        if folder is not None and self._from_journal is None:
            waiting += waiting_in_journal(folder)
        return replace(report, waiting=waiting, lost=self._pending.lost)


def _session_values(session_id: str, details: tuple[str, float]) -> dict[str, Any]:
    return {"session_id": session_id, "workspace_path": details[0], "started_at": details[1]}
