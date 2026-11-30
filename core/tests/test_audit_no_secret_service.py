"""No secret service, ``audit.key_store``, and the export gate (TD-5420, the 0.5.14 packaged check).

The keychain is never the real one: ``secret-tool``'s stderr is played
through the real Linux lookup (``keychain_secret_tool.lookup``) and the
real classification, from a runner that never starts a process.
"""

from __future__ import annotations

import csv
import os
import stat
import sys
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest

from tests.audit_chain_helpers import FakeKeychain, raw, rehash
from tests.audit_key_helpers import NO_SERVICE, Keyring, chained, jsonl, v8_log
from tests.machine_helpers import Fleet, ask, window
from tstd import audit_key, keychain, keychain_secret_tool
from tstd import config as config_module
from tstd.audit import AuditStore, audit_db_path
from tstd.audit_chain import ChainBroken
from tstd.audit_doctor import NO_SERVICE_FIX, UNANCHORED_FIX, audit_doctor_row
from tstd.audit_files import publish_private
from tstd.audit_integrity import VERIFIED, VERIFIED_FOLDER_KEY
from tstd.audit_key_store import OUTAGES_FILE
from tstd.audit_queries import export_csv, export_jsonl
from tstd.audit_tamper import read_notes
from tstd.audit_verify import UNANCHORED_WHY
from tstd.config import config_from_data, default_config_yaml
from tstd.daemon import Daemon
from tstd.managed_policy import parse_policy

STDERRS = [
    NO_SERVICE,
    b"Error: GDBus.Error:org.freedesktop.DBus.Error.ServiceUnknown: no such name",
    b"secret-tool: Cannot autolaunch D-Bus without X11 $DISPLAY",
]
NOT_VERIFIED = "integrity: not verified, key store unavailable since "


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
    v8_log(db)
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
    assert (tmp_path / OUTAGES_FILE).read_text().startswith("start ")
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
    last = (tmp_path / OUTAGES_FILE).read_text().splitlines()[-1]
    assert last.startswith("window "), "closed by the first run that reads the keychain"


def test_a_locked_keychain_keeps_its_own_fix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "audit.db"
    v8_log(db)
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
    v8_log(audit_db_path(data))
    ring = Keyring(monkeypatch)
    daemon = await fleet.start(data)
    row, usage, audit = await _doctor_and_exports(daemon)
    assert row["status"] == "fail"
    assert row["fix"] == (
        "No secret service is running. Start your keyring once and restart TST Desk, "
        "or set audit.key_store: data_folder."
    )
    (call,) = jsonl(usage)
    assert call["cost"] == 0.5 and call["source"] == "audit.db"
    assert call["integrity"].startswith(NOT_VERIFIED)
    head = jsonl(audit)[0]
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
    assert [c["integrity"] for c in jsonl(usage)] == [VERIFIED_FOLDER_KEY]
    assert jsonl(audit)[0]["integrity"] == VERIFIED_FOLDER_KEY
    assert jsonl(audit)[0]["chain"]["status"] == "ok"
    assert ring.asked and not ring.items, "rule A reads the keychain, never writes it"
    key = data / audit_key.KEY_FILE
    assert key.exists()
    last = (data / OUTAGES_FILE).read_text().splitlines()[-1]
    assert last.startswith("window "), "the folder key closed the outage"
    if sys.platform != "win32":
        assert stat.S_IMODE(os.stat(key).st_mode) == 0o600


def _set_key_store(data: Path, old: str, new: str) -> None:
    config = data / "config.yaml"
    text = config.read_text(encoding="utf-8")
    config.write_text(text.replace(f"key_store: {old}", f"key_store: {new}"), "utf-8")
    config_module.cached_config.cache_clear()


