"""No secret service and the export gate (TD-5420, the 0.5.14 packaged check).

The keychain is never the real one: ``secret-tool``'s stderr is played
through the real Linux lookup (``keychain_secret_tool.lookup``) and the
real classification, from a runner that never starts a process.
"""

from __future__ import annotations

import asyncio
import csv
import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest

from tests.audit_chain_helpers import FakeKeychain, raw, rehash
from tests.audit_key_helpers import NO_SERVICE, Keyring, all_marked, chained, jsonl, v8_log
from tests.machine_helpers import Fleet, ask, window
from tstd import audit_key, keychain, keychain_secret_tool
from tstd.audit import AuditStore, audit_db_path
from tstd.audit_doctor import NO_SERVICE_FIX, UNANCHORED_FIX, audit_doctor_row
from tstd.audit_files import publish_private
from tstd.audit_handlers import export_audit
from tstd.audit_integrity import VERIFIED
from tstd.audit_key_store import OUTAGES_FILE
from tstd.audit_queries import export_csv, export_jsonl
from tstd.audit_verify import UNANCHORED_WHY
from tstd.audit_wire import AuditFilters
from tstd.daemon import Daemon
from tstd.protocol import ExportAudit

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


# ── The manager's scenario, through the daemon ───────────────────────────


@pytest.fixture
async def fleet(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Fleet]:
    running = Fleet(monkeypatch)
    try:
        yield running
    finally:
        await running.close()


async def _doctor_and_exports(daemon: Daemon, fmt: str) -> tuple[dict[str, Any], Path, Path]:
    async with window(daemon) as ws:
        report = await ask(ws, {"type": "run_diagnostics"}, "diagnostics_report")
        usage = await ask(ws, {"type": "export_usage", "format": fmt}, "usage_exported")
        audit = await ask(ws, {"type": "export_audit", "format": "jsonl"}, "audit_exported")
    assert usage["type"] == "usage_exported", usage
    assert audit["type"] == "audit_exported", audit
    row = next(c for c in report["checks"] if c["name"] == "audit")
    return row, Path(usage["path"]), Path(audit["path"])


async def test_an_upgraded_log_with_no_secret_service_exports_and_heals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fleet: Fleet
) -> None:
    """A 0.5.13 log upgraded with no secret service; then the keyring is started."""
    data = tmp_path / "data"
    v8_log(audit_db_path(data))
    ring = Keyring(monkeypatch)
    daemon = await fleet.start(data)
    row, usage, audit = await _doctor_and_exports(daemon, "jsonl")
    assert row["status"] == "fail"
    assert row["fix"] == (
        "No secret service is running. Start your keyring once and restart TST Desk."
    )
    (call,) = jsonl(usage)
    assert call["cost"] == 0.5 and call["source"] == "audit.db"
    assert call["integrity"].startswith(NOT_VERIFIED)
    head = jsonl(audit)[0]
    assert head["integrity"] == call["integrity"]
    assert head["chain"]["status"] == "unchecked"
    _, usage, _ = await _doctor_and_exports(daemon, "csv")
    with usage.open(newline="") as f:
        header, record = list(csv.reader(f))
    assert header[-1] == "integrity" and record[-1].startswith(NOT_VERIFIED)
    assert not (data / audit_key.KEY_FILE).exists()
    assert not ring.items
    await fleet.stop(daemon)

    ring.gone = False
    daemon = await fleet.start(data)
    row, usage, audit = await _doctor_and_exports(daemon, "jsonl")
    assert row["status"] == "ok", row
    assert [c["integrity"] for c in jsonl(usage)] == [VERIFIED]
    assert jsonl(audit)[0]["integrity"] == VERIFIED
    assert not (data / audit_key.KEY_FILE).exists()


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
        export_csv(store, tmp_path / "marked.csv")  # never refuses (0.5.14)
        assert all_marked(tmp_path / "marked.csv")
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
        export_jsonl(store, tmp_path / "marked.jsonl")  # never refuses (0.5.14)
        assert all_marked(tmp_path / "marked.jsonl")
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


# ── A planted key ────────────────────────────────────────────────────────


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


