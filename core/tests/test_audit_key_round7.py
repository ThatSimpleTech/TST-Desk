"""Review rounds 7 and 8 of the audit key store (TD-5420): the note, and reading order."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.audit_chain_helpers import kept_files, raw
from tests.audit_key_helpers import chained, jsonl
from tstd.audit import AuditStore
from tstd.audit_handlers import export_audit
from tstd.audit_tamper import NOTE_FILE, read_notes, record_note
from tstd.audit_wire import AuditFilters
from tstd.protocol import ExportAudit


def test_a_deeply_nested_note_is_unreadable_not_a_crash(tmp_path: Path) -> None:
    """Round 7: a planted nested audit.tampered.json raised RecursionError."""
    (tmp_path / NOTE_FILE).write_text("[" * 100_000 + "]" * 100_000)
    (tmp_path / NOTE_FILE).chmod(0o600)
    read_notes(tmp_path)  # does not raise


def test_a_note_that_is_not_utf8_is_unreadable_not_a_crash(tmp_path: Path) -> None:
    (tmp_path / NOTE_FILE).write_bytes(b"\xff\xfe{")
    (tmp_path / NOTE_FILE).chmod(0o600)
    (note,) = read_notes(tmp_path)
    assert "could not be read" in note.why


def test_a_lone_surrogate_in_a_note_does_not_stop_writing_notes(tmp_path: Path) -> None:
    """Round 8 (same on main): writing the note back raised UnicodeEncodeError."""
    (tmp_path / NOTE_FILE).write_text(
        '{"set_aside": [{"kept_as": "x", "why": "\\ud800", "at": "now"}]}'
    )
    (tmp_path / NOTE_FILE).chmod(0o600)
    record_note(tmp_path, "audit.db.tampered-1", "a trigger was added")
    assert len(read_notes(tmp_path)) == 2


def test_a_trigger_added_before_an_export_is_set_aside_before_any_row_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The read itself checks the structure first: no row goes out as a checked audit.db."""
    db = tmp_path / "audit.db"
    chained(db, monkeypatch).gone = False
    store = AuditStore(db)
    raw(db, "CREATE TRIGGER t AFTER INSERT ON turns BEGIN SELECT 1; END")

    async def read(fn: Callable[[AuditStore], Any]) -> Any:
        return fn(store)

    try:
        reply = asyncio.run(
            export_audit(ExportAudit(format="jsonl", filters=AuditFilters()), read, tmp_path, False)
        )
    finally:
        store.close()
    (kept,) = kept_files(db)
    rows = jsonl(Path(json.loads(reply)["path"]))[1:]
    assert rows and all(r["source"] == kept.name for r in rows), rows
