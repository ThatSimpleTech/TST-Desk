"""No secret service, ``audit.key_store``, and the export gate (TD-5420, the 0.5.14 packaged check).

The keychain is never the real one: ``secret-tool``'s stderr is played
through the real Linux lookup (``keychain_secret_tool.lookup``) and the
real classification, from a runner that never starts a process.
"""

from __future__ import annotations

import csv
import json
import os
import sqlite3
import stat
import sys
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest

from tests.audit_chain_helpers import FakeKeychain, raw, rehash
from tests.machine_helpers import Fleet, ask, window
from tstd import audit_key, keychain, keychain_secret_tool
from tstd import config as config_module
from tstd.audit import MIGRATIONS, AuditStore, audit_db_path
from tstd.audit_chain import ChainBroken
from tstd.audit_doctor import NO_SERVICE_FIX, UNANCHORED_FIX, audit_doctor_row
from tstd.audit_files import publish_private
from tstd.audit_integrity import VERIFIED, VERIFIED_FOLDER_KEY
from tstd.audit_key_store import UNAVAILABLE_FILE
from tstd.audit_queries import export_csv, export_jsonl
from tstd.audit_verify import UNANCHORED_WHY
from tstd.config import config_from_data, default_config_yaml
from tstd.daemon import Daemon
from tstd.managed_policy import parse_policy

NO_SERVICE = b"secret-tool: The name org.freedesktop.secrets was not provided by any .service files"
STDERRS = [
    NO_SERVICE,
    b"Error: GDBus.Error:org.freedesktop.DBus.Error.ServiceUnknown: no such name",
    b"secret-tool: Cannot autolaunch D-Bus without X11 $DISPLAY",
]
NOT_VERIFIED = "integrity: not verified, key store unavailable since "


