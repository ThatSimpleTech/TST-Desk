"""Where a chain begins is recorded where it can be trusted (TD-5420, review round 2, items 3, 4).

Item 3: a log begun while the keychain was locked had only the file
anchor, never copied to the keychain, so deleting the file with the rest
let a new genesis bless edited rows. Item 4: an anchor read that was
locked, timed out or failed counted as "never begun". Only "not found"
means that now; otherwise no genesis is made over rows, new rows chain
from a fixed "unanchored" marker, and Doctor and export fail.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from tests.audit_chain_helpers import FakeKeychain, fill, raw
from tstd import keychain as keychain_module
from tstd.audit import MIGRATIONS, AuditStore
from tstd.audit_chain import CHAINED_TABLES
from tstd.audit_doctor import UNANCHORED_FIX, audit_doctor_row
from tstd.audit_hash import UNANCHORED
from tstd.audit_marker import MARKER_FILE, chain_begun_account
from tstd.audit_queries import export_jsonl
from tstd.audit_verify import REMOVED_WHY, UNANCHORED_WHY

_WIPE = (
    "UPDATE turns SET tokens = 999 WHERE id = 2;"
    + "".join(
        f"UPDATE {t} SET prev_hash = NULL, row_hash = NULL, mac = NULL, key_id = NULL;"
        for t in CHAINED_TABLES
    )
    + "DELETE FROM chain_genesis;"
)


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "audit.db"


def _wipe(db: Path) -> None:
    raw(db, _WIPE)
    for name in (MARKER_FILE, "audit.key"):
        (db.parent / name).unlink(missing_ok=True)


def _session(db: Path) -> None:
    store = AuditStore(db)
    try:
        store.append_session("s1", "/ws", started_at=1000)
        store.append_turn("s1", 8, "brain", 1, 0.5, 0.1, ts=1500.0)
    finally:
        store.close()


def test_a_file_anchor_is_copied_to_the_keychain_once_it_works(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keychain = FakeKeychain(monkeypatch)
    keychain.locked = True
    store = AuditStore(db)
    fill(store)
    store.close()
    assert (db.parent / MARKER_FILE).exists()
    keychain.locked = False
    _session(db)
    assert chain_begun_account(db.parent) in keychain.items
    _wipe(db)
    store = AuditStore(db)
    try:
        report = store.verify_chain()
        assert report.first_bad is not None and report.first_bad.why == REMOVED_WHY
    finally:
        store.close()


def test_an_intact_chain_writes_the_missing_keychain_anchor(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Any sign of chaining is enough: here only chain_genesis rows and row hashes."""
    _session(db)  # the suite's keychain is unavailable: the file anchor only
    (db.parent / MARKER_FILE).unlink()
    keychain = FakeKeychain(monkeypatch)
    _session(db)
    assert chain_begun_account(db.parent) in keychain.items


def _assert_unanchored(db: Path, tmp_path: Path) -> None:
    store = AuditStore(db)
    try:
        store.append_turn("s1", 9, "brain", 1, 0.5, 0.1, ts=2000.0)
        prev = store._conn.execute(
            "SELECT prev_hash FROM turns ORDER BY id DESC LIMIT 1"
        ).fetchone()[0]
        assert prev == UNANCHORED
        report = store.verify_chain()
        assert report.first_bad is not None and report.first_bad.why == UNANCHORED_WHY
        row = audit_doctor_row(report)
        assert row.status == "fail"
        assert row.fix == UNANCHORED_FIX
        assert "Unlock the OS keychain and restart TST Desk" in UNANCHORED_FIX
        # Not tampering, by the manager's decision: the export works, not verified.
        out = tmp_path / "out.jsonl"
        assert export_jsonl(store, out) == 1
        (call,) = [json.loads(line) for line in out.read_text().splitlines()]
        assert call["integrity"].startswith("integrity: not verified, key store unavailable since ")
    finally:
        store.close()


@pytest.mark.parametrize(
    "error",
    [
        keychain_module.KeychainLockedError("timed out"),
        keychain_module.KeychainError("D-Bus hiccup"),
        keychain_module.KeychainUnavailable("gone"),
    ],
)
def test_an_anchor_read_that_fails_never_blesses_a_wiped_log(
    db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    keychain = FakeKeychain(monkeypatch)
    store = AuditStore(db)
    fill(store)
    store.close()
    _wipe(db)
    keychain.broken["audit-chain-begun-"] = error
    _assert_unanchored(db, tmp_path)


def test_a_locked_keychain_never_blesses_a_wiped_log(
    db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keychain = FakeKeychain(monkeypatch)
    store = AuditStore(db)
    fill(store)
    store.close()
    _wipe(db)
    keychain.locked = True
    _assert_unanchored(db, tmp_path)


def test_a_locked_keychain_still_starts_an_empty_log(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Deleting the whole file was never detectable; a new log must still verify."""
    FakeKeychain(monkeypatch).locked = True
    store = AuditStore(db)
    try:
        fill(store)
        assert store.verify_chain().ok
    finally:
        store.close()


# ── Review round 3, item 3: a locked run makes no genesis at all ──────────


def _v8_log(db: Path) -> None:
    """A log from before the chain: rows in some tables, none in the rest."""
    conn = sqlite3.connect(db)
    try:
        AuditStore._migrate(conn, MIGRATIONS[:8])
        conn.execute("INSERT INTO sessions VALUES ('s1', '/ws', 1000.0)")
        conn.execute(
            "INSERT INTO turns (session_id, turn_index, tier, tokens, cost, duration, ts)"
            " VALUES ('s1', 1, 'brain', 10, 0.0, 1.0, 1001.0)"
        )
        conn.commit()
    finally:
        conn.close()


def test_upgrading_while_locked_then_unlocking_ends_ok(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keychain = FakeKeychain(monkeypatch)
    _v8_log(db)
    keychain.locked = True
    store = AuditStore(db)  # even Doctor alone used to give the empty tables a genesis
    try:
        report = store.verify_chain()
        assert report.first_bad is not None and report.first_bad.why == UNANCHORED_WHY
        store.append_turn("s1", 2, "brain", 1, 0.5, 0.1, ts=1500.0)
        assert store._conn.execute("SELECT COUNT(*) FROM chain_genesis").fetchone()[0] == 0
    finally:
        store.close()
    keychain.locked = False
    for _ in range(2):  # the run that can read the anchor begins it; the next verifies
        store = AuditStore(db)
        try:
            assert store.verify_chain().ok
            store.append_turn("s1", 3, "brain", 1, 0.5, 0.1, ts=1600.0)
            report = store.verify_chain()
            assert report.ok and report.key_source == "keychain", report.first_bad
        finally:
            store.close()
    assert chain_begun_account(db.parent) in keychain.items


def test_wiping_while_locked_then_unlocking_with_an_anchor_still_fails(
    db: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keychain = FakeKeychain(monkeypatch)
    store = AuditStore(db)
    fill(store)
    store.close()
    assert chain_begun_account(db.parent) in keychain.items
    keychain.locked = True
    _wipe(db)
    _assert_unanchored(db, tmp_path)
    keychain.locked = False
    store = AuditStore(db)
    try:
        store.append_turn("s1", 10, "brain", 1, 0.5, 0.1, ts=2100.0)
        report = store.verify_chain()
        assert report.first_bad is not None and report.first_bad.why == REMOVED_WHY
        assert audit_doctor_row(report).status == "fail"
    finally:
        store.close()
