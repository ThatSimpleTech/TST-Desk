"""OS keychain abstraction for secure credential storage.

API keys live in the OS keychain, never in config files or environment variables
(prime directive §2.2). This module provides a platform-agnostic interface for
reading and writing secrets.

Supported platforms:
- macOS: `security` CLI. Writes go through `security -i` with the add
  command on stdin (keychain_macos, TD-4838) so the secret never rides in
  argv and `/usr/bin/security` stays the trusted reader
- Linux: `secret-tool` CLI (libsecret); the secret travels over stdin
- Windows: Credential Manager via ctypes (keychain_windows, TD-1102)

The service name is always ``com.thatsimpletech.tstdesk``.
"""

from __future__ import annotations

import asyncio
import re
import sys
from abc import ABC, abstractmethod
from typing import ClassVar

from .logging import register_secret_value
from .proc_lifecycle import finish_subprocess


class KeychainError(Exception):
    """Raised when a keychain operation fails."""

    #: The ``error_code`` of a turn this ended. On the class, so every path
    #: that reads a key names the same reason (TD-5536).
    turn_code: ClassVar[str] = "missing_api_key"


class KeychainValueError(KeychainError):
    """The value typed cannot be kept; the keychain was not asked (TD-5537)."""


class KeychainNotFound(KeychainError):
    """The keychain answered, and holds no item under that account (TD-5420).

    Raised by every backend's ``get_secret`` for a missing item, and only
    for that: any other failure is a plain :class:`KeychainError`, so a
    caller that mints a value on "not found" never mints over one it merely
    could not read.
    """


class KeychainUnavailable(KeychainError):
    """No keychain can be used on this computer: no backend, or its helper is missing."""


class KeychainLockedError(KeychainError):
    """The login keychain is locked or its password drifted (TD-1105).

    A macOS password change (notably on AD-bound Macs) leaves the login
    keychain on the old password: every ``security`` call fails with
    "user name or passphrase not correct" until it is re-keyed.  A locked
    Secret Service collection is the Linux equivalent.  The daemon maps
    this to the ``keychain_locked`` error code so the UI can show unlock
    guidance instead of raw CLI stderr.
    """

    turn_code: ClassVar[str] = "keychain_locked"


# stderr substrings that mean "keychain is locked / password drifted",
# matched case-insensitively.
_LOCKED_MARKERS = (
    "user name or passphrase",
    "interaction is not allowed",  # errSecInteractionNotAllowed — unlock UI barred
    "interaction not allowed",
    "is locked",
    "locked collection",
)

# What secret-tool prints where no key service answers at all: a server, a
# minimal desktop. As good as no helper, so the audit log keeps its own key
# file instead of going on unsigned (TD-5581).
_NO_SERVICE_MARKERS = (
    "cannot autolaunch d-bus",
    "cannot spawn a message bus",
    "could not connect:",
    "not provided by any .service",
)

_LOCKED_GUIDANCE = (
    "The login keychain is locked — most often a macOS password change left "
    "the keychain on the old password. Open Keychain Access, unlock the login "
    "keychain (or update its password to the current login password), then retry."
)

# Bound so a locked Secret Service / security prompt cannot stall the
# daemon (or the suite) forever. Unlock-and-retry is the TD-1105 path.
_CLI_TIMEOUT_SECS = 5.0
# Saving a key: a person waits for it, and a very busy computer took more than
# five seconds and then said "not stored" of a key it did store (TD-5581).
_WRITE_TIMEOUT_SECS = 20.0
_TIMEOUT_GUIDANCE = (
    "The login keychain did not respond in time. It is probably locked "
    "or waiting on an unlock prompt. Unlock it (Keychain Access on "
    "macOS, the login keyring on Linux) and retry."
)


async def _await_cli(
    proc: asyncio.subprocess.Process,
    stdin: bytes | None = None,
    writing: bool = False,
) -> tuple[bytes, bytes]:
    """``communicate`` with a deadline; a hung CLI is a locked keychain."""
    limit = _WRITE_TIMEOUT_SECS if writing else _CLI_TIMEOUT_SECS
    try:
        # The post-kill wait stays at one second: a CLI that ignores
        # SIGKILL is already a locked keychain, and the suite's hung-CLI
        # stand-in must not pick up the longer default grace.
        return await finish_subprocess(proc, timeout=limit, stdin=stdin, reap_timeout=1.0)
    except TimeoutError:
        raise KeychainLockedError(_TIMEOUT_GUIDANCE) from None


