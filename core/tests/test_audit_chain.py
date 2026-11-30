"""The audit log's hash chain (TD-5420).

Every test tampers with audit.db the way someone with write access to the
data folder could: a second sqlite connection running raw SQL. The suite's
keychain seams fail (conftest), so the key is ``audit.key`` unless a test
installs a working keychain.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import stat
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.audit_chain_helpers import FakeKeychain, rehash
from tests.audit_chain_helpers import count_rows as _rows
from tests.audit_chain_helpers import fill as _fill
from tests.audit_chain_helpers import raw as _raw
from tstd import audit_key
from tstd.audit import MIGRATIONS, AuditStore
from tstd.audit_chain import CHAIN_COLUMNS, CHAINED_TABLES, ChainBroken
from tstd.audit_doctor import KEY_NOT_IN_KEYCHAIN, audit_doctor_row
from tstd.audit_key_file import parse_key
from tstd.audit_queries import export_csv, export_jsonl
from tstd.audit_tamper import read_notes

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "audit.db"


@pytest.fixture
def store(db: Path) -> Iterator[AuditStore]:
    s = AuditStore(db)
    _fill(s)
    yield s
    s.close()


# ── An intact chain ────────────────────────────────────────────────────


def test_new_rows_are_chained_and_verify(store: AuditStore) -> None:
    for table in CHAINED_TABLES:
        cols = ", ".join(CHAIN_COLUMNS)
        rows = store._conn.execute(f"SELECT {cols} FROM {table}").fetchall()
        assert rows, table
        assert all(all(v is not None for v in row) for row in rows), table
    first = store._conn.execute("SELECT prev_hash FROM turns ORDER BY rowid LIMIT 1").fetchone()[0]
    genesis = store._conn.execute(
        "SELECT digest FROM chain_genesis WHERE table_name = 'turns'"
    ).fetchone()[0]
    assert first == genesis == hashlib.sha256(b"").hexdigest()
    report = store.verify_chain()
    assert report.ok
    assert report.rows_checked == _rows(store)
    assert (report.unsigned, report.unchecked) == (0, 0)


def test_rows_survive_a_reopen_and_keep_chaining(store: AuditStore, db: Path) -> None:
    store.close()
    again = AuditStore(db)
    try:
        again.append_turn("s1", 9, "brain", 1, 0.5, 0.1, ts=2000.0)
        assert again.verify_chain().ok
    finally:
        again.close()


def test_a_failed_first_insert_does_not_lose_the_genesis(db: Path) -> None:
    """The first transaction makes the genesis rows; its rollback takes them too."""
    store = AuditStore(db)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            store.append_turn("no-such-session", 1, "brain", 1, 0.0, 0.1, ts=1.0)
        store.append_session("s1", "/ws", 1.0)
        store.append_turn("s1", 1, "brain", 1, 0.0, 0.1, ts=2.0)
        count = store._conn.execute("SELECT COUNT(*) FROM chain_genesis").fetchone()[0]
        assert count == len(CHAINED_TABLES)
        assert store.verify_chain().ok
    finally:
        store.close()


# ── Tampering ──────────────────────────────────────────────────────────


def test_an_edited_row_is_named(store: AuditStore, db: Path) -> None:
    _raw(db, "UPDATE turns SET tokens = 999 WHERE id = 2")
    report = store.verify_chain()
    assert report.first_bad is not None
    assert (report.first_bad.table, report.first_bad.rowid) == ("turns", 2)
    assert "changed" in report.first_bad.why


def test_an_edit_with_rehashed_rows_fails_on_the_signature(store: AuditStore, db: Path) -> None:
    """Recomputing row_hash for the rest of the chain is easy; the MAC needs the key."""
    _raw(db, "UPDATE turns SET tokens = 999 WHERE id = 2")
    rehash(store, db, "turns", 2)
    bad = store.verify_chain().first_bad
    assert bad is not None
    assert (bad.table, bad.rowid) == ("turns", 2)
    assert "signature" in bad.why


def test_a_deleted_middle_row_is_named_at_the_next(store: AuditStore, db: Path) -> None:
    _raw(db, "DELETE FROM turns WHERE id = 2")
    bad = store.verify_chain().first_bad
    assert bad is not None
    assert (bad.table, bad.rowid) == ("turns", 3)
    assert "removed" in bad.why


def test_deleting_the_newest_row_is_not_detected(store: AuditStore, db: Path) -> None:
    """The documented limit: the log alone cannot tell its end was cut off."""
    _raw(db, "DELETE FROM turns WHERE id = 3")
    assert store.verify_chain().ok


def test_a_removed_genesis_is_reported_not_remade(store: AuditStore, db: Path) -> None:
    _raw(db, "DELETE FROM chain_genesis WHERE table_name = 'turns'")
    store.close()
    again = AuditStore(db)
    try:
        bad = again.verify_chain().first_bad
        assert bad is not None
        assert (bad.table, bad.rowid) == ("turns", None)
        assert "removed" in bad.why
    finally:
        again.close()


# ── A log from before the chain ────────────────────────────────────────


def _v8_database(path: Path) -> None:
    conn = sqlite3.connect(path)
    AuditStore._migrate(conn, MIGRATIONS[:8])
    conn.executescript(
        """
        INSERT INTO sessions VALUES ('old', '/ws', 1.0);
        INSERT INTO turns (session_id, turn_index, tier, tokens, cost, duration, ts)
            VALUES ('old', 1, 'brain', 10, 0.5, 1.0, 2.0), ('old', 2, 'brain', 20, 0.5, 1.0, 3.0);
        """
    )
    conn.commit()
    conn.close()


def test_a_v8_log_gets_a_genesis_and_verifies(db: Path) -> None:
    _v8_database(db)
    store = AuditStore(db)
    try:
        store.append_turn("old", 3, "brain", 30, 0.5, 1.0, ts=4.0)
        through, digest = store._conn.execute(
            "SELECT through_rowid, digest FROM chain_genesis WHERE table_name = 'turns'"
        ).fetchone()
        assert through == 2
        new_prev = store._conn.execute("SELECT prev_hash FROM turns WHERE id = 3").fetchone()[0]
        assert new_prev == digest
        old = store._conn.execute("SELECT row_hash FROM turns WHERE id = 1").fetchone()[0]
        assert old is None
        report = store.verify_chain()
        assert report.ok
        assert report.rows_checked == 4  # one session, three turns
    finally:
        store.close()


def test_tampering_a_row_from_before_the_chain_is_reported(db: Path) -> None:
    _v8_database(db)
    store = AuditStore(db)
    try:
        store.append_turn("old", 3, "brain", 30, 0.5, 1.0, ts=4.0)
        _raw(db, "UPDATE turns SET cost = 0 WHERE id = 1")
        bad = store.verify_chain().first_bad
        assert bad is not None
        assert (bad.table, bad.rowid) == ("turns", None)
        assert "before the chain began" in bad.why
    finally:
        store.close()


# ── The key ────────────────────────────────────────────────────────────


@posix_only
def test_keychain_failure_uses_a_0600_key_file_and_doctor_warns(
    store: AuditStore, db: Path
) -> None:
    key_file = db.parent / audit_key.KEY_FILE
    assert stat.S_IMODE(os.stat(key_file).st_mode) == 0o600
    key = parse_key(key_file.read_text(encoding="utf-8"), "file")
    assert key is not None
    ids = {r[0] for r in store._conn.execute("SELECT key_id FROM turns")}
    assert ids == {key.key_id}
    report = store.verify_chain()
    assert report.ok and report.key_source == "file"
    row = audit_doctor_row(report)
    assert row.status == "warn"
    assert KEY_NOT_IN_KEYCHAIN in row.detail
    assert key_file.read_text(encoding="utf-8").strip() not in row.detail


def test_a_locked_keychain_is_not_asked_again_and_mints_no_file(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A locked keychain waits out a 5 s timeout per call; one call is enough.

    Rule D (TD-5420): it is an outage, so no audit.key is made and rows are
    recorded unsigned inside the outage window.
    """
    calls: list[str] = []

    async def locked(*_args: object) -> str:
        calls.append("get")
        raise audit_key.keychain.KeychainLockedError("locked")

    async def refuse(*_args: object) -> bool:
        calls.append("other")
        raise AssertionError("a locked keychain must not be asked to store a key")

    monkeypatch.setattr("tstd.keychain.get_audit_secret", locked)
    monkeypatch.setattr("tstd.keychain.store_audit_secret", refuse)
    store = AuditStore(db)
    try:
        store.append_session("s1", "/ws", time.time())
        assert calls == ["get"]
        report = store.verify_chain()
        assert report.key_source == "none" and report.unavailable_since is not None
        assert report.unsigned and not report.unsigned_outside
        assert not (db.parent / audit_key.KEY_FILE).exists()
    finally:
        store.close()


