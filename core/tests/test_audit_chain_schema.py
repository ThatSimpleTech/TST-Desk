"""The table schema is not trusted (TD-5420, review round 2, items 1, 2 and 6).

A column named rowid (or _rowid_, oid) shadows the real rowid in every
query, so a forged row was skipped and renumbered ids verified; a
generated column showed a value no insert wrote, and table_info did not
list it. The expected columns are now known in code and compared with
PRAGMA table_xinfo; a table that differs is reported changed, and inserts
into it still record, chained from a fixed "schema-changed" marker.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from tests.audit_chain_helpers import fill, raw
from tstd.audit import MIGRATIONS, AuditStore
from tstd.audit_chain import CHAINED_TABLES
from tstd.audit_doctor import audit_doctor_row
from tstd.audit_hash import SCHEMA_CHANGED
from tstd.audit_schema import expected_columns


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "audit.db"
    store = AuditStore(path)
    fill(store)
    store.close()
    return path


def _assert_table_reported(db: Path, table: str) -> AuditStore:
    store = AuditStore(db)
    report = store.verify_chain()
    assert report.first_bad is not None
    assert report.first_bad.table == table
    row = audit_doctor_row(report)
    assert row.status == "fail"
    assert table in row.detail
    return store


def test_the_expected_columns_are_the_migrated_schema() -> None:
    conn = sqlite3.connect(":memory:")
    AuditStore._migrate(conn, MIGRATIONS)
    for table in (*CHAINED_TABLES, "chain_genesis"):
        real = tuple(str(r[1]) for r in conn.execute(f"PRAGMA table_xinfo({table})"))
        assert real == expected_columns(table), table


@pytest.mark.parametrize("name", ["rowid", "_rowid_", "oid", "ROWID"])
def test_a_rowid_column_cannot_hide_a_forged_row(db: Path, name: str) -> None:
    raw(
        db,
        f"ALTER TABLE model_calls ADD COLUMN {name} INTEGER;"
        "INSERT INTO model_calls (session_id, tier, model, prompt_tokens,"
        " cached_prompt_tokens, completion_tokens, cost, ts)"
        " VALUES ('s1', 'brain', 'm', 1, 0, 1, 99.0, 5000.0);",
    )
    store = _assert_table_reported(db, "model_calls")
    assert store.verify_chain().first_bad.rowid is None  # type: ignore[union-attr]
    store.close()


def test_renumbered_ids_behind_a_rowid_column_are_reported(db: Path) -> None:
    raw(
        db,
        "ALTER TABLE turns ADD COLUMN rowid INTEGER;"
        "UPDATE turns SET rowid = id; UPDATE turns SET id = id + 100;",
    )
    _assert_table_reported(db, "turns").close()


def test_rows_still_record_into_a_table_with_a_rowid_column(db: Path) -> None:
    raw(db, "ALTER TABLE turns ADD COLUMN rowid INTEGER")
    store = AuditStore(db)
    try:
        before = store._conn.execute("SELECT COUNT(*) FROM turns").fetchone()[0]
        new = store.append_turn("s1", 9, "brain", 1, 0.5, 0.1, ts=2000.0)
        row = store._conn.execute(
            "SELECT _rowid_, prev_hash, row_hash, tokens FROM turns WHERE id = ?", (new,)
        ).fetchone()
        assert store._conn.execute("SELECT COUNT(*) FROM turns").fetchone()[0] == before + 1
        assert row[1] == SCHEMA_CHANGED and len(row[2]) == 64 and row[3] == 1
        # The other tables chain on as usual.
        store.append_session("s9", "/ws", 3000.0)
        assert store.verify_chain().first_bad.table == "turns"  # type: ignore[union-attr]
    finally:
        store.close()


def test_a_generated_column_is_seen_and_rows_still_record(db: Path) -> None:
    raw(
        db,
        "ALTER TABLE decisions DROP COLUMN commit_sha;"
        "ALTER TABLE decisions ADD COLUMN commit_sha TEXT GENERATED ALWAYS AS ('forged') VIRTUAL;",
    )
    store = _assert_table_reported(db, "decisions")
    try:
        assert "generated" in store.verify_chain().first_bad.why  # type: ignore[union-attr]
        store.append_decision("s1", "A", "w", "y", "abc", ts=2000.0)
        prev = store._conn.execute(
            "SELECT prev_hash FROM decisions ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
        assert prev == SCHEMA_CHANGED
    finally:
        store.close()


def test_a_column_nobody_made_is_reported_and_rows_still_record(db: Path) -> None:
    raw(db, "ALTER TABLE turns ADD COLUMN reviewed_by TEXT")
    store = _assert_table_reported(db, "turns")
    try:
        store.append_turn("s1", 9, "brain", 1, 0.5, 0.1, ts=2000.0)
        assert store.verify_chain().first_bad.table == "turns"  # type: ignore[union-attr]
    finally:
        store.close()


def test_a_removed_chain_column_is_reported_and_rows_still_record(db: Path) -> None:
    raw(db, "ALTER TABLE steers DROP COLUMN mac")
    store = _assert_table_reported(db, "steers")
    try:
        store.append_steer("s1", "m2", "t2", 2, 1, ["c1"], ts=2000.0)
        assert store._conn.execute("SELECT COUNT(*) FROM steers").fetchone()[0] == 2
    finally:
        store.close()


def test_an_id_that_is_no_longer_the_row_number_is_reported(db: Path) -> None:
    cols = ", ".join(expected_columns("questions"))
    raw(
        db,
        "PRAGMA foreign_keys = OFF; BEGIN;"
        "ALTER TABLE questions RENAME TO q_old;"
        f"CREATE TABLE questions ({cols.replace('id,', 'id INTEGER,', 1)});"
        f"INSERT INTO questions ({cols}) SELECT {cols} FROM q_old;"
        "DROP TABLE q_old; COMMIT;",
    )
    _assert_table_reported(db, "questions").close()


def test_an_intact_log_is_unaffected(db: Path) -> None:
    store = AuditStore(db)
    try:
        store.append_turn("s1", 9, "brain", 1, 0.5, 0.1, ts=2000.0)
        assert store.verify_chain().ok
    finally:
        store.close()
