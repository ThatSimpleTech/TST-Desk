"""The third security review of the audit key store rules (TD-5420), one test per finding.

Each fails on be6aa071 and passes after:

1. a failed key read on the first keychain run after data_folder left the
   switch never made, so every folder-signed row read as changed;
2. the same, with the switch's heads failing to record once;
3. an unsigned row stamped inside an honest, closed outage window passed;
4. a window forged with the leftover folder key, "ended before the switch",
   covered nulled keychain-era rows;
5. deleting the switch's head row and the rows after it let an earlier
   folder-signed row be edited and re-signed.

The keychain is always a fake (:mod:`tests.audit_key_helpers`).
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import pytest

from tests.audit_chain_helpers import add_column, kept_files, raw
from tests.audit_key_helpers import Keyring, chained, forge, jsonl, refused, switched, turns, v8_log
from tstd import audit_chain_key, audit_key
from tstd.audit import AuditStore
from tstd.audit_doctor import audit_doctor_row
from tstd.audit_hash import sign
from tstd.audit_key import IntegrityKey
from tstd.audit_key_store import OUTAGES_FILE
from tstd.audit_queries import export_jsonl

OUTAGE = "integrity: not verified, key store unavailable "
OUTSIDE = "outside any recorded key store outage"


def _folder_rows(db: Path, monkeypatch: pytest.MonkeyPatch) -> Keyring:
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


def _switch_completes(db: Path, ring: Keyring, tmp_path: Path) -> None:
    """The next keychain run switches: every row verifies, the outage rows in their window."""
    assert audit_key.chain_begun_account(tmp_path) not in ring.items, (
        "no chain-begun record while the switch is pending"
    )
    assert audit_key.integrity_key_account(tmp_path) not in ring.items, "nor a keychain key"
    store = AuditStore(db)
    try:
        turns(store, 5)
        report = store.verify_chain()
        assert report.first_bad is None, report.first_bad
        assert report.key_source == "keychain"
        assert report.unsigned == 1 and not report.unsigned_outside
        assert "was changed" not in audit_doctor_row(report).detail
        assert export_jsonl(store, tmp_path / "u.jsonl") == 1
    finally:
        store.close()
    kept = audit_key.parse_kept(ring.items.get(audit_key.folder_key_account(tmp_path)))
    folder_key = audit_key.read_key_file(tmp_path / audit_key.KEY_FILE)[1]
    assert kept is not None and folder_key is not None and kept.key.key_id == folder_key.key_id
    assert jsonl(tmp_path / "u.jsonl")[0]["integrity"].startswith(OUTAGE + "from ")


# ── Findings 1 and 2: a switch that fails once is tried again ────────────


def test_r1_a_failed_key_read_on_the_first_keychain_run_still_switches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "audit.db"
    ring = _folder_rows(db, monkeypatch)
    ring.fail_reads = 1  # the first keychain run's key read fails once
    store = AuditStore(db)
    try:
        turns(store, 4)
        assert store.verify_chain().key_source == "none"
    finally:
        store.close()
    _switch_completes(db, ring, tmp_path)  # be6aa071: rows 2 and 3 "signed with the folder key"


def test_r2_heads_that_fail_to_record_once_are_recorded_by_the_next_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "audit.db"
    ring = _folder_rows(db, monkeypatch)
    with monkeypatch.context() as m:
        m.setattr(audit_chain_key, "record_heads", lambda *_: None)  # a full disk, once
        store = AuditStore(db)
        try:
            turns(store, 4)
        finally:
            store.close()
    _switch_completes(db, ring, tmp_path)


def test_r2_a_new_key_the_keychain_would_not_keep_is_switched_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The switch record was made but the key was not: the next run starts over."""
    db = tmp_path / "audit.db"
    ring = _folder_rows(db, monkeypatch)
    with monkeypatch.context() as m:
        m.setattr(audit_key, "_keychain_mint", lambda _account: ("error", None))
        store = AuditStore(db)
        try:
            turns(store, 4)
        finally:
            store.close()
    assert audit_key.folder_key_account(tmp_path) in ring.items
    _switch_completes(db, ring, tmp_path)


# ── Finding 3: a window covers the rows its outage wrote, not times ──────


