"""Reading one secret through Linux ``secret-tool`` (TD-5420, review round 3, item 9).

``secret-tool lookup`` prints nothing and exits 1 when no item matches, but
it does the same after an unlock prompt was dismissed: the item is there,
behind a locked collection. Read as "not found", that let a caller mint a
value over one it merely could not read. So a silent miss is confirmed with
``secret-tool search`` for the same attributes, which lists locked items
too: only an empty, successful search means not found. If it lists an item,
or fails, the keychain is treated as locked.

The search's output can hold the secret of an unlocked item; it is only
tested for being empty, never kept, logged or raised.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from .keychain import (
    KeychainError,
    KeychainLockedError,
    KeychainNotFound,
    _await_cli,
    _classify_cli_failure,
    _spawn_cli,
)

#: Runs one ``secret-tool`` command: its exit code, stdout and stderr.
Runner = Callable[[tuple[str, ...]], Awaitable[tuple[int, bytes, bytes]]]

_UNCONFIRMED = (
    "The keychain did not return this item, and could not confirm that it holds "
    "none: it is probably locked, or an unlock prompt was dismissed. Unlock the "
    "login keyring and retry."
)


async def run_secret_tool(args: tuple[str, ...]) -> tuple[int, bytes, bytes]:
    proc = await _spawn_cli("secret-tool", *args)
    stdout, stderr = await _await_cli(proc)
    return proc.returncode if proc.returncode is not None else 1, stdout, stderr


def _attributes(service: str, account: str) -> tuple[str, ...]:
    return ("service", service, "account", account)


async def lookup(service: str, account: str, run: Runner = run_secret_tool) -> str:
    """The secret stored under ``service``/``account``.

    Raises KeychainNotFound only when the lookup missed and a search for the
    same attributes confirms there is no item; KeychainLockedError when a
    silent miss cannot be confirmed; another KeychainError for any other
    failure.
    """
    code, stdout, stderr = await run(("lookup", *_attributes(service, account)))
    if code == 0:
        value = stdout.decode().strip()
        if not value:
            raise KeychainError("API key not found in keychain (empty value).")
        return value
    stderr_text = stderr.decode().strip()
    # A real failure (no D-Bus, a locked collection) prints its error.
    if stderr_text and "not found" not in stderr_text and "does not exist" not in stderr_text:
        raise _classify_cli_failure(stderr_text, "Failed to read keychain")
    await _confirm_missing(service, account, run)
    raise KeychainNotFound(
        "API key not found in keychain. Run: secret-tool store "
        f"--label='TST Desk {account}' service '{service}' account '{account}'"
    )


async def _confirm_missing(service: str, account: str, run: Runner) -> None:
    """Return only when a search finds no item with these attributes."""
    try:
        code, stdout, _ = await run(("search", *_attributes(service, account)))
    except KeychainLockedError:
        raise
    except KeychainError as exc:
        raise KeychainLockedError(_UNCONFIRMED) from exc
    if code != 0 or stdout.strip():
        raise KeychainLockedError(_UNCONFIRMED)
