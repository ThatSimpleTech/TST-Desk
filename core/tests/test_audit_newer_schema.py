"""A newer audit schema opens read-only, not as tampered (TD-5421, the manager's rule).

An audit.db whose ``schema_migrations`` names a step this build does not know
was written by a newer TST Desk: it is not set aside, nothing in it changes,
this run records in memory, spend and the Audit view read it from disk, and
Doctor says it is not checked here. A log at a known version whose
structure differs is still set aside as tampered.
"""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from tests.audit_chain_helpers import fill, kept_files, raw
from tests.machine_helpers import Fleet, ask, window
from tstd.audit import MIGRATIONS, AuditStore, audit_db_path
from tstd.audit_conn import is_memory
from tstd.audit_doctor import audit_in_memory_row
from tstd.audit_open import open_audit_store
from tstd.audit_rows import read_all
from tstd.audit_spend import session_spend
from tstd.audit_tamper import NOTE_FILE
from tstd.audit_wire import AuditFilters
from tstd.daemon import Daemon

NEWER = len(MIGRATIONS) + 1
#: What a later step could do: a new column, and its version.
_NEWER_STEP = (
    "ALTER TABLE tool_calls ADD COLUMN worker_id TEXT;"
    f"INSERT INTO schema_migrations (version, applied_at) VALUES ({NEWER}, 0);"
)


def _newer_log(folder: Path) -> Path:
    db = audit_db_path(folder)
    store = AuditStore(db)
    fill(store)
    store.append_model_call("s1", None, "brain", "m", 100, 0, 50, 1.25, ts=1100.0)
    store.close()
    raw(db, _NEWER_STEP)
    return db


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _files(folder: Path) -> set[str]:
    return {p.name for p in folder.iterdir()}


def test_a_newer_schema_is_read_only_not_set_aside(tmp_path: Path) -> None:
    db = _newer_log(tmp_path)
    before, files = _digest(db), _files(tmp_path)
    store, recovery = open_audit_store(tmp_path)
    try:
        assert recovery is None
        assert store.newer_schema == NEWER and is_memory(store._live)
        # Its spend and its rows are read from the file on disk.
        spend = session_spend(store, "s1", tmp_path)
        assert spend.by_tier["brain"] == pytest.approx(1.25)
        rows = read_all(store, AuditFilters(), tmp_path)
        assert {r.source for r in rows} == {"audit.db"} and rows
        # This run's own records go to memory.
        store.append_session("s2", "/ws", 5.0)
        store.append_decision("s2", "B", "x", "y", None, ts=6.0)
    finally:
        store.close()
    assert kept_files(db) == [] and not (tmp_path / NOTE_FILE).exists()
    assert _digest(db) == before and _files(tmp_path) == files
    row = audit_in_memory_row([], None, NEWER)
    assert row.status == "warn"
    assert "written by a newer TST Desk" in row.detail and "not checked here" in row.detail
    assert f"schema version {NEWER}" in row.detail


def test_a_known_version_whose_structure_differs_is_still_set_aside(tmp_path: Path) -> None:
    db = audit_db_path(tmp_path)
    store = AuditStore(db)
    fill(store)
    store.close()
    raw(db, "ALTER TABLE tool_calls ADD COLUMN worker_id TEXT;")
    store, recovery = open_audit_store(tmp_path)
    try:
        assert store.newer_schema is None and recovery is None
        (kept,) = kept_files(db)
        assert kept.name.startswith("audit.db.tampered-")
        report = store.verify_chain()
        assert report.set_aside and "tool_calls was changed" in report.set_aside[0].why
    finally:
        store.close()


def test_a_newer_log_put_at_the_path_while_running_is_not_set_aside(tmp_path: Path) -> None:
    other = tmp_path / "other"
    other.mkdir()
    newer = _newer_log(other)
    db = audit_db_path(tmp_path)
    store = AuditStore(db)
    try:
        store.append_session("s1", "/ws", 1.0)
        for suffix in ("-wal", "-shm"):
            db.with_name(db.name + suffix).unlink(missing_ok=True)
        shutil.copyfile(newer, db.with_name("audit.db.next"))
        db.with_name("audit.db.next").replace(db)
        store.append_decision("s1", "B", "x", "y", None, ts=6.0)
        assert store.newer_schema == NEWER and is_memory(store._live)
    finally:
        store.close()
    assert kept_files(db) == []
    conn = sqlite3.connect(db)
    try:
        assert conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == NEWER
    finally:
        conn.close()


@pytest.fixture
async def daemon(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Daemon]:
    data = tmp_path / "a"
    data.mkdir()
    _newer_log(data)
    fleet = Fleet(monkeypatch)
    try:
        yield await fleet.start(data)
    finally:
        await fleet.close()


async def test_doctor_and_the_view_say_a_newer_log_is_not_checked(daemon: Daemon) -> None:
    db = audit_db_path(daemon.data_dir)
    row = await daemon._check_audit_chain()
    assert row.status == "warn", row
    assert "written by a newer TST Desk" in row.detail and "not checked here" in row.detail
    async with window(daemon) as ws:
        reply = await ask(ws, {"type": "get_audit_rows"}, "audit_rows")
    assert reply["type"] == "audit_rows", reply
    assert reply["chain"]["status"] == "unchecked"
    assert "was written by a newer TST Desk" in reply["chain"]["detail"]
    assert f"schema version {NEWER}" in reply["chain"]["detail"]
    # audit.db is read from disk, unchecked; this run's own log is in memory.
    assert set(reply["chain"]["unchecked_sources"]) == {"audit.db", "this run (in memory)"}
    assert kept_files(db) == []
