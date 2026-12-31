"""Tests for the OS keychain abstraction.

Uses a mock backend so tests are deterministic and offline.
"""

from __future__ import annotations

import asyncio
import sys
from typing import Any

import pytest

import tstd.keychain as kc_mod
import tstd.keychain_macos as keychain_macos  # must import off-macOS
import tstd.keychain_windows as keychain_windows  # must import off-Windows
import tstd.logging as tstd_logging
from tstd.keychain import (
    DISCORD_WEBHOOK_ACCOUNT,
    NTFY_TOPIC_ACCOUNT,
    SLACK_WEBHOOK_ACCOUNT,
    SMTP_PASSWORD_ACCOUNT,
    TELEGRAM_BOT_ACCOUNT,
    KeychainBackend,
    KeychainError,
    KeychainLockedError,
    MacOSKeychain,
    _classify_cli_failure,
    api_key_is_stored,
    delete_api_key,
    get_api_key,
    get_discord_webhook_url,
    get_ntfy_topic_url,
    get_slack_webhook_url,
    get_smtp_password,
    get_telegram_bot_url,
    has_keychain_backend,
    store_api_key,
    store_discord_webhook_url,
    store_ntfy_topic_url,
    store_slack_webhook_url,
    store_smtp_password,
    store_telegram_bot_url,
)
from tstd.logging import REDACTED, redact_secrets
from tstd.provider import ProviderClient

# ── Mock backend ────────────────────────────────────────────────────────


class MockKeychain(KeychainBackend):
    """In-memory keychain backend for testing."""

    def __init__(self) -> None:
        self._secrets: dict[str, str] = {}

    async def get_secret(self, account: str, service: str = "com.thatsimpletech.tstdesk") -> str:
        key = f"{service}:{account}"
        if key not in self._secrets:
            raise KeychainError("API key not found in keychain.")
        return self._secrets[key]

    async def set_secret(
        self, account: str, secret: str, service: str = "com.thatsimpletech.tstdesk"
    ) -> None:
        key = f"{service}:{account}"
        self._secrets[key] = secret

    async def delete_secret(
        self, account: str, service: str = "com.thatsimpletech.tstdesk"
    ) -> None:
        key = f"{service}:{account}"
        if key not in self._secrets:
            raise KeychainError("Failed to delete keychain secret.")
        del self._secrets[key]


@pytest.fixture(autouse=True)
def _patch_keychain(monkeypatch: pytest.MonkeyPatch) -> MockKeychain:
    """Replace the real keychain backend with a mock for all tests in this module."""
    mock = MockKeychain()
    # Patch the module-level _get_backend function to return our mock
    import tstd.keychain as kc_mod

    monkeypatch.setattr(kc_mod, "_get_backend", lambda: mock)
    return mock


# ── Tests ───────────────────────────────────────────────────────────────


class TestNotifyAccounts:
    async def test_slack_webhook_is_tst_slack_webhook(self) -> None:
        assert SLACK_WEBHOOK_ACCOUNT == "tst-slack-webhook"
        await store_slack_webhook_url("https://hooks.slack.com/services/x")
        assert await get_slack_webhook_url() == "https://hooks.slack.com/services/x"

    async def test_ntfy_topic_is_tst_ntfy_topic(self) -> None:
        assert NTFY_TOPIC_ACCOUNT == "tst-ntfy-topic"
        await store_ntfy_topic_url("https://ntfy.sh/desk")
        assert await get_ntfy_topic_url() == "https://ntfy.sh/desk"


class TestExtraNotifyAccounts:
    async def test_discord_webhook_is_tst_discord_webhook(self) -> None:
        assert DISCORD_WEBHOOK_ACCOUNT == "tst-discord-webhook"
        await store_discord_webhook_url("https://discord.com/api/webhooks/x")
        assert await get_discord_webhook_url() == "https://discord.com/api/webhooks/x"

    async def test_telegram_bot_is_tst_telegram_bot(self) -> None:
        assert TELEGRAM_BOT_ACCOUNT == "tst-telegram-bot"
        await store_telegram_bot_url("https://api.telegram.org/botx/sendMessage?chat_id=1")
        assert await get_telegram_bot_url() == "https://api.telegram.org/botx/sendMessage?chat_id=1"

    async def test_smtp_password_is_tst_smtp_password(self) -> None:
        assert SMTP_PASSWORD_ACCOUNT == "tst-smtp-password"
        await store_smtp_password("desk-secret")
        assert await get_smtp_password() == "desk-secret"

    async def test_smtp_password_rejects_a_newline(self) -> None:
        with pytest.raises(KeychainError, match="newline"):
            await store_smtp_password("desk\nsecret")