async def _spawn_cli(*args: str, stdin: bool = False) -> asyncio.subprocess.Process:
    """Start a keychain helper. A missing binary is a KeychainError, not a crash.

    ``setup_state`` probes every named credential. On a clean Linux guest
    ``secret-tool`` is often absent; FileNotFoundError used to kill the
    WebSocket handler and leave the window on Connecting….
    """
    try:
        if stdin:
            return await asyncio.create_subprocess_exec(
                *args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                stdin=asyncio.subprocess.PIPE,
            )
        return await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        name = args[0] if args else "keychain helper"
        if name == "secret-tool":
            hint = "Install libsecret-tools and retry."
        elif name == "security":
            hint = "The macOS security CLI was not found."
        else:
            hint = f"{name} was not found."
        raise KeychainUnavailable(f"Keychain helper {name!r} is not installed. {hint}") from exc


def _classify_cli_failure(stderr_text: str, fallback: str) -> KeychainError:
    """Map keychain-CLI stderr to the right error type.

    Locked/drifted keychains get KeychainLockedError with unlock guidance;
    anything else keeps the raw stderr in a plain KeychainError.
    """
    low = stderr_text.lower()
    if any(marker in low for marker in _LOCKED_MARKERS):
        return KeychainLockedError(_LOCKED_GUIDANCE)
    if any(marker in low for marker in _NO_SERVICE_MARKERS):
        return KeychainUnavailable(f"{fallback}: {stderr_text}")
    return KeychainError(f"{fallback}: {stderr_text}")


class KeychainBackend(ABC):
    """Platform-specific keychain backend."""

    @abstractmethod
    async def get_secret(self, account: str, service: str = "com.thatsimpletech.tstdesk") -> str:
        """Retrieve a secret from the keychain.

        Raises:
            KeychainNotFound: If no item exists under that account.
            KeychainError: If retrieval fails for any other reason.
        """
        ...

    @abstractmethod
    async def set_secret(
        self, account: str, secret: str, service: str = "com.thatsimpletech.tstdesk"
    ) -> None:
        """Store a secret in the keychain.

        Raises:
            KeychainError: If storage fails.
        """
        ...

    @abstractmethod
    async def delete_secret(
        self, account: str, service: str = "com.thatsimpletech.tstdesk"
    ) -> None:
        """Delete a secret from the keychain.

        Raises:
            KeychainError: If the secret is not found or deletion fails.
        """
        ...

    async def has_secret(self, account: str, service: str = "com.thatsimpletech.tstdesk") -> bool:
        """Whether an item exists. The default reads the secret (Linux/Windows).

        macOS overrides this with an attributes-only lookup so presence never
        reads the password or raises an ACL prompt (TD-4838).
        """
        try:
            await self.get_secret(account, service)
        except KeychainLockedError:
            raise  # as on macOS: it cannot be looked for, which is not "none" (TD-5582)
        except KeychainError:
            return False
        return True


class MacOSKeychain(KeychainBackend):
    """macOS keychain via the `security` CLI, with trust `security` can read."""

    async def get_secret(self, account: str, service: str = "com.thatsimpletech.tstdesk") -> str:
        from . import keychain_macos

        return await keychain_macos.read_secret(account, service)

    async def set_secret(
        self, account: str, secret: str, service: str = "com.thatsimpletech.tstdesk"
    ) -> None:
        from . import keychain_macos

        await keychain_macos.write_secret(account, secret, service)

    async def has_secret(self, account: str, service: str = "com.thatsimpletech.tstdesk") -> bool:
        from . import keychain_macos

        return await keychain_macos.secret_exists(account, service)

    async def delete_secret(
        self, account: str, service: str = "com.thatsimpletech.tstdesk"
    ) -> None:
        proc = await _spawn_cli(
            "security",
            "delete-generic-password",
            "-a",
            account,
            "-s",
            service,
        )
        _, stderr = await _await_cli(proc)
        if proc.returncode != 0:
            raise _classify_cli_failure(stderr.decode().strip(), "Failed to delete keychain secret")


