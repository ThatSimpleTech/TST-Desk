"""The manager's set-aside switch and the fourth review of the key store rules (TD-5420).

Rule B (round 3's in-place data_folder -> keychain switch) is replaced, by
the manager's decision, with a set-aside: the folder-key chain check runs
once, its result goes in the note, audit.db is kept as
``audit.db.folder-key-<stamp>``, and a new log begins with a keychain key.

Each test that is a change fails on 8adcb6f9; its docstring says how. The
keychain is always a fake (:mod:`tests.audit_key_helpers`).
"""

from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path

import pytest

from tests.audit_chain_helpers import raw
from tests.audit_key_helpers import (
    Keyring,
    chained,
    folder_key_files,
    forge,
    jsonl,
    refused,
    switched,
    turns,
    v8_log,
)
from tstd import audit_key, audit_key_store, keychain
from tstd.audit import AuditStore
from tstd.audit_chain import CHAINED_TABLES
from tstd.audit_doctor import audit_doctor_row
from tstd.audit_handlers import _check
from tstd.audit_hash import sign
from tstd.audit_integrity import BROKEN, NOT_VERIFIED, VERIFIED
from tstd.audit_key import IntegrityKey
from tstd.audit_key_file import KEYED_FILE
from tstd.audit_key_store import OUTAGES_FILE
from tstd.audit_log_now import log_now
from tstd.audit_queries import export_jsonl
from tstd.audit_rows import read_found
from tstd.audit_tamper import TamperNote, read_notes
from tstd.audit_verify import FOLDER_KEY_WHY
from tstd.audit_wire import AuditFilters

INTACT = "verified with the folder key at "
OUTSIDE = "outside any recorded key store outage"


def _folder_log(db: Path, monkeypatch: pytest.MonkeyPatch) -> Keyring:
    """A v8 log with turns 2 and 3 signed under data_folder, the keychain working."""
    v8_log(db)
    ring = Keyring(monkeypatch)
    ring.gone = False
    store = AuditStore(db, "data_folder")
    try:
        turns(store, 2, 3)
    finally:
        store.close()
    return ring


def _note(db: Path) -> TamperNote:
    (note,) = [n for n in read_notes(db.parent) if n.folder_key]
    assert [note.kept_as] == [p.name for p in folder_key_files(db)]
    return note


def _audit_export(store: AuditStore, db: Path) -> tuple[str, str, str]:
    """The audit export's header (status, detail) and integrity, as the daemon makes them."""
    found = read_found(store, AuditFilters(), db.parent)
    check, integrity = _check(store, db.parent, False, found.sources)
    return check.status, check.detail, integrity


# ── The manager's switch scenarios ───────────────────────────────────────


def test_switch_intact_note_and_doctor_and_both_exports_show_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """8adcb6f9 switched in place: no audit.db.folder-key file, no note."""
    db = tmp_path / "audit.db"
    switched(db, monkeypatch)
    note = _note(db)
    assert note.result.startswith(INTACT) and note.result.endswith(": intact")
    assert not note.breaks
    assert not (tmp_path / "audit.key-switch-heads").exists()
    store = AuditStore(db)
    try:
        report = store.verify_chain()
        row = audit_doctor_row(report)
        assert row.status == "warn", row
        assert f"{note.kept_as} ({note.result})" in row.detail
        assert export_jsonl(store, tmp_path / "u.jsonl") == 1
        status, detail, integrity = _audit_export(store, db)
    finally:
        store.close()
    (call,) = jsonl(tmp_path / "u.jsonl")
    assert call["source"] == note.kept_as and call["cost"] == 0.5
    assert call["integrity"] == f"{NOT_VERIFIED}, the rows read from {note.kept_as}: {note.result}"
    assert status == "unchecked" and note.result in detail
    assert integrity.startswith(NOT_VERIFIED) and note.result in integrity
    assert "not chain-checked" not in integrity


