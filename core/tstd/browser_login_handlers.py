"""The daemon's answers to the four saved-login messages (TD-5472).

Loopback-only (``peer_policy.LOOPBACK_VERBS``, checked again by the
daemon) and refused in read-only mode like any other change. A refusal
is an ``error`` whose ``in_reply_to`` names the message, so the Settings
section can show it; nothing here ever carries or logs a password.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

from .browser.logins import LoginError, LoginStore
from .keychain import KeychainError
from .logging import get_logger
from .protocol import (
    BrowserImportFileDelete,
    BrowserImportFileDeleted,
    BrowserLoginRemove,
    BrowserLoginRow,
    BrowserLogins,
    BrowserLoginsImport,
    BrowserLoginsList,
    build_error,
)

log = get_logger("tstd.browser")

LoginMessage = (
    BrowserLoginsList | BrowserLoginsImport | BrowserLoginRemove | BrowserImportFileDelete
)


def _expanded(raw: str) -> Path:
    """*raw* with ``~`` expanded: no disk access, only the home folder's name."""
    return Path(raw).expanduser()


async def _listing(
    store: LoginStore,
    imported: int | None = None,
    skipped: int | None = None,
    import_path: str | None = None,
) -> str:
    rows = [
        BrowserLoginRow(site=x.site, url=x.url, username=x.username) for x in await store.logins()
    ]
    return BrowserLogins(
        logins=rows, imported=imported, skipped=skipped, import_path=import_path
    ).model_dump_json()


async def handle_login_message(
    msg: LoginMessage, store: LoginStore, imported_paths: set[str]
) -> str:
    """Answer one saved-login message. *imported_paths* are the exports read this run."""
    if isinstance(msg, BrowserLoginsList):
        return await _listing(store)
    if isinstance(msg, BrowserLoginsImport):
        return await _import(msg, store, imported_paths)
    if isinstance(msg, BrowserLoginRemove):
        try:
            await store.remove(msg.site, msg.username)
        except LoginError as exc:
            return build_error("no_saved_login", str(exc), in_reply_to=msg.type)
        except KeychainError as exc:
            return build_error(
                "keychain_error",
                f"The keychain refused: {type(exc).__name__}.",
                in_reply_to=msg.type,
            )
        return await _listing(store)
    return await _delete_export(msg, imported_paths)


async def _import(msg: BrowserLoginsImport, store: LoginStore, imported_paths: set[str]) -> str:
    path = _expanded(msg.path)
    if not path.is_absolute():
        return build_error(
            "bad_request", "Pick the export file by its full path.", in_reply_to=msg.type
        )
    try:
        result = await store.import_csv(path)
    except LoginError as exc:
        return build_error("import_failed", str(exc), in_reply_to=msg.type)
    except KeychainError as exc:
        # The keychain's own text can quote what it was given: name the kind only.
        log.warning("browser login import stopped at the keychain: %s", type(exc).__name__)
        return build_error(
            "keychain_error",
            "The keychain refused a login, so the import stopped. Unlock the keychain "
            "and import again.",
            in_reply_to=msg.type,
        )
    imported_paths.add(str(path))
    log.info("browser logins imported: %d, skipped: %d", result.imported, result.skipped)
    return await _listing(
        store, imported=result.imported, skipped=result.skipped, import_path=str(path)
    )


async def _delete_export(msg: BrowserImportFileDelete, imported_paths: set[str]) -> str:
    path = str(_expanded(msg.path))
    if path not in imported_paths:
        # A delete verb for any file would be more than this message is for.
        return build_error(
            "not_an_import",
            "Only an export file imported since TST Desk started can be deleted here.",
            in_reply_to=msg.type,
        )
    try:
        await asyncio.to_thread(os.remove, path)
    except FileNotFoundError:
        imported_paths.discard(path)
        return BrowserImportFileDeleted(path=path, ok=True).model_dump_json()
    except OSError as exc:
        error = f"The file could not be deleted: {exc.strerror or type(exc).__name__}."
        return BrowserImportFileDeleted(path=path, ok=False, error=error).model_dump_json()
    imported_paths.discard(path)
    return BrowserImportFileDeleted(path=path, ok=True).model_dump_json()
