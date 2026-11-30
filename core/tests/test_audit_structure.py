"""The database's structure is not trusted (TD-5420, review round 3, items 1, 2, 4, 5, 6, 8).

Triggers, a rebuilt table, a renamed column or table, an added unique
index or a ``sqlite_sequence`` at its ceiling forged, dropped or stopped
new rows while Doctor said ok. The expected structure is now exactly what
this build's migrations make; a database that differs is set aside as
``audit.db.tampered-<stamp>`` and a new one started, with the pending row.
"""

from __future__ import annotations

import os
import sqlite3
import stat
import sys
from pathlib import Path

import pytest

from tests.audit_chain_helpers import assert_set_aside, fill, kept_files, raw
from tstd.audit import MIGRATIONS, AuditStore
from tstd.audit_doctor import audit_doctor_row
from tstd.audit_structure import expected_master, read_master
from tstd.audit_tamper import NOTE_FILE

_TURN = "INSERT INTO turns (session_id, turn_index, tier, tokens, cost, duration, ts)"
_KEYED = "id INTEGER PRIMARY KEY AUTOINCREMENT,"
_COLS = (
    "id, session_id, turn_index, tier, tokens, cost, duration, ts, prev_hash, row_hash, mac, key_id"
)


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "audit.db"
    store = AuditStore(path)
    fill(store)
    store.close()
    return path


def test_a_v1_database_migrated_to_v9_matches_a_fresh_one(tmp_path: Path) -> None:
    """Including the first v1, whose decisions.commit_sha was NOT NULL (TD-1412)."""
    oldest = MIGRATIONS[0].replace("commit_sha TEXT NULL", "commit_sha TEXT NOT NULL")
    assert oldest != MIGRATIONS[0]
    for first in (MIGRATIONS[0], oldest):
        folder = tmp_path / f"v1-{len(first)}"
        folder.mkdir()
        path = folder / "audit.db"
        conn = sqlite3.connect(path)
        AuditStore._migrate(conn, [first])
        conn.execute("INSERT INTO sessions VALUES ('s1', '/ws', 1.0)")
        conn.commit()
        conn.close()
        store = AuditStore(path)
        try:
            assert store.schema_version == len(MIGRATIONS)
            assert read_master(store._conn) == expected_master()
            assert store.verify_chain().ok
        finally:
            store.close()
        assert not kept_files(path)


_FORGE = (
    "CREATE TRIGGER forge AFTER INSERT ON turns BEGIN"
    " UPDATE turns SET tokens = 999 WHERE id = NEW.id; END;"
)


@pytest.mark.parametrize(
    ("sql", "what"),
    [
        (_FORGE, "trigger forge that TST Desk never made"),
        (
            "CREATE TRIGGER quiet BEFORE INSERT ON turns BEGIN SELECT RAISE(IGNORE); END;",
            "trigger quiet",
        ),
        (
            "CREATE TRIGGER gone AFTER INSERT ON turns BEGIN"
            " DELETE FROM turns WHERE id = NEW.id; END;",
            "trigger gone",
        ),
        (
            "PRAGMA foreign_keys = OFF; BEGIN; ALTER TABLE turns RENAME TO t_old;"
            f"CREATE TABLE turns ({_COLS.replace('id,', _KEYED, 1)},"
            " UNIQUE (session_id) ON CONFLICT IGNORE);"
            f"INSERT INTO turns ({_COLS}) SELECT {_COLS} FROM t_old WHERE id = 1;"
            "DROP TABLE t_old; COMMIT;",
            "an index sqlite_autoindex_turns_1 that TST Desk never made",
        ),
        ("ALTER TABLE chain_genesis RENAME COLUMN digest TO d", "table chain_genesis"),
        ("ALTER TABLE sessions RENAME COLUMN workspace_path TO w", "table sessions"),
        ("CREATE UNIQUE INDEX one_turn ON turns(turn_index)", "index one_turn"),
        ("PRAGMA foreign_keys = OFF; DROP TABLE sessions;", "table sessions is gone"),
        (
            "UPDATE sqlite_sequence SET seq = 9223372036854775807 WHERE name = 'turns'",
            "sqlite_sequence for turns",
        ),
    ],
)
def test_a_changed_structure_is_set_aside_at_open_and_recording_goes_on(
    db: Path, sql: str, what: str
) -> None:
    raw(db, sql)
    assert_set_aside(db, what)
    store = AuditStore(db)  # the new file is the one TST Desk made: kept as it is
    try:
        assert len(kept_files(db)) == 1
        assert store._conn.execute("SELECT tokens FROM turns").fetchall() == [(1,)]
    finally:
        store.close()


@pytest.mark.parametrize(
    "sql",
    [
        _FORGE,
        "CREATE TRIGGER quiet BEFORE INSERT ON turns BEGIN SELECT RAISE(IGNORE); END;",
        "CREATE UNIQUE INDEX one_turn ON turns(turn_index)",
        "ALTER TABLE sessions RENAME COLUMN workspace_path TO w",
        "PRAGMA foreign_keys = OFF; DROP TABLE sessions;",
        "UPDATE sqlite_sequence SET seq = 9223372036854775807 WHERE name = 'turns'",
    ],
)
def test_a_change_made_while_running_sets_it_aside_before_the_next_row(db: Path, sql: str) -> None:
    store = AuditStore(db)
    try:
        store.record_session_attach("s1", "/ws", 5000.0)
        raw(db, sql)
        turn = store.append_turn("s1", 9, "brain", 7, 0.5, 0.1, ts=2000.0)
        # The session the turn belongs to was carried into the new log.
        rows = store._conn.execute("SELECT id, session_id, tokens FROM turns").fetchall()
        assert rows == [(turn, "s1", 7)]
        assert kept_files(db)
        report = store.verify_chain()
        assert report.first_bad is None and report.set_aside
        assert audit_doctor_row(report).status == "fail"
    finally:
        store.close()


