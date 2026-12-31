"""The approvals table (schema v10, TD-5421) under TD-5420's machinery.

A log chained at v9 still verifies after v10 adds the table (its genesis is
made while it is empty); the structure check accepts v10 however it was
reached; an edited approvals row is named by Doctor; a write a lock stopped
is kept and shown; a kept file's approvals are read, an older one's absence
is not an error; and nothing secret-shaped is stored.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from tests.audit_chain_helpers import as_build, fill, kept_files, raw
from tstd.approval_record import APPROVER_KINDS, ApprovalDecision, Approver
from tstd.audit import MIGRATIONS, AuditStore, audit_db_path
from tstd.audit_chain import LATE_TABLES, V9_TABLES
from tstd.audit_doctor import audit_doctor_row
from tstd.audit_rows import read_all
from tstd.audit_structure import expected_master, read_master, structure_problem
from tstd.audit_wire import AuditFilters

TOKEN = "ghp_" + "B" * 36
SECRET = "sk-ant-api03-" + "Q" * 40


def _v9_log(db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A log written by a v9 build: chained rows in every v9 table, no approvals table."""
    with as_build(9):
        store = AuditStore(db)
        store.append_session("s1", "/ws", 1000.0)
        store.append_turn("s1", 1, "brain", 10, 0.0, 1.0, ts=1001.0)
        store.append_tool_call("s1", "c1", "shell", {"cmd": "ls"}, "A", "success", "x", 1002.0)
        store.append_decision("s1", "B", "read", "why", None, ts=1003.0)
        store.close()
    conn = sqlite3.connect(db)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "approvals" not in tables
        assert conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 9
        assert conn.execute("SELECT COUNT(*) FROM turns WHERE row_hash IS NOT NULL").fetchone()[0]
    finally:
        conn.close()


def test_the_late_tables_are_the_ones_after_v9() -> None:
    assert LATE_TABLES == ("approvals",)
    assert "approvals" not in V9_TABLES and "CREATE TABLE approvals" in MIGRATIONS[9]


def test_a_v9_log_with_chained_rows_still_verifies_after_the_v10_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = audit_db_path(tmp_path)
    _v9_log(db, monkeypatch)
    store = AuditStore(db)
    try:
        assert store.schema_version == len(MIGRATIONS)
        assert kept_files(db) == []  # not set aside: v10 is this build's structure
        report = store.verify_chain()
        assert report.ok and report.first_bad is None, report
        # The approvals table got its genesis, empty, and new rows chain on from it.
        genesis = store._conn.execute(
            "SELECT through_rowid FROM chain_genesis WHERE table_name = 'approvals'"
        ).fetchone()
        assert genesis == (0,)
        store.append_approval("s1", "c1", "approved", "window", None, None, ts=1004.0)
        store.append_tool_call("s1", "c2", "shell", {}, "B", "success", None, 1005.0)
        after = store.verify_chain()
        assert after.ok and after.first_bad is None
        assert audit_doctor_row(after).status in ("ok", "warn")
    finally:
        store.close()