class TestKeychainCRUD:
    """Test basic create, read, update, delete operations."""

    @pytest.mark.parametrize("how", ["stored", "read"])
    async def test_a_key_of_any_shape_is_hidden_from_then_on(
        self, how: str, monkeypatch: pytest.MonkeyPatch, _patch_keychain: MockKeychain
    ) -> None:
        # TD-5568: a host of one's own gives keys no pattern knows, and the
        # chat showed one the model said.
        monkeypatch.setattr(tstd_logging, "_KNOWN_SECRETS", ())
        key = "Quiet.Harbor.71.Lantern"
        said = f"The key is {key}, as saved."
        assert redact_secrets(said) == said
        if how == "stored":
            await store_api_key(key, "own-server")
        else:
            await _patch_keychain.set_secret("tst-own-server", key)
            assert await get_api_key("own-server") == key
        assert redact_secrets(said) == f"The key is {REDACTED}, as saved."

    async def test_store_and_read(self) -> None:
        await store_api_key("sk-test-key-12345")
        key = await get_api_key()
        assert key == "sk-test-key-12345"

    async def test_store_multiple_providers(self) -> None:
        await store_api_key("sk-openrouter-key", provider_name="openrouter")
        await store_api_key("sk-openai-key", provider_name="openai")

        assert await get_api_key("openrouter") == "sk-openrouter-key"
        assert await get_api_key("openai") == "sk-openai-key"

    async def test_delete(self) -> None:
        await store_api_key("sk-to-delete")
        await delete_api_key()

        with pytest.raises(KeychainError, match="not found"):
            await get_api_key()

    async def test_delete_nonexistent_raises(self) -> None:
        with pytest.raises(KeychainError, match="Failed to delete"):
            await delete_api_key("nonexistent")

    async def test_read_nonexistent_raises(self) -> None:
        with pytest.raises(KeychainError, match="not found"):
            await get_api_key("unknown-provider")

    async def test_overwrite(self) -> None:
        """Storing a key that already exists should overwrite."""
        await store_api_key("sk-old-key")
        await store_api_key("sk-new-key")
        assert await get_api_key() == "sk-new-key"

    async def test_presence_follows_the_stored_item(self) -> None:
        assert await api_key_is_stored() is False
        await store_api_key("sk-test-key-12345")
        assert await api_key_is_stored() is True

    async def test_a_locked_store_is_not_an_empty_one(
        self, _patch_keychain: MockKeychain, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def locked(*_: object) -> str:
            raise KeychainLockedError("locked")

        monkeypatch.setattr(_patch_keychain, "get_secret", locked)
        with pytest.raises(KeychainLockedError):
            await api_key_is_stored()

    async def test_printable_ascii_round_trips(self) -> None:
        secret = "k" * 48
        await store_api_key("tick`tick $")
        assert await get_api_key() == "tick`tick $"
        await store_api_key(secret)
        assert await get_api_key() == secret

    @pytest.mark.parametrize(
        "secret",
        ["a€b-sentinel", "héllo-sentinel", "密钥", "a\rb-sentinel", "\x7f-sentinel"],
    )
    async def test_non_ascii_is_refused_before_store(
        self, secret: str, _patch_keychain: MockKeychain
    ) -> None:
        with pytest.raises(KeychainError, match="printable ASCII") as exc:
            await store_api_key(secret)
        # TD-5507: which character, by place, and never the key itself.
        place = next(n for n, ch in enumerate(secret, start=1) if not " " <= ch <= "~")
        assert f"position {place} " in str(exc.value)
        assert secret not in str(exc.value)
        assert _patch_keychain._secrets == {}

    @pytest.mark.parametrize("secret", ["", " ", "   ", "\t", " \t "])
    async def test_blank_is_refused_before_store(
        self, secret: str, _patch_keychain: MockKeychain
    ) -> None:
        with pytest.raises(KeychainError) as exc:
            await store_api_key(secret)
        assert str(exc.value) == "API key is empty"
        assert _patch_keychain._secrets == {}

    async def test_newline_is_refused_before_store(self, _patch_keychain: MockKeychain) -> None:
        with pytest.raises(KeychainError, match="newline or NUL") as exc:
            await store_api_key("line\nsecret-sentinel")
        assert "secret-sentinel" not in str(exc.value)
        assert _patch_keychain._secrets == {}

    async def test_empty_stored_value_is_missing(self, _patch_keychain: MockKeychain) -> None:
        _patch_keychain._secrets["com.thatsimpletech.tstdesk:tst-openrouter"] = ""
        with pytest.raises(KeychainError, match="is empty") as exc:
            await get_api_key()
        assert str(exc.value) == (
            "the stored API key for 'openrouter' is empty — re-save it in Settings → API keys"
        )

    async def test_whitespace_stored_value_is_missing(self, _patch_keychain: MockKeychain) -> None:
        _patch_keychain._secrets["com.thatsimpletech.tstdesk:tst-openai"] = " \t "
        with pytest.raises(KeychainError, match="is empty") as exc:
            await get_api_key("openai")
        assert str(exc.value) == (
            "the stored API key for 'openai' is empty — re-save it in Settings → API keys"
        )
        assert "\t" not in str(exc.value)


class TestKeychainDetection:
    """Test backend detection."""

    def test_has_backend(self) -> None:
        """On macOS/Linux, a backend should be detectable."""
        # This test runs with the mock installed by autouse; the real
        # has_keychain_backend checks the real platform.
        # We just check the function exists and returns bool.
        result = has_keychain_backend()
        assert isinstance(result, bool)

    async def test_mock_is_used(self, _patch_keychain: MockKeychain) -> None:
        """Verify the mock backend is actually in use."""
        await store_api_key("sk-mock-works")
        assert (
            _patch_keychain._secrets["com.thatsimpletech.tstdesk:tst-openrouter"] == "sk-mock-works"
        )


class TestProviderKeychainIntegration:
    """Test that ProviderClient can load keys from the keychain."""

    async def test_from_keychain(self, _patch_keychain: MockKeychain) -> None:
        """ProviderClient.from_keychain() should load the key from the keychain."""
        await store_api_key("sk-keychain-key")
        client = await ProviderClient.from_keychain(
            base_url="http://test.local/v1",
        )
        assert client.api_key == "sk-keychain-key"
        assert client.base_url == "http://test.local/v1"
        await client.close()

    async def test_from_keychain_custom_provider(self, _patch_keychain: MockKeychain) -> None:
        """from_keychain with a custom provider name."""
        await store_api_key("sk-custom-provider", provider_name="openai")
        client = await ProviderClient.from_keychain(
            base_url="http://test.local/v1",
            provider_name="openai",
        )
        assert client.api_key == "sk-custom-provider"
        await client.close()

    async def test_from_keychain_missing_key(self, _patch_keychain: MockKeychain) -> None:
        """from_keychain should raise KeychainError when no key is stored."""
        with pytest.raises(KeychainError, match="not found"):
            await ProviderClient.from_keychain(base_url="http://test.local/v1")

    async def test_empty_stored_key_does_not_build_a_client(
        self, _patch_keychain: MockKeychain
    ) -> None:
        """An empty item must not become ``Authorization: Bearer ``."""
        _patch_keychain._secrets["com.thatsimpletech.tstdesk:tst-openrouter"] = "   "
        with pytest.raises(KeychainError, match="is empty"):
            await ProviderClient.from_keychain(base_url="http://test.local/v1")


class TestWindowsBackend:
    """Windows Credential Manager backend (TD-1102), ctypes seam mocked.

    Importing tstd.keychain_windows at module load (above) is itself the
    assertion that the module imports cleanly off Windows.
    """

    async def test_get_decodes_utf16_blob(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            keychain_windows, "_cred_read", lambda target: "sekret".encode("utf-16-le")
        )
        backend = keychain_windows.WindowsCredentialManager()
        assert await backend.get_secret("tst-openrouter") == "sekret"

    async def test_get_strips_a_trailing_terminator(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Credentials written by other tools may carry a NUL terminator.
        monkeypatch.setattr(
            keychain_windows,
            "_cred_read",
            lambda target: "sekret\x00".encode("utf-16-le"),
        )
        backend = keychain_windows.WindowsCredentialManager()
        assert await backend.get_secret("tst-openrouter") == "sekret"

    async def test_get_not_found_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def _raise(target: str) -> bytes:
            raise KeychainError("API key not found in Windows Credential Manager")

        monkeypatch.setattr(keychain_windows, "_cred_read", _raise)
        backend = keychain_windows.WindowsCredentialManager()
        with pytest.raises(KeychainError, match="not found"):
            await backend.get_secret("tst-openrouter")

    async def test_store_encodes_utf16_under_service_target(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        captured: dict[str, object] = {}

        def _write(target: str, blob: bytes, username: str) -> None:
            captured.update(target=target, blob=blob, username=username)

        monkeypatch.setattr(keychain_windows, "_cred_write", _write)
        backend = keychain_windows.WindowsCredentialManager()
        await backend.set_secret("tst-openrouter", "sekret")
        assert captured["target"] == "com.thatsimpletech.tstdesk:tst-openrouter"
        assert captured["blob"] == "sekret".encode("utf-16-le")
        assert captured["username"] == "tst-openrouter"

    async def test_delete_targets_service_account(self, monkeypatch: pytest.MonkeyPatch) -> None:
        captured: list[str] = []
        monkeypatch.setattr(keychain_windows, "_cred_delete", captured.append)
        backend = keychain_windows.WindowsCredentialManager()
        await backend.delete_secret("tst-openrouter")
        assert captured == ["com.thatsimpletech.tstdesk:tst-openrouter"]


class TestBackendDispatch:
    """_detect_backend picks the platform backend (TD-1102 adds win32)."""

    def test_win32_dispatches_to_credential_manager(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(sys, "platform", "win32")
        backend = kc_mod._detect_backend()
        assert isinstance(backend, keychain_windows.WindowsCredentialManager)

    def test_darwin_dispatches_to_macos(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(sys, "platform", "darwin")
        assert isinstance(kc_mod._detect_backend(), kc_mod.MacOSKeychain)

    def test_linux_dispatches_to_secret_service(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(sys, "platform", "linux")
        assert isinstance(kc_mod._detect_backend(), kc_mod.LinuxSecretService)

    def test_unknown_platform_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(sys, "platform", "plan9")
        with pytest.raises(KeychainError, match="Unsupported platform"):
            kc_mod._detect_backend()


class TestLockedClassification:
    """TD-1105: locked/drifted keychain stderr maps to KeychainLockedError
    with unlock guidance instead of raw CLI output."""

    @pytest.mark.parametrize(
        "stderr",
        [
            # The observed AD-drift failure (2026-08-14).
            "security: SecKeychainItemCreateFromContent: "
            "The user name or passphrase you entered is not correct.",
            "security: SecItemAdd: User interaction is not allowed.",
            "secret-tool: Cannot create an item in a locked collection",
        ],
    )
    def test_locked_markers_classify(self, stderr: str) -> None:
        err = _classify_cli_failure(stderr, "Failed to store keychain secret")
        assert isinstance(err, KeychainLockedError)
        assert "Keychain Access" in str(err)
        assert stderr not in str(err)  # guidance replaces raw stderr

    def test_other_failures_keep_the_raw_stderr(self) -> None:
        err = _classify_cli_failure("weird backend exploded", "Failed to store keychain secret")
        assert type(err) is KeychainError
        assert "weird backend exploded" in str(err)

    async def test_macos_store_raises_locked_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # The add is `security -i`. A locked keychain is CLI stderr on that
        # command, after the in-process delete (faked) and the CLI delete.
        calls = 0

        class _Proc:
            def __init__(self, returncode: int, stderr: bytes) -> None:
                self.returncode = returncode
                self._stderr = stderr

            async def communicate(self, input: bytes | None = None) -> tuple[bytes, bytes]:
                return b"", self._stderr

        async def _fake_exec(*_args: Any, **_kwargs: Any) -> _Proc:
            nonlocal calls
            calls += 1
            if calls == 1:
                return _Proc(0, b"")
            return _Proc(
                1,
                b"security: The user name or passphrase you entered is not correct.",
            )

        monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)
        monkeypatch.setattr(keychain_macos, "_sec_item_delete", lambda *_args: -25300)
        with pytest.raises(KeychainLockedError, match="login keychain is locked"):
            await MacOSKeychain().set_secret("tst-openrouter", "sk-x")


class TestMissingHelper:
    """A clean guest without secret-tool must not crash setup_state."""

    async def test_missing_secret_tool_is_keychain_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def missing(*_args: object, **_kwargs: object) -> object:
            raise FileNotFoundError(2, "No such file or directory", "secret-tool")

        monkeypatch.setattr(asyncio, "create_subprocess_exec", missing)
        with pytest.raises(KeychainError, match="secret-tool"):
            await kc_mod.LinuxSecretService().get_secret("tst-openrouter")


class TestCliTimeout:
    """A hung secret-tool / security prompt is a locked keychain (TD-1105)."""

    async def test_hung_lookup_raises_locked_and_kills_the_cli(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        hung = _HungProc()

        async def fake_exec(*_args: object, **_kwargs: object) -> _HungProc:
            return hung

        monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
        monkeypatch.setattr(kc_mod, "_CLI_TIMEOUT_SECS", 0.05)
        with pytest.raises(KeychainLockedError, match="did not respond"):
            await kc_mod.LinuxSecretService().get_secret("tst-openrouter")
        assert hung.killed


class _HungProc:
    returncode = None

    def __init__(self) -> None:
        self.killed = False

    def kill(self) -> None:
        self.killed = True

    async def communicate(self, input: bytes | None = None) -> tuple[bytes, bytes]:
        await asyncio.sleep(30)
        return b"", b""

    async def wait(self) -> int:
        return 0
