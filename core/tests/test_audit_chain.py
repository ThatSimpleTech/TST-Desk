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

from tstd import audit_key
from tstd.audit import MIGRATIONS, AuditStore
from tstd.audit_chain import CHAIN_COLUMNS, CHAINED_TABLES, ChainBroken, row_hash
from tstd.audit_doctor import KEY_NOT_IN_KEYCHAIN, audit_doctor_row
from tstd.audit_queries import export_csv, export_jsonl

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX file modes")


def _fill(store: AuditStore) -> None:
    """A row or more in every chained table, with ints where REALs go."""
    store.append_session("s1", "/ws", started_at=1000)
    for i in range(1, 4):
        store.append_turn("s1", i, "brain", tokens=10 * i, cost=0, duration=1, ts=1000 + i)
    store.append_tool_call(
        "s1", "c1", "shell", {"cmd": "git log"}, "A", "success", "out", 1001, ["git log"]
    )
    store.append_decision("s1", "B", "read", "judgment", None, ts=1002)
    store.append_model_call("s1", 1, "brain", "m", 5, 0, 5, 0.01, is_classifier=True, ts=1003)
    store.append_judgment("s1", "worker", "d" * 8, "safe", 0.9, 1, 0, True, "A", ts=1004)
    store.append_steer("s1", "m1", "t1", 1, 1, ["c1"], ts=1005)
    store.append_question("s1", "c2", [{"q": "?"}], "answered", [{"a": "y"}], ts=1006)
    store.append_hook_run(
        "s1", "user:pre:1", "user", "pre", "echo", "c1", "ok", 0, "", "", 3, ts=1007
    )
    store.append_network_egress("s1", "c1", "example.com", 443, "1.2.3.4", "allow", "", 1008)


def _rows(store: AuditStore) -> int:
    return sum(
        store._conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in CHAINED_TABLES
    )


def _raw(path: Path, sql: str) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.executescript(sql)
    finally:
        conn.close()


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "audit.db"


@pytest.fixture
def store(db: Path) -> Iterator[AuditStore]:
    s = AuditStore(db)
    _fill(s)
    yield s
    s.close()


class _Keychain:
    """A working OS keychain holding one account."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.value: str | None = None

        async def get() -> str:
            if self.value is None:
                raise audit_key.keychain.KeychainError("not found")
            return self.value

        async def put(key: str) -> None:
            self.value = key

        async def present() -> bool:
            return self.value is not None

        monkeypatch.setattr("tstd.keychain.get_audit_integrity_key", get)
        monkeypatch.setattr("tstd.keychain.store_audit_integrity_key", put)
        monkeypatch.setattr("tstd.keychain.audit_integrity_key_is_stored", present)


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
    conn = sqlite3.connect(db)
    cols = store._chain.data_columns("turns")
    prev = conn.execute("SELECT row_hash FROM turns WHERE id = 1").fetchone()[0]
    for rowid, *data in conn.execute(
        f"SELECT id, {', '.join(cols)} FROM turns WHERE id >= 2 ORDER BY id"
    ).fetchall():
        digest = row_hash(prev, dict(zip(cols, data, strict=True)))
        conn.execute(
            "UPDATE turns SET prev_hash = ?, row_hash = ? WHERE id = ?", (prev, digest, rowid)
        )
        prev = digest
    conn.commit()
    conn.close()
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

    monkeypatch.setattr("tstd.keychain.get_audit_integrity_key", locked)
    monkeypatch.setattr("tstd.keychain.store_audit_integrity_key", refuse)
    monkeypatch.setattr("tstd.keychain.audit_integrity_key_is_stored", refuse)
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
    finally:
        store.close()


def test_each_row_verifies_with_its_own_key(
    store: AuditStore, db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.close()
    keychain = _Keychain(monkeypatch)
    again = AuditStore(db)
    try:
        again.append_turn("s1", 4, "brain", 1, 0.5, 0.1, ts=2000.0)
        ids = [r[0] for r in again._conn.execute("SELECT key_id FROM turns ORDER BY id")]
        assert len(set(ids)) == 2
        assert keychain.value is not None
        report = again.verify_chain()
        assert report.ok
        assert report.key_source == "keychain"
        assert report.unchecked == 0
        assert audit_doctor_row(report).status == "ok"
        assert audit_doctor_row(report).detail.endswith("integrity key in the OS keychain")
        # Without the file, the keychain answered, so a row signed with a key
        # nobody has is reported.
        (db.parent / audit_key.KEY_FILE).unlink()
        bad = again.verify_chain().first_bad
        assert bad is not None
        assert "integrity key" in bad.why
    finally:
        again.close()


def test_a_forged_mac_is_reported(store: AuditStore, db: Path) -> None:
    _raw(db, "UPDATE decisions SET mac = 'ab' || substr(mac, 3)")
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