def test_switch_after_a_row_was_edited_records_broken_at_row_n(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """8adcb6f9 switched in place and named the row; there was no note to record it in."""
    db = tmp_path / "audit.db"
    _folder_log(db, monkeypatch)
    raw(db, "UPDATE turns SET tokens = 999 WHERE id = 2")
    store = AuditStore(db)
    try:
        turns(store, 4)
        note = _note(db)
        assert note.result.startswith(INTACT)
        assert ": broken at row 2 of turns (was changed after it was written)" in note.result
        assert note.breaks
        report = store.verify_chain()
        assert report.first_bad is None, "the new log is intact"
        row = audit_doctor_row(report)
        assert row.status == "fail" and "broken at row 2 of turns" in row.detail
        refused(store, tmp_path, "broken at row 2")
        status, detail, integrity = _audit_export(store, db)
        assert status == "broken" and "broken at row 2" in detail and integrity == BROKEN
    finally:
        store.close()


def test_switch_with_audit_key_unreadable_still_sets_aside_and_chains_anew(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """8adcb6f9 minted a keychain key with no switch record: every folder row broke for good."""
    db = tmp_path / "audit.db"
    ring = _folder_log(db, monkeypatch)
    (tmp_path / audit_key.KEY_FILE).write_text("not a key\n")
    store = AuditStore(db)
    try:
        turns(store, 4)
        note = _note(db)
        assert note.result.startswith("not verified with the folder key: audit.key could not")
        assert "could not run" in note.result and not note.breaks
        report = store.verify_chain()
        assert report.first_bad is None and report.key_source == "keychain"
        assert (report.unsigned, report.unchecked) == (0, 0), "the new log is signed"
        assert audit_doctor_row(report).status == "warn"
        assert export_jsonl(store, tmp_path / "u.jsonl") == 1
    finally:
        store.close()
    assert audit_key.integrity_key_account(tmp_path) in ring.items
    (call,) = jsonl(tmp_path / "u.jsonl")
    assert call["integrity"] == f"{NOT_VERIFIED}, the rows read from {note.kept_as}: {note.result}"


def test_a_failed_key_read_switches_on_the_next_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing is minted while the folder-key log is in place; the next run sets it aside.

    8adcb6f9 never set the log aside.
    """
    db = tmp_path / "audit.db"
    ring = _folder_log(db, monkeypatch)
    ring.fail_reads = 1
    store = AuditStore(db)
    try:
        turns(store, 4)
    finally:
        store.close()
    assert not folder_key_files(db)
    assert audit_key.integrity_key_account(tmp_path) not in ring.items
    assert audit_key.chain_begun_account(tmp_path) not in ring.items
    store = AuditStore(db)
    try:
        turns(store, 5)
        report = store.verify_chain()
        assert report.first_bad is None and report.key_source == "keychain"
    finally:
        store.close()
    note = _note(db)
    assert note.result.endswith(
        ": intact (1 row carries no signature, written while the key store was unavailable)"
    ), note.result


def test_a_set_aside_that_fails_mints_nothing_and_is_tried_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """8adcb6f9 had no set-aside to fail."""
    db = tmp_path / "audit.db"
    ring = _folder_log(db, monkeypatch)
    monkeypatch.setattr("tstd.audit_folder_store.set_aside_kept", lambda path, kind: None)
    store = AuditStore(db)
    try:
        turns(store, 4)
        row = store._conn.execute("SELECT mac FROM turns WHERE turn_index = 4").fetchone()
        assert row == (None,), "an outage while the folder-key log is in place"
    finally:
        store.close()
    assert audit_key.integrity_key_account(tmp_path) not in ring.items
    assert audit_key.chain_begun_account(tmp_path) not in ring.items
    monkeypatch.undo()
    _folder_ring_again(ring, monkeypatch)
    store = AuditStore(db)
    try:
        turns(store, 5)
        assert store.verify_chain().first_bad is None
    finally:
        store.close()
    assert _note(db).result.endswith("unavailable)")


def _folder_ring_again(ring: Keyring, monkeypatch: pytest.MonkeyPatch) -> None:
    """``monkeypatch.undo`` took the fake keychain away too: put the same items back."""
    again = Keyring(monkeypatch)
    again.gone = False
    again.items.update(ring.items)


# ── Robustness: no line of the outages file stops a write or a check ─────


def test_a_huge_rowid_in_the_outages_file_loses_no_write_and_is_named_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """8adcb6f9 raised ValueError (int() of 5000 digits) and lost the audit write."""
    db = tmp_path / "audit.db"
    ring = chained(db, monkeypatch)
    digits = "9" * 5000
    with (tmp_path / OUTAGES_FILE).open("a") as f:
        f.write(f"start 1.0 turns={digits} -\n")
        f.write(f"window 1.0 2.0 turns=1:{digits} - {'0' * 16} {'0' * 64}\n")
    store = AuditStore(db)  # no secret service: an outage
    try:
        turns(store, 5)
        assert store._conn.execute("SELECT count(*) FROM turns WHERE turn_index = 5").fetchone()
        report = store.verify_chain()
        assert report.outage_lines_ignored == 2
        detail = audit_doctor_row(report).detail
        assert detail.count("audit.key-store-outages") == 1
        assert "2 lines of audit.key-store-outages in the data folder are not" in detail
    finally:
        store.close()
    ring.gone = False
    store = AuditStore(db)
    try:
        report = store.verify_chain()
        assert report.first_bad is None and report.unsigned == 1 and not report.unsigned_outside
    finally:
        store.close()


def test_a_malformed_line_never_makes_a_break_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The break stays a break; 8adcb6f9 did not name the ignored line."""
    db = tmp_path / "audit.db"
    ring = chained(db, monkeypatch)
    ring.gone = False
    (tmp_path / OUTAGES_FILE).write_text(f"window 0.0 9e9 turns=-1:{'9' * 30} - x y\n")
    store = AuditStore(db)
    try:
        forge(db, store, "turns", 3, None)
        report = store.verify_chain()
        assert report.unsigned_outside == 2 and report.outage_lines_ignored == 1
        assert "1 line of audit.key-store-outages" in audit_doctor_row(report).detail
        refused(store, tmp_path, OUTSIDE)
    finally:
        store.close()


def test_a_closed_and_an_open_window_with_one_start_do_not_crash_verify(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """8adcb6f9 raised TypeError sorting (start, None) against (start, end)."""
    db = tmp_path / "audit.db"
    chained(db, monkeypatch)
    start = audit_key_store.RUN_STARTED
    marks = _marks_now(db)  # round 5: a window covers rows only of the file it names
    with (tmp_path / OUTAGES_FILE).open("a") as f:
        f.write(f"window {start!r} {start + 1.0!r} turns=4:5 {marks} {'0' * 16} {'0' * 64}\n")
    store = AuditStore(db)  # the outage's start has the same time: this run's
    try:
        turns(store, 5, 6)
        report = store.verify_chain()
        assert report.first_bad is None and report.unsigned == 2
        assert report.outages == ((start, start + 1.0), (start, None))
        assert audit_doctor_row(report).status == "fail"
        assert export_jsonl(store, tmp_path / "u.jsonl") == 1
    finally:
        store.close()


def _marks_now(db: Path) -> str:
    """The marks a window recorded on ``db`` as it is now carries."""
    conn = sqlite3.connect(db)
    try:
        return audit_key_store.marks_text(log_now(conn, CHAINED_TABLES).marks)
    finally:
        conn.close()


# ── Round 4, defect 4: rule A holds when the keychain cannot answer ──────


def _keyed_without_turns(db: Path, monkeypatch: pytest.MonkeyPatch) -> Keyring:
    """A keychain key minted for this folder by a run that wrote no row, then no keyring."""
    v8_log(db)
    ring = Keyring(monkeypatch)
    ring.gone = False
    store = AuditStore(db)
    try:
        assert store._chain.key_state() == "keychain"
    finally:
        store.close()
    ring.gone = True
    return ring


def test_data_folder_on_a_keychain_keyed_folder_without_a_keyring_signs_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """8adcb6f9 signed with a new audit.key here, and back on the keychain the log broke."""
    db = tmp_path / "audit.db"
    ring = _keyed_without_turns(db, monkeypatch)
    store = AuditStore(db, "data_folder")
    try:
        turns(store, 5)
        report = store.verify_chain()
        assert report.key_store == "keychain" and report.key_store_note == "keyed_here"
        assert "audit.keychain-keyed" in audit_doctor_row(report).detail
    finally:
        store.close()
    assert not (tmp_path / audit_key.KEY_FILE).exists()
    assert (tmp_path / KEYED_FILE).exists(), "recorded when the key was minted"
    ring.gone = False
    store = AuditStore(db)
    try:
        report = store.verify_chain()
        # The outage's rows waited unanchored; the keychain run's genesis covers them.
        assert report.first_bad is None, report.first_bad
        assert not report.unsigned_outside and report.key_source == "keychain"
        assert export_jsonl(store, tmp_path / "u.jsonl") == 1
    finally:
        store.close()


def test_no_keychain_helper_on_a_keychain_keyed_folder_signs_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the keychain helper gone, audit.key is not made either: 8adcb6f9 made it."""
    db = tmp_path / "audit.db"
    ring = _keyed_without_turns(db, monkeypatch)
    ring.gone = False
    ring.broken["audit-"] = keychain.KeychainUnavailable("no keychain helper")
    store = AuditStore(db)
    try:
        turns(store, 5)
        report = store.verify_chain()
        assert report.key_source == "none" and report.key_store_note == "keyed_here"
    finally:
        store.close()
    assert not (tmp_path / audit_key.KEY_FILE).exists()


def test_deleting_the_keychain_keyed_record_gains_only_a_loud_break(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The disclosed gap: data_folder then applies, and the folder key's rows read as changed."""
    db = tmp_path / "audit.db"
    ring = _keyed_without_turns(db, monkeypatch)
    (tmp_path / KEYED_FILE).unlink()  # what a data-folder writer can do
    store = AuditStore(db, "data_folder")
    try:
        turns(store, 5)
        assert store.verify_chain().key_store_note == "unconfirmed"
    finally:
        store.close()
    ring.gone = False
    store = AuditStore(db)
    try:
        report = store.verify_chain()
        assert report.first_bad is not None and report.first_bad.why == FOLDER_KEY_WHY
        assert audit_doctor_row(report).status == "fail"
        refused(store, tmp_path, "data-folder key")
    finally:
        store.close()
    assert (tmp_path / KEYED_FILE).exists(), "the next keychain run records it again"


# ── Round 4's other findings no longer apply ─────────────────────────────


def test_the_folder_key_log_never_verifies_in_place_of_the_new_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finding 1 (heads not tied to one audit.db): no heads; the old file put back is a break.

    Fails on 8adcb6f9 at :func:`switched` (no file set aside).
    """
    db = tmp_path / "audit.db"
    switched(db, monkeypatch)
    (kept,) = folder_key_files(db)
    os.replace(kept, db)
    store = AuditStore(db)
    try:
        report = store.verify_chain()
        assert report.first_bad is not None and report.first_bad.why == FOLDER_KEY_WHY
    finally:
        store.close()


def test_no_switch_record_is_read_so_an_unreadable_one_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finding 2: 8adcb6f9 read valid folder rows as folder-signed when its record failed."""
    db = tmp_path / "audit.db"
    ring, _ = switched(db, monkeypatch)
    folder_id = audit_key.folder_id(tmp_path)
    ring.items[f"audit-folder-key-{folder_id}"] = "junk"
    ring.broken["audit-folder-key-"] = keychain.KeychainError("Failed to read keychain")
    store = AuditStore(db)
    try:
        turns(store, 6)
        report = store.verify_chain()
        assert report.first_bad is None and (report.unsigned, report.unchecked) == (0, 0)
        assert export_jsonl(store, tmp_path / "u.jsonl") == 1
    finally:
        store.close()
    assert jsonl(tmp_path / "u.jsonl")[0]["integrity"] != VERIFIED, "its source is the kept file"


def test_a_window_the_folder_key_signed_vouches_for_nothing_after_the_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finding 5 (pinned junk windows): 8adcb6f9 pinned it at the switch and trusted it."""
    db = tmp_path / "audit.db"
    _folder_log(db, monkeypatch)
    folder_key = audit_key.read_key_file(tmp_path / audit_key.KEY_FILE)[1]
    assert folder_key is not None
    _junk_window(tmp_path / OUTAGES_FILE, folder_key)
    store = AuditStore(db)
    try:
        turns(store, 4, 5)
        forge(db, store, "turns", 1, None)
        report = store.verify_chain()
        assert report.unsigned_outside == 2
        refused(store, tmp_path, OUTSIDE)
    finally:
        store.close()


def _junk_window(path: Path, key: IntegrityKey) -> None:
    """A window over every turns row of any audit.db (no marks), signed with ``key``."""
    signed = "turns=-1:1000000 -"
    end = time.time() + 3600.0
    mac = sign(key, f"audit outage {0.0!r} {end!r} {signed}")
    with path.open("a") as f:
        f.write(f"window {0.0!r} {end!r} {signed} {key.key_id} {mac}\n")


# ── Review round 6 ───────────────────────────────────────────────────────


def test_a_switch_on_the_run_that_adds_a_tables_genesis_is_not_broken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Round 6: a folder-key log without a late table's genesis switched as broken."""
    db = tmp_path / "audit.db"
    _folder_log(db, monkeypatch)
    raw(db, "DELETE FROM chain_genesis WHERE table_name = 'approvals'")
    store = AuditStore(db)  # the keychain run: the switch
    try:
        turns(store, 4)
    finally:
        store.close()
    note = _note(db)
    assert note.result.startswith(INTACT) and note.result.endswith(": intact"), note.result


def test_a_start_row_that_is_not_utf8_is_not_carried_into_the_new_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Round 6: a planted non-UTF-8 path made every later write of that chat fail."""
    db = tmp_path / "audit.db"
    _folder_log(db, monkeypatch)
    raw(db, "UPDATE sessions SET workspace_path = CAST(x'ff' AS TEXT)")
    store = AuditStore(db)  # the keychain run: the switch
    try:
        turns(store, 4, 5)
        report = store.verify_chain()
    finally:
        store.close()
    assert report.lost == 0
