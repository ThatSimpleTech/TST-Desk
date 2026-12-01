"""Review round 7 of the audit key store (TD-5420): the switch before reads, signed rows, locks."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.audit_key_helpers import Keyring, folder_key_files, turns, v8_log
from tstd import keychain
from tstd.audit import AuditStore
from tstd.audit_folder_switch import switch_due
from tstd.audit_handlers import export_audit
from tstd.audit_wire import AuditFilters
from tstd.protocol import ExportAudit


def _folder_log(db: Path, monkeypatch: pytest.MonkeyPatch) -> Keyring:
    v8_log(db)
    ring = Keyring(monkeypatch)
    ring.gone = False
    store = AuditStore(db, "data_folder")
    try:
        turns(store, 2, 3)
    finally:
        store.close()
    return ring


def test_an_audit_export_first_after_the_switch_reads_the_set_aside_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Round 7: rows were read before the switch, so the old log's went out as audit.db."""
    db = tmp_path / "audit.db"
    _folder_log(db, monkeypatch)
    store = AuditStore(db)  # the keychain run; nothing else touches the log first

    async def read(fn: Callable[[AuditStore], Any]) -> Any:
        return fn(store)

    try:
        reply = asyncio.run(
            export_audit(ExportAudit(format="jsonl", filters=AuditFilters()), read, tmp_path, False)
        )
    finally:
        store.close()
    path = Path(json.loads(reply)["path"])
    lines = [json.loads(line) for line in path.read_text().splitlines()]
    (kept,) = folder_key_files(db)
    rows = lines[1:]
    assert rows and all(r["source"] == kept.name for r in rows), rows
    assert not any(r.get("integrity") == "integrity: verified" for r in rows)


def test_a_keychain_that_refuses_its_new_key_does_not_set_the_new_log_aside_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Round 7: each start set the new, unsigned log aside as the folder key's."""
    db = tmp_path / "audit.db"
    _folder_log(db, monkeypatch)

    async def refuse(_account: str, _value: str) -> None:
        raise keychain.KeychainError("the keyring refused the item")

    monkeypatch.setattr("tstd.keychain.store_audit_secret", refuse)
    for n in range(4):
        store = AuditStore(db)
        try:
            turns(store, 10 + n)
            store.verify_chain()
        finally:
            store.close()
    assert len(folder_key_files(db)) == 1


def test_a_lock_is_cannot_tell_never_no_chain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Round 7: a lock read as "not begun" let a key be minted with the folder log in place."""
    db = tmp_path / "audit.db"
    _folder_log(db, monkeypatch)
    other = sqlite3.connect(db, isolation_level=None)
    other.execute("PRAGMA locking_mode=EXCLUSIVE")
    other.execute("BEGIN EXCLUSIVE")
    conn = sqlite3.connect(db, timeout=0)
    try:
        assert switch_due(conn, tmp_path) is True  # due: the run mints no key
    finally:
        conn.close()
        other.rollback()
        other.close()


def test_a_deeply_nested_note_is_unreadable_not_a_crash(tmp_path: Path) -> None:
    """Round 7: a planted nested audit.tampered.json raised RecursionError."""
    from tstd.audit_tamper import NOTE_FILE, read_notes

    (tmp_path / NOTE_FILE).write_text("[" * 100_000 + "]" * 100_000)
    (tmp_path / NOTE_FILE).chmod(0o600)
    read_notes(tmp_path)  # does not raise