def test_a_row_that_does_not_read_back_as_written_sets_it_aside(db: Path) -> None:
    """A temporary trigger is invisible to sqlite_master; the read-back still sees it."""
    store = AuditStore(db)
    try:
        store.record_session_attach("s1", "/ws", 5000.0)
        store._conn.execute(
            "CREATE TEMP TRIGGER late AFTER INSERT ON main.turns WHEN NEW.row_hash IS NOT NULL"
            " BEGIN UPDATE turns SET tier = 'forged' WHERE rowid = NEW.rowid; END"
        )
        store.append_turn("s1", 9, "brain", 7, 0.5, 0.1, ts=2000.0)
        assert store._conn.execute("SELECT tier FROM turns").fetchall() == [("brain",)]
        report = store.verify_chain()
        assert report.first_bad is None
        assert "stored with a different tier" in report.set_aside[0].why
    finally:
        store.close()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_the_kept_file_is_0600_evidence_and_doctor_keeps_saying_so(db: Path) -> None:
    raw(db, _FORGE)
    assert_set_aside(db, "trigger forge")
    (kept,) = kept_files(db)
    assert stat.S_IMODE(os.stat(kept).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(db.parent / NOTE_FILE).st_mode) == 0o600
    conn = sqlite3.connect(kept)
    try:  # the evidence is intact: the trigger and the old rows are there
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
        assert "forge" in names
        assert conn.execute("SELECT COUNT(*) FROM turns").fetchone()[0] == 3
    finally:
        conn.close()
    for _ in range(2):  # every restart
        store = AuditStore(db)
        try:
            row = audit_doctor_row(store.verify_chain())
            assert row.status == "fail" and kept.name in row.detail
        finally:
            store.close()
    (db.parent / NOTE_FILE).unlink()
    store = AuditStore(db)
    try:
        assert audit_doctor_row(store.verify_chain()).status != "fail"
    finally:
        store.close()


def test_a_reader_that_sets_it_aside_moves_the_writer_too(db: Path) -> None:
    writer = AuditStore(db)
    try:
        writer.record_session_attach("s1", "/ws", 5000.0)
        raw(db, _FORGE)
        AuditStore(db).close()  # a usage read opens its own store
        assert len(kept_files(db)) == 1
        writer.append_turn("s1", 9, "brain", 7, 0.5, 0.1, ts=2000.0)
        assert len(kept_files(db)) == 1
        reader = AuditStore(db)
        try:
            assert reader._conn.execute("SELECT tokens FROM turns").fetchall() == [(7,)]
        finally:
            reader.close()
    finally:
        writer.close()


def test_a_folder_a_newer_version_wrote_is_not_set_aside(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tstd.data_version import NewerData

    monkeypatch.setattr("tstd.audit_guard.read_only", lambda: NewerData(99, "9.9.9"))
    raw(db, "CREATE TABLE added_by_a_newer_version (x)")
    AuditStore(db).close()
    assert not kept_files(db)
    assert not (db.parent / NOTE_FILE).exists()


def test_a_claimed_newer_schema_in_our_folder_is_set_aside_as_newer(db: Path) -> None:
    """TD-5420 set it aside as tampered; TD-5421 (review round 2) as ``newer``.

    Only data_version.json marks a folder newer. A log whose own version
    row says so is kept as evidence all the same, noted, and fails Doctor
    (this build cannot vouch for it), in words that accuse no one; recording
    goes on in a new audit.db on disk.
    """
    raw(db, "INSERT INTO schema_migrations VALUES (99, 0); CREATE TABLE extra (x);")
    store = AuditStore(db)
    try:
        (kept,) = [
            p for p in db.parent.glob("audit.db.newer-*") if not p.name.endswith(("-wal", "-shm"))
        ]
        assert not kept_files(db) and store._live == db
        store.append_session("s9", "/ws", 3000.0)
        report = store.verify_chain()
        assert report.first_bad is None and report.set_aside, report
        row = audit_doctor_row(report)
        assert row.status == "fail" and kept.name in row.detail
        assert "written by a newer TST Desk (schema v99)" in row.detail
        assert "changed outside TST Desk" not in row.detail
    finally:
        store.close()


def test_a_file_that_cannot_be_moved_leaves_the_run_recording_in_memory(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows will not rename a file another process holds open."""
    monkeypatch.setattr("tstd.audit_guard.set_aside_kept", lambda _path, _kind: None)
    raw(db, _FORGE)
    store = AuditStore(db)
    try:
        store.append_session("s9", "/ws", 3000.0)
        store.append_turn("s9", 1, "brain", 1, 0.5, 0.1, ts=3001.0)
        assert store._conn.execute("SELECT tokens FROM turns").fetchall() == [(1,)]
        row = audit_doctor_row(store.verify_chain())
        assert row.status == "fail"
        assert "could not be moved" in row.detail and "in memory" in row.detail
    finally:
        store.close()
    assert not kept_files(db)
