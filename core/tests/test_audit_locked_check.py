"""A check that meets another program's lock says so (TD-5420, review rounds 12 and 13).

Doctor must not suggest damage, must say how many writes wait, must never
call an unread log intact, and the export waits for a check. A kept file
holding a row the export cannot read is an error, not a crash.
"""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest

from tests.audit_chain_helpers import raw
from tests.test_audit_close import busy, call, locked
from tstd.audit import AuditStore, audit_db_path
from tstd.audit_chain import BadRow, ChainReport
from tstd.audit_conn import connect as real_connect
from tstd.audit_doctor import KEY_NOT_IN_KEYCHAIN, audit_doctor_row
from tstd.audit_queries import (
    export_jsonl,
    export_rows,
    session_spend,
    usage_rollup,
)
from tstd.audit_spend import unreadable_files
from tstd.audit_tamper import TamperNote, record_note


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return audit_db_path(tmp_path)


@pytest.fixture
def short_opens(monkeypatch: pytest.MonkeyPatch) -> None:
    """A reconnect waits 50 ms on a lock, not 5 s, so a held lock is quick to meet."""

    def short(path: Path, wait_ms: int | None = None) -> sqlite3.Connection:
        return real_connect(path, 50 if wait_ms is None else min(wait_ms, 50))

    monkeypatch.setattr("tstd.audit_guard.connect", short)


def exclusive(db: Path) -> sqlite3.Connection:
    other = sqlite3.connect(db, isolation_level=None)
    other.execute("PRAGMA locking_mode=EXCLUSIVE")
    other.execute("BEGIN EXCLUSIVE")
    return other