class LinuxSecretService(KeychainBackend):
    """Linux keychain via `secret-tool` (libsecret)."""

    async def get_secret(self, account: str, service: str = "com.thatsimpletech.tstdesk") -> str:
        # A silent miss is confirmed before it counts as not found (TD-5420).
        from . import keychain_secret_tool

        return await keychain_secret_tool.lookup(service, account)

    async def set_secret(
        self, account: str, secret: str, service: str = "com.thatsimpletech.tstdesk"
    ) -> None:
        proc = await _spawn_cli(
            "secret-tool",
            "store",
            "--label",
            f"TST Desk {account}",
            "service",
            service,
            "account",
            account,
            stdin=True,
        )
        _, stderr = await _await_cli(proc, stdin=secret.encode(), writing=True)
        if proc.returncode != 0:
            raise _classify_cli_failure(stderr.decode().strip(), "Failed to store keychain secret")

    async def delete_secret(
        self, account: str, service: str = "com.thatsimpletech.tstdesk"
    ) -> None:
        proc = await _spawn_cli(
            "secret-tool",
            "clear",
            "service",
            service,
            "account",
            account,
        )
        _, stderr = await _await_cli(proc)
        if proc.returncode != 0:
            raise _classify_cli_failure(stderr.decode().strip(), "Failed to delete keychain secret")


def _detect_backend() -> KeychainBackend:
    """Detect the appropriate keychain backend for the current platform."""
    system = sys.platform
    if system == "darwin":
        return MacOSKeychain()

    # On Linux, check if secret-tool is available
    if system in ("linux", "linux2"):
        # Use a simpler check: just try to use secret-tool
        # The actual availability check happens at call time
        return LinuxSecretService()

    if system == "win32":
        # Lazy import: keychain_windows touches ctypes.windll at call time,
        # but keeping the import here too means non-Windows platforms never
        # load the module.
        from .keychain_windows import WindowsCredentialManager

        return WindowsCredentialManager()

    raise KeychainUnavailable(f"Unsupported platform: {system}.")


# Module-level singleton backend
_backend: KeychainBackend | None = None


def _get_backend() -> KeychainBackend:
    global _backend
    if _backend is None:
        _backend = _detect_backend()
    return _backend


# ── Public API ─────────────────────────────────────────────────────────


def _reject_api_key_value(secret: str) -> None:
    """Refuse a value ``security find-generic-password -w`` cannot echo.

    That flag prints any byte outside printable ASCII (0x20-0x7E) as hex.
    A real key can be all hex, so the read path must not decode it. An
    empty or whitespace-only value would leave the provider as
    ``Authorization: Bearer ``. The message names the character's place
    (TD-5507) and never includes the secret, not even that character.
    """
    position = _unprintable_position(secret)
    if position is not None and secret[position - 1] in "\n\x00":
        raise KeychainValueError(
            f"A keychain value cannot contain a newline or NUL (character {position})."
        )
    if not secret.strip():
        raise KeychainValueError("API key is empty")
    if position is not None:
        raise KeychainValueError(
            f"The character at position {position} can't be used. API keys must be "
            "printable ASCII: plain letters, digits and symbols. Copy the key again."
        )


def _unprintable_position(text: str) -> int | None:
    """1-based place of the first character outside printable ASCII, if any."""
    for position, char in enumerate(text, start=1):
        if not " " <= char <= "~":
            return position
    return None


def unsendable_key_position(key: str) -> int | None:
    """1-based place of the first character of *key* no HTTP header takes, if any.

    A key goes out as ``Authorization: Bearer <key>``. httpx raises a codec
    error for a character outside ASCII and, for a trailing space, an error
    whose text quotes the whole header (TD-5507). Callers ask first.
    """
    position = _unprintable_position(key)
    if position is None and key.endswith(" "):
        return len(key.rstrip(" ")) + 1
    return position


def invalid_key_message(position: int) -> str:
    """What a person reads when a key that is already saved cannot be sent."""
    return (
        f"This key isn't valid: the character at position {position} can't be sent to a "
        "server. Copy the key again and save it in Settings → API keys."
    )


