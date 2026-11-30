"""Schema v11's worker columns under TD-5420's chain and structure check (TD-5423).

v11 adds ``worker_id`` and ``parent_call_id`` to tool_calls, decisions and
model_calls. Rows chained before it keep NULLs there, which the chain
leaves out of a row's hash, so they still verify; the structure check
accepts v11 however it was reached; an edited worker id is named by the
chain; and a kept file from before v11 still reads, its worker columns
empty.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from tests.audit_chain_helpers import as_build, kept_files, raw
from tstd.audit import MIGRATIONS, AuditStore, audit_db_path
from tstd.audit_queries import export_rows
from tstd.audit_rows import read_all
from tstd.audit_schema import LATE_COLUMNS, WORKER_COLUMNS, WORKER_TABLES, expected_columns
from tstd.audit_structure import expected_master, read_master, structure_problem
from tstd.audit_wire import ROW_COLUMNS, AuditFilters


def _v10_log(db: Path) -> None:
    """A log a v10 build wrote: chained rows in every table a child writes."""
    with as_build(10):
        store = AuditStore(db)
        store.append_session("s1", "/ws", 1000.0)
        store.append_turn("s1", 1, "brain", 10, 0.0, 1.0, ts=1001.0)
        store.append_tool_call("s1", "c1", "shell", {"cmd": "ls"}, "A", "success", "x", 1002.0)
        store.append_decision("s1", "B", "read", "why", None, ts=1003.0)
        store.append_model_call("s1", None, "worker", "m", 5, 0, 5, 0.01, ts=1004.0)
        store.close()
    conn = sqlite3.connect(db)
    try:
        assert conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 10
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(tool_calls)")}
        assert "worker_id" not in cols
    finally:
        conn.close()


def test_v11_adds_the_two_columns_after_the_chain_columns() -> None:
    assert "worker_id" in MIGRATIONS[10]
    for table in WORKER_TABLES:
        assert LATE_COLUMNS[table] == WORKER_COLUMNS
        assert expected_columns(table)[-2:] == WORKER_COLUMNS


def test_a_v10_log_with_chained_rows_still_verifies_after_v11(tmp_path: Path) -> None:
    db = audit_db_path(tmp_path)
    _v10_log(db)
    store = AuditStore(db)
    try:
        assert store.schema_version == len(MIGRATIONS) == 11
        assert kept_files(db) == []  # not set aside: v11 is this build's structure
        report = store.verify_chain()
        assert report.ok and report.first_bad is None, report
        # A worker's rows chain on from the older ones.
        store.append_tool_call(
            "s1",
            "c1/x",
            "fs_read",
            {},
            "A",
            "success",
            "y",
            1005.0,
            worker_id="run-1",
            parent_call_id="c1",
        )
        store.append_decision(
            "s1", "B", "w", "why", None, ts=1006.0, worker_id="run-1", parent_call_id="c1"
        )
        store.append_model_call(
            "s1",
            None,
            "worker",
            "m",
            1,
            0,
            1,
            0.0,
            ts=1007.0,
            worker_id="run-1",
            parent_call_id="c1",
        )
        after = store.verify_chain()
        assert after.ok and after.first_bad is None, after
    finally:
        store.close()


def test_the_structure_check_accepts_v11_reached_either_way(tmp_path: Path) -> None:
    upgraded = audit_db_path(tmp_path / "a")
    upgraded.parent.mkdir()
    _v10_log(upgraded)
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


def test_an_edited_worker_id_is_named_by_the_chain(tmp_path: Path) -> None:
    db = audit_db_path(tmp_path)
    store = AuditStore(db)
    store.append_session("s1", "/ws", 1000.0)
    store.append_tool_call(
        "s1",
        "c1/x",
        "fs_read",
        {},
        "A",
        "success",
        "y",
        1001.0,
        worker_id="run-1",
        parent_call_id="c1",
    )
    store.close()
    raw(db, "UPDATE tool_calls SET worker_id = 'run-2' WHERE id = 1;")
    store = AuditStore(db)
    try:
        bad = store.verify_chain().first_bad
        assert bad is not None and (bad.table, bad.rowid) == ("tool_calls", 1)
    finally:
        store.close()


def test_a_kept_file_from_before_v11_still_reads_with_empty_worker_columns(
    tmp_path: Path,
) -> None:
    older = tmp_path / "audit.db.damaged-20260101T000000Z"
    _v10_log(older)
    store = AuditStore(audit_db_path(tmp_path))
    try:
        rows = read_all(store, AuditFilters(), tmp_path)
        calls = [r for r in rows if r.kind == "tool_call"]
        assert calls and all(r.worker_id is None and r.parent_call_id is None for r in calls)
        usage = export_rows(store, tmp_path)
        assert usage and all(r["worker_id"] is None for r in usage)
    finally:
        store.close()


def test_the_export_has_the_two_columns() -> None:
    at = ROW_COLUMNS.index("tool_call_id")
    assert ROW_COLUMNS[at + 1 : at + 3] == ("worker_id", "parent_call_id")