class Keyring(FakeKeychain):
    """A keychain whose secret service can be gone: then the CLI's own stderr decides."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, stderr: bytes = NO_SERVICE) -> None:
        super().__init__(monkeypatch)
        self.gone = True
        self.asked = 0
        working_get = keychain.get_audit_secret
        working_put = keychain.store_audit_secret

        async def run(args: tuple[str, ...]) -> tuple[int, bytes, bytes]:
            return 1, b"", stderr

        async def get(account: str) -> str:
            self.asked += 1
            if self.gone:
                service = "com.thatsimpletech.tstdesk"
                return await keychain_secret_tool.lookup(service, account, run)
            return await working_get(account)

        async def put(account: str, value: str) -> None:
            self.asked += 1
            if self.gone:
                raise keychain._classify_cli_failure(stderr.decode(), "Failed to store")
            await working_put(account, value)

        monkeypatch.setattr("tstd.keychain.get_audit_secret", get)
        monkeypatch.setattr("tstd.keychain.store_audit_secret", put)


def _v8_log(db: Path) -> None:
    """A 0.5.13 log (schema v8, before the chain), with a model call to export."""
    db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db)
    try:
        AuditStore._migrate(conn, MIGRATIONS[:8])
        conn.execute("INSERT INTO sessions VALUES ('s1', '/ws', 1000.0)")
        conn.execute(
            "INSERT INTO turns (session_id, turn_index, tier, tokens, cost, duration, ts)"
            " VALUES ('s1', 1, 'brain', 10, 0.5, 1.0, 1001.0)"
        )
        conn.execute(
            "INSERT INTO model_calls (session_id, turn_id, tier, model, prompt_tokens,"
            " cached_prompt_tokens, completion_tokens, cost, is_classifier, ts)"
            " VALUES ('s1', 1, 'brain', 'm', 5, 0, 5, 0.5, 0, 1002.0)"
        )
        conn.commit()
    finally:
        conn.close()


def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


# ── The keychain's reading of the CLI ────────────────────────────────────


@pytest.mark.parametrize("stderr", STDERRS)
async def test_no_secret_service_is_its_own_reason_and_still_an_unknown_answer(
    stderr: bytes,
) -> None:
    """Not KeychainUnavailable (that would let the data folder decide), nor locked."""

    async def run(args: tuple[str, ...]) -> tuple[int, bytes, bytes]:
        return 1, b"", stderr

    with pytest.raises(keychain.KeychainNoService) as caught:
        await keychain_secret_tool.lookup("svc", "audit-integrity-key-0", run)
    assert not isinstance(caught.value, keychain.KeychainUnavailable | keychain.KeychainNotFound)
    assert not isinstance(caught.value, keychain.KeychainLockedError)
    assert str(caught.value) == f"Failed to read keychain: {stderr.decode()}"


def test_the_audit_key_names_it_and_decides_as_for_any_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Keyring(monkeypatch)
    assert audit_key.keychain_get("audit-integrity-key-x") == ("no_service", None)
    found = audit_key.resolve_key(tmp_path)
    assert found.key is None and found.keychain_usable and found.keychain_answer == "no_service"
    assert not (tmp_path / audit_key.KEY_FILE).exists()


# ── The review's case: a keyring unreachable for one run ─────────────────


@pytest.mark.parametrize("stderr", STDERRS)
def test_a_keyring_unreachable_for_one_run_never_mints_a_folder_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stderr: bytes
) -> None:
    """No session bus or no service for one run: nothing in the folder, and it heals.

    The reverted classification minted audit.key here, and once the keyring
    was back Doctor called the rows changed for good.
    """
    db = tmp_path / "audit.db"
    _v8_log(db)
    ring = Keyring(monkeypatch, stderr)
    store = AuditStore(db)
    try:
        store.append_turn("s1", 2, "brain", 1, 0.5, 0.1, ts=1500.0)
        report = store.verify_chain()
        assert report.first_bad is not None and report.first_bad.why == UNANCHORED_WHY
        assert report.no_secret_service and report.key_source == "none"
        assert audit_doctor_row(report).fix == NO_SERVICE_FIX
    finally:
        store.close()
    assert not (tmp_path / audit_key.KEY_FILE).exists()
    assert (tmp_path / UNAVAILABLE_FILE).exists()
    ring.gone = False
    store = AuditStore(db)
    try:
        report = store.verify_chain()
        assert report.ok and report.key_source == "keychain", report.first_bad
        assert (report.unsigned, report.unchecked) == (0, 0)
        assert audit_doctor_row(report).status == "ok"
    finally:
        store.close()
    assert not (tmp_path / audit_key.KEY_FILE).exists()
    assert not (tmp_path / UNAVAILABLE_FILE).exists(), "cleared when the chain began"


def test_a_locked_keychain_keeps_its_own_fix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "audit.db"
    _v8_log(db)
    FakeKeychain(monkeypatch).locked = True
    store = AuditStore(db)
    try:
        report = store.verify_chain()
        assert not report.no_secret_service
        assert audit_doctor_row(report).fix == UNANCHORED_FIX
    finally:
        store.close()


# ── The manager's two scenarios, through the daemon ──────────────────────


@pytest.fixture
async def fleet(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Fleet]:
    running = Fleet(monkeypatch)
    try:
        yield running
    finally:
        await running.close()


async def _doctor_and_exports(daemon: Daemon) -> tuple[dict[str, Any], Path, Path]:
    async with window(daemon) as ws:
        report = await ask(ws, {"type": "run_diagnostics"}, "diagnostics_report")
        usage = await ask(ws, {"type": "export_usage", "format": "jsonl"}, "usage_exported")
        audit = await ask(ws, {"type": "export_audit", "format": "jsonl"}, "audit_exported")
    assert usage["type"] == "usage_exported", usage
    assert audit["type"] == "audit_exported", audit
    row = next(c for c in report["checks"] if c["name"] == "audit")
    return row, Path(usage["path"]), Path(audit["path"])


async def test_no_secret_service_then_data_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fleet: Fleet
) -> None:
    """The manager's scenarios: an upgraded 0.5.13 log with no secret service, then data_folder."""
    data = tmp_path / "data"
    _v8_log(audit_db_path(data))
    ring = Keyring(monkeypatch)
    daemon = await fleet.start(data)
    row, usage, audit = await _doctor_and_exports(daemon)
    assert row["status"] == "fail"
    assert row["fix"] == (
        "No secret service is running. Start your keyring once and restart TST Desk, "
        "or set audit.key_store: data_folder."
    )
    (call,) = _jsonl(usage)
    assert call["cost"] == 0.5 and call["source"] == "audit.db"
    assert call["integrity"].startswith(NOT_VERIFIED)
    head = _jsonl(audit)[0]
    assert head["integrity"] == call["integrity"]
    assert head["chain"]["status"] == "unchecked"
    assert not (data / audit_key.KEY_FILE).exists()
    await fleet.stop(daemon)

    config = data / "config.yaml"
    text = config.read_text(encoding="utf-8")
    assert "key_store: keychain" in text
    config.write_text(text.replace("key_store: keychain", "key_store: data_folder"), "utf-8")
    config_module.cached_config.cache_clear()
    ring.asked = 0
    daemon = await fleet.start(data)
    assert daemon._audit_key_store == "data_folder"
    row, usage, audit = await _doctor_and_exports(daemon)
    assert row["status"] == "warn", row
    assert "integrity key not in the OS keychain" in row["detail"]
    assert "audit.key_store: data_folder chose" in row["detail"]
    assert [c["integrity"] for c in _jsonl(usage)] == [VERIFIED_FOLDER_KEY]
    assert _jsonl(audit)[0]["integrity"] == VERIFIED_FOLDER_KEY
    assert _jsonl(audit)[0]["chain"]["status"] == "ok"
    assert ring.asked == 0, "data_folder never asks the keychain"
    key = data / audit_key.KEY_FILE
    assert key.exists() and not (data / UNAVAILABLE_FILE).exists()
    if sys.platform != "win32":
        assert stat.S_IMODE(os.stat(key).st_mode) == 0o600