def _require_api_key_value(value: str, name: str) -> str:
    """Treat an empty or whitespace-only secret as missing.

    ``name`` is the provider id or the keychain account. It is not the secret.
    """
    if value.strip():
        return value
    raise KeychainError(
        f"the stored API key for '{name}' is empty — re-save it in Settings → API keys"
    )


async def api_key_is_stored(provider_name: str = "openrouter") -> bool:
    """Whether ``tst-{provider_name}`` exists, without reading the secret.

    A full read prompts when the item's ACL trusts only an older ``tstd``
    binary, which made a saved key look missing (TD-4838). Callers that
    need the value still use :func:`get_api_key`.
    """
    backend = _get_backend()
    return await backend.has_secret(f"tst-{provider_name}")


async def secret_is_stored(account: str) -> bool:
    """Whether *account* exists, without reading it (TD-4838)."""
    return await _get_backend().has_secret(account)


async def get_api_key(provider_name: str = "openrouter") -> str:
    """Retrieve an API key from the OS keychain.

    The key is stored with account name ``tst-{provider_name}``
    under the service ``com.thatsimpletech.tstdesk``. Its exact text is
    hidden in chats, logs and the audit trail from then on, whatever its
    shape: a host of one's own gives keys no pattern knows (TD-5568).

    Args:
        provider_name: The provider name (e.g. ``openrouter``, ``openai``).

    Returns:
        The API key string.

    Raises:
        KeychainError: If the key is not found, empty, or retrieval fails.
            An empty or whitespace-only item uses the not-found family so it
            is never returned as a bearer token.
    """
    backend = _get_backend()
    value = _require_api_key_value(await backend.get_secret(f"tst-{provider_name}"), provider_name)
    register_secret_value(value)
    return value


def check_api_key(api_key: str) -> None:
    """Raise what :func:`store_api_key` would for a key it cannot keep.

    For a caller that writes something else first, a catalog row say, and
    must not leave it behind for a key that is then refused (TD-5507).
    """
    _reject_api_key_value(api_key)
    position = unsendable_key_position(api_key)
    if position is not None:
        raise KeychainValueError(
            f"There is a space at the end, at position {position}. Remove it and save again."
        )


async def store_api_key(api_key: str, provider_name: str = "openrouter") -> None:
    """Store an API key in the OS keychain.

    The key is stored with account name ``tst-{provider_name}``
    under the service ``com.thatsimpletech.tstdesk``, and hidden wherever
    it is said, as one that is read is.

    Args:
        api_key: The API key to store.
        provider_name: The provider name (e.g. ``openrouter``, ``openai``).

    Raises:
        KeychainError: If the value is empty, has a character an HTTP header
            cannot carry, or storage fails. The message does not include the secret.
    """
    check_api_key(api_key)
    register_secret_value(api_key)
    backend = _get_backend()
    await backend.set_secret(f"tst-{provider_name}", api_key)


async def delete_api_key(provider_name: str = "openrouter") -> None:
    """Delete an API key from the OS keychain.

    Args:
        provider_name: The provider name (e.g. ``openrouter``, ``openai``).

    Raises:
        KeychainError: If deletion fails.
    """
    backend = _get_backend()
    await backend.delete_secret(f"tst-{provider_name}")


SLACK_WEBHOOK_ACCOUNT = "tst-slack-webhook"


async def get_slack_webhook_url() -> str:
    """Retrieve the Slack incoming-webhook URL from the OS keychain.

    Stored under account ``tst-slack-webhook``. The URL is a secret —
    callers must not write it to config, logs, or the audit database.
    """
    backend = _get_backend()
    return await backend.get_secret(SLACK_WEBHOOK_ACCOUNT)


async def store_slack_webhook_url(url: str) -> None:
    """Store the Slack incoming-webhook URL in the OS keychain."""
    backend = _get_backend()
    await backend.set_secret(SLACK_WEBHOOK_ACCOUNT, url)


async def delete_slack_webhook_url() -> None:
    """Delete the Slack incoming-webhook URL from the OS keychain."""
    backend = _get_backend()
    await backend.delete_secret(SLACK_WEBHOOK_ACCOUNT)


NTFY_TOPIC_ACCOUNT = "tst-ntfy-topic"


