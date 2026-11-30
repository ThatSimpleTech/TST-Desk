"""The audit integrity key: where it lives and when it may be made (TD-5420, review round 1)."""

from __future__ import annotations

import asyncio
import os
import stat
import sys
import threading
from pathlib import Path

import pytest

from tests.audit_chain_helpers import FakeKeychain, fill, raw, rehash
from tstd import audit_key
from tstd.audit import AuditStore
from tstd.audit_doctor import audit_doctor_row
from tstd.audit_files import publish_private
from tstd.audit_key import KEY_FILE, LEGACY_ACCOUNT, IntegrityKey, resolve_key
from tstd.audit_verify import FOLDER_KEY_WHY

posix_not_root = pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0, reason="POSIX modes, not root"
)


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "audit.db"


# ── Item 1: a key in the data folder does not vouch while the keychain holds one ──


def test_a_planted_key_file_and_re_signed_edits_fail(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    FakeKeychain(monkeypatch)
    store = AuditStore(db)
    try:
        fill(store)
        planted = IntegrityKey(bytes(range(32)), "file")
        (db.parent / KEY_FILE).write_text(planted.secret.hex() + "\n", encoding="utf-8")
        raw(db, "UPDATE turns SET tokens = 999 WHERE id = 2")
        rehash(store, db, "turns", 2, key=planted)
        report = store.verify_chain()
        assert report.first_bad is not None
        assert (report.first_bad.table, report.first_bad.rowid) == ("turns", 2)
        assert report.first_bad.why == FOLDER_KEY_WHY
        row = audit_doctor_row(report)
        assert row.status == "fail"
        assert "data-folder key" in row.detail
    finally:
        store.close()


def test_without_a_keychain_the_file_key_still_verifies(db: Path) -> None:
    store = AuditStore(db)
    try:
        fill(store)
        report = store.verify_chain()
        assert report.ok and report.key_source == "file"
        assert audit_doctor_row(report).status == "warn"
    finally:
        store.close()


# ── Item 3: only "not found" mints; one account per data folder ──────────


def test_a_transient_read_error_never_replaces_the_stored_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keychain = FakeKeychain(monkeypatch)
    first = resolve_key(tmp_path).key
    assert first is not None and first.source == "keychain"
    stored = dict(keychain.items)
    keychain.stores.clear()
    keychain.fail_reads = 1
    again = resolve_key(tmp_path)
    assert keychain.stores == [], "a failed read minted a key"
    assert keychain.items == stored
    # No file key is made either: the keychain may hold this folder's key.
    assert again.key is None
    assert not (tmp_path / KEY_FILE).exists()


def test_a_transient_read_error_never_uses_an_existing_file_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rule D (TD-5420): an outage records rows unsigned, even beside an audit.key."""
    on_file = IntegrityKey(bytes(range(32)), "file")
    (tmp_path / KEY_FILE).write_text(on_file.secret.hex(), encoding="utf-8")
    keychain = FakeKeychain(monkeypatch)
    keychain.items[audit_key.integrity_key_account(tmp_path)] = "ab" * 32
    keychain.fail_reads = 1
    assert resolve_key(tmp_path).key is None
    assert keychain.stores == []


def test_each_data_folder_has_its_own_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    keychain = FakeKeychain(monkeypatch)
    one, two = tmp_path / "one", tmp_path / "two"
    key_one, key_two = resolve_key(one).key, resolve_key(two).key
    assert key_one is not None and key_two is not None
    assert key_one.key_id != key_two.key_id
    accounts = set(keychain.items)
    assert accounts == {
        audit_key.integrity_key_account(one),
        audit_key.integrity_key_account(two),
    }
    assert all(a.startswith("audit-integrity-key-") and len(a) == 36 for a in accounts)


def test_rows_signed_under_the_old_shared_account_still_verify(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keychain = FakeKeychain(monkeypatch)
    with monkeypatch.context() as old_build:
        # A build from before per-folder accounts signed with the shared one.
        old_build.setattr(audit_key, "integrity_key_account", lambda _d: LEGACY_ACCOUNT)
        store = AuditStore(db)
        fill(store)
        store.close()
    assert {a for a in keychain.items if "integrity" in a} == {LEGACY_ACCOUNT}
    store = AuditStore(db)
    try:
        store.append_turn("s1", 9, "brain", 1, 0.5, 0.1, ts=2000.0)
        ids = {r[0] for r in store._conn.execute("SELECT key_id FROM turns")}
        assert len(ids) == 2
        assert keychain.key_for("audit-integrity-key-") is not None
        report = store.verify_chain()
        assert report.ok and report.key_source == "keychain"
        assert audit_doctor_row(report).status == "ok"
    finally:
        store.close()


# ── Item 4: one minter at a time; an unreadable key file is kept ──────────


def test_racing_resolvers_share_one_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    items: dict[str, str] = {}
    stores: list[str] = []

    async def get(account: str) -> str:
        await asyncio.sleep(0.005)
        if account not in items:
            raise audit_key.keychain.KeychainNotFound("not found")
        return items[account]

    async def put(account: str, value: str) -> None:
        await asyncio.sleep(0.005)
        stores.append(value)
        items[account] = value

    monkeypatch.setattr("tstd.keychain.get_audit_secret", get)
    monkeypatch.setattr("tstd.keychain.store_audit_secret", put)
    barrier = threading.Barrier(8)
    found: list[str | None] = []

    def race() -> None:
        barrier.wait()
        key = resolve_key(tmp_path).key
        found.append(key.key_id if key else None)

    threads = [threading.Thread(target=race) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(stores) == 1
    stored = IntegrityKey(bytes.fromhex(stores[0]), "keychain").key_id
    assert found == [stored] * 8


@posix_not_root
def test_an_unreadable_key_file_is_never_replaced(db: Path) -> None:
    store = AuditStore(db)
    fill(store)
    store.close()
    key_file = db.parent / KEY_FILE
    before = key_file.read_bytes()
    key_file.chmod(0o000)
    try:
        again = AuditStore(db)
        try:
            again.append_turn("s1", 9, "brain", 1, 0.5, 0.1, ts=2000.0)
            mac = again._conn.execute("SELECT mac FROM turns ORDER BY id DESC LIMIT 1").fetchone()[
                0
            ]
            assert mac is None
            report = again.verify_chain()
            assert report.key_file_unreadable and report.key_source == "none"
            row = audit_doctor_row(report)
            assert "audit.key in the data folder could not be read" in row.detail
        finally:
            again.close()
    finally:
        key_file.chmod(0o600)
    assert key_file.read_bytes() == before


def test_a_key_file_that_is_not_a_key_is_never_replaced(db: Path) -> None:
    key_file = db.parent / KEY_FILE
    key_file.write_text("not a key\n", encoding="utf-8")
    found = resolve_key(db.parent)
    assert found.key is None and found.file_unreadable
    assert key_file.read_text(encoding="utf-8") == "not a key\n"


# ── Item 10: the secret stays out of reprs; the file is on disk before it appears ──


def test_the_secret_is_not_in_repr_or_str() -> None:
    key = IntegrityKey(bytes.fromhex("ab" * 32), "keychain")
    for text in (repr(key), str(key), f"{key}", repr([key])):
        assert "ab" * 32 not in text
        assert "\\xab" not in text


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")
def test_the_key_file_is_flushed_to_disk_before_it_is_published(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[str] = []
    real_fsync, real_link = os.fsync, os.link

    def fsync(fd: int) -> None:
        events.append("fsync")
        real_fsync(fd)

    def link(src: str, dst: str) -> None:
        events.append("link")
        real_link(src, dst)

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(os, "link", link)
    path = tmp_path / KEY_FILE
    publish_private(path, "ab" * 32 + "\n")
    assert "link" in events and events.index("fsync") < events.index("link")
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    # An existing file is never replaced.
    publish_private(path, "cd" * 32 + "\n")
    assert path.read_text(encoding="utf-8") == "ab" * 32 + "\n"
