"""The third security review of the audit key store rules (TD-5420), one test per finding.

Each fails on be6aa071 and passes after:

3. an unsigned row stamped inside an honest, closed outage window passed;
4. a window forged with the leftover folder key, "ended before the switch",
   covered nulled keychain-era rows.

Findings 1, 2 and 5 were about round 3's in-place switch (a failed switch
retried, its heads); the manager replaced it in review round 4 with a
set-aside, tested in :mod:`tests.test_audit_key_round4`.

The keychain is always a fake (:mod:`tests.audit_key_helpers`).
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from tests.audit_chain_helpers import add_column, kept_files, raw
from tests.audit_key_helpers import chained, forge, refused, switched, turns
from tstd.audit import AuditStore
from tstd.audit_doctor import audit_doctor_row
from tstd.audit_hash import sign
from tstd.audit_key import IntegrityKey
from tstd.audit_key_store import OUTAGES_FILE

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
    _, folder_key = switched(db, monkeypatch)
    _forged_windows(tmp_path / OUTAGES_FILE, folder_key, time.time() - 1.0)
    raw(db, "UPDATE turns SET tokens = 999, ts = 1.0 WHERE id = 1")
    raw(db, "UPDATE turns SET ts = 1.0 WHERE id = 2")
    store = AuditStore(db)
    try:
        forge(db, store, "turns", 1, None)
        report = store.verify_chain()
        assert report.unsigned_outside == 2, "be6aa071: not verified from 1970"
        refused(store, tmp_path, OUTSIDE)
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