async def get_ntfy_topic_url() -> str:
    """Retrieve the ntfy topic URL from the OS keychain.

    Stored under account ``tst-ntfy-topic``. The URL is a secret —
    callers must not write it to config, logs, or the audit database.
    """
    backend = _get_backend()
    return await backend.get_secret(NTFY_TOPIC_ACCOUNT)


async def store_ntfy_topic_url(url: str) -> None:
    """Store the ntfy topic URL in the OS keychain."""
    backend = _get_backend()
    await backend.set_secret(NTFY_TOPIC_ACCOUNT, url)


async def delete_ntfy_topic_url() -> None:
    """Delete the ntfy topic URL from the OS keychain."""
    backend = _get_backend()
    await backend.delete_secret(NTFY_TOPIC_ACCOUNT)


DISCORD_WEBHOOK_ACCOUNT = "tst-discord-webhook"


async def get_discord_webhook_url() -> str:
    """Retrieve the Discord incoming-webhook URL from the OS keychain.

    Stored under account ``tst-discord-webhook``. The URL is a secret —
    callers must not write it to config, logs, or the audit database.
    """
    backend = _get_backend()
    return await backend.get_secret(DISCORD_WEBHOOK_ACCOUNT)


async def store_discord_webhook_url(url: str) -> None:
    """Store the Discord incoming-webhook URL in the OS keychain."""
    backend = _get_backend()
    await backend.set_secret(DISCORD_WEBHOOK_ACCOUNT, url)


async def delete_discord_webhook_url() -> None:
    """Delete the Discord incoming-webhook URL from the OS keychain."""
    backend = _get_backend()
    await backend.delete_secret(DISCORD_WEBHOOK_ACCOUNT)


TELEGRAM_BOT_ACCOUNT = "tst-telegram-bot"


async def get_telegram_bot_url() -> str:
    """Retrieve the Telegram bot sendMessage URL from the OS keychain.

    Stored under account ``tst-telegram-bot``. The URL is a secret —
    callers must not write it to config, logs, or the audit database.
    """
    backend = _get_backend()
    return await backend.get_secret(TELEGRAM_BOT_ACCOUNT)


async def store_telegram_bot_url(url: str) -> None:
    """Store the Telegram bot sendMessage URL in the OS keychain."""
    backend = _get_backend()
    await backend.set_secret(TELEGRAM_BOT_ACCOUNT, url)


async def delete_telegram_bot_url() -> None:
    """Delete the Telegram bot sendMessage URL from the OS keychain."""
    backend = _get_backend()
    await backend.delete_secret(TELEGRAM_BOT_ACCOUNT)


# ── Paired computers (TD-5015) ─────────────────────────────────────────
# One key per computer this hub paired, under ``tst-machine.<mch>``. The
# ``.`` keeps it out of the credential namespace (``tst-<id>``, whose ids
# allow neither ``.`` nor ``_``). computers.yaml is the index.

MACHINE_KEY_ACCOUNT_PREFIX = "tst-machine."
_MCH_RE = re.compile(r"^mch_[0-9a-f]{12}$")


def machine_key_account(mch: str) -> str:
    """``tst-machine.<mch>``. Refuses anything that is not a machine handle."""
    if not _MCH_RE.match(mch):
        raise KeychainError("not a paired computer's handle")
    return f"{MACHINE_KEY_ACCOUNT_PREFIX}{mch}"


def _machine_account(mch: str) -> str:
    return machine_key_account(mch)


async def store_machine_key(mch: str, key: str) -> None:
    """Store the key another computer minted for this hub.

    Raises:
        KeychainError: If the value is not a printable one-line value, or
            storage fails (KeychainLockedError when the keychain is locked).
            The message never includes the key.
    """
    _reject_api_key_value(key)
    backend = _get_backend()
    await backend.set_secret(_machine_account(mch), key)


async def get_machine_key(mch: str) -> str:
    """The key for one paired computer.

    Raises:
        KeychainError: If it is missing, empty, or cannot be read.
    """
    backend = _get_backend()
    account = _machine_account(mch)
    return _require_api_key_value(await backend.get_secret(account), account)


async def delete_machine_key(mch: str) -> None:
    """Delete one paired computer's key.

    Raises:
        KeychainError: If deletion fails.
    """
    backend = _get_backend()
    await backend.delete_secret(_machine_account(mch))


