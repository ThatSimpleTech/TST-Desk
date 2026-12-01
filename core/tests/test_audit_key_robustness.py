"""No line of the outages file stops a write or a check (TD-5420, review round 4).

The keychain is always a fake (:mod:`tests.audit_key_helpers`); the real OS
keychain is never touched.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from tests.audit_key_helpers import chained, forge, marked_not_verified, turns
from tstd import audit_key_store
from tstd.audit import AuditStore
from tstd.audit_chain import CHAINED_TABLES
from tstd.audit_doctor import audit_doctor_row
from tstd.audit_key_store import OUTAGES_FILE
from tstd.audit_log_now import log_now
from tstd.audit_outage_lines import marks_text
from tstd.audit_queries import export_jsonl

OUTSIDE = "outside any recorded key store outage"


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
        marked_not_verified(store, tmp_path, OUTSIDE)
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
        return marks_text(log_now(conn, CHAINED_TABLES).marks)
    finally:
        conn.close()