async def test_then_the_keyring_starts_and_the_folder_key_log_is_set_aside(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fleet: Fleet
) -> None:
    """The manager's switch, continuing the scenarios: Doctor and both exports show the check."""
    data = tmp_path / "data"
    v8_log(audit_db_path(data))
    ring = Keyring(monkeypatch)
    daemon = await fleet.start(data)  # no secret service: an outage
    await _doctor_and_exports(daemon)
    await fleet.stop(daemon)
    _set_key_store(data, "keychain", "data_folder")
    daemon = await fleet.start(data)  # the folder key signs
    await _doctor_and_exports(daemon)
    await fleet.stop(daemon)
    _set_key_store(data, "data_folder", "keychain")
    ring.gone = False
    daemon = await fleet.start(data)
    row, usage, audit = await _doctor_and_exports(daemon)
    (note,) = read_notes(data)
    assert note.kept_as.startswith("audit.db.folder-key-") and note.result.endswith(": intact")
    assert row["status"] == "warn", row
    assert note.result in row["detail"] and "Nothing was changed" in row["fix"]
    (call,) = jsonl(usage)
    assert call["source"] == note.kept_as
    assert call["integrity"] == (
        f"integrity: not verified, the rows read from {note.kept_as}: {note.result}"
    )
    head = jsonl(audit)[0]
    assert head["chain"]["status"] == "unchecked"
    assert note.result in head["chain"]["detail"] and note.result in head["integrity"]
    assert note.kept_as in head["chain"]["unchecked_sources"]


# ── The gate: only a real break refuses ──────────────────────────────────


def test_an_edited_row_still_refuses_the_usage_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Even with the key store unavailable, a row that fails its hash is a break."""
    db = tmp_path / "audit.db"
    chained(db, monkeypatch)
    store = AuditStore(db)
    try:
        assert export_jsonl(store, tmp_path / "before.jsonl") == 1
        assert jsonl(tmp_path / "before.jsonl")[0]["integrity"].startswith(NOT_VERIFIED)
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
    ring = chained(db, monkeypatch)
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
    chained(db, monkeypatch)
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
    ring = chained(db, monkeypatch)
    ring.gone = False
    store = AuditStore(db)
    try:
        assert export_jsonl(store, tmp_path / "usage.jsonl") == 1
    finally:
        store.close()
    assert jsonl(tmp_path / "usage.jsonl")[0]["integrity"] == VERIFIED


# ── Switching back to the keychain ───────────────────────────────────────


def test_switching_back_to_the_keychain_sets_the_folder_key_log_aside(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "audit.db"
    v8_log(db)
    ring = Keyring(monkeypatch)
    ring.gone = False
    store = AuditStore(db, "data_folder")
    try:
        store.append_turn("s1", 2, "brain", 1, 0.5, 0.1, ts=1500.0)
        report = store.verify_chain()
        assert report.ok and report.key_source == "file" and report.key_store == "data_folder"
    finally:
        store.close()
    assert not ring.items, "rule A only reads the keychain"
    store = AuditStore(db)
    try:
        store.append_turn("s1", 3, "brain", 1, 0.5, 0.1, ts=1600.0)
        report = store.verify_chain()
        assert report.first_bad is None and report.key_source == "keychain", report.first_bad
        assert audit_doctor_row(report).status == "warn"
    finally:
        store.close()
    assert audit_key.read_key_file(tmp_path / audit_key.KEY_FILE)[1] is not None, "left as is"
    (note,) = read_notes(tmp_path)
    assert note.kept_as.startswith("audit.db.folder-key-")
    assert note.result.startswith("verified with the folder key at ")
    assert note.result.endswith(": intact")


def test_a_keychain_that_lost_only_its_key_never_trusts_a_planted_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The keychain still holds the "chain begun" record: the folder key is not copied."""
    db = tmp_path / "audit.db"
    ring = chained(db, monkeypatch)
    ring.gone = False
    del ring.items[audit_key.integrity_key_account(tmp_path)]
    publish_private(tmp_path / audit_key.KEY_FILE, "ab" * 32 + "\n")
    planted = audit_key.read_key_file(tmp_path / audit_key.KEY_FILE)[1]
    store = AuditStore(db)
    try:
        rehash(store, db, "turns", 3, planted)
        report = store.verify_chain()
        assert report.first_bad is not None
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