# ── The gate: only a real break refuses ──────────────────────────────────


def _chained(db: Path, monkeypatch: pytest.MonkeyPatch) -> Keyring:
    """A log chained and signed while the keyring ran; then its service is gone."""
    _v8_log(db)
    ring = Keyring(monkeypatch)
    ring.gone = False
    store = AuditStore(db)
    try:
        for i in range(2, 5):
            store.append_turn("s1", i, "brain", 1, 0.5, 0.1, ts=1500.0 + i)
        assert store.verify_chain().ok
    finally:
        store.close()
    ring.gone = True
    return ring


def test_an_edited_row_still_refuses_the_usage_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Even with the key store unavailable, a row that fails its hash is a break."""
    db = tmp_path / "audit.db"
    _chained(db, monkeypatch)
    store = AuditStore(db)
    try:
        assert export_jsonl(store, tmp_path / "before.jsonl") == 1
        assert _jsonl(tmp_path / "before.jsonl")[0]["integrity"].startswith(NOT_VERIFIED)
        raw(db, "UPDATE turns SET tokens = 999 WHERE id = 3")
        with pytest.raises(ChainBroken, match="was changed"):
            export_csv(store, tmp_path / "refused.csv")
    finally:
        store.close()
    assert not (tmp_path / "refused.csv").exists()


def test_a_nulled_signature_with_no_outage_recorded_is_a_break(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nulling a MAC and rehashing the rows after it needs no key: not "not verified"."""
    db = tmp_path / "audit.db"
    ring = _chained(db, monkeypatch)
    ring.gone = False
    raw(db, "UPDATE turns SET tokens = 999, mac = NULL, key_id = NULL WHERE id >= 3")
    store = AuditStore(db)
    try:
        rehash(store, db, "turns", 3)
        report = store.verify_chain()
        assert report.first_bad is None and report.unsigned == 2
        with pytest.raises(ChainBroken, match="carry no signature"):
            export_jsonl(store, tmp_path / "refused.jsonl")
    finally:
        store.close()


def test_rows_written_unsigned_during_an_outage_export_not_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "audit.db"
    _chained(db, monkeypatch)
    store = AuditStore(db)
    try:
        store.append_model_call("s1", 1, "brain", "m", 5, 0, 5, 0.25, ts=4_000_000_000.0)
        report = store.verify_chain()
        assert report.unsigned == 1 and report.first_bad is None
        assert export_csv(store, tmp_path / "usage.csv") == 2
    finally:
        store.close()
    with (tmp_path / "usage.csv").open(newline="") as f:
        rows = list(csv.DictReader(f))
    assert all(r["integrity"].startswith(NOT_VERIFIED) for r in rows)


