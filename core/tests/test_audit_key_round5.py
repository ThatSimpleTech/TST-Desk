"""The fifth review of the key store rules (TD-5420): five defects in 12eff3dd.

Each test fails on 12eff3dd; its docstring says how. The keychain is always
a fake (:mod:`tests.audit_key_helpers`); the real OS keychain is never touched.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.audit_key_helpers import (
    Keyring,
    chained,
    folder_key_files,
    jsonl,
    refused,
    turns,
    v8_log,
)
from tstd import audit_key, keychain
from tstd.audit import AuditStore
from tstd.audit_chain import CHAINED_TABLES
from tstd.audit_doctor import audit_doctor_row
from tstd.audit_hash import genesis_message, row_hash, rows_digest, sign
from tstd.audit_integrity import NOT_VERIFIED
from tstd.audit_key import IntegrityKey
from tstd.audit_key_file import KEYED_FILE
from tstd.audit_key_store import OUTAGES_FILE, windows
from tstd.audit_log_now import LogNow
from tstd.audit_queries import export_jsonl
from tstd.audit_schema import DATA_COLUMNS
from tstd.audit_tamper import FOLDER_KEY_BROKEN, NOTE_FILE, read_notes
from tstd.audit_verify import FOLDER_KEY_WHY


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


def _plant_key(folder: Path) -> IntegrityKey:
    path = folder / audit_key.KEY_FILE
    path.unlink(missing_ok=True)
    key = audit_key.file_mint(path)
    assert key is not None
    return key


def _resign_everything(db: Path, key: IntegrityKey) -> None:
    """Recompute every genesis digest and rehash every chained row, all signed with ``key``."""
    conn = sqlite3.connect(db)
    try:
        for table, through in conn.execute(
            "SELECT table_name, through_rowid FROM chain_genesis"
        ).fetchall():
            digest = rows_digest(conn, table, DATA_COLUMNS[table], through)[1]
            mac = sign(key, genesis_message(table, through, digest))
            conn.execute(
                "UPDATE chain_genesis SET digest = ?, mac = ?, key_id = ? WHERE table_name = ?",
                (digest, mac, key.key_id, table),
            )
            cols = DATA_COLUMNS[table]
            prev = digest
            for rowid, *data in conn.execute(
                f"SELECT rowid, {', '.join(cols)} FROM {table} WHERE rowid > ? ORDER BY rowid",
                (through,),
            ).fetchall():
                digest_now = row_hash(prev, rowid, dict(zip(cols, data, strict=True)))
                conn.execute(
                    f"UPDATE {table} SET prev_hash = ?, row_hash = ?, mac = ?, key_id = ?"
                    " WHERE rowid = ?",
                    (prev, digest_now, sign(key, digest_now), key.key_id, rowid),
                )
                prev = digest_now
        conn.commit()
    finally:
        conn.close()


def _within(seconds: float, work: Callable[[], object]) -> bool:
    """Whether ``work`` returned within ``seconds`` (run in a thread left behind if not)."""
    done = threading.Event()

    def run() -> None:
        work()
        done.set()

    threading.Thread(target=run, daemon=True).start()
    return done.wait(seconds)


# ── Defect 1: audit.key never vouches for rows while a keychain helper is installed ──


@pytest.mark.parametrize("outage", ["locked", "no_service"])
def test_a_planted_audit_key_re_signing_the_log_is_a_break_in_a_keychain_outage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outage: str
) -> None:
    """12eff3dd said "integrity: verified", the status ok, Doctor only warned."""
    db = tmp_path / "audit.db"
    ring = chained(db, monkeypatch)  # keychain-keyed; then no secret service
    if outage == "locked":
        ring.gone = False
        ring.locked = True
    raw_conn = sqlite3.connect(db)
    raw_conn.execute("UPDATE model_calls SET cost = 0")
    raw_conn.execute("UPDATE turns SET tokens = 99999 WHERE turn_index = 3")
    raw_conn.commit()
    raw_conn.close()
    key = _plant_key(tmp_path)
    _resign_everything(db, key)
    store = AuditStore(db)
    try:
        report = store.verify_chain()
        assert report.first_bad is not None and report.first_bad.why == FOLDER_KEY_WHY
        assert audit_doctor_row(report).status == "fail"
        refused(store, tmp_path, "data-folder key")
    finally:
        store.close()


def test_the_folder_key_log_waiting_for_its_switch_reads_not_verified_while_locked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The legitimate case: data_folder, then keychain while it is locked.

    12eff3dd trusted audit.key there and said "verified"; now its rows are
    not verified until the keychain answers, and then the switch decides.
    """
    db = tmp_path / "audit.db"
    ring = _folder_log(db, monkeypatch)
    ring.locked = True
    store = AuditStore(db)
    try:
        report = store.verify_chain()
        assert report.first_bad is None and audit_doctor_row(report).status == "fail"
        assert "audit.key" in audit_doctor_row(report).detail
        assert report.folder_key_unchecked > 0
        assert export_jsonl(store, tmp_path / "u.jsonl") == 1
    finally:
        store.close()
    assert jsonl(tmp_path / "u.jsonl")[0]["integrity"].startswith(NOT_VERIFIED)
    ring.locked = False
    store = AuditStore(db)
    try:
        turns(store, 4)
        assert store.verify_chain().first_bad is None
    finally:
        store.close()
    (note,) = [n for n in read_notes(tmp_path) if n.folder_key]
    assert ": intact" in note.result