def test_r3_a_row_dated_inside_a_closed_window_but_written_after_it_is_a_break(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "audit.db"
    ring = chained(db, monkeypatch)
    store = AuditStore(db)  # one honest outage
    try:
        turns(store, 5)
    finally:
        store.close()
    ring.gone = False
    store = AuditStore(db)  # healthy again: the window closed, rows signed
    try:
        turns(store, 6, 7, 8)
    finally:
        store.close()
    window = (tmp_path / OUTAGES_FILE).read_text().splitlines()[-1].split(" ")
    assert window[0] == "window"
    inside = (float(window[1]) + float(window[2])) / 2
    raw(db, "DELETE FROM turns WHERE id > 6")
    raw(db, f"UPDATE turns SET tokens = 999, ts = {inside!r} WHERE id = 6")
    store = AuditStore(db)
    try:
        forge(db, store, "turns", 6, None)
        report = store.verify_chain()
        assert report.unsigned_outside == 1, "be6aa071: inside the window by its ts"
        assert OUTSIDE in audit_doctor_row(report).detail
        refused(store, tmp_path, OUTSIDE)
    finally:
        store.close()


# ── Finding 4: the leftover folder key cannot vouch for a window ─────────


def _forged_windows(path: Path, key: IntegrityKey, end: float) -> None:
    """A window over every turns row, signed with ``key``: the line format before and after."""
    spans = "turns=-1:1000000"
    old = sign(key, f"audit outage {0.0!r} {end!r}")
    new = sign(key, f"audit outage {0.0!r} {end!r} {spans}")
    with path.open("a") as f:
        f.write(f"window {0.0!r} {end!r} {key.key_id} {old}\n")
        f.write(f"window {0.0!r} {end!r} {spans} {key.key_id} {new}\n")


def test_r4_a_window_forged_with_the_leftover_folder_key_vouches_for_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "audit.db"
    ring, folder_key = switched(db, monkeypatch)
    kept = audit_key.parse_kept(ring.items[audit_key.folder_key_account(tmp_path)])
    assert kept is not None
    _forged_windows(tmp_path / OUTAGES_FILE, folder_key, kept.at - 1e-6)
    raw(db, "UPDATE turns SET tokens = 999, ts = 1.0 WHERE id = 4")
    raw(db, "UPDATE turns SET ts = 1.0 WHERE id = 5")
    store = AuditStore(db)
    try:
        forge(db, store, "turns", 4, None)
        report = store.verify_chain()
        assert report.unsigned_outside == 2, "be6aa071: not verified from 1970"
        refused(store, tmp_path, OUTSIDE)
    finally:
        store.close()


# ── Finding 5: every head the switch recorded must still be there ────────


def test_r5_deleting_the_switch_head_row_and_resigning_an_earlier_row_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "audit.db"
    _, folder_key = switched(db, monkeypatch)
    raw(db, "DELETE FROM turns WHERE id >= 3")  # the head (row 3) and everything after
    raw(db, "UPDATE turns SET tokens = 999 WHERE id = 2")
    store = AuditStore(db)
    try:
        forge(db, store, "turns", 2, folder_key)
        report = store.verify_chain()
        assert report.first_bad is not None, "be6aa071: integrity verified"
        assert (report.first_bad.table, report.first_bad.rowid) == ("turns", 3)
        assert "removed after the audit key moved" in report.first_bad.why
        assert audit_doctor_row(report).status == "fail"
        refused(store, tmp_path, "turns row 3")
    finally:
        store.close()


def test_r5_a_head_row_still_there_keeps_the_log_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "audit.db"
    switched(db, monkeypatch)
    conn = sqlite3.connect(db)
    try:
        assert conn.execute("SELECT max(id) FROM turns").fetchone() == (5,)
    finally:
        conn.close()
    store = AuditStore(db)
    try:
        turns(store, 6)
        report = store.verify_chain()
        assert report.ok and report.unsigned == 0, report.first_bad
    finally:
        store.close()


def test_r3_an_outage_across_a_set_aside_covers_the_new_files_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rowids belong to one audit.db: the new file after a set-aside gets a start of its own.

    Not a be6aa071 failure: it keeps the rowid windows from calling the new
    file's outage rows breaks because the old file had more rows.
    """
    db = tmp_path / "audit.db"
    ring = chained(db, monkeypatch)
    store = AuditStore(db)  # an outage on the old file, past the new file's rows
    try:
        turns(store, 5, 6, 7)
    finally:
        store.close()
    add_column(db, "turns", "extra TEXT")
    store = AuditStore(db)  # the same outage: the changed file is set aside
    try:
        store.append_session("s1", "/ws", time.time())
        turns(store, 1, 2)
    finally:
        store.close()
    assert kept_files(db)
    starts = [
        x for x in (tmp_path / OUTAGES_FILE).read_text().splitlines() if x.startswith("start")
    ]
    assert len(starts) == 2, "a start for the new file"
    ring.gone = False
    store = AuditStore(db)
    try:
        report = store.verify_chain()
        assert report.first_bad is None, report.first_bad
        assert report.unsigned and not report.unsigned_outside
    finally:
        store.close()