def test_an_intact_keychain_log_says_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "audit.db"
    ring = _chained(db, monkeypatch)
    ring.gone = False
    store = AuditStore(db)
    try:
        assert export_jsonl(store, tmp_path / "usage.jsonl") == 1
    finally:
        store.close()
    assert _jsonl(tmp_path / "usage.jsonl")[0]["integrity"] == VERIFIED


# ── Switching back to the keychain ───────────────────────────────────────


def test_switching_back_to_the_keychain_keeps_old_rows_verifying(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "audit.db"
    _v8_log(db)
    ring = Keyring(monkeypatch)
    ring.gone = False
    store = AuditStore(db, "data_folder")
    try:
        store.append_turn("s1", 2, "brain", 1, 0.5, 0.1, ts=1500.0)
        report = store.verify_chain()
        assert report.ok and report.key_source == "file" and report.key_store == "data_folder"
    finally:
        store.close()
    assert ring.asked == 0 and not ring.items
    store = AuditStore(db)
    try:
        store.append_turn("s1", 3, "brain", 1, 0.5, 0.1, ts=1600.0)
        report = store.verify_chain()
        assert report.ok and report.key_source == "keychain", report.first_bad
        assert audit_doctor_row(report).status == "ok"
    finally:
        store.close()
    folder_key = audit_key.read_key_file(tmp_path / audit_key.KEY_FILE)[1]
    assert folder_key is not None
    assert ring.items[audit_key.folder_key_account(tmp_path)] == folder_key.secret.hex()


def test_a_keychain_that_lost_only_its_key_never_trusts_a_planted_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The keychain still holds the "chain begun" record: the folder key is not copied."""
    db = tmp_path / "audit.db"
    ring = _chained(db, monkeypatch)
    ring.gone = False
    del ring.items[audit_key.integrity_key_account(tmp_path)]
    publish_private(tmp_path / audit_key.KEY_FILE, "ab" * 32 + "\n")
    planted = audit_key.read_key_file(tmp_path / audit_key.KEY_FILE)[1]
    store = AuditStore(db)
    try:
        rehash(store, db, "turns", 3, planted)
        report = store.verify_chain()
        assert report.first_bad is not None
        assert audit_key.folder_key_account(tmp_path) not in ring.items
    finally:
        store.close()


# ── A managed policy locks it ────────────────────────────────────────────

POLICY = Path("/etc/tst-desk/policy.yaml")


def _locked(monkeypatch: pytest.MonkeyPatch) -> None:
    lock = "lock:\n  audit.key_store: data_folder\n"
    monkeypatch.setattr(config_module, "read_policy", lambda: parse_policy(lock, POLICY))


def test_a_policy_lock_pins_audit_key_store(monkeypatch: pytest.MonkeyPatch) -> None:
    _locked(monkeypatch)
    import yaml

    data = yaml.safe_load(default_config_yaml())
    assert data["audit"]["key_store"] == "keychain"
    config = config_from_data(data, Path("config.yaml"))
    assert config.audit.key_store == "data_folder"
    assert config.managed_overrides == ["audit.key_store"]


async def test_a_locked_key_store_is_used_and_shown_managed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fleet: Fleet
) -> None:
    _locked(monkeypatch)
    start: Callable[..., Any] = fleet.start
    daemon: Daemon = await start(tmp_path / "data")
    assert daemon._audit_key_store == "data_folder"
    async with window(daemon) as ws:
        view = await ask(ws, {"type": "get_config_editor"}, "config_editor")
        edit = {"type": "set_config_value", "path": ["audit", "key_store"], "value": "keychain"}
        refused = await ask(ws, edit, "config_value_rejected")
    assert ["audit", "key_store"] in view["managed_paths"]
    assert view["values"]["audit"]["key_store"] == "data_folder"
    assert refused["code"] == "managed" and str(POLICY) in refused["message"]