def test_the_structure_check_accepts_v10_reached_either_way(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    upgraded = audit_db_path(tmp_path / "a")
    upgraded.parent.mkdir()
    _v9_log(upgraded, monkeypatch)
    AuditStore(upgraded).close()
    fresh = audit_db_path(tmp_path / "b")
    fresh.parent.mkdir()
    AuditStore(fresh).close()
    for path in (upgraded, fresh):
        conn = sqlite3.connect(path)
        try:
            assert structure_problem(conn) is None
            assert read_master(conn) == expected_master()
        finally:
            conn.close()


def test_an_approvals_table_with_rows_and_no_genesis_is_reported_removed(tmp_path: Path) -> None:
    db = audit_db_path(tmp_path)
    store = AuditStore(db)
    fill(store)
    store.close()
    raw(db, "DELETE FROM chain_genesis WHERE table_name = 'approvals';")
    store = AuditStore(db)
    try:
        bad = store.verify_chain().first_bad
        assert bad is not None and bad.table == "approvals" and bad.rowid is None
    finally:
        store.close()


@pytest.mark.parametrize(
    "edit",
    [
        "UPDATE approvals SET approver_kind = 'phone' WHERE id = 1;",
        "UPDATE approvals SET outcome = 'denied' WHERE id = 1;",
        "UPDATE approvals SET approver = 'someone else' WHERE id = 1;",
    ],
)
def test_an_edited_approvals_row_is_named_by_doctor(tmp_path: Path, edit: str) -> None:
    db = audit_db_path(tmp_path)
    store = AuditStore(db)
    fill(store)
    store.append_approval("s1", "c2", "denied", "cli", None, "no", ts=1010.0)
    store.close()
    raw(db, edit)
    store = AuditStore(db)
    try:
        report = store.verify_chain()
        assert report.first_bad is not None and report.first_bad.table == "approvals"
        row = audit_doctor_row(report)
        assert row.status == "fail"
        assert "approvals row 1" in row.detail and "changed after it was written" in row.detail
    finally:
        store.close()


def test_an_approval_a_lock_stopped_is_kept_shown_and_written_later(tmp_path: Path) -> None:
    db = audit_db_path(tmp_path)
    store = AuditStore(db)
    store.append_session("s1", "/ws", 1.0)
    store._conn.execute("PRAGMA busy_timeout=50")
    other = sqlite3.connect(db, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(sqlite3.OperationalError):
            store.append_approval("s1", "c1", "approved", "phone", "Pixel", None, ts=5.0)
        assert len(store._pending) == 1
        (row,) = read_all(store, AuditFilters(kinds=["approval"]))
        assert row.source == "kept audit writes" and row.approver == "Pixel"
    finally:
        other.rollback()
        other.close()
    try:
        (landed,) = read_all(store, AuditFilters(kinds=["approval"]))
        assert landed.source == "audit.db" and landed.approver_kind == "phone"
        assert store.verify_chain().ok
    finally:
        store.close()


def test_a_kept_files_approvals_are_read_and_an_older_ones_absence_is_not_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = audit_db_path(tmp_path)
    store = AuditStore(db)
    fill(store)
    store.close()
    raw(db, "CREATE TRIGGER forge AFTER INSERT ON turns BEGIN SELECT 1; END;")
    store = AuditStore(db)  # sets the v10 file aside
    (kept,) = kept_files(db)
    store.close()
    older = tmp_path / "audit.db.damaged-20200101T000000Z"
    _v9_log(older, monkeypatch)
    store = AuditStore(db)
    try:
        rows = read_all(store, AuditFilters(kinds=["approval", "tool_call"]))
        approvals = [r for r in rows if r.kind == "approval"]
        assert [(r.source, r.approver_kind) for r in approvals] == [(kept.name, "window")]
        older_call = next(r for r in rows if r.source == older.name)
        assert older_call.approval_outcome is None and older_call.approver_kind is None
    finally:
        store.close()


def test_no_token_or_secret_is_stored_in_an_approval(tmp_path: Path) -> None:
    db = audit_db_path(tmp_path)
    store = AuditStore(db)
    try:
        store.append_session("s1", "/ws", 1.0)
        store.append_approval("s1", "c1", "denied", "phone", f"Pixel {TOKEN}", f"no: {SECRET}")
        stored = store._conn.execute("SELECT approver, reason FROM approvals").fetchone()
    finally:
        store.close()
    assert TOKEN not in str(stored) and SECRET not in str(stored)
    assert stored[0].startswith("Pixel ") and "[REDACTED]" in stored[0]


def test_an_outcome_or_kind_the_table_does_not_know_is_refused(tmp_path: Path) -> None:
    store = AuditStore(audit_db_path(tmp_path))
    try:
        store.append_session("s1", "/ws", 1.0)
        with pytest.raises(sqlite3.IntegrityError):
            store.append_approval("s1", "c1", "maybe", "window", None, None)  # type: ignore[arg-type]
        with pytest.raises(sqlite3.IntegrityError):
            store.append_approval("s1", "c1", "approved", "fax", None, None)  # type: ignore[arg-type]
    finally:
        store.close()


@pytest.mark.parametrize("fmt", ["jsonl", "csv"])
def test_the_export_carries_the_approval_columns(tmp_path: Path, fmt: str) -> None:
    import csv
    import json

    from tstd.audit_export import chain_check, write_export
    from tstd.audit_rows import read_found

    store = AuditStore(audit_db_path(tmp_path))
    try:
        fill(store)
        store.append_approval("s1", "c9", "denied", "paired_computer", "Studio", "no", ts=1100.0)
        found = read_found(store, AuditFilters(approver="studio"))
        chain = chain_check(store.verify_chain(), found.sources)
    finally:
        store.close()
    path = tmp_path / f"out.{fmt}"
    assert write_export("csv" if fmt == "csv" else "jsonl", chain, found.rows, path) == 1
    if fmt == "jsonl":
        (row,) = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()[1:]]
    else:
        with path.open(newline="", encoding="utf-8") as f:
            table = list(csv.reader(f))
        row = dict(zip(table[2], table[3], strict=True))
    assert row["kind"] == "approval" and row["approval_outcome"] == "denied"
    assert row["approver_kind"] == "paired_computer" and row["approver"] == "Studio"
    assert str(row["approval_ts"]).startswith("1970-01-01T00:18:20")
    assert "allowed_by" in row


def test_the_cli_sends_the_approver_and_the_allow_list_entry_apart(tmp_path: Path) -> None:
    from tstd.cli import parse_args
    from tstd.cli_audit import export_frame

    args = parse_args(
        [
            "audit",
            "export",
            "--data-dir",
            str(tmp_path),
            "--approver",
            "phone",
            "--allowed-by",
            "git",
        ]
    )
    assert export_frame(args)["filters"] == {"approver": "phone", "allowed_by": "git"}


def _v12_log(db: Path, *, rows: int) -> None:
    """A log of the last release, its approvals chained and signed as it did."""
    with as_build(12):
        store = AuditStore(db)
        store.append_session("s1", "/ws", 1000.0)
        for n in range(rows):
            call = f"c{n}"
            asked = ApprovalDecision(call, "approved", Approver("phone", "Pixel"), None, 1001.0 + n)
            store.append_tool_call(
                "s1", call, "shell", {}, "B", "success", None, 1002.0 + n, approvals=[asked]
            )
        store.close()


@pytest.mark.parametrize("rows", [0, 3])
def test_a_log_from_before_telegram_was_named_goes_on(tmp_path: Path, rows: int) -> None:
    """TD-5599: the table is made anew, and its rows keep their ids and their place in the chain."""
    db = audit_db_path(tmp_path)
    _v12_log(db, rows=rows)
    conn = sqlite3.connect(db)
    before = conn.execute("SELECT * FROM approvals ORDER BY id").fetchall()
    conn.close()
    assert len(before) == rows
    store = AuditStore(db)
    try:
        assert kept_files(db) == [] and store.schema_version == len(MIGRATIONS)
        assert store._conn.execute("SELECT * FROM approvals ORDER BY id").fetchall() == before
        report = store.verify_chain()
        assert report.ok and report.first_bad is None, report
        store.append_approval("s1", "c9", "approved", "telegram", None, None, ts=1100.0)
        assert store._conn.execute("SELECT MAX(id) FROM approvals").fetchone() == (rows + 1,)
        after = store.verify_chain()
        assert after.ok and after.first_bad is None, after
    finally:
        store.close()
    conn = sqlite3.connect(db)
    try:
        assert structure_problem(conn) is None and read_master(conn) == expected_master()
        assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()


def test_the_log_names_every_kind_of_approver(tmp_path: Path) -> None:
    store = AuditStore(audit_db_path(tmp_path))
    try:
        store.append_session("s1", "/ws", 1000.0)
        for n, kind in enumerate(APPROVER_KINDS):
            store.append_approval("s1", f"c{n}", "approved", kind, None, None, ts=1001.0 + n)
        kinds = store._conn.execute("SELECT approver_kind FROM approvals ORDER BY id").fetchall()
        assert [kind for (kind,) in kinds] == list(APPROVER_KINDS)
    finally:
        store.close()
