"""Every audit write op lands whole, or is kept until it can (TD-5420, review round 7).

Items 1-4 of round 7: a lock (real, held by another connection, or injected
where a real one cannot be timed) raised anywhere in a write op, the
session attach included, keeps the whole op; kept ops are written in order
before the next write, never dropped for a missing session row, counted by
a spend read, and written at close or kept in ``audit.pending.jsonl`` for
the next start. Cap: an op that cannot be kept fails Doctor.
"""

from __future__ import annotations

import sqlite3
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from tests.audit_chain_helpers import kept_files, raw
from tstd import audit_pending
from tstd.audit import AuditStore, audit_db_path
from tstd.audit_conn import connect as real_connect
from tstd.audit_doctor import audit_doctor_row
from tstd.audit_open import open_audit_store
from tstd.audit_ops import WriteOp
from tstd.audit_pending import JOURNAL_FILE
from tstd.audit_queries import session_spend

_FORGE = "CREATE TRIGGER forge AFTER INSERT ON turns BEGIN SELECT 1; END;"


@pytest.fixture
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The audit.db path; every connection the store opens waits 50 ms on a lock, not 5 s."""

    def short(path: Path) -> sqlite3.Connection:
        conn = real_connect(path)
        conn.execute("PRAGMA busy_timeout=50")
        return conn

    monkeypatch.setattr("tstd.audit_guard.connect", short)
    return audit_db_path(tmp_path)


@contextmanager
def locked(db: Path) -> Iterator[None]:
    """A real write lock on the file at ``db``, held by another connection."""
    other = sqlite3.connect(db, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    try:
        yield
    finally:
        other.rollback()
        other.close()


def refuse(_path: Path) -> sqlite3.Connection:
    raise sqlite3.OperationalError("database is locked")


def short_waits(store: AuditStore) -> AuditStore:
    store._conn.execute("PRAGMA busy_timeout=50")
    return store


def set_aside_by_another_opener(db: Path) -> None:
    raw(db, _FORGE)
    AuditStore(db).close()


def turns(db: Path) -> list[tuple[str, int]]:
    conn = sqlite3.connect(db)
    try:
        return conn.execute("SELECT session_id, turn_index FROM turns ORDER BY id").fetchall()
    finally:
        conn.close()


def sessions(db: Path) -> list[str]:
    conn = sqlite3.connect(db)
    try:
        return [r[0] for r in conn.execute("SELECT session_id FROM sessions ORDER BY rowid")]
    finally:
        conn.close()


def turn(store: AuditStore, sid: str, index: int) -> None:
    store.append_turn(sid, index, "brain", 1, 0.0, 0.1, ts=float(index))


# ── Item 1 ────────────────────────────────────────────────────────────


def test_a_write_into_another_openers_locked_new_file_is_kept_with_its_session(db: Path) -> None:
    writer = short_waits(AuditStore(db))
    try:
        writer.record_session_attach("s1", "/ws", 1.0)
        turn(writer, "s1", 1)
        set_aside_by_another_opener(db)  # a new audit.db with no s1 row
        with locked(db), pytest.raises(sqlite3.OperationalError, match="locked"):
            turn(writer, "s1", 2)
        turn(writer, "s1", 3)  # the kept turn first, then this one, with s1's row
        assert sessions(db) == ["s1"]
        assert turns(db) == [("s1", 2), ("s1", 3)]
        assert len(kept_files(db)) == 1
        assert writer.verify_chain().first_bad is None
    finally:
        writer.close()


# ── Item 2 ────────────────────────────────────────────────────────────


def test_a_session_attach_a_lock_stops_is_kept_and_its_turns_land_after_it(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = AuditStore(db)
    try:
        writer.record_session_attach("s1", "/ws", 1.0)
        set_aside_by_another_opener(db)
        with monkeypatch.context() as m:
            m.setattr("tstd.audit_guard.connect", refuse)
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                writer.record_session_attach("s2", "/other", 5.0)
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                turn(writer, "s2", 1)
        turn(writer, "s2", 2)
        assert sessions(db) == ["s2"]
        assert turns(db) == [("s2", 1), ("s2", 2)]
        assert writer.verify_chain().lost == 0
    finally:
        writer.close()


def test_a_kept_turn_whose_session_row_was_never_written_here_writes_it_first(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = AuditStore(db)
    try:
        writer.record_session_attach("s1", "/ws", 1.0)
        set_aside_by_another_opener(db)
        with monkeypatch.context() as m:
            m.setattr("tstd.audit_guard.connect", refuse)
            for index in (1, 2):
                with pytest.raises(sqlite3.OperationalError):
                    turn(writer, "s1", index)
        turn(writer, "s1", 3)
        conn = sqlite3.connect(db)
        try:
            row = conn.execute("SELECT workspace_path, started_at FROM sessions").fetchall()
        finally:
            conn.close()
        assert row == [("/ws", 1.0)]  # the start this store knew, not a new clock
        assert turns(db) == [("s1", 1), ("s1", 2), ("s1", 3)]
    finally:
        writer.close()


# ── Item 3 ────────────────────────────────────────────────────────────


def test_a_lock_from_the_reopen_inside_a_write_keeps_the_write(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = AuditStore(db)
    try:
        writer.record_session_attach("s1", "/ws", 1.0)
        real = writer._transact
        calls: list[int] = []

        def moved_then_failed(op: WriteOp) -> int | None:
            if not calls:
                calls.append(1)
                set_aside_by_another_opener(db)  # after the structure check passed
                monkeypatch.setattr("tstd.audit_guard.connect", refuse)
                raise sqlite3.OperationalError("disk I/O error")
            return real(op)

        monkeypatch.setattr(writer, "_transact", moved_then_failed)
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            turn(writer, "s1", 1)
        monkeypatch.setattr("tstd.audit_guard.connect", real_connect)
        turn(writer, "s1", 2)
        assert turns(db) == [("s1", 1), ("s1", 2)]
    finally:
        writer.close()


# ── Item 4 ────────────────────────────────────────────────────────────


def _model_call(store: AuditStore, cost: float) -> None:
    store.append_model_call("s1", None, "brain", "m", 1, 0, 1, cost)


def _cost_in_file(db: Path) -> float:
    conn = sqlite3.connect(db)
    try:
        return float(conn.execute("SELECT COALESCE(SUM(cost), 0) FROM model_calls").fetchone()[0])
    finally:
        conn.close()


def test_a_spend_read_counts_kept_writes_and_writes_them_once_it_can(db: Path) -> None:
    writer = short_waits(AuditStore(db))
    try:
        writer.record_session_attach("s1", "/ws", 1.0)
        with locked(db):
            with pytest.raises(sqlite3.OperationalError):
                _model_call(writer, 9.0)
            assert session_spend(writer, "s1").by_tier == {"brain": 9.0}
        assert session_spend(writer, "s1").by_tier == {"brain": 9.0}  # written, read once
        assert _cost_in_file(db) == 9.0
    finally:
        writer.close()


def test_close_writes_the_kept_writes_when_the_path_is_free(db: Path) -> None:
    writer = short_waits(AuditStore(db))
    writer.record_session_attach("s1", "/ws", 1.0)
    with locked(db), pytest.raises(sqlite3.OperationalError):
        _model_call(writer, 9.0)
    writer.close()
    assert _cost_in_file(db) == 9.0
    assert not (db.parent / JOURNAL_FILE).exists()


def test_what_close_cannot_write_is_journaled_then_written_first_at_the_next_start(
    db: Path,
) -> None:
    writer = short_waits(AuditStore(db))
    writer.record_session_attach("s1", "/ws", 1.0)
    with locked(db):
        with pytest.raises(sqlite3.OperationalError):
            _model_call(writer, 9.0)
        report = writer.verify_chain()
        assert report.waiting == 1
        row = audit_doctor_row(report)
        assert row.status == "warn" and "1 audit write is waiting" in row.detail
        writer.close()
    journal = db.parent / JOURNAL_FILE
    assert stat.S_IMODE(journal.stat().st_mode) == 0o600
    assert len(journal.read_text().splitlines()) == 1
    reader = AuditStore(db)  # Doctor's reader never replays it, and says it waits
    try:
        assert reader.verify_chain().waiting == 1
    finally:
        reader.close()
    assert _cost_in_file(db) == 0.0
    store, _ = open_audit_store(db.parent)
    try:
        assert _cost_in_file(db) == 9.0
        assert not journal.exists()
        assert store.verify_chain().waiting == 0
    finally:
        store.close()


def test_a_journaled_write_whose_file_was_replaced_writes_its_session_from_the_journal(
    db: Path,
) -> None:
    writer = short_waits(AuditStore(db))
    writer.record_session_attach("s1", "/ws", 1.0)
    with locked(db):
        with pytest.raises(sqlite3.OperationalError):
            turn(writer, "s1", 1)
        writer.close()
    set_aside_by_another_opener(db)  # the next start has a file with no s1 row
    store, _ = open_audit_store(db.parent)
    try:
        assert sessions(db) == ["s1"]
        assert turns(db) == [("s1", 1)]
    finally:
        store.close()


# ── The cap ───────────────────────────────────────────────────────────


def test_an_op_that_cannot_be_kept_fails_doctor_saying_how_many(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(audit_pending, "MAX_PENDING", 2)
    writer = short_waits(AuditStore(db))
    try:
        writer.record_session_attach("s1", "/ws", 1.0)
        with locked(db):
            for cost in (1.0, 2.0, 3.0):
                with pytest.raises(sqlite3.OperationalError):
                    _model_call(writer, cost)
        report = writer.verify_chain()
        assert (report.waiting, report.lost) == (0, 1)
        assert _cost_in_file(db) == 3.0
        row = audit_doctor_row(report)
        assert row.status == "fail"
        assert row.detail.startswith("1 audit write could not be kept")
    finally:
        writer.close()