# ── Browser logins (TD-5472) ───────────────────────────────────────────

BROWSER_LOGIN_PREFIX = "browser-login:"


def _browser_login_account(account: str) -> str:
    """Only accounts under ``browser-login:`` are reachable through these helpers."""
    if not account.startswith(BROWSER_LOGIN_PREFIX) or "\n" in account:
        raise KeychainError("not a saved browser login's account")
    return account


async def store_browser_login(account: str, secret: str) -> None:
    """Store one saved login: base64 of its JSON, so printable ASCII on one line.

    Raises:
        KeychainError: The value is not storable or storage fails. The
            message never includes the value.
    """
    _reject_api_key_value(secret)
    await _get_backend().set_secret(_browser_login_account(account), secret)


async def get_browser_login(account: str) -> str:
    """One saved login's stored value. Callers decode it and never log it.

    Raises:
        KeychainError: If it is missing or cannot be read.
    """
    return await _get_backend().get_secret(_browser_login_account(account))


async def delete_browser_login(account: str) -> None:
    """Delete one saved login.

    Raises:
        KeychainError: If deletion fails.
    """
    await _get_backend().delete_secret(_browser_login_account(account))


# ── SMTP password (TD-3820) ────────────────────────────────────────────

SMTP_PASSWORD_ACCOUNT = "tst-smtp-password"


async def get_smtp_password() -> str:
    """Retrieve the SMTP password from the OS keychain.

    Stored under account ``tst-smtp-password``. Callers must not write it
    to config, logs, or the audit database.
    """
    backend = _get_backend()
    return await backend.get_secret(SMTP_PASSWORD_ACCOUNT)


async def store_smtp_password(password: str) -> None:
    """Store the SMTP password. Uses the TD-4838 ``set_secret`` path."""
    _reject_api_key_value(password)
    backend = _get_backend()
    await backend.set_secret(SMTP_PASSWORD_ACCOUNT, password)


GITHUB_OAUTH_ACCOUNT = "tst-github-oauth"


async def get_github_oauth() -> str:
    """Read the GitHub token blob. Callers must not log it."""
    backend = _get_backend()
    return await backend.get_secret(GITHUB_OAUTH_ACCOUNT)


async def store_github_oauth(blob: str) -> None:
    """Store the GitHub token blob. Uses the TD-4838 ``set_secret`` path."""
    _reject_api_key_value(blob)
    backend = _get_backend()
    await backend.set_secret(GITHUB_OAUTH_ACCOUNT, blob)


async def delete_github_oauth() -> None:
    """Delete the GitHub sign-in. A missing item is success.

    The macOS backend treats a missing item as already gone. A test double
    may raise instead. If the item is still there, the error is fixed text
    so a backend message cannot carry the blob.
    """
    backend = _get_backend()
    try:
        await backend.delete_secret(GITHUB_OAUTH_ACCOUNT)
    except KeychainError:
        if not await backend.has_secret(GITHUB_OAUTH_ACCOUNT):
            return
        raise KeychainError("Could not delete the GitHub sign-in.") from None


async def github_oauth_is_stored() -> bool:
    """Whether a GitHub sign-in exists, without reading the blob."""
    backend = _get_backend()
    return await backend.has_secret(GITHUB_OAUTH_ACCOUNT)


MICROSOFT_OAUTH_ACCOUNT = "tst-microsoft-oauth"


async def get_microsoft_oauth() -> str:
    """Read the Microsoft token blob. Callers must not log it."""
    backend = _get_backend()
    return await backend.get_secret(MICROSOFT_OAUTH_ACCOUNT)


async def store_microsoft_oauth(blob: str) -> None:
    """Store the Microsoft token blob. Uses the TD-4838 ``set_secret`` path."""
    _reject_api_key_value(blob)
    backend = _get_backend()
    await backend.set_secret(MICROSOFT_OAUTH_ACCOUNT, blob)


async def delete_microsoft_oauth() -> None:
    """Delete the Microsoft sign-in. A missing item is success.

    A backend message is not re-raised: it can carry the blob.
    """
    backend = _get_backend()
    try:
        await backend.delete_secret(MICROSOFT_OAUTH_ACCOUNT)
    except KeychainError:
        if not await backend.has_secret(MICROSOFT_OAUTH_ACCOUNT):
            return
        raise KeychainError("Could not delete the Microsoft sign-in.") from None


