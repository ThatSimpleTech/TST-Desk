"""Where a chain begins is recorded where it can be trusted (TD-5420, review round 2, items 3, 4).

Item 3: a log begun while the keychain was locked had only the file
anchor, never copied to the keychain, so deleting the file with the rest
let a new genesis bless edited rows. Item 4: an anchor read that was
locked, timed out or failed counted as "never begun". Only "not found"
means that now; otherwise no genesis is made over rows, new rows chain
from a fixed "unanchored" marker, and Doctor and export fail.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.audit_chain_helpers import FakeKeychain, fill, raw
from tstd import keychain as keychain_module
from tstd.audit import AuditStore
from tstd.audit_chain import CHAINED_TABLES, ChainBroken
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
        with pytest.raises(ChainBroken):
            export_jsonl(store, tmp_path / "out.jsonl")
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