def test_a_keychain_helper_installed_after_the_folder_key_signed_still_exports_usage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The manager (0.5.14): the usage export never refuses; the rows are marked, Doctor says why.

    No keychain helper at first: audit.key signs the log (rule D allows it).
    Then a keychain helper answers: those rows no longer verify (as on main),
    yet the usage export a 0.5.13 user always had still writes every row.
    """
    db = audit_db_path(tmp_path)
    store = AuditStore(db)  # the conftest's keychain is unavailable: no helper
    try:
        store.record_session_attach("s1", "/ws", 1.0)
        store.append_model_call("s1", None, "brain", "m", 1, 0, 1, 0.5)
        assert store.verify_chain().key_source == "file"
    finally:
        store.close()
    FakeKeychain(monkeypatch)  # a keychain helper is installed, and answers
    store = AuditStore(db)
    try:
        store.append_model_call("s1", None, "brain", "m", 1, 0, 1, 0.25)
        row = audit_doctor_row(store.verify_chain())
        export_jsonl(store, tmp_path / "usage.jsonl")
    finally:
        store.close()
    records = jsonl(tmp_path / "usage.jsonl")
    assert len(records) == 2
    assert all(str(r["integrity"]).startswith("integrity: not verified") for r in records)
    assert row.status == "fail"


@pytest.mark.parametrize("fmt", ["jsonl", "csv"])
def test_the_audit_export_never_refuses_it_exports_every_row_and_names_the_break(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fmt: str
) -> None:
    """The manager (0.5.14): the audit export stays as TD-5421 made it; the rows are the evidence.

    Same late-helper case: the log no longer verifies, yet every row is
    written and the header (JSONL) or chain columns (CSV) name the break.
    """
    db = audit_db_path(tmp_path)
    store = AuditStore(db)
    try:
        store.record_session_attach("s1", "/ws", 1.0)
        store.append_model_call("s1", None, "brain", "m", 1, 0, 1, 0.5)
    finally:
        store.close()
    FakeKeychain(monkeypatch)
    store = AuditStore(db)
    store.append_model_call("s1", None, "brain", "m", 1, 0, 1, 0.25)

    async def read(fn: Callable[[AuditStore], Any]) -> Any:
        return fn(store)

    try:
        reply = json.loads(
            asyncio.run(
                export_audit(ExportAudit(format=fmt, filters=AuditFilters()), read, tmp_path, False)
            )
        )
    finally:
        store.close()
    assert reply["type"] == "audit_exported", reply
    assert reply["chain"]["status"] != "ok", reply["chain"]
    path = Path(reply["path"])
    if fmt == "jsonl":
        head, *rows = jsonl(path)
        assert head["chain"]["status"] == reply["chain"]["status"]
        assert not str(head["integrity"]).startswith(VERIFIED)
    else:
        with path.open(newline="") as f:
            lines = list(csv.reader(f))
        rows = lines[3:]  # chain columns, chain values, row columns
        assert lines[1][0] == reply["chain"]["status"]
        assert not lines[1][-1].startswith(VERIFIED)
    assert len(rows) == reply["rows"] == 2  # both model calls, the signed and the later one


def test_a_failed_check_marks_a_kept_files_records_without_calling_them_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review rounds 2 and 3: every record is marked, and none is called changed.

    The break may lie in a kept or set-aside file (Doctor names where), so a
    kept file's records carry the failure too, plus that they were not checked.
    """
    import shutil

    from tstd.audit_integrity import CHECK_FAILED, NOT_VERIFIED

    db = audit_db_path(tmp_path)
    first = AuditStore(db)
    first.record_session_attach("s0", "/ws", 1.0)
    first.append_model_call("s0", None, "brain", "m", 1, 0, 1, 0.1)
    first.close()
    kept = db.with_name("audit.db.newer-1")
    shutil.move(db, kept)
    store = AuditStore(db)  # no keychain helper: audit.key signs
    try:
        store.record_session_attach("s1", "/ws", 1.0)
        store.append_model_call("s1", None, "brain", "m", 1, 0, 1, 0.5)
    finally:
        store.close()
    FakeKeychain(monkeypatch)  # a helper answers now: audit.db fails its check
    store = AuditStore(db)
    try:
        export_jsonl(store, tmp_path / "usage.jsonl")
    finally:
        store.close()
    records = jsonl(tmp_path / "usage.jsonl")
    by_source = {str(r["source"]): str(r["integrity"]) for r in records}
    assert by_source["audit.db"] == CHECK_FAILED
    assert by_source[kept.name].startswith(CHECK_FAILED)
    assert by_source[kept.name].startswith(NOT_VERIFIED)
    assert f"the rows read from {kept.name} are not chain-checked" in by_source[kept.name]
    assert "changed" not in by_source[kept.name]