def test_no_key_store_at_all_still_records_unsigned_rows(db: Path) -> None:
    # A directory where the key file goes: it can be neither read nor written.
    (db.parent / audit_key.KEY_FILE).mkdir(parents=True)
    store = AuditStore(db)
    try:
        _fill(store)
        rows = store._conn.execute("SELECT row_hash, mac, key_id FROM turns").fetchall()
        assert len(rows) == 3
        assert all(h is not None and m is None and k is None for h, m, k in rows)
        report = store.verify_chain()
        assert report.ok
        assert report.key_source == "none"
        assert report.unsigned == report.rows_checked + len(CHAINED_TABLES)  # + genesis rows
        row = audit_doctor_row(report)
        # Unsigned rows cannot be vouched for (an attacker can make them too),
        # so they fail Doctor's row; recording itself carried on.
        assert row.status == "fail"
        assert "no signature" in row.detail and row.fix
    finally:
        store.close()


def test_file_signed_rows_are_set_aside_once_the_keychain_holds_the_key(
    store: AuditStore, db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A keychain helper newly installed: the folder key's log is checked and set aside (TD-5420).

    The keychain, asked for the first time, holds nothing of this folder, so
    the file key's log is checked with it once, kept as
    ``audit.db.folder-key-<stamp>`` with the result in its note, and a new
    log begins with the keychain's own key (review round 4, the manager's
    set-aside). A row of the new log re-signed with the file key fails, as a
    key someone put in the data folder would (review round 1, item 1).
    """
    store.close()
    keychain = FakeKeychain(monkeypatch)
    again = AuditStore(db)
    try:
        again.append_turn("s1", 4, "brain", 1, 0.5, 0.1, ts=2000.0)
        ids = {
            r[0] for r in again._conn.execute("SELECT key_id FROM turns WHERE key_id IS NOT NULL")
        }
        assert len(ids) == 1
        assert keychain.key_for("audit-integrity-key-") is not None
        assert keychain.key_for("audit-folder-key-") is None
        (note,) = read_notes(db.parent)
        assert note.folder_key and note.result.endswith(": intact"), note
        report = again.verify_chain()
        assert report.first_bad is None and report.key_source == "keychain", report.first_bad
        assert audit_doctor_row(report).status == "warn"
        again.append_turn("s1", 5, "brain", 1, 0.5, 0.1, ts=2100.0)
        last = again._conn.execute("SELECT MAX(id) FROM turns").fetchone()[0]
        folder_key = audit_key.read_key_file(db.parent / audit_key.KEY_FILE)[1]
        rehash(again, db, "turns", last, folder_key)
        report = again.verify_chain()
        assert report.first_bad is not None and report.first_bad.rowid == last
        assert "data-folder key" in report.first_bad.why
        assert audit_doctor_row(report).status == "fail"
    finally:
        again.close()


def test_a_keychain_signed_log_is_ok(db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    FakeKeychain(monkeypatch)
    store = AuditStore(db)
    try:
        _fill(store)
        report = store.verify_chain()
        assert report.ok and report.key_source == "keychain"
        assert (report.unchecked, report.unsigned) == (0, 0)
        row = audit_doctor_row(report)
        assert row.status == "ok"
        assert row.detail.endswith("integrity key in the OS keychain")
        assert not (db.parent / audit_key.KEY_FILE).exists()
    finally:
        store.close()


def test_a_forged_mac_is_reported(store: AuditStore, db: Path) -> None:
    # A prefix that differs from the stored one (round 16: 'ab' was a no-op 1 run in 256).
    _raw(
        db,
        "UPDATE decisions SET mac = CASE WHEN substr(mac, 1, 2) = 'ab' THEN 'cd' ELSE 'ab' END"
        " || substr(mac, 3)",
    )
    bad = store.verify_chain().first_bad
    assert bad is not None
    assert bad.table == "decisions"


# ── File modes ─────────────────────────────────────────────────────────


@posix_only
def test_database_wal_and_shm_are_owner_only(store: AuditStore, db: Path) -> None:
    for suffix in ("", "-wal", "-shm"):
        path = db.with_name(db.name + suffix)
        assert path.exists(), suffix
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600, suffix


@posix_only
def test_an_existing_world_readable_log_is_narrowed(db: Path) -> None:
    AuditStore(db).close()
    os.chmod(db, 0o644)
    store = AuditStore(db)
    try:
        for suffix in ("", "-wal", "-shm"):
            assert stat.S_IMODE(os.stat(db.with_name(db.name + suffix)).st_mode) == 0o600
    finally:
        store.close()


# ── Export ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("export", [export_jsonl, export_csv])
def test_export_refuses_a_broken_chain(
    store: AuditStore, db: Path, tmp_path: Path, export: object
) -> None:
    _raw(db, "UPDATE model_calls SET cost = 0")
    out = tmp_path / "out" / "usage.txt"
    with pytest.raises(ChainBroken, match="model_calls row 1"):
        export(store, out)  # type: ignore[operator]
    assert not out.exists()