# ── Defect 2: every window is bound to the audit.db it was recorded on ──────────────


def _window_lines(folder: Path) -> list[list[str]]:
    text = (folder / OUTAGES_FILE).read_text(encoding="utf-8")
    return [line.split(" ") for line in text.splitlines() if line.startswith("window ")]


def test_the_no_service_upgrade_window_names_its_file_and_covers_no_other(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """12eff3dd closed it before the genesis existed: marks ``-``, so it covered any audit.db."""
    db = tmp_path / "audit.db"
    v8_log(db)
    ring = Keyring(monkeypatch)  # no secret service: the upgrade cannot begin the chain
    store = AuditStore(db)
    try:
        turns(store, 2)
    finally:
        store.close()
    ring.gone = False
    store = AuditStore(db)
    try:
        turns(store, 3)
        report = store.verify_chain()
        assert report.first_bad is None and not report.unsigned_outside
        key = store._chain._signing_key()
        assert key is not None
    finally:
        store.close()
    lines = _window_lines(tmp_path)
    assert lines and all(parts[4] != "-" for parts in lines)
    other = LogNow({t: 1000 for t in CHAINED_TABLES}, {t: 0 for t in CHAINED_TABLES}, {})
    ring_now = audit_key.known_keys(tmp_path, key)
    assert windows(tmp_path, ring_now, False, other) == ()


def test_an_unsigned_outage_genesis_edited_after_its_window_is_a_break(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """12eff3dd read zeroed historical costs under a recomputed digest as "not verified".

    The genesis written in the outage over the old rows is covered by its
    window, as it was when the window was recorded: honest, the export says
    "not verified"; edited after, the window no longer covers it.
    """
    db = tmp_path / "audit.db"
    v8_log(db)
    ring = Keyring(monkeypatch)
    ring.gone = False
    ring.broken["audit-integrity-key-"] = keychain.KeychainError("Failed to read keychain")
    store = AuditStore(db)  # no key; the keychain says the chain never began: unsigned genesis
    try:
        turns(store, 2)
    finally:
        store.close()
    del ring.broken["audit-integrity-key-"]
    store = AuditStore(db)
    try:
        report = store.verify_chain()
        assert report.first_bad is None and report.unsigned > 0 and not report.unsigned_outside
        assert export_jsonl(store, tmp_path / "u.jsonl") >= 1
    finally:
        store.close()
    assert jsonl(tmp_path / "u.jsonl")[0]["integrity"].startswith(NOT_VERIFIED)
    conn = sqlite3.connect(db)
    try:
        conn.execute("UPDATE model_calls SET cost = 0")
        (through,) = conn.execute(
            "SELECT through_rowid FROM chain_genesis WHERE table_name = 'model_calls'"
        ).fetchone()
        digest = rows_digest(conn, "model_calls", DATA_COLUMNS["model_calls"], through)[1]
        conn.execute(
            "UPDATE chain_genesis SET digest = ? WHERE table_name = 'model_calls'", (digest,)
        )
        conn.commit()
    finally:
        conn.close()
    store = AuditStore(db)
    try:
        report = store.verify_chain()
        assert report.unsigned_outside > 0 or report.first_bad is not None
        assert audit_doctor_row(report).status == "fail"
        refused(store, tmp_path, ".")
    finally:
        store.close()


# ── Defect 3: side files are regular files only, never waited on ────────────────────


def test_a_fifo_at_the_outages_file_never_stops_recording_and_doctor_names_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """12eff3dd's first write did not return: opening the FIFO to append blocked."""
    db = tmp_path / "audit.db"
    ring = chained(db, monkeypatch)
    ring.gone = False
    ring.locked = True
    os.mkfifo(tmp_path / OUTAGES_FILE)
    store = AuditStore(db)
    found: list[object] = []
    try:
        assert _within(8.0, lambda: (turns(store, 7), found.append(store.verify_chain())))
        (report,) = found
        assert audit_doctor_row(report).status == "fail"  # the outage could not be recorded
        assert f"{OUTAGES_FILE} in the data folder is not a regular file" in (
            audit_doctor_row(report).detail
        )
    finally:
        store.close()


def test_a_fifo_at_the_note_never_blocks_doctor_and_is_named(tmp_path: Path) -> None:
    """12eff3dd read audit.tampered.json with a plain read: it blocked on the FIFO."""
    os.mkfifo(tmp_path / NOTE_FILE)
    found: list[object] = []
    assert _within(8.0, lambda: found.append(read_notes(tmp_path)))
    ((note,),) = found
    assert "is not a regular file" in note.why  # type: ignore[attr-defined]


def test_a_link_at_the_outages_file_is_not_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """12eff3dd followed it and read whatever it named, without limit."""
    db = tmp_path / "audit.db"
    chained(db, monkeypatch).gone = False
    elsewhere = tmp_path / "elsewhere"
    elsewhere.write_text("start 1.0 - -\n" * 10)
    (tmp_path / OUTAGES_FILE).symlink_to(elsewhere)
    store = AuditStore(db)
    try:
        turns(store, 7)
        report = store.verify_chain()
        assert f"{OUTAGES_FILE} in the data folder is not a regular file" in (
            audit_doctor_row(report).detail
        )
        assert report.side_files_ignored == (OUTAGES_FILE,)
    finally:
        store.close()
    assert elsewhere.read_text() == "start 1.0 - -\n" * 10, "never written through"


def test_a_fifo_at_the_keychain_keyed_record_is_ignored_and_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """12eff3dd counted anything at that path as the record, and Doctor said nothing of it."""
    db = tmp_path / "audit.db"
    chained(db, monkeypatch).gone = False
    (tmp_path / KEYED_FILE).unlink()
    os.mkfifo(tmp_path / KEYED_FILE)
    store = AuditStore(db)
    try:
        report = store.verify_chain()
        assert report.first_bad is None
        assert f"{KEYED_FILE} in the data folder is not a regular file" in (
            audit_doctor_row(report).detail
        )
        assert report.side_files_ignored == (KEYED_FILE,)
    finally:
        store.close()


# ── Defect 4: when the keychain answers, it decides ─────────────────────────────────


def test_a_planted_keyed_record_is_ignored_when_the_keychain_never_keyed_the_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """12eff3dd minted a keychain key, set nothing aside, broke the log and refused export."""
    db = tmp_path / "audit.db"
    ring = _folder_log(db, monkeypatch)
    (tmp_path / KEYED_FILE).write_text("keychain 1\n")
    store = AuditStore(db, "data_folder")
    try:
        turns(store, 4)
        report = store.verify_chain()
        assert report.first_bad is None and report.key_source == "file", report.first_bad
        assert report.key_store == "data_folder" and report.key_store_note is None
        assert export_jsonl(store, tmp_path / "u.jsonl") == 1
    finally:
        store.close()
    assert ring.key_for("audit-integrity-key-") is None, "no keychain key was made"
    assert not (tmp_path / KEYED_FILE).exists(), "the untrue record is removed"


def test_a_planted_keyed_record_does_not_stop_the_switch_in_keychain_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """12eff3dd skipped the set-aside, minted a key, and the folder key's rows broke the log."""
    db = tmp_path / "audit.db"
    _folder_log(db, monkeypatch)
    (tmp_path / KEYED_FILE).write_text("keychain 1\n")
    store = AuditStore(db)
    try:
        turns(store, 4)
        report = store.verify_chain()
        assert report.first_bad is None and report.key_source == "keychain", report.first_bad
    finally:
        store.close()
    assert len(folder_key_files(db)) == 1
    (note,) = [n for n in read_notes(tmp_path) if n.folder_key]
    assert ": intact" in note.result


# ── Defect 5: a row signed with another key breaks a folder-key log ─────────────────


def test_a_swapped_audit_key_at_the_switch_records_broken_not_intact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """12eff3dd recorded "intact (… signed with another key, so not checked)"."""
    db = tmp_path / "audit.db"
    _folder_log(db, monkeypatch)
    _plant_key(tmp_path)
    store = AuditStore(db)
    try:
        turns(store, 4)
        report = store.verify_chain()
        assert audit_doctor_row(report).status == "fail"
        refused(store, tmp_path, ".")
    finally:
        store.close()
    (note,) = [n for n in read_notes(tmp_path) if n.folder_key]
    assert FOLDER_KEY_BROKEN in note.result and "intact" not in note.result
    assert note.result.endswith("(signed with another key)") and note.breaks
