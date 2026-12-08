"""A kept audit file that cannot be read is named, not only felt (TD-5420, review round 5).

Items 2 and 3: a log damaged at start was set aside with no note, and an
``audit.db.damaged-*`` an earlier version left had none either; one that
cannot be read paused every chat at each start while Doctor showed only the
key warning. Every set-aside now writes the note, an earlier version's kept
files go into it on the first start after the upgrade, Doctor's audit row
names each kept file that cannot be read and what to do, and the spend error
names every such file.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from tstd.audit import AuditStore, audit_db_path
from tstd.audit_doctor import UNREADABLE_FIX, audit_doctor_row
from tstd.audit_open import open_audit_store
from tstd.audit_queries import session_spend
from tstd.audit_tamper import EARLIER_MARKER, EARLIER_WHY, NOTE_FILE, read_notes
from tstd.daemon import Daemon
from tstd.store_recovery import Recovery

_EARLIER = "audit.db.damaged-20250101T000000Z"


def _doctor(data: Path) -> tuple[str, str, str | None]:
    store = AuditStore(audit_db_path(data))
    try:
        row = audit_doctor_row(store.verify_chain())
    finally:
        store.close()
    return row.status, row.detail, row.fix


def test_a_log_damaged_at_start_is_noted_and_named_after_a_restart(tmp_path: Path) -> None:
    audit_db_path(tmp_path).write_bytes(os.urandom(8192))
    store, recovery = open_audit_store(tmp_path)
    store.close()
    assert recovery is not None and recovery.kept_as.startswith("audit.db.damaged-")
    (note,) = read_notes(tmp_path)
    assert note.kept_as == recovery.kept_as
    assert "could not open it as the audit log when TST Desk started" in note.why
    status, detail, fix = _doctor(tmp_path)  # a restart: a new store on the same folder
    assert status == "fail"
    assert detail.count(recovery.kept_as) == 2  # noted, and it cannot be read
    assert "each chat pauses when it starts" in detail
    assert fix is not None and fix.startswith(UNREADABLE_FIX)


def test_doctor_names_an_unreadable_kept_file_with_no_note(tmp_path: Path) -> None:
    AuditStore(audit_db_path(tmp_path)).close()
    (tmp_path / _EARLIER).write_bytes(b"not a database at all")
    assert not (tmp_path / NOTE_FILE).exists()
    status, detail, fix = _doctor(tmp_path)
    assert status == "fail"
    assert _EARLIER in detail and "cannot be read" in detail
    assert fix == UNREADABLE_FIX
    assert "Move each file named out of the data folder" in UNREADABLE_FIX


def test_every_unreadable_file_is_named_in_the_spend_error(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    store = AuditStore(audit_db_path(tmp_path))
    try:
        for name in (_EARLIER, "audit.db.tampered-20250102T000000Z"):
            (tmp_path / name).write_bytes(b"garbage")
        with caplog.at_level("WARNING", logger="tstd.audit_spend"):
            assert session_spend(store, "s1").total == 0
        logged = " ".join(str(getattr(r, "extra_fields", "")) for r in caplog.records)
        assert _EARLIER in logged
        assert "audit.db.tampered-20250102T000000Z" in logged
    finally:
        store.close()


def _earlier_folder(data: Path) -> None:
    data.mkdir()
    (data / "data_version.json").write_text(json.dumps({"format": 1, "written_by": "0.5.12"}))
    AuditStore(audit_db_path(data)).close()
    (data / _EARLIER).write_bytes(b"not a database at all")


async def test_an_earlier_versions_kept_file_is_noted_on_the_first_start_after_upgrade(
    tmp_path: Path,
) -> None:
    data = tmp_path / "data"
    _earlier_folder(data)
    daemon = Daemon(data_dir=data)
    try:
        daemon._open_audit().close()
        (note,) = read_notes(data)
        assert (note.kept_as, note.why) == (_EARLIER, EARLIER_WHY)
        row = await daemon._check_audit_chain()
        assert row.status == "fail" and _EARLIER in row.detail
    finally:
        await daemon._shutdown()
    # Once noted, a later start does not add it again after the note is deleted.
    (data / NOTE_FILE).unlink()
    again = Daemon(data_dir=data)
    try:
        again._open_audit().close()
        assert read_notes(data) == ()
    finally:
        await again._shutdown()


async def test_the_in_memory_row_names_an_unreadable_kept_file(tmp_path: Path) -> None:
    data = tmp_path / "data"
    _earlier_folder(data)
    daemon = Daemon(data_dir=data)
    try:
        daemon._audit_recovery = Recovery(
            store="audit", kept_as="", from_backup=0, rebuilt=0, error="locked", memory_only=True
        )
        row = await daemon._check_audit_chain()
        assert row.status == "fail"
        assert _EARLIER in row.detail and "not checked" in row.detail
        assert row.fix is not None and row.fix.startswith(UNREADABLE_FIX)
    finally:
        await daemon._shutdown()


async def test_an_unreadable_stamp_does_not_note_kept_files_again_after_the_note_is_deleted(
    tmp_path: Path,
) -> None:
    """Review round 6, item 6: an unreadable data_version.json is never restamped, so
    every start looked like the first after the upgrade and re-noted the kept files."""
    data = tmp_path / "data"
    _earlier_folder(data)
    (data / "data_version.json").write_text("{ not json")
    first = Daemon(data_dir=data)
    try:
        first._open_audit().close()
        assert [n.kept_as for n in read_notes(data)] == [_EARLIER]
    finally:
        await first._shutdown()
    (data / NOTE_FILE).unlink()
    again = Daemon(data_dir=data)
    try:
        again._open_audit().close()
        assert read_notes(data) == ()
    finally:
        await again._shutdown()
    # That they were noted is kept in a marker of its own, owner-only.
    assert stat.S_IMODE((data / EARLIER_MARKER).stat().st_mode) == 0o600
