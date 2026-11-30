""" "Chain begun" is recorded only once the genesis is committed (TD-5420, review round 17).

It was recorded first: a full disk or a kill before the genesis commit, on
the first start after upgrading, left the record without the genesis, and
every later start called an untouched log's chain removed. A crash after
the commit but before the record is healed at the next start. Text that is
not UTF-8 in a stored row no longer makes the begin raise.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from tests.audit_chain_helpers import FakeKeychain, raw
from tests.test_audit_chain_anchor import _v8_log
from tstd import audit_chain
from tstd.audit import AuditStore
from tstd.audit_chain import Chain
from tstd.audit_marker import MARKER_FILE, chain_begun_account


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "audit.db"


def _begins_cleanly(db: Path) -> None:
    for _ in range(2):  # the run that begins it, then one that verifies it
        store = AuditStore(db)
        try:
            report = store.verify_chain()
            assert report.ok, report.first_bad
            store.append_turn("s1", 2, "brain", 1, 0.5, 0.1, ts=1500.0)
        finally:
            store.close()


@pytest.mark.parametrize("crash", [KeyboardInterrupt, sqlite3.OperationalError])
def test_a_crash_before_the_genesis_commits_leaves_no_record(
    db: Path, monkeypatch: pytest.MonkeyPatch, crash: type[BaseException]
) -> None:
    keychain = FakeKeychain(monkeypatch)
    _v8_log(db)
    real = Chain._make_genesis

    def interrupted(self: Chain, key: object) -> dict[str, str]:
        real(self, key)  # type: ignore[arg-type]
        raise crash("database or disk is full")

    with monkeypatch.context() as m:
        m.setattr(Chain, "_make_genesis", interrupted)
        with pytest.raises((crash, sqlite3.Error)):
            store = AuditStore(db)
            try:
                store.append_turn("s1", 2, "brain", 1, 0.5, 0.1, ts=1400.0)
            finally:
                store.close()
    assert chain_begun_account(db.parent) not in keychain.items
    assert not (db.parent / MARKER_FILE).exists()
    _begins_cleanly(db)  # was: "the chain was removed" at every start


@pytest.mark.parametrize("keychain_works", [True, False], ids=["keychain", "file"])
def test_a_crash_after_the_genesis_commits_is_healed_at_the_next_start(
    db: Path, monkeypatch: pytest.MonkeyPatch, keychain_works: bool
) -> None:
    # Without a FakeKeychain the conftest's keychain is unavailable: the file decides.
    keychain = FakeKeychain(monkeypatch) if keychain_works else None
    _v8_log(db)

    def killed(*_args: object, **_kwargs: object) -> bool:
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr(audit_chain, "record_chain_begun", killed)
        with pytest.raises(KeyboardInterrupt):
            store = AuditStore(db)
            try:
                store.verify_chain()
            finally:
                store.close()
    _begins_cleanly(db)
    if keychain is not None:
        assert chain_begun_account(db.parent) in keychain.items
    else:
        assert (db.parent / MARKER_FILE).exists()


def test_text_that_is_not_utf8_does_not_stop_the_begin(db: Path) -> None:
    """Round 17: the begin's reads were strict, so every write after reopen was lost."""
    _v8_log(db)
    raw(db, "UPDATE sessions SET workspace_path = CAST(x'ff' AS TEXT)")
    store = AuditStore(db)
    try:
        store.append_turn("s1", 2, "brain", 1, 0.5, 0.1, ts=1500.0)
        report = store.verify_chain()
    finally:
        store.close()
    assert report.lost == 0


def test_the_heal_keeps_the_file_record_when_the_keychain_refuses_the_store(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Round 18: the heal only logged when the keychain read but refused the store."""
    from tstd import keychain as keychain_module

    keychain = FakeKeychain(monkeypatch)
    _v8_log(db)

    def killed(*_args: object, **_kwargs: object) -> bool:
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr(audit_chain, "record_chain_begun", killed)
        with pytest.raises(KeyboardInterrupt):
            store = AuditStore(db)
            try:
                store.verify_chain()
            finally:
                store.close()

    async def refuse(_account: str, _value: str) -> None:
        raise keychain_module.KeychainError("the keychain refused the item")

    monkeypatch.setattr("tstd.keychain.store_audit_secret", refuse)
    store = AuditStore(db)
    try:
        assert store.verify_chain().ok
    finally:
        store.close()
    assert chain_begun_account(db.parent) not in keychain.items
    assert (db.parent / MARKER_FILE).exists()


def test_the_heal_keeps_the_file_record_when_the_keychain_cannot_say(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Round 19: a locked read during the heal counted as "held", so no record was written."""
    keychain = FakeKeychain(monkeypatch)
    _v8_log(db)

    def killed(*_args: object, **_kwargs: object) -> bool:
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr(audit_chain, "record_chain_begun", killed)
        with pytest.raises(KeyboardInterrupt):
            store = AuditStore(db)
            try:
                store.verify_chain()
            finally:
                store.close()
    store = AuditStore(db)  # the key is read while the keychain answers
    try:
        keychain.fail_reads = 99  # then the record read fails during the heal
        store.verify_chain()
    finally:
        store.close()
    assert (db.parent / MARKER_FILE).exists()
