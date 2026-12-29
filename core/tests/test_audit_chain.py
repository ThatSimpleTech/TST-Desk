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
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.audit_chain_helpers import FakeKeychain, rehash
from tests.audit_chain_helpers import count_rows as _rows
from tests.audit_chain_helpers import fill as _fill
from tests.audit_chain_helpers import raw as _raw
from tstd import audit_key
from tstd.audit import MIGRATIONS, AuditStore
from tstd.audit_chain import CHAIN_COLUMNS, CHAINED_TABLES
from tstd.audit_doctor import KEY_NOT_IN_KEYCHAIN, audit_doctor_row
from tstd.audit_export import chain_check
from tstd.audit_queries import export_csv, export_jsonl
from tstd.keychain import KeychainUnavailable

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
    key = audit_key._parse(key_file.read_text(encoding="utf-8"), "file")
    assert key is not None
    ids = {r[0] for r in store._conn.execute("SELECT key_id FROM turns")}
    assert ids == {key.key_id}
    report = store.verify_chain()
    assert report.ok and report.key_source == "file"
    row = audit_doctor_row(report)
    assert row.status == "warn"
    assert KEY_NOT_IN_KEYCHAIN in row.detail
    assert key_file.read_text(encoding="utf-8").strip() not in row.detail


def test_a_locked_keychain_is_not_asked_again_and_the_file_is_used(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A locked keychain waits out a 5 s timeout per call; one call is enough."""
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
        store.append_session("s1", "/ws", 1.0)
        assert calls == ["get"]
        assert store.verify_chain().key_source == "file"
        assert (db.parent / audit_key.KEY_FILE).exists()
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
        # TD-5605: what it means for the person, before what else it could mean.
        assert row.detail.startswith("No change was found") and "expected" in row.fix
        assert "once the OS keychain can be used" in row.fix
    finally:
        store.close()


@pytest.mark.parametrize("starts", ["on off on", "off on on"])
def test_a_start_without_the_key_store_is_no_change_of_the_log(
    db: Path, monkeypatch: pytest.MonkeyPatch, starts: str
) -> None:
    """TD-5605: Doctor and every export said for good that somebody had changed it."""
    keychain = FakeKeychain(monkeypatch)
    for number, how in enumerate(starts.split()):
        with monkeypatch.context() as patch:
            if how == "off":

                async def none(*_args: object, **_kwargs: object) -> str:
                    raise KeychainUnavailable("Cannot autolaunch D-Bus")

                patch.setattr("tstd.keychain.get_audit_secret", none)
                patch.setattr("tstd.keychain.store_audit_secret", none)
            store = AuditStore(db)
            try:
                store.append_session(f"s{number}", "/ws", float(number))
                report = store.verify_chain()
            finally:
                store.close()
    assert keychain.key_for("audit-integrity-key-") is not None
    row, check = audit_doctor_row(report), chain_check(report)
    assert row.status == "fail" and "data-folder key" in row.detail
    assert "was changed" not in row.detail and "No change was found" in row.detail
    assert row.fix is not None and "this is expected" in row.fix
    assert check.status == "unchecked"
    assert report.rows_checked >= 3  # to its end, not up to the first such row

    # A row that was changed is told all the same, also one after those.
    _raw(db, "UPDATE sessions SET workspace_path = '/other' WHERE rowid = 3")
    store = AuditStore(db)
    try:
        report = store.verify_chain()
    finally:
        store.close()
    assert report.first_bad is not None and report.first_bad.rowid == 3
    assert "was changed" in audit_doctor_row(report).detail
    assert chain_check(report).status == "broken"


def test_file_signed_rows_fail_once_the_keychain_holds_the_key(
    store: AuditStore, db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rows signed while the keychain could not be used no longer vouch once it can.

    They cannot be told apart from rows someone re-signed with a key they
    put in the data folder (review round 1, item 1).
    """
    store.close()
    keychain = FakeKeychain(monkeypatch)
    again = AuditStore(db)
    try:
        again.append_turn("s1", 4, "brain", 1, 0.5, 0.1, ts=2000.0)
        ids = [r[0] for r in again._conn.execute("SELECT key_id FROM turns ORDER BY id")]
        assert len(set(ids)) == 2
        assert keychain.key_for("audit-integrity-key-") is not None
        report = again.verify_chain()
        assert report.key_source == "keychain"
        assert report.first_bad is not None
        assert report.first_bad.table == "sessions"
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
        assert "integrity key in the OS keychain" in row.detail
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
    store: AuditStore,
    db: Path,
    tmp_path: Path,
    export: object,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _raw(db, "UPDATE model_calls SET cost = 0")
    row = audit_doctor_row(store.verify_chain())
    assert row.status == "fail" and "model_calls row 1" in row.detail
    out = tmp_path / "out" / "usage.txt"
    with caplog.at_level("WARNING", logger="tstd.audit_queries"):
        assert export(store, out) == 1  # type: ignore[operator]
    assert out.exists()
    assert any("audit integrity warning" in r.message for r in caplog.records)