def test_a_check_that_meets_a_lock_before_the_chain_begins_says_so(
    db: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Round 12: verify reports the lock in Doctor while export warns and succeeds."""
    store = busy(AuditStore(db), 50)
    with locked(db):
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            store.record_session_attach("s1", "/ws", 1.0)  # the first chained write: kept
        report = store.verify_chain()
        row = audit_doctor_row(report)
        with caplog.at_level("WARNING", logger="tstd.audit_queries"):
            export_rows(store)
    assert any("audit integrity warning" in r.message for r in caplog.records)
    assert report.not_checked is not None and report.waiting == 1
    assert row.status == "fail"
    assert "could not be checked just now" in row.detail and "waiting" in row.detail
    assert "changed" not in row.detail and "damaged" not in (row.fix or "")
    store._land_kept()  # the lock is gone: the check runs
    assert store.verify_chain().not_checked is None
    store.close()


def test_a_check_whose_reconnect_meets_an_exclusive_lock_says_so(
    db: Path, short_opens: None
) -> None:
    """Round 13: the structure check before the chain check raised on the lock."""
    store = busy(AuditStore(db), 50)
    store.record_session_attach("s1", "/ws", 1.0)
    with locked(db), pytest.raises(sqlite3.OperationalError):
        call(store, 9.0)  # kept
    store._conn.close()  # the check has to reconnect
    other = exclusive(db)
    try:
        report = store.verify_chain()
    finally:
        other.rollback()
        other.close()
    row = audit_doctor_row(report)
    assert report.not_checked is not None and report.waiting == 1
    assert row.status == "fail" and "could not be checked just now" in row.detail
    assert "waiting" in row.detail
    store.close()


def test_a_set_aside_log_under_a_lock_is_not_called_intact(db: Path) -> None:
    """Round 13: the set-aside row said "the new log is intact: 0 rows checked"."""
    store = busy(AuditStore(db), 50)
    record_note(db.parent, "audit.db.tampered-20250102T000000Z", "a trigger was added")
    with locked(db):
        with pytest.raises(sqlite3.OperationalError):
            store.record_session_attach("s1", "/ws", 1.0)  # kept before the chain begins
        report = store.verify_chain()
    row = audit_doctor_row(report)
    assert report.set_aside and report.not_checked is not None
    assert "intact" not in row.detail
    assert "the new log could not be checked just now" in row.detail
    assert "waiting" in row.detail and row.status == "fail"
    store.close()


def test_a_kept_file_whose_time_is_not_a_number_is_an_error_not_a_crash(
    db: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Round 13: a readable kept file with ts 'x' warns and is skipped, never crashes."""
    first = AuditStore(db)
    first.record_session_attach("s1", "/ws", 1.0)
    call(first, 1.0)
    first.close()
    kept = db.with_name("audit.db.tampered-20250102T000000Z")
    shutil.move(db, kept)
    conn = sqlite3.connect(kept)
    conn.execute("UPDATE model_calls SET ts = 'x'")
    conn.commit()
    conn.close()
    assert [name for name, _ in unreadable_files(db.parent)] == [kept.name]
    store = AuditStore(db)
    try:
        with caplog.at_level("WARNING", logger="tstd.audit_spend"):
            assert export_rows(store) == []
    finally:
        store.close()
    assert any(kept.name in str(getattr(r, "extra_fields", "")) for r in caplog.records)


# ── Round 14: failing rows keep the key warning; kept values of the wrong kind ──


def _report(**fields: object) -> ChainReport:
    base: dict[str, object] = {
        "rows_checked": 3,
        "first_bad": None,
        "unsigned": 0,
        "unsigned_since": None,
        "unchecked": 0,
        "key_source": "file",
    }
    return ChainReport(**{**base, **fields})  # type: ignore[arg-type]


_NOTE = TamperNote("audit.db.damaged-20250102T000000Z", "SQLite could not read it", "now")


@pytest.mark.parametrize(
    "fields",
    [
        {"set_aside": (_NOTE,)},
        {"first_bad": BadRow("turns", 2, "its hash does not match")},
        {"not_checked": "database is locked"},
    ],
    ids=["set-aside", "first-bad", "not-checked"],
)
def test_a_failing_row_still_says_the_key_is_not_in_the_keychain(
    fields: dict[str, object],
) -> None:
    row = audit_doctor_row(_report(**fields))
    assert row.status == "fail" and KEY_NOT_IN_KEYCHAIN in row.detail


def test_a_set_aside_row_does_not_call_unsigned_rows_intact() -> None:
    row = audit_doctor_row(_report(set_aside=(_NOTE,), unsigned=2))
    assert "intact" not in row.detail and "carry no signature" in row.detail


def _kept_with(db: Path, sql: str) -> Path:
    first = AuditStore(db)
    first.record_session_attach("s1", "/ws", 1.0)
    call(first, 1.0)
    first.close()
    kept = db.with_name("audit.db.tampered-20250102T000000Z")
    shutil.move(db, kept)
    conn = sqlite3.connect(kept)
    conn.execute(sql)
    conn.commit()
    conn.close()
    return kept


def test_a_kept_blob_is_an_unreadable_file_not_a_crash(
    db: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    kept = _kept_with(db, "UPDATE model_calls SET model = x'00ff'")
    assert [name for name, _ in unreadable_files(db.parent)] == [kept.name]
    store = AuditStore(db)
    try:
        with caplog.at_level("WARNING", logger="tstd.audit_spend"):
            assert export_jsonl(store, tmp_path / "out.jsonl") == 0
    finally:
        store.close()
    assert any(kept.name in str(getattr(r, "extra_fields", "")) for r in caplog.records)


def test_a_kept_count_past_any_integer_is_an_unreadable_file(
    db: Path, caplog: pytest.LogCaptureFixture
) -> None:
    kept = _kept_with(db, "UPDATE model_calls SET prompt_tokens = 9e999")
    assert [name for name, _ in unreadable_files(db.parent)] == [kept.name]
    store = AuditStore(db)
    try:
        with caplog.at_level("WARNING", logger="tstd.audit_spend"):
            assert usage_rollup(store, "day") == []
    finally:
        store.close()
    assert any(kept.name in str(getattr(r, "extra_fields", "")) for r in caplog.records)


# ── Round 15: an edited start row; every reader and Doctor treat bad values alike ──


@pytest.mark.parametrize(
    "edit",
    ["UPDATE sessions SET started_at = 'x'", "UPDATE sessions SET workspace_path = x'ff'"],
    ids=["start-time", "not-utf8-path"],
)
def test_a_start_row_edited_past_reading_stands_and_writes_go_on(db: Path, edit: str) -> None:
    store = AuditStore(db)
    store.record_session_attach("s1", "/ws", 1.0)
    conn = sqlite3.connect(db)
    conn.execute(edit.replace("x'ff'", "CAST(x'ff' AS TEXT)"))
    conn.commit()
    conn.close()
    try:
        call(store, 2.0)  # raised on every later write of this chat
        store.record_session_attach("s1", "/ws", 1.0)
        report = store.verify_chain()
    finally:
        store.close()
    assert report.lost == 0 and report.first_bad is not None  # Doctor names the edit
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT COUNT(*) FROM model_calls").fetchone()[0] == 1
    conn.close()


@pytest.mark.parametrize(
    "edit",
    [
        "UPDATE model_calls SET model = x'00ff'",
        "UPDATE model_calls SET prompt_tokens = 9e999",
        "UPDATE model_calls SET ts = 'x'",
        "UPDATE model_calls SET tier = CAST(x'ff' AS TEXT)",
    ],
    ids=["blob", "infinite", "bad-time", "not-utf8"],
)
def test_a_kept_value_of_the_wrong_kind_is_unreadable_to_every_reader_and_doctor(
    db: Path, tmp_path: Path, edit: str, caplog: pytest.LogCaptureFixture
) -> None:
    kept = _kept_with(db, edit)
    assert [name for name, _ in unreadable_files(db.parent)] == [kept.name]
    store = AuditStore(db)
    try:
        row = audit_doctor_row(store.verify_chain())
        assert row.status == "fail" and kept.name in row.detail
        with caplog.at_level("WARNING", logger="tstd.audit_spend"):
            assert export_jsonl(store, tmp_path / "out.jsonl") == 0
            assert usage_rollup(store, "day") == []
            assert session_spend(store, "s1", db.parent).total == 0
    finally:
        store.close()
    assert any(kept.name in str(getattr(r, "extra_fields", "")) for r in caplog.records)


# ── Round 16: values a provider may send are readable, live or kept ──


def test_a_fractional_or_negative_count_from_a_provider_pauses_nothing(db: Path) -> None:
    """Round 16: round 15's check called a signed live row unreadable, pausing every chat."""
    store = AuditStore(db)
    store.record_session_attach("s1", "/ws", 1.0)
    store.append_model_call("s1", None, "brain", "m", 12.5, -1, 1, 1.0)  # type: ignore[arg-type]
    try:
        spend = session_spend(store, "s1", db.parent)
        usage_rollup(store, "day")
        assert store.verify_chain().first_bad is None
    finally:
        store.close()
    assert spend.by_tier == {"brain": 1.0}
    kept = db.with_name("audit.db.tampered-20250102T000000Z")
    shutil.move(db, kept)
    assert unreadable_files(db.parent) == []  # set aside, it is still readable


def test_the_smallest_integer_is_a_readable_count(db: Path) -> None:
    """Round 17: abs() of it overflowed, calling the file unreadable."""
    _kept_with(db, "UPDATE model_calls SET prompt_tokens = -9223372036854775808")
    assert unreadable_files(db.parent) == []


# ── Round 18: Doctor and every reader agree on a kept file's structure and sums ──


@pytest.mark.parametrize(
    "edit",
    [
        "ALTER TABLE model_calls RENAME COLUMN model TO model_x",
        "UPDATE model_calls SET prompt_tokens = 9223372036854775807",
        "CREATE TABLE m2 (id INTEGER PRIMARY KEY, session_id TEXT, turn_id INTEGER, tier TEXT,"
        " model TEXT, prompt_tokens INTEGER, cached_prompt_tokens INTEGER,"
        " completion_tokens INTEGER, cost REAL, is_classifier INTEGER, ts REAL) WITHOUT ROWID;"
        " INSERT INTO m2 SELECT id, session_id, turn_id, tier, model, prompt_tokens,"
        " cached_prompt_tokens, completion_tokens, cost, is_classifier, ts FROM model_calls;"
        " DROP VIEW costs; DROP TABLE model_calls; ALTER TABLE m2 RENAME TO model_calls",
    ],
    ids=["renamed-column", "sum-past-an-integer", "without-rowid"],
)
def test_doctor_and_every_reader_agree_on_a_kept_file(
    db: Path, tmp_path: Path, edit: str, caplog: pytest.LogCaptureFixture
) -> None:
    first = AuditStore(db)
    first.record_session_attach("s1", "/ws", 1.0)
    call(first, 1.0)
    call(first, 2.0)  # two rows, so a sum past an integer overflows
    first.close()
    kept = db.with_name("audit.db.tampered-20250102T000000Z")
    shutil.move(db, kept)
    raw(kept, edit)
    assert [name for name, _ in unreadable_files(db.parent)] == [kept.name]
    store = AuditStore(db)
    try:
        with caplog.at_level("WARNING", logger="tstd.audit_spend"):
            assert usage_rollup(store, "day") == []
            assert session_spend(store, "s1", db.parent).total == 0
    finally:
        store.close()
    assert any(kept.name in str(getattr(r, "extra_fields", "")) for r in caplog.records)
