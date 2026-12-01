"""The third security review of the audit key store rules (TD-5420), one test per finding.

3. an unsigned row stamped inside an honest, closed outage window passed;
4. a window forged with a key in the data folder covered nulled keychain rows.

The keychain is always a fake (:mod:`tests.audit_key_helpers`).
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import pytest

from tests.audit_chain_helpers import add_column, kept_files, raw
from tests.audit_key_helpers import chained, forge, marked_not_verified, turns
from tstd import audit_key
from tstd.audit import AuditStore
from tstd.audit_chain import CHAINED_TABLES
from tstd.audit_doctor import audit_doctor_row
from tstd.audit_hash import sign
from tstd.audit_key import IntegrityKey
from tstd.audit_key_file import file_mint
from tstd.audit_key_store import OUTAGES_FILE
from tstd.audit_log_now import log_now
from tstd.audit_outage_lines import marks_text, outage_message

OUTAGE = "integrity: not verified, key store unavailable "
OUTSIDE = "outside any recorded key store outage"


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
        marked_not_verified(store, tmp_path, OUTSIDE)
    finally:
        store.close()


# ── Finding 4: a key in the data folder cannot vouch for a window ────────


def _forged_window(db: Path, key: IntegrityKey) -> None:
    """A well-formed window over every turns row of this audit.db, signed with ``key``."""
    conn = sqlite3.connect(db)
    try:
        marks = marks_text(log_now(conn, CHAINED_TABLES).marks)
    finally:
        conn.close()
    signed = f"turns=-1:1000000 {marks}"
    end = time.time() + 3600.0
    mac = sign(key, outage_message(0.0, end, signed))
    with (db.parent / OUTAGES_FILE).open("a") as f:
        f.write(f"window {0.0!r} {end!r} {signed} {key.key_id} {mac}\n")


def test_r4_a_window_forged_with_a_data_folder_key_vouches_for_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "audit.db"
    chained(db, monkeypatch).gone = False
    planted = file_mint(tmp_path / audit_key.KEY_FILE)
    assert planted is not None
    _forged_window(db, planted)
    raw(db, "UPDATE turns SET tokens = 999, ts = 1.0 WHERE id = 3")
    store = AuditStore(db)
    try:
        forge(db, store, "turns", 3, None)
        report = store.verify_chain()
        assert report.unsigned_outside == 2 and not report.outage_lines_ignored
        marked_not_verified(store, tmp_path, OUTSIDE)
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
