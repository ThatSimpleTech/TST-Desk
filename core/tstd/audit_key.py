"""The key that signs audit rows (TD-5420).

The HMAC key lives in the OS keychain under an account of its own for each
data folder, ``audit-integrity-key-<folder id>``: 64 hex characters from
:func:`secrets.token_hex`, made the first time a row is signed. It is made
only when the keychain answers that the account holds nothing; any other
answer never replaces what may be there.

Only on a computer with no keychain helper at all is the key ``audit.key``
in the data folder instead (:mod:`tstd.audit_key_file`), and not even there
for a folder that records the keychain keyed it (``audit.keychain-keyed``):
a run that only cannot find the helper never gets a key minted in its place.
A keychain that is locked, timed out, has no secret service running, or
fails is an outage (rule D): no key file is made or used, and rows are
recorded unsigned inside a recorded outage window
(:mod:`tstd.audit_key_store`). The audit log never stops for a missing key
store. Nor does ``audit.key`` vouch for rows then (review round 5, defect
1): with a keychain helper installed, a row signed with it is never
verified (:func:`known_keys`).

The keychain calls are async and can block for their 5 s timeout, so
everything here is synchronous and meant for a worker thread (the audit
writer's), never the event loop.
"""

from __future__ import annotations

import asyncio
import hashlib
import secrets
import threading
from collections.abc import Callable, Coroutine
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, TypeVar

from . import keychain
from .audit_key_file import (
    KEY_FILE,
    IntegrityKey,
    KeySource,
    file_mint,
    keychain_keyed,
    note_keychain_keyed,
    parse_key,
    read_key_file,
)
from .logging import get_logger

log = get_logger("tstd.audit_key")

__all__ = [
    "KEY_FILE",
    "IntegrityKey",
    "KeyRing",
    "KeySource",
    "Resolved",
    "known_keys",
    "read_key_file",
    "resolve_key",
]

#: The one shared account the first chained builds used; read, never written.
LEGACY_ACCOUNT = keychain.AUDIT_INTEGRITY_KEY_ACCOUNT
#: What the keychain said: a key, nothing there, locked or timed out, no
#: keychain helper on this computer, no secret service running (Linux;
#: decided as "error", only named apart for Doctor), or anything else.
Answer = Literal["found", "missing", "locked", "unavailable", "no_service", "error"]

# One acquisition at a time in this process: a writer and a Doctor reader
# opening together must not each mint a keychain key, one replacing the other.
_RESOLVE_LOCK = threading.Lock()

_T = TypeVar("_T")


@dataclass(frozen=True)
class KeyRing:
    """Every key verification may use. Nothing is created to fill it."""

    keychain: tuple[IntegrityKey, ...]
    file: IntegrityKey | None
    file_unreadable: bool
    #: Whether ``file`` may vouch for rows when no keychain key is here: the
    #: data folder is the key store (rule D; review round 5, defect 1).
    file_trusted: bool = False
    #: This run cannot sign, and the folder does not record that the keychain
    #: keyed it, so it cannot tell whether ``file`` was the key store: rows
    #: that key signed are then not verified, not a break (:func:`known_keys`).
    file_unconfirmed: bool = False


def folder_id(data_dir: Path) -> str:
    """First 16 hex of SHA-256 over the data folder's absolute path."""
    path = str(data_dir.resolve())
    return hashlib.sha256(path.encode("utf-8", "surrogatepass")).hexdigest()[:16]


def integrity_key_account(data_dir: Path) -> str:
    return f"audit-integrity-key-{folder_id(data_dir)}"


def chain_begun_account(data_dir: Path) -> str:
    """The keychain record that this folder's chain began (:mod:`tstd.audit_marker`)."""
    return f"audit-chain-begun-{folder_id(data_dir)}"


def seen_account(data_dir: Path) -> str:
    """When a run last read this folder's key from the keychain (:mod:`tstd.audit_key_store`)."""
    return f"audit-key-store-seen-{folder_id(data_dir)}"


