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
import tstd.keychain_secret_tool as keychain_secret_tool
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


def _runner(
    answers: dict[str, tuple[int, bytes, bytes] | Exception], calls: list[str]
) -> keychain_secret_tool.Runner:
    """A fake ``secret-tool``: one scripted answer per subcommand."""

    async def run(args: tuple[str, ...]) -> tuple[int, bytes, bytes]:
        calls.append(args[0])
        assert args[1:] == ("service", "svc", "account", "audit-integrity-key-0")
        answer = answers[args[0]]
        if isinstance(answer, Exception):
            raise answer
        return answer

    return run


async def test_linux_no_match_is_not_found_once_a_search_confirms_it() -> None:
    # secret-tool exits 1 and prints nothing when no item matches.
    calls: list[str] = []
    run = _runner({"lookup": (1, b"", b""), "search": (0, b"", b"")}, calls)
    with pytest.raises(KeychainNotFound):
        await keychain_secret_tool.lookup("svc", "audit-integrity-key-0", run)
    assert calls == ["lookup", "search"]


@pytest.mark.parametrize(
    "search",
    [
        # The item is there, behind a dismissed unlock prompt.
        (0, b"[/org/freedesktop/secrets/collection/login/7]\nlabel = TST Desk\n", b""),
        (1, b"", b"secret-tool: Cannot autolaunch D-Bus without X11 $DISPLAY"),
        (1, b"", b""),
        KeychainLockedError("timed out"),
        KeychainError("spawn failed"),
    ],
)
async def test_linux_a_silent_miss_that_a_search_does_not_confirm_is_locked(
    search: tuple[int, bytes, bytes] | Exception,
) -> None:
    """Review round 3, item 9: a dismissed unlock prompt also exits 1 silently."""
    run = _runner({"lookup": (1, b"", b""), "search": search}, [])
    with pytest.raises(KeychainLockedError):
        await keychain_secret_tool.lookup("svc", "audit-integrity-key-0", run)


async def test_linux_a_found_item_needs_no_search() -> None:
    calls: list[str] = []
    run = _runner({"lookup": (0, b"ab" * 32 + b"\n", b"")}, calls)
    assert await keychain_secret_tool.lookup("svc", "audit-integrity-key-0", run) == "ab" * 32
    assert calls == ["lookup"]


async def test_linux_backend_confirms_through_secret_tool_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[object, ...]] = []

    async def fake_exec(*args: object, **_kwargs: object) -> _Proc:
        seen.append(args)
        return _Proc(1) if args[1] == "lookup" else _Proc(0)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    with pytest.raises(KeychainNotFound):
        await kc_mod.LinuxSecretService().get_secret("audit-integrity-key-0")
    assert [a[:2] for a in seen] == [("secret-tool", "lookup"), ("secret-tool", "search")]
    assert seen[1][2:] == (
        "service",
        "com.thatsimpletech.tstdesk",
        "account",
        "audit-integrity-key-0",
    )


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


@pytest.mark.parametrize(
    "stderr",
    [
        b"secret-tool: The name org.freedesktop.secrets was not provided by any .service files",
        b"secret-tool: Cannot autolaunch D-Bus without X11 $DISPLAY",
    ],
)
async def test_linux_no_secret_service_is_no_keychain(
    stderr: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The 0.5.14 packaged check: a computer with no keyring read as an unknown answer.

    Then an upgraded audit log was never chained, and Doctor and the export
    failed for good. There is no keychain to ask: the data folder decides.
    """
    run = _runner({"lookup": (1, b"", stderr)}, [])
    with pytest.raises(KeychainUnavailable):
        await keychain_secret_tool.lookup("svc", "audit-integrity-key-0", run)

    from tstd import audit_key

    async def unavailable(_account: str) -> str:
        return await keychain_secret_tool.lookup("svc", "audit-integrity-key-0", run)

    monkeypatch.setattr("tstd.keychain.get_audit_secret", unavailable)
    assert audit_key.keychain_get("audit-integrity-key-0")[0] == "unavailable"
