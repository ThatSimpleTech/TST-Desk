"""The fifth review of the key store rules (TD-5420): defects 1 to 3 of 12eff3dd.

The defect tests fail on 12eff3dd; each docstring says how. The keychain is
always a fake (:mod:`tests.audit_key_helpers`); the real OS keychain is never
touched.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.audit_key_helpers import Keyring, chained, jsonl, marked_not_verified, turns, v8_log
from tstd import audit_key, keychain
from tstd.audit import AuditStore
from tstd.audit_chain import CHAINED_TABLES
from tstd.audit_doctor import audit_doctor_row
from tstd.audit_hash import genesis_message, row_hash, rows_digest, sign
from tstd.audit_integrity import NOT_VERIFIED, VERIFIED_FOLDER_KEY
from tstd.audit_key import IntegrityKey
from tstd.audit_key_file import KEYED_FILE
from tstd.audit_key_store import OUTAGES_FILE, windows
from tstd.audit_log_now import LogNow
from tstd.audit_queries import export_jsonl
from tstd.audit_schema import DATA_COLUMNS
from tstd.audit_tamper import NOTE_FILE, read_notes
from tstd.audit_verify import FOLDER_KEY_WHY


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
        marked_not_verified(store, tmp_path, "data-folder key")
    finally:
        store.close()


@pytest.mark.parametrize("outage", ["locked", "no_service"])
def test_a_helper_installed_later_and_not_answering_refuses_no_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outage: str
) -> None:
    """audit.key signed where no helper was; then a helper whose keychain cannot answer.

    Its rows cannot be told from a planted key's, so they are not verified,
    never verified, and no export is refused only because the key store is
    unavailable. Once the keychain answers, they read as changed.
    """
    db = tmp_path / "audit.db"
    v8_log(db)
    ring = Keyring(monkeypatch)
    ring.gone = False
    ring.broken["audit-"] = keychain.KeychainUnavailable("no keychain helper")
    store = AuditStore(db)
    try:
        turns(store, 2)
        assert store.verify_chain().key_source == "file"
        assert export_jsonl(store, tmp_path / "file.jsonl") == 1
    finally:
        store.close()
    assert jsonl(tmp_path / "file.jsonl")[0]["integrity"] == VERIFIED_FOLDER_KEY
    ring.broken.clear()
    ring.locked = outage == "locked"
    ring.gone = outage == "no_service"
    store = AuditStore(db)
    try:
        report = store.verify_chain()
        row = audit_doctor_row(report)
        assert report.first_bad is None and report.file_key_unchecked > 0
        assert row.status == "fail" and "audit.key" in row.detail
        assert export_jsonl(store, tmp_path / "u.jsonl") == 1
    finally:
        store.close()
    assert jsonl(tmp_path / "u.jsonl")[0]["integrity"].startswith(NOT_VERIFIED)
    ring.locked = ring.gone = False
    store = AuditStore(db)
    try:
        report = store.verify_chain()
        assert report.first_bad is not None and report.first_bad.why == FOLDER_KEY_WHY
        marked_not_verified(store, tmp_path, "data-folder key")
    finally:
        store.close()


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
        marked_not_verified(store, tmp_path, ".")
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