def blocking(factory: Callable[[], Coroutine[Any, Any, _T]]) -> _T:
    """Run a keychain coroutine to completion from synchronous code.

    In a worker thread there is no loop, so ``asyncio.run`` is enough. On a
    thread that runs a loop (a test calling the store directly) the call
    gets a thread of its own, since a loop cannot be re-entered.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(factory())
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(lambda: asyncio.run(factory())).result()


def keychain_get(account: str) -> tuple[Answer, str | None]:
    """Read one audit account; never raises. The value only when found."""
    try:
        return "found", blocking(lambda: keychain.get_audit_secret(account))
    except keychain.KeychainNotFound:
        return "missing", None
    except keychain.KeychainLockedError:
        # Each further call would wait out the same 5 s timeout.
        return "locked", None
    except keychain.KeychainUnavailable:
        return "unavailable", None
    except keychain.KeychainNoService:
        return "no_service", None
    except Exception as exc:  # any other failure: something may be there
        log.info(
            "audit keychain item not read",
            extra={"extra_fields": {"error": type(exc).__name__}},
        )
        return "error", None


def keychain_put(account: str, value: str) -> bool:
    """Store one audit value; False, logged, when the keychain would not."""
    try:
        blocking(lambda: keychain.store_audit_secret(account, value))
    except Exception as exc:  # the caller decides what an unstored value means
        log.info(
            "audit keychain item not stored",
            extra={"extra_fields": {"error": type(exc).__name__}},
        )
        return False
    return True


def _keychain_key(account: str) -> tuple[Answer, IntegrityKey | None]:
    answer, value = keychain_get(account)
    if value is None:
        return answer, None
    key = parse_key(value, "keychain")
    # An item that is there but is not a key is never replaced.
    return ("found", key) if key is not None else ("error", None)


def _keychain_mint(account: str) -> tuple[Answer, IntegrityKey | None]:
    """Store a fresh key, then use what the keychain holds after.

    Called only after a "missing" answer, under :data:`_RESOLVE_LOCK`.
    Reading back confirms the store worked and picks up a key another
    process stored first. A keychain that would not keep it, or keeps it
    unreadable, is an outage (rule D): no file key takes over.
    """
    try:
        blocking(lambda: keychain.store_audit_secret(account, secrets.token_hex(32)))
    except keychain.KeychainLockedError:
        return "locked", None
    except Exception as exc:
        log.info(
            "audit integrity key not stored in the OS keychain",
            extra={"extra_fields": {"error": type(exc).__name__}},
        )
        return "error", None
    answer, key = _keychain_key(account)
    return answer if key is not None or answer != "missing" else "error", key


@dataclass(frozen=True)
class Resolved:
    """The key new rows are signed with, and what was learned finding it."""

    key: IntegrityKey | None
    #: ``audit.key`` exists but could not be read; it is left as it is.
    file_unreadable: bool
    #: Whether the keychain can be asked again this run (not locked, not absent).
    keychain_usable: bool
    #: What the keychain answered when the key was read (before any mint).
    keychain_answer: Answer = "unavailable"


def resolve_key(data_dir: Path | None) -> Resolved:
    """Find the key new rows are signed with, making it on first use.

    ``data_dir`` None (a log held in memory) has no folder, so no key: its
    rows are unsigned and gone at exit. Only a "missing" answer mints a
    keychain key. ``audit.key`` is used or made only when this computer has
    no keychain helper and the folder does not record that the keychain keyed
    it; any other keychain failure records rows unsigned (rule D).
    """
    if data_dir is None:
        return Resolved(None, False, False)
    with _RESOLVE_LOCK:
        account = integrity_key_account(data_dir)
        answer, key = _keychain_key(account)
        read = answer
        if answer == "missing":
            answer, key = _keychain_mint(account)
        usable = answer not in ("locked", "unavailable")
        if key is not None:
            note_keychain_keyed(data_dir)
            return Resolved(key, False, usable, read)
        if answer != "unavailable":
            log.warning("audit integrity key not read from the OS keychain; rows unsigned")
            return Resolved(None, False, usable, read)
        if keychain_keyed(data_dir):
            log.warning("no audit keychain helper on a folder the keychain keyed; rows unsigned")
            return Resolved(None, False, usable, read)
        # No keychain helper on this computer: the data folder is the key store.
        path = data_dir / KEY_FILE
        state, from_file = read_key_file(path)
        if state == "unreadable":
            # Never replaced: rows it signed would no longer verify.
            return Resolved(None, True, usable, read)
        return Resolved(from_file or file_mint(path), False, usable, read)


def known_keys(data_dir: Path | None, current: IntegrityKey | None) -> KeyRing:
    """Every key verification can use. Nothing is created.

    ``current`` is the key this store signs with. The keychain is read for
    this folder's account and the old shared one, unless it is locked.

    Rule D (review round 5, defect 1): ``audit.key`` vouches for rows only on
    a computer with no keychain helper, for a folder that does not record the
    keychain keyed it: the only case it signs. With a helper installed it
    never does, whether or not the keychain answers this run, since anyone who
    can write the data folder can plant it. A run that cannot sign, on a
    folder with no such record, reports rows it signed as not verified (a
    key store that is only unavailable refuses no export).
    """
    if data_dir is None:
        return KeyRing((current,) if current is not None else (), None, False)
    state, from_file = read_key_file(data_dir / KEY_FILE)
    found: list[IntegrityKey] = []
    if current is not None and current.source == "keychain":
        found.append(current)
        answer: Answer = "found"
    else:
        answer, key = _keychain_key(integrity_key_account(data_dir))
        if key is not None:
            found.append(key)
    if answer not in ("locked", "unavailable"):
        legacy = _keychain_key(LEGACY_ACCOUNT)[1]
        if legacy is not None and legacy.key_id not in {k.key_id for k in found}:
            found.append(legacy)
    keyed = keychain_keyed(data_dir)
    return KeyRing(
        tuple(found),
        from_file,
        state == "unreadable",
        file_trusted=answer == "unavailable" and not keyed,
        file_unconfirmed=current is None and not keyed,
    )
