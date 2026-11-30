"""A path that is not a writable regular file is set aside (TD-5420, review round 7, item 5).

A directory, a FIFO or a 0400 file at audit.db made every write and every
``verify_chain`` raise, on each attempt, while writes piled up. It is now
renamed (never deleted), noted, and recording goes on in a new file; if it
cannot be renamed, this run records in memory and the check says so.
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest

from tests.audit_chain_helpers import kept_files
from tstd import audit_guard
from tstd.audit import AuditStore, audit_db_path
from tstd.audit_conn import is_memory
from tstd.audit_doctor import audit_doctor_row
from tstd.audit_guard import IN_MEMORY_WHY
from tstd.audit_open import open_audit_store
from tstd.audit_queries import session_spend
from tstd.audit_tamper import UNMOVED, read_notes


def _unusable(db: Path) -> list[Path]:
    found = db.parent.glob(f"{db.name}.unusable-*")
    return sorted(p for p in found if not p.name.endswith(("-wal", "-shm")))


def _records(store: AuditStore) -> None:
    store.record_session_attach("s1", "/ws", 1.0)
    store.append_turn("s1", 1, "brain", 1, 0.0, 0.1, ts=2.0)


@pytest.mark.parametrize("make", ["directory", "fifo"])
def test_a_directory_or_fifo_at_the_path_is_set_aside_and_recording_goes_on(
    tmp_path: Path, make: str
) -> None:
    db = audit_db_path(tmp_path)
    if make == "directory":
        db.mkdir()
        (db / "inside").write_text("kept as it is")
    else:
        if not hasattr(os, "mkfifo"):
            pytest.skip("no FIFOs here")
        os.mkfifo(db)
    store, recovery = open_audit_store(tmp_path)
    try:
        assert recovery is None and not is_memory(store._live)
        _records(store)
        (kept,) = _unusable(db)
        if make == "directory":
            assert (kept / "inside").read_text() == "kept as it is"
        assert [n.kept_as for n in read_notes(tmp_path)] == [kept.name]
        report = store.verify_chain()
        assert report.first_bad is None and report.rows_checked >= 2
        assert session_spend(store, "s1").by_tier == {}  # the kept one is not read: no raise
        assert audit_doctor_row(report).status == "fail"  # it names the set-aside
    finally:
        store.close()


def test_a_0400_audit_db_is_set_aside_as_evidence_and_its_spend_still_read(
    tmp_path: Path,
) -> None:
    if os.geteuid() == 0:
        pytest.skip("root writes a 0400 file")
    db = audit_db_path(tmp_path)
    first = AuditStore(db)
    first.record_session_attach("s1", "/ws", 1.0)
    first.append_model_call("s1", None, "brain", "m", 1, 0, 1, 4.0, ts=3.0)
    first.close()
    os.chmod(db, 0o400)
    store = AuditStore(db)
    try:
        store.record_session_attach("s1", "/ws", 1.0)
        store.append_model_call("s1", None, "brain", "m", 1, 0, 1, 2.0, ts=4.0)
        (kept,) = kept_files(db)
        assert kept.name.startswith("audit.db.tampered-")
        assert "cannot be read and written" in read_notes(tmp_path)[0].why
        assert session_spend(store, "s1").by_tier == {"brain": 6.0}
        assert store.verify_chain().first_bad is None
    finally:
        store.close()


def test_a_path_that_cannot_be_moved_records_in_memory_and_the_check_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = audit_db_path(tmp_path)
    db.mkdir()
    monkeypatch.setattr(audit_guard, "set_aside_kept", lambda _p, _k: None)
    store = AuditStore(db)
    try:
        assert is_memory(store._live)
        _records(store)
        report = store.verify_chain()
        whys = [n.why for n in report.set_aside]
        assert whys[0].startswith(UNMOVED) and IN_MEMORY_WHY in whys
        assert db.is_dir()  # never deleted
        assert audit_doctor_row(report).status == "fail"
    finally:
        store.close()


def test_a_directory_put_at_the_path_while_running_is_set_aside_too(tmp_path: Path) -> None:
    db = audit_db_path(tmp_path)
    store = AuditStore(db)
    try:
        _records(store)
        os.replace(db, tmp_path / "moved.db")
        db.mkdir()
        store.append_turn("s1", 2, "brain", 1, 0.0, 0.1, ts=3.0)
        assert len(_unusable(db)) == 1 and db.is_file()
        conn = sqlite3.connect(db)
        try:
            assert conn.execute("SELECT turn_index FROM turns").fetchall() == [(2,)]
        finally:
            conn.close()
        assert store.verify_chain().first_bad is None
    finally:
        store.close()