async def microsoft_oauth_is_stored() -> bool:
    """Whether a Microsoft sign-in exists, without reading the blob."""
    backend = _get_backend()
    return await backend.has_secret(MICROSOFT_OAUTH_ACCOUNT)


GOOGLE_OAUTH_ACCOUNT = "tst-google-oauth"
GOOGLE_CLIENT_SECRET_ACCOUNT = "tst-google-client-secret"


async def get_google_oauth() -> str:
    """Read the Google token blob. Callers must not log it."""
    backend = _get_backend()
    return await backend.get_secret(GOOGLE_OAUTH_ACCOUNT)


async def store_google_oauth(blob: str) -> None:
    """Store the Google token blob. Uses the TD-4838 ``set_secret`` path."""
    _reject_api_key_value(blob)
    backend = _get_backend()
    await backend.set_secret(GOOGLE_OAUTH_ACCOUNT, blob)


async def delete_google_oauth() -> None:
    """Delete the Google sign-in. A missing item is success.

    A backend message is not re-raised: it can carry the blob. The
    desktop client secret is a different account and is left in place.
    """
    backend = _get_backend()
    try:
        await backend.delete_secret(GOOGLE_OAUTH_ACCOUNT)
    except KeychainError:
        if not await backend.has_secret(GOOGLE_OAUTH_ACCOUNT):
            return
        raise KeychainError("Could not delete the Google sign-in.") from None


async def google_oauth_is_stored() -> bool:
    """Whether a Google sign-in exists, without reading the blob."""
    backend = _get_backend()
    return await backend.has_secret(GOOGLE_OAUTH_ACCOUNT)


async def get_google_client_secret() -> str:
    """Read the desktop client secret. Callers must not log it."""
    backend = _get_backend()
    return await backend.get_secret(GOOGLE_CLIENT_SECRET_ACCOUNT)


async def store_google_client_secret(secret: str) -> None:
    """Store the desktop client secret. Uses the TD-4838 ``set_secret`` path."""
    _reject_api_key_value(secret)
    backend = _get_backend()
    await backend.set_secret(GOOGLE_CLIENT_SECRET_ACCOUNT, secret)


async def google_client_secret_is_stored() -> bool:
    """Whether the desktop client secret exists, without reading it."""
    backend = _get_backend()
    return await backend.has_secret(GOOGLE_CLIENT_SECRET_ACCOUNT)


async def smtp_password_is_stored() -> bool:
    """Whether the SMTP password exists, without reading it.

    A full read prompts when the item's ACL trusts only an older binary
    (TD-4838). Settings only needs presence.
    """
    backend = _get_backend()
    return await backend.has_secret(SMTP_PASSWORD_ACCOUNT)


# ── Audit integrity key and chain marker (TD-5420) ─────────────────────
# Accounts are per data folder (``audit_key`` names them); the bare
# ``audit-integrity-key`` is the shared account of the first chained builds,
# still read so their rows verify.

AUDIT_ACCOUNT_PREFIX = "audit-"
AUDIT_INTEGRITY_KEY_ACCOUNT = "audit-integrity-key"


def _audit_account(account: str) -> str:
    if not account.startswith(AUDIT_ACCOUNT_PREFIX):
        raise KeychainError("not an audit keychain account")
    return account


async def get_audit_secret(account: str) -> str:
    """An audit value (the HMAC key, or the chain marker). Never log it.

    Raises:
        KeychainNotFound: If the account holds nothing.
        KeychainError: If it could not be read.
    """
    backend = _get_backend()
    return await backend.get_secret(_audit_account(account))


async def store_audit_secret(account: str, value: str) -> None:
    """Store an audit value. Callers store only after reading "not found"."""
    _reject_api_key_value(value)
    backend = _get_backend()
    await backend.set_secret(_audit_account(account), value)


def has_keychain_backend() -> bool:
    """Check if a keychain backend is available for this platform."""
    try:
        _detect_backend()
        return True
    except (KeychainError, ImportError, OSError):
        return False
