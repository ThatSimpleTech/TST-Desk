"""The table schema is not trusted (TD-5420, review round 2, items 1, 2 and 6).

A column named rowid (or _rowid_, oid) shadows the real rowid in every
query, so a forged row was skipped and renumbered ids verified; a
generated column showed a value no insert wrote, and table_info did not
list it. The expected columns are now known in code and compared with
PRAGMA table_xinfo; a table that differs is reported changed, and inserts
into it still record, chained from a fixed "schema-changed" marker.

Round 3 went further: any structure that is not what the migrations make
sets the whole database aside (``test_audit_structure``). So through
:class:`AuditStore` each case below is now set aside at open, Doctor fails
naming the kept file, and new rows go into a new audit.db; the column check
itself is still tested on a :class:`Chain` over the changed file.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from tests.audit_chain_helpers import add_column, assert_set_aside, fill, raw
from tstd.audit import MIGRATIONS, AuditStore
from tstd.audit_chain import CHAINED_TABLES, Chain
from tstd.audit_hash import SCHEMA_CHANGED
from tstd.audit_schema import expected_columns


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "audit.db"
    store = AuditStore(path)
    fill(store)
    store.close()
    return path


def _assert_table_reported(db: Path, table: str) -> Chain:
    """The column check alone, on the changed file, then the store sets the file aside."""
    conn = sqlite3.connect(db)
    chain = Chain(conn, None)
    report = chain.verify()
    assert report.first_bad is not None
    assert report.first_bad.table == table and report.first_bad.whole_table
    assert_set_aside(db, f"table {table} was changed")
    return chain


def test_the_expected_columns_are_the_migrated_schema() -> None:
    conn = sqlite3.connect(":memory:")
    AuditStore._migrate(conn, MIGRATIONS)
    for table in (*CHAINED_TABLES, "chain_genesis"):
        real = tuple(str(r[1]) for r in conn.execute(f"PRAGMA table_xinfo({table})"))
        assert real == expected_columns(table), table


# Both ways a rowid-alias column can be made: newer SQLite allows only the
# rebuild (CI), older ones both.
BOTH_WAYS = pytest.mark.parametrize("rebuild", [False, True], ids=["alter", "rebuild"])


@BOTH_WAYS
@pytest.mark.parametrize("name", ["rowid", "_rowid_", "oid", "ROWID"])
def test_a_rowid_column_cannot_hide_a_forged_row(db: Path, name: str, rebuild: bool) -> None:
    add_column(db, "model_calls", f"{name} INTEGER", rebuild=rebuild)
    raw(
        db,
        "INSERT INTO model_calls (session_id, tier, model, prompt_tokens,"
        " cached_prompt_tokens, completion_tokens, cost, ts)"
        " VALUES ('s1', 'brain', 'm', 1, 0, 1, 99.0, 5000.0);",
    )
    chain = _assert_table_reported(db, "model_calls")
    assert chain.verify().first_bad.rowid is None  # type: ignore[union-attr]
    chain.conn.close()


@BOTH_WAYS
def test_renumbered_ids_behind_a_rowid_column_are_reported(db: Path, rebuild: bool) -> None:
    add_column(db, "turns", "rowid INTEGER", rebuild=rebuild)
    raw(db, "UPDATE turns SET rowid = id; UPDATE turns SET id = id + 100;")
    _assert_table_reported(db, "turns").conn.close()


@BOTH_WAYS
def test_rows_still_record_into_a_table_with_a_rowid_column(db: Path, rebuild: bool) -> None:
    add_column(db, "turns", "rowid INTEGER", rebuild=rebuild)
    conn = sqlite3.connect(db)
    chain = Chain(conn, None)
    try:
        before = conn.execute("SELECT COUNT(*) FROM turns").fetchone()[0]
        with chain.transaction() as tx:
            new = tx.insert(
                "turns",
                {
                    "session_id": "s1",
                    "turn_index": 9,
                    "tier": "brain",
                    "tokens": 1,
                    "cost": 0.5,
                    "duration": 0.1,
                    "ts": 2000.0,
                },
            )
        row = conn.execute(
            "SELECT _rowid_, prev_hash, row_hash, tokens FROM turns WHERE id = ?", (new,)
        ).fetchone()
        assert conn.execute("SELECT COUNT(*) FROM turns").fetchone()[0] == before + 1
        assert row[1] == SCHEMA_CHANGED and len(row[2]) == 64 and row[3] == 1
        assert chain.verify().first_bad.table == "turns"  # type: ignore[union-attr]
    finally:
        conn.close()
    assert_set_aside(db, "table turns was changed")


@pytest.mark.parametrize(
    ("sql", "table", "why"),
    [
        (
            "ALTER TABLE decisions DROP COLUMN commit_sha;"
            "ALTER TABLE decisions ADD COLUMN commit_sha TEXT"
            " GENERATED ALWAYS AS ('forged') VIRTUAL;",
            "decisions",
            "generated",
        ),
        ("ALTER TABLE turns ADD COLUMN reviewed_by TEXT", "turns", "never made"),
        ("ALTER TABLE steers DROP COLUMN mac", "steers", "removed"),
    ],
)
def test_a_changed_column_is_reported_and_rows_still_record(
    db: Path, sql: str, table: str, why: str
) -> None:
    raw(db, sql)
    chain = _assert_table_reported(db, table)
    assert why in chain.verify().first_bad.why  # type: ignore[union-attr]
    chain.conn.close()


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
    _assert_table_reported(db, "questions").conn.close()


def test_an_intact_log_is_unaffected(db: Path) -> None:
    store = AuditStore(db)
    try:
        store.append_turn("s1", 9, "brain", 1, 0.5, 0.1, ts=2000.0)
        assert store.verify_chain().ok
    finally:
        store.close()
