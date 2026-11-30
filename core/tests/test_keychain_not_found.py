"""Every backend tells "no such item" apart from every other failure (TD-5420, review item 3).

Only :class:`KeychainNotFound` lets the audit key be made; a read that merely
failed must never look like a missing item, or the key would be replaced.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

import tstd.keychain as kc_mod
import tstd.keychain_macos as keychain_macos
import tstd.keychain_windows as keychain_windows
from tstd.keychain import (
    KeychainError,
    KeychainLockedError,
    KeychainNotFound,
    KeychainUnavailable,
)


class _Proc:
    def __init__(self, returncode: int, stdout: bytes = b"", stderr: bytes = b"") -> None:
        self.returncode = returncode
        self._out = (stdout, stderr)

    async def communicate(self, input: bytes | None = None) -> tuple[bytes, bytes]:
        return self._out

    async def wait(self) -> int:
        return self.returncode

    def kill(self) -> None:
        return None


def _answer(monkeypatch: pytest.MonkeyPatch, proc: _Proc) -> None:
    async def fake_exec(*_args: object, **_kwargs: object) -> _Proc:
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)


# ── Linux: secret-tool ─────────────────────────────────────────────────


async def test_linux_no_match_is_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    # secret-tool exits 1 and prints nothing when no item matches.
    _answer(monkeypatch, _Proc(1))
    with pytest.raises(KeychainNotFound):
        await kc_mod.LinuxSecretService().get_secret("audit-integrity-key-0")


@pytest.mark.parametrize(
    "stderr",
    [
        b"secret-tool: Cannot autolaunch D-Bus without X11 $DISPLAY",
        b"secret-tool: Timeout was reached",
    ],
)
async def test_linux_other_failures_are_not_not_found(
    monkeypatch: pytest.MonkeyPatch, stderr: bytes
) -> None:
    _answer(monkeypatch, _Proc(1, stderr=stderr))
    with pytest.raises(KeychainError) as exc:
        await kc_mod.LinuxSecretService().get_secret("audit-integrity-key-0")
    assert not isinstance(exc.value, KeychainNotFound)


async def test_linux_locked_is_locked(monkeypatch: pytest.MonkeyPatch) -> None:
    _answer(monkeypatch, _Proc(1, stderr=b"secret-tool: Cannot read from a locked collection"))
    with pytest.raises(KeychainLockedError):
        await kc_mod.LinuxSecretService().get_secret("audit-integrity-key-0")


async def test_a_missing_helper_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    async def missing(*_args: object, **_kwargs: object) -> object:
        raise FileNotFoundError(2, "No such file or directory", "secret-tool")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", missing)
    with pytest.raises(KeychainUnavailable):
        await kc_mod.LinuxSecretService().get_secret("audit-integrity-key-0")


# ── macOS: security ────────────────────────────────────────────────────


async def test_macos_missing_item_is_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    _answer(
        monkeypatch,
        _Proc(44, stderr=b"security: The specified item could not be found in the keychain.\n"),
    )
    with pytest.raises(KeychainNotFound):
        await keychain_macos.read_secret("audit-integrity-key-0")


# ── Windows: Credential Manager ────────────────────────────────────────


def _cred_read_failing(monkeypatch: pytest.MonkeyPatch, err: int) -> None:
    adv: Any = SimpleNamespace(CredReadW=lambda *_a: 0, CredFree=lambda *_a: None)
    monkeypatch.setattr(keychain_windows, "_adv", lambda: adv)
    monkeypatch.setattr(keychain_windows, "_winctypes", SimpleNamespace(get_last_error=lambda: err))


def test_windows_not_found_is_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    _cred_read_failing(monkeypatch, keychain_windows._ERROR_NOT_FOUND)
    with pytest.raises(KeychainNotFound):
        keychain_windows._cred_read("com.thatsimpletech.tstdesk:audit-integrity-key-0")


def test_windows_other_errors_are_not_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    _cred_read_failing(monkeypatch, 5)  # ERROR_ACCESS_DENIED
    with pytest.raises(KeychainError) as exc:
        keychain_windows._cred_read("com.thatsimpletech.tstdesk:audit-integrity-key-0")
    assert not isinstance(exc.value, KeychainNotFound)


# ── The audit accounts ─────────────────────────────────────────────────


async def test_audit_values_only_reach_audit_accounts() -> None:
    with pytest.raises(KeychainError, match="not an audit keychain account"):
        await kc_mod.get_audit_secret("tst-openrouter")
    with pytest.raises(KeychainError, match="not an audit keychain account"):
        await kc_mod.store_audit_secret("tst-openrouter", "ab" * 32)
