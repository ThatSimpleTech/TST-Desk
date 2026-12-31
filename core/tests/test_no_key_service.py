"""A computer whose key service does not answer, or answers late (TD-5581)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from tests.test_audit_chain_anchor import _v8_log
from tstd import keychain, keychain_macos
from tstd.audit import AuditStore
from tstd.audit_doctor import audit_doctor_row
from tstd.keychain import (
    KeychainError,
    KeychainLockedError,
    KeychainUnavailable,
    LinuxSecretService,
)

NO_SERVICE = [
    "secret-tool: Cannot autolaunch D-Bus without X11 $DISPLAY",
    "secret-tool: Cannot spawn a message bus without a machine-id: Unable to load /etc/machine-id",
    "secret-tool: Could not connect: No such file or directory",
    "secret-tool: The name org.freedesktop.secrets was not provided by any .service files",
]


class _Proc:
    """A helper that says *stderr* after *takes* seconds."""

    def __init__(self, code: int, stderr: str = "", takes: float = 0.0) -> None:
        self.returncode: int | None = code
        self._stderr, self._takes = stderr.encode(), takes

    def kill(self) -> None: ...

    async def wait(self) -> int:
        return 0

    async def communicate(self, input: bytes | None = None) -> tuple[bytes, bytes]:
        await asyncio.sleep(self._takes)
        return b"", self._stderr


def _helper(monkeypatch: pytest.MonkeyPatch, proc: _Proc) -> None:
    async def spawn(*_args: Any, **_kwargs: Any) -> _Proc:
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)


def _open(db: Path) -> tuple[str, str, bool]:
    store = AuditStore(db)
    try:
        store.append_session("s9", "/ws", 3000.0)
        report = store.verify_chain()
        row = audit_doctor_row(report)
        return row.status, row.detail, report.ok
    finally:
        store.close()


@pytest.mark.parametrize("said", NO_SERVICE)
@pytest.mark.parametrize("updated", [False, True], ids=["new", "after-an-update"])
def test_the_audit_log_goes_on_with_its_own_key_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, said: str, updated: bool
) -> None:
    """The health check failed, and after an update the usage export was refused."""
    linux = LinuxSecretService()
    _helper(monkeypatch, _Proc(1, said))
    monkeypatch.setattr("tstd.keychain.get_audit_secret", lambda a: linux.get_secret(a))
    monkeypatch.setattr("tstd.keychain.store_audit_secret", lambda a, v: linux.set_secret(a, v))
    db = tmp_path / "audit.db"
    if updated:
        _v8_log(db)
    for _ in range(2):  # the first start, and one after it
        status, detail, ok = _open(db)
        assert (status, ok) == ("warn", True), detail
        assert "integrity key not in the OS keychain: it is in audit.key" in detail
    assert (tmp_path / "audit.key").stat().st_mode & 0o777 == 0o600


async def test_a_locked_or_failing_key_service_is_not_none(monkeypatch: pytest.MonkeyPatch) -> None:
    for said in ("Cannot read from a locked collection", "Timeout was reached", "Unknown error"):
        _helper(monkeypatch, _Proc(1, f"secret-tool: {said}"))
        with pytest.raises(KeychainError) as exc:
            await LinuxSecretService().get_secret("a")
        assert not isinstance(exc.value, KeychainUnavailable), said


async def test_saving_a_key_waits_longer_than_reading_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(keychain, "_CLI_TIMEOUT_SECS", 0.05)
    monkeypatch.setattr(keychain_macos, "_delete_in_process", lambda *_a: asyncio.sleep(0))
    monkeypatch.setattr(keychain_macos, "_cli_delete_missing_ok", lambda *_a: asyncio.sleep(0))
    _helper(monkeypatch, _Proc(0, takes=0.3))
    await LinuxSecretService().set_secret("a", "sk-not-a-real-key")
    await keychain.MacOSKeychain().set_secret("a", "sk-not-a-real-key")
    with pytest.raises(KeychainLockedError):
        await LinuxSecretService().get_secret("a")
    assert keychain._WRITE_TIMEOUT_SECS == 20.0


def test_the_health_check_says_what_it_proved(tmp_path: Path) -> None:
    """A log whose newest rows are gone still passes: it said "Audit log intact"."""
    import sqlite3

    db = tmp_path / "audit.db"
    _open(db)
    with sqlite3.connect(db) as conn:
        conn.execute("DELETE FROM sessions WHERE rowid = (SELECT MAX(rowid) FROM sessions)")
    store = AuditStore(db)
    try:
        detail = audit_doctor_row(store.verify_chain()).detail
    finally:
        store.close()
    assert "intact" not in detail
    assert "No audit row before the newest was changed or removed" in detail
    assert "Newest rows that were deleted, or a deleted log, would not show here" in detail
