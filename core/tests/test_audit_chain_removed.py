"""A chain that was removed is reported, never remade (TD-5420, review round 1, item 2).

Editing rows, then nulling every chain column and deleting every genesis
row (or downgrading the schema so v9 runs again) used to leave a log that
looked as if chaining had never begun, and the next start covered the edits
with a fresh genesis. A record outside the database (keychain, else a 0600
file) now says this folder's log was chained.
"""

from __future__ import annotations

import os
import sqlite3
import stat
import sys
from pathlib import Path

import pytest

from tests.audit_chain_helpers import FakeKeychain, fill, raw
from tstd.audit import MIGRATIONS, AuditStore
from tstd.audit_chain import CHAIN_COLUMNS, CHAINED_TABLES, V9_TABLES
from tstd.audit_doctor import audit_doctor_row
from tstd.audit_marker import MARKER_FILE, chain_begun_account
from tstd.audit_schema import WORKER_COLUMNS, WORKER_TABLES
from tstd.audit_verify import REMOVED_WHY

_NULL_CHAIN = "".join(
    f"UPDATE {t} SET prev_hash = NULL, row_hash = NULL, mac = NULL, key_id = NULL;"
    for t in CHAINED_TABLES
)


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "audit.db"


def _chained_log(db: Path) -> None:
    store = AuditStore(db)
    fill(store)
    store.close()


def _assert_removed_and_still_recording(db: Path) -> None:
    store = AuditStore(db)
    try:
        # Recording carries on, linked to the fixed "removed" marker.
        store.append_turn("s1", 9, "brain", 1, 0.5, 0.1, ts=2000.0)
        prev = store._conn.execute(
            "SELECT prev_hash FROM turns ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
        assert prev == "removed"
        # No genesis over rows that exist: only an empty table may get one.
        named = [r[0] for r in store._conn.execute("SELECT table_name FROM chain_genesis")]
        assert [t for t in named if store._conn.execute(f"SELECT 1 FROM {t}").fetchone()] == []
        report = store.verify_chain()
        assert report.first_bad is not None
        assert report.first_bad.why == REMOVED_WHY
        row = audit_doctor_row(report)
        assert row.status == "fail"
        assert "the chain was removed" in row.detail
    finally:
        store.close()


def test_nulled_chain_and_deleted_genesis_are_reported_with_a_keychain(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keychain = FakeKeychain(monkeypatch)
    _chained_log(db)
    assert chain_begun_account(db.parent) in keychain.items
    raw(
        db,
        "UPDATE turns SET tokens = 999 WHERE id = 2;" + _NULL_CHAIN + "DELETE FROM chain_genesis;",
    )
    _assert_removed_and_still_recording(db)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_without_a_keychain_the_marker_is_a_0600_file(db: Path) -> None:
    _chained_log(db)
    marker = db.parent / MARKER_FILE
    assert stat.S_IMODE(os.stat(marker).st_mode) == 0o600
    raw(
        db,
        "UPDATE turns SET tokens = 999 WHERE id = 2;" + _NULL_CHAIN + "DELETE FROM chain_genesis;",
    )
    _assert_removed_and_still_recording(db)


def test_a_downgraded_schema_running_v9_again_is_reported(db: Path) -> None:
    _chained_log(db)
    drops = "".join(f"ALTER TABLE {t} DROP COLUMN {c};" for t in V9_TABLES for c in CHAIN_COLUMNS)
    # v11's worker columns (TD-5423) go too: the steps from v9 on run again.
    drops += "".join(
        f"ALTER TABLE {t} DROP COLUMN {c};" for t in WORKER_TABLES for c in WORKER_COLUMNS
    )
    raw(
        db,
        "UPDATE turns SET tokens = 999 WHERE id = 2;"
        + drops
        + "DROP TABLE chain_genesis; DROP TABLE approvals;"
        " DELETE FROM schema_migrations WHERE version >= 9;",
    )
    _assert_removed_and_still_recording(db)


def test_a_new_empty_log_in_a_chained_folder_gets_a_genesis(db: Path) -> None:
    _chained_log(db)
    for suffix in ("", "-wal", "-shm"):
        db.with_name(db.name + suffix).unlink(missing_ok=True)
    store = AuditStore(db)
    try:
        fill(store)
        assert store.verify_chain().ok
    finally:
        store.close()


def test_only_the_tables_with_rows_lose_their_genesis(db: Path) -> None:
    """An empty table may always get a genesis; a filled one, once chained, never."""
    store = AuditStore(db)
    store.append_session("s1", "/ws", 1.0)
    store.close()
    raw(db, _NULL_CHAIN + "DELETE FROM chain_genesis;")
    store = AuditStore(db)
    try:
        store.append_turn("s1", 1, "brain", 1, 0.5, 0.1, ts=2.0)
        names = {r[0] for r in store._conn.execute("SELECT table_name FROM chain_genesis")}
        assert names == set(CHAINED_TABLES) - {"sessions"}
        bad = store.verify_chain().first_bad
        assert bad is not None and bad.table == "sessions" and bad.why == REMOVED_WHY
    finally:
        store.close()


def test_a_log_from_before_the_chain_still_gets_its_first_genesis(db: Path) -> None:
    conn = sqlite3.connect(db)
    AuditStore._migrate(conn, MIGRATIONS[:8])
    conn.execute("INSERT INTO sessions VALUES ('old', '/ws', 1.0)")
    conn.commit()
    conn.close()
    store = AuditStore(db)
    try:
        store.append_session("s2", "/ws", 2.0)
        assert store.verify_chain().ok
        assert (db.parent / MARKER_FILE).exists()
    finally:
        store.close()


def test_the_marker_is_recorded_before_the_first_chained_row(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tstd import audit_chain

    seen: list[int] = []
    real = audit_chain.record_chain_begun

    def spy(folder: Path, ask: bool = True) -> bool:
        conn = sqlite3.connect(db)
        try:
            seen.append(conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0])
        finally:
            conn.close()
        return real(folder, ask)

    monkeypatch.setattr(audit_chain, "record_chain_begun", spy)
    store = AuditStore(db)
    try:
        store.append_session("s1", "/ws", 1.0)
    finally:
        store.close()
    assert seen == [0]
