"""The file at the path is the log; a connection to any other file is never used (TD-5420, round 6).

Round 5 kept the old connection when a reopen failed and took the path's
identity anyway, so the next write went through the old connection into a
file that was no longer the log: an unlinked one, or a kept one. A foreign
SQLite file at the path made writes "succeed" where no one would read them,
one passing I/O error sent the next write into a kept file, and a trigger
in the old file had the healthy new audit.db set aside with the old file's
reason. Now a stale connection is closed, the path opened afresh (twice,
so one passing error is not a changed file) and judged by its own content.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from tests.audit_chain_helpers import raw
from tstd import audit_guard
from tstd.audit import AuditStore
from tstd.audit_doctor import audit_doctor_row
from tstd.audit_guard import IN_MEMORY_WHY, MEMORY
from tstd.audit_tamper import kept_files, read_notes

_FORGE = "CREATE TRIGGER forge AFTER INSERT ON turns BEGIN SELECT 1; END;"
_SIDES = ("", "-wal", "-shm")


def _turns(path: Path) -> int:
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        return int(conn.execute("SELECT COUNT(*) FROM turns").fetchone()[0])
    finally:
        conn.close()


def _put_at_path(db: Path, content: str | bytes) -> None:
    """Remove the live audit.db and its WAL files and put another file at the path."""
    for side in _SIDES:
        db.with_name(db.name + side).unlink(missing_ok=True)
    if isinstance(content, bytes):
        db.write_bytes(content)
    else:
        raw(db, content)


def _writer(db: Path) -> AuditStore:
    store = AuditStore(db)
    store.append_session("s1", "/ws", 1.0)
    store.append_turn("s1", 1, "brain", 1, 0.0, 0.1, ts=2.0)
    return store


_FOREIGN = {
    "a foreign turns table": "CREATE TABLE turns (x TEXT); INSERT INTO turns VALUES ('theirs');",
    "a foreign sessions table": "CREATE TABLE sessions (x TEXT); CREATE TABLE turns (y TEXT);",
    "a schema_migrations with a text version": (
        "CREATE TABLE schema_migrations (version TEXT, applied_at REAL);"
        "INSERT INTO schema_migrations VALUES ('x', 0); CREATE TABLE turns (y TEXT);"
    ),
    "a schema_migrations with no applied_at": (
        "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY); CREATE TABLE turns (y);"
    ),
}


@pytest.mark.parametrize("sql", _FOREIGN.values(), ids=_FOREIGN.keys())
def test_a_file_that_fails_migration_is_set_aside_and_writes_reach_the_path(
    tmp_path: Path, sql: str
) -> None:
    db = tmp_path / "audit.db"
    writer = _writer(db)
    try:
        _put_at_path(db, sql)
        writer.append_turn("s1", 2, "brain", 1, 0.0, 0.1, ts=3.0)
        writer.append_turn("s1", 3, "brain", 1, 0.0, 0.1, ts=4.0)
        (kept,) = kept_files(tmp_path)
        assert kept.name.startswith("audit.db.tampered-")
        assert [n.kept_as for n in read_notes(tmp_path)] == [kept.name]
        assert writer._live == db
        assert _turns(db) == 2  # both writes are in the file at the path
        row = audit_doctor_row(writer.verify_chain())
        assert row.status == "fail" and kept.name in row.detail
    finally:
        writer.close()


def test_a_file_that_is_not_sqlite_is_set_aside_as_damaged(tmp_path: Path) -> None:
    db = tmp_path / "audit.db"
    writer = _writer(db)
    try:
        _put_at_path(db, b"not a database, not at all, not even close to one" * 40)
        writer.append_turn("s1", 2, "brain", 1, 0.0, 0.1, ts=3.0)
        (kept,) = kept_files(tmp_path)
        assert kept.name.startswith("audit.db.damaged-")
        assert [n.kept_as for n in read_notes(tmp_path)] == [kept.name]
        assert _turns(db) == 1
    finally:
        writer.close()


def _moved_by_another(db: Path, how: str) -> Path:
    """Another opener sets the live file aside and starts a new audit.db; the kept path."""
    if how == "trigger":
        raw(db, _FORGE)
        AuditStore(db).close()
        (kept,) = kept_files(db.parent)
        return kept
    kept = db.with_name(db.name + ".damaged-20260101T000000Z")
    for side in _SIDES:
        source = db.with_name(db.name + side)
        if source.exists():
            source.rename(kept.with_name(kept.name + side))
    AuditStore(db).close()
    return kept


@pytest.mark.parametrize("how", ["trigger", "renamed"])
def test_one_passing_error_on_reopen_never_sends_a_write_elsewhere(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    db = tmp_path / "audit.db"
    writer = _writer(db)
    real = audit_guard.connect
    calls: list[Path] = []

    def flaky(path: Path, wait_ms: int | None = None) -> sqlite3.Connection:
        calls.append(path)
        if len(calls) == 1:
            raise sqlite3.OperationalError("disk I/O error")
        return real(path, wait_ms)

    try:
        kept = _moved_by_another(db, how)
        notes = read_notes(tmp_path)
        monkeypatch.setattr("tstd.audit_guard.connect", flaky)
        writer.append_turn("s1", 2, "brain", 1, 0.0, 0.1, ts=3.0)
        writer.append_turn("s1", 3, "brain", 1, 0.0, 0.1, ts=4.0)
        # The healthy new audit.db is not set aside; nothing is added to the note.
        assert kept_files(tmp_path) == [kept]
        assert read_notes(tmp_path) == notes
        assert _turns(db) == 2
        assert writer.verify_chain().first_bad is None
    finally:
        writer.close()
    assert _turns(kept) == 1  # the kept file holds only what it held when set aside


def test_a_locked_path_keeps_the_write_for_the_next_one_and_writes_it_nowhere_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "audit.db"
    writer = _writer(db)

    def locked(_path: Path, _wait_ms: int | None = None) -> sqlite3.Connection:
        raise sqlite3.OperationalError("database is locked")

    try:
        kept = _moved_by_another(db, "renamed")
        with monkeypatch.context() as m:
            m.setattr("tstd.audit_guard.connect", locked)
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                writer.append_turn("s1", 2, "brain", 1, 0.0, 0.1, ts=3.0)
        assert _turns(db) == 0
        writer.append_turn("s1", 3, "brain", 1, 0.0, 0.1, ts=4.0)
        assert _turns(db) == 2  # the kept write landed first, then this one
        assert kept_files(tmp_path) == [kept]
    finally:
        writer.close()
    assert _turns(kept) == 1


def test_a_write_that_cannot_land_in_any_file_goes_to_memory_never_ok_into_the_old_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "audit.db"
    writer = _writer(db)
    try:
        _put_at_path(db, _FOREIGN["a foreign turns table"])
        monkeypatch.setattr("tstd.audit_guard.set_aside_kept", lambda _path, _kind: None)
        writer.append_turn("s1", 2, "brain", 1, 0.0, 0.1, ts=3.0)
        assert writer._live == MEMORY
        assert writer._conn.execute("SELECT COUNT(*) FROM turns").fetchone()[0] == 1
        report = writer.verify_chain()
        assert IN_MEMORY_WHY in [n.why for n in report.set_aside]
        assert audit_doctor_row(report).status == "fail"
        assert _turns(db) == 1  # only the foreign row: nothing of ours went to the path
    finally:
        writer.close()
