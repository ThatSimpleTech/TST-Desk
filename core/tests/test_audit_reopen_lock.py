"""A reopen that hits a lock keeps the connection it had (TD-5420, review round 5, item 1).

The guard closed its connection before opening the new one. When that open
hit a lock, the closed handle stayed, and after the lock went the next write
failed "Cannot operate on a closed database", which was taken for tampering:
a healthy audit.db was set aside. The new connection is now opened first and
swapped in only once it works; a lock or a closed handle is never tampering.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from tests.audit_chain_helpers import kept_files, raw
from tstd.audit import AuditStore
from tstd.audit_tamper import read_notes

_FORGE = "CREATE TRIGGER forge AFTER INSERT ON turns BEGIN SELECT 1; END;"


@pytest.mark.parametrize("error", ["database is locked", "unable to open database file"])
def test_a_reopen_that_hits_a_lock_does_not_set_a_healthy_log_aside(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: str
) -> None:
    db = tmp_path / "audit.db"
    writer = AuditStore(db)
    try:
        writer.append_session("s1", "/ws", 1.0)
        raw(db, _FORGE)
        AuditStore(db).close()  # another opener sets it aside and starts a new audit.db
        assert len(kept_files(db)) == 1

        def refuse(_path: Path, _wait_ms: int | None = None) -> sqlite3.Connection:
            raise sqlite3.OperationalError(error)

        with monkeypatch.context() as m:
            m.setattr("tstd.audit_guard.connect", refuse)
            with pytest.raises(sqlite3.OperationalError, match=error):
                writer.append_turn("s1", 1, "brain", 1, 0.0, 0.1, ts=2.0)
        # The lock is gone: the kept write and this one go into the new audit.db
        # (round 6: a write a lock stopped is kept), which is not set aside.
        writer.append_turn("s1", 2, "brain", 1, 0.0, 0.1, ts=3.0)
        assert len(kept_files(db)) == 1
        assert [n.kept_as for n in read_notes(tmp_path)] == [kept_files(db)[0].name]
        assert writer._conn.execute("SELECT COUNT(*) FROM turns").fetchone()[0] == 2
        report = writer.verify_chain()
        assert report.first_bad is None
    finally:
        writer.close()


def test_a_closed_connection_is_never_taken_for_tampering(tmp_path: Path) -> None:
    db = tmp_path / "audit.db"
    store = AuditStore(db)
    try:
        store.append_session("s1", "/ws", 1.0)
        store._conn.close()
        store.append_turn("s1", 1, "brain", 1, 0.0, 0.1, ts=2.0)  # opened again, and written
        assert store._conn.execute("SELECT COUNT(*) FROM turns").fetchone()[0] == 1
        assert kept_files(db) == []
        assert read_notes(tmp_path) == ()
    finally:
        store.close()
