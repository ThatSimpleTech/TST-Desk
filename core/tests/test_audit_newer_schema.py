"""A newer audit schema is set aside as ``newer``; recording goes on, on disk (TD-5421).

Review round 2. An audit.db whose ``schema_migrations`` names a step this
build does not know, in a folder not marked newer, is kept as
``audit.db.newer-<stamp>`` (never "tampered"), noted, and a new audit.db is
started at once: after a downgrade and "Continue with a backup" every later
start records to disk, not to memory. This build cannot check that file, so
Doctor fails for it as for any set-aside, in words that accuse no one, and
the export is not "ok". A known schema whose structure differs is still
tampered; a folder marked newer (data_version.json) is still read-only.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import stat
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import pytest

from tests.audit_chain_helpers import fill, kept_files, raw
from tests.machine_helpers import Fleet, ask, window
from tstd.audit import MIGRATIONS, AuditStore, audit_db_path
from tstd.audit_doctor import audit_doctor_row
from tstd.audit_open import open_audit_store
from tstd.audit_rows import read_all
from tstd.audit_spend import session_spend
from tstd.audit_tamper import NOTE_FILE, newer_why, read_notes
from tstd.audit_wire import AuditFilters
from tstd.data_version import DATA_FORMAT, STAMP_NAME, set_read_only

NEWER = len(MIGRATIONS) + 1
#: What a later step could do: a new column, and its version.
_NEWER_STEP = (
    "ALTER TABLE tool_calls ADD COLUMN later_field TEXT;"
    f"INSERT INTO schema_migrations (version, applied_at) VALUES ({NEWER}, 0);"
)
#: A tamperer's bump: only the version row, no change to the structure.
_BUMP = f"INSERT INTO schema_migrations (version, applied_at) VALUES ({NEWER}, 0);"
_CHANGED = "changed outside TST Desk"


def _log(folder: Path, step: str) -> Path:
    db = audit_db_path(folder)
    store = AuditStore(db)
    fill(store)
    store.append_model_call("s1", None, "brain", "m", 100, 0, 50, 1.25, ts=1100.0)
    store.close()
    raw(db, step)
    return db


def _newer_kept(folder: Path) -> list[Path]:
    found = folder.glob("audit.db.newer-*")
    return sorted(p for p in found if not p.name.endswith(("-wal", "-shm")))


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sessions(db: Path) -> set[str]:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return {str(r[0]) for r in conn.execute("SELECT session_id FROM sessions")}
    finally:
        conn.close()


def test_a_newer_schema_is_set_aside_as_newer_and_recording_goes_on(tmp_path: Path) -> None:
    db = _log(tmp_path, _NEWER_STEP)
    before = _digest(db)
    store, recovery = open_audit_store(tmp_path)
    try:
        assert recovery is None
        (kept,) = _newer_kept(tmp_path)
        assert kept_files(db) == []  # not "tampered"
        assert _digest(kept) == before and stat.S_IMODE(kept.stat().st_mode) == 0o600
        (note,) = read_notes(tmp_path)
        assert note.kept_as == kept.name and note.why == newer_why(NEWER) and note.newer
        assert "written by a newer TST Desk" in note.why and "cannot check it" in note.why
        # A new audit.db on disk, at this build's schema, takes this run's records.
        assert store._live == db and store.schema_version == len(MIGRATIONS)
        store.append_session("s2", "/ws", 5.0)
        store.append_decision("s2", "B", "x", "y", None, ts=6.0)
        # The kept file is read for spend and the Audit view, read-only.
        assert session_spend(store, "s1", tmp_path).by_tier["brain"] == pytest.approx(1.25)
        sources = {r.source for r in read_all(store, AuditFilters(), tmp_path)}
        assert sources == {"audit.db", kept.name}
        row = audit_doctor_row(store.verify_chain())
    finally:
        store.close()
    assert _sessions(db) == {"s2"} and _digest(kept) == before
    assert row.status == "fail", row
    assert "written by a newer TST Desk" in row.detail and kept.name in row.detail
    assert _CHANGED not in row.detail


def test_a_known_schema_whose_structure_differs_is_still_tampered(tmp_path: Path) -> None:
    db = _log(tmp_path, "ALTER TABLE tool_calls ADD COLUMN later_field TEXT;")
    store, _ = open_audit_store(tmp_path)
    try:
        (kept,) = kept_files(db)
        assert kept.name.startswith("audit.db.tampered-") and _newer_kept(tmp_path) == []
        (note,) = read_notes(tmp_path)
        assert not note.newer and "tool_calls was changed" in note.why
        row = audit_doctor_row(store.verify_chain())
    finally:
        store.close()
    assert row.status == "fail" and _CHANGED in row.detail
    assert "newer TST Desk" not in row.detail


def test_a_newer_log_put_at_the_path_while_running_is_set_aside_as_newer(tmp_path: Path) -> None:
    other = tmp_path / "other"
    other.mkdir()
    newer = _log(other, _NEWER_STEP)
    db = audit_db_path(tmp_path)
    store = AuditStore(db)
    try:
        store.append_session("s1", "/ws", 1.0)
        for suffix in ("-wal", "-shm"):
            db.with_name(db.name + suffix).unlink(missing_ok=True)
        shutil.copyfile(newer, db.with_name("audit.db.next"))
        db.with_name("audit.db.next").replace(db)
        store.append_decision("s1", "B", "x", "y", None, ts=6.0)
        assert store._live == db
    finally:
        store.close()
    (kept,) = _newer_kept(tmp_path)
    assert kept_files(db) == [] and read_notes(tmp_path)[0].kept_as == kept.name
    assert "s1" in _sessions(db)  # the session the decision refers to went with it


@pytest.fixture
async def fleet(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Fleet]:
    fleet = Fleet(monkeypatch)
    try:
        yield fleet
    finally:
        await fleet.close()
        set_read_only(None)  # a folder marked newer sets it for the process


def _session_and_decision(sid: str, ts: float) -> Callable[[AuditStore], None]:
    def write(store: AuditStore) -> None:
        store.append_session(sid, "/ws", ts)
        store.append_decision(sid, "B", "x", "y", None, ts=ts)

    return write


async def test_a_downgrade_and_continue_records_to_disk_across_a_restart(
    tmp_path: Path, fleet: Fleet
) -> None:
    data = tmp_path / "a"
    data.mkdir()
    # A newer TST Desk migrated the log; the folder's stamp is this version's
    # again, as "Continue with a backup" leaves it (TD-5399).
    _log(data, _NEWER_STEP)
    first = await fleet.start(data)
    assert first._audit_writer is not None
    await first._audit_writer.read_store(_session_and_decision("s2", 5.0))
    await fleet.stop(first)
    db = audit_db_path(data)
    assert "s2" in _sessions(db)
    second = await fleet.start(data)
    assert second._audit_writer is not None
    await second._audit_writer.read_store(_session_and_decision("s3", 6.0))
    async with window(second) as ws:
        frame = {"type": "get_audit_rows", "filters": {"kinds": ["decision"]}}
        reply = await ask(ws, frame, "audit_rows")
    await fleet.stop(second)
    assert {"s2", "s3"} <= _sessions(db)
    assert len(_newer_kept(data)) == 1  # set aside once, not on every start
    by_source = {(r["source"], r["session_id"]) for r in reply["rows"]}
    assert ("audit.db", "s2") in by_source and ("audit.db", "s3") in by_source


async def test_a_version_bump_fails_doctor_and_the_export_is_not_ok(
    tmp_path: Path, fleet: Fleet
) -> None:
    data = tmp_path / "a"
    data.mkdir()
    _log(data, _BUMP)
    daemon = await fleet.start(data)
    row = await daemon._check_audit_chain()
    assert row.status == "fail", row
    assert "written by a newer TST Desk" in row.detail and _CHANGED not in row.detail
    (kept,) = _newer_kept(data)
    async with window(daemon) as ws:
        reply = await ask(ws, {"type": "export_audit", "format": "jsonl"}, "audit_exported")
    assert reply["type"] == "audit_exported", reply
    header = json.loads(_first_line(Path(reply["path"])))["chain"]
    assert header["status"] == reply["chain"]["status"] == "broken"
    assert kept.name in header["set_aside"] and kept.name in header["unchecked_sources"]
    assert header["checked_sources"] == ["audit.db"]


async def test_a_set_aside_note_plus_a_newer_schema_still_fails(
    tmp_path: Path, fleet: Fleet
) -> None:
    data = tmp_path / "a"
    data.mkdir()
    db = _log(data, "ALTER TABLE tool_calls ADD COLUMN later_field TEXT;")
    AuditStore(db).close()  # set aside as tampered, a new log started
    (tampered,) = kept_files(db)
    store = AuditStore(db)
    store.append_session("s5", "/ws", 50.0)
    store.close()
    raw(db, _BUMP)
    daemon = await fleet.start(data)
    row = await daemon._check_audit_chain()
    (kept,) = _newer_kept(data)
    assert row.status == "fail", row
    assert tampered.name in row.detail and kept.name in row.detail
    assert _CHANGED in row.detail and "written by a newer TST Desk" in row.detail


async def test_a_folder_marked_newer_is_still_read_only(tmp_path: Path, fleet: Fleet) -> None:
    data = tmp_path / "a"
    await fleet.stop(await fleet.start(data))  # a real folder first, as a newer one ran on
    db = audit_db_path(data)
    for path in (db, db.with_name("audit.db-wal"), db.with_name("audit.db-shm")):
        path.unlink(missing_ok=True)
    _log(data, _NEWER_STEP)
    (data / STAMP_NAME).write_text(
        json.dumps({"format": DATA_FORMAT + 1, "written_by": "9.9.9"}), encoding="utf-8"
    )
    before, names = _digest(db), sorted(os.listdir(data))
    daemon = await fleet.start(data)
    row = await daemon._check_audit_chain()
    await fleet.stop(daemon)
    assert row.status == "warn" and "not checked" in row.detail, row
    assert _newer_kept(data) == [] and not (data / NOTE_FILE).exists()
    assert _digest(db) == before and sorted(os.listdir(data)) == names


def _first_line(path: Path) -> str:
    """Sync on purpose: blocking file calls do not belong in an async body (ASYNC240)."""
    return path.read_text(encoding="utf-8").splitlines()[0]


async def test_a_folder_marked_newer_does_not_hide_a_set_aside(
    tmp_path: Path, fleet: Fleet
) -> None:
    """Marking the folder newer (writing data_version.json) keeps the failure a failure."""
    data = tmp_path / "a"
    await fleet.stop(await fleet.start(data))
    db = audit_db_path(data)
    raw(db, "CREATE TABLE extra (x);")
    AuditStore(db).close()  # set aside as tampered
    (tampered,) = kept_files(db)
    (data / STAMP_NAME).write_text(
        json.dumps({"format": DATA_FORMAT + 1, "written_by": "9.9.9"}), encoding="utf-8"
    )
    daemon = await fleet.start(data)
    row = await daemon._check_audit_chain()
    async with window(daemon) as ws:
        reply = await ask(ws, {"type": "get_audit_rows"}, "audit_rows")
    assert row.status == "fail" and tampered.name in row.detail, row
    assert reply["chain"]["status"] == "broken", reply["chain"]
    assert reply["chain"]["set_aside"] == [tampered.name]


def test_a_newer_note_never_hides_an_earlier_tampered_one(tmp_path: Path) -> None:
    """Round 3: unmoved entries merged under the latest reason, so "newer" hid a tamper."""
    from tstd.audit_tamper import UNMOVED, newer_why, read_notes, record_note

    record_note(tmp_path, "", f"{UNMOVED}: a trigger was added")
    record_note(tmp_path, "", f"{UNMOVED}: {newer_why(99)}")
    notes = read_notes(tmp_path)
    assert sorted(n.newer for n in notes) == [False, True]
    assert any("a trigger was added" in n.why for n in notes)
