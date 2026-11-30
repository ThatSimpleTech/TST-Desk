"""The key that signs audit rows (TD-5420).

The HMAC key lives in the OS keychain under an account of its own for each
data folder, ``audit-integrity-key-<folder id>``: 64 hex characters from
:func:`secrets.token_hex`, made the first time a row is signed. It is made
only when the keychain answers that the account holds nothing; any other
answer never replaces what may be there.

Only on a computer with no keychain helper at all is the key ``audit.key``
in the data folder instead (:mod:`tstd.audit_key_file`). A keychain that is
locked, timed out, has no secret service running, or fails is an outage:
no key file is made or used, and rows are recorded unsigned inside a
recorded outage window (:mod:`tstd.audit_key_store`). The audit log never
stops for a missing key store.

``audit.key_store: data_folder`` (a deliberate choice, never a fallback)
keeps the key in ``audit.key``, but only for a folder the keychain has never
keyed (rule A, :func:`data_folder_state`). When the keychain first makes a
key for a folder that has a readable ``audit.key`` and that it knows nothing
of (back to ``keychain`` after ``data_folder``, or a keychain helper newly
installed), it mints a new key, and first records the folder key with the
per-table heads the log had then (rule B, :mod:`tstd.audit_switch`): the
folder key vouches only for rows up to those heads, so the file left in the
folder cannot sign anything after them. A switch that fails part way leaves
the keychain with no key and no chain-begun record, so the next run starts
it over (:func:`_switch`).

The keychain calls are async and can block for their 5 s timeout, so
everything here is synchronous and meant for a worker thread (the audit
writer's), never the event loop.
"""

from __future__ import annotations

import asyncio
import hashlib
import secrets
import threading
import time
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
    parse_key,
    read_key_file,
)
from .logging import get_logger

log = get_logger("tstd.audit_key")

__all__ = [
    "KEY_FILE",
    "IntegrityKey",
    "Kept",
    "KeyRing",
    "KeySource",
    "Resolved",
    "StoreNote",
    "data_folder_state",
    "known_keys",
    "read_key_file",
    "resolve_key",
]

#: The one shared account the first chained builds used; read, never written.
LEGACY_ACCOUNT = keychain.AUDIT_INTEGRITY_KEY_ACCOUNT
#: Where the key is kept: the OS keychain (the default), or ``audit.key`` by choice.
KeyStore = Literal["keychain", "data_folder"]
#: What the keychain said: a key, nothing there, locked or timed out, no
#: keychain helper on this computer, no secret service running (Linux;
#: decided as "error", only named apart for Doctor), or anything else.
Answer = Literal["found", "missing", "locked", "unavailable", "no_service", "error"]
#: Rule A: whether the keychain holds this folder's key or chain-begun record.
FolderState = Literal["never", "keyed", "unknown"]
#: Why ``audit.key_store: data_folder`` was not simply applied (rule A):
#: ignored because the keychain holds this folder's key or record, ignored
#: because the log carries another key's signatures and the keychain could
#: not be asked, or applied though the keychain could not be asked.
StoreNote = Literal["keyed", "signed_elsewhere", "unconfirmed"]

# One acquisition at a time in this process: a writer and a Doctor reader
# opening together must not each mint a keychain key, one replacing the other.
_RESOLVE_LOCK = threading.Lock()

_T = TypeVar("_T")


@dataclass(frozen=True)
class Kept:
    """The folder key the keychain recorded at the switch (rule B).

    It vouches only for rows up to the heads pinned by ``heads`` (the
    SHA-256 of ``audit.key-switch-heads``), and for the windows that file holds.
    """

    key: IntegrityKey
    at: float
    heads: str


@dataclass(frozen=True)
class KeyRing:
    """Every key verification may use. Nothing is created to fill it."""

    keychain: tuple[IntegrityKey, ...]
    file: IntegrityKey | None
    file_unreadable: bool
    kept: Kept | None = None


def folder_id(data_dir: Path) -> str:
    """First 16 hex of SHA-256 over the data folder's absolute path."""
    path = str(data_dir.resolve())
    return hashlib.sha256(path.encode("utf-8", "surrogatepass")).hexdigest()[:16]


def integrity_key_account(data_dir: Path) -> str:
    return f"audit-integrity-key-{folder_id(data_dir)}"


def folder_key_account(data_dir: Path) -> str:
    return f"audit-folder-key-{folder_id(data_dir)}"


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


def kept_text(key: IntegrityKey, at: float, heads: str) -> str:
    return f"kept {key.secret.hex()} {at!r} {heads}"


def parse_kept(text: str | None) -> Kept | None:
    """The switch record; None for anything else (it then vouches for nothing)."""
    parts = (text or "").split(" ")
    if len(parts) != 4 or parts[0] != "kept":
        return None
    key = parse_key(parts[1], "file")
    try:
        at = float(parts[2])
    except ValueError:
        return None
    if key is None or len(parts[3]) != 64 or at != at:
        return None
    return Kept(key, at, parts[3])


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


#: Records the per-table heads for a switch (rule B): their digest, or None
#: when they could not be recorded (the switch then waits for a later run).
PinHeads = Callable[[], str | None]


def data_folder_state(data_dir: Path) -> FolderState:
    """Rule A: whether the keychain already keyed this folder. Reads only.

    "keyed" when it holds this folder's key or its chain-begun record,
    "never" when it answers it holds neither, "unknown" otherwise (locked,
    no secret service, failing, or no keychain helper to ask).
    """
    answer, _ = keychain_get(integrity_key_account(data_dir))
    if answer == "found":
        return "keyed"
    if answer == "unavailable":
        # No keychain helper on this computer: it holds nothing.
        return "never"
    if answer != "missing":
        return "unknown"
    begun, _ = keychain_get(chain_begun_account(data_dir))
    if begun == "found":
        return "keyed"
    return "never" if begun == "missing" else "unknown"


def _folder_only(data_dir: Path) -> Resolved:
    """``audit.key_store: data_folder``: the file key, made if missing."""
    path = data_dir / KEY_FILE
    state, key = read_key_file(path)
    if state == "absent":
        key = file_mint(path)
    return Resolved(key, state == "unreadable", False)


def _switch(data_dir: Path, pin: PinHeads | None) -> bool:
    """Rule B, before the keychain's first key for this folder: record the folder key.

    Only for a readable ``audit.key`` in a folder whose keychain holds
    neither its key (the caller read "missing") nor its chain-begun record:
    its rows then verify up to the heads pinned now, and nothing the file
    signs after them does. True when the keychain may mint; False when it
    must not (it could not answer, or the record could not be made): this
    run is an outage, and records nothing in the keychain (KeyInfo's
    ``anchor_in_keychain``), so the next run starts the switch over.

    Order: the heads file, then the switch record, then (the caller) the
    key. No keychain write covers two items, so the key comes last: a key
    without the record would tell every later run the switch was done, and
    the folder key's rows would lose their key. A record without the key (a
    crash or a refused store between the two) is harmless: the keychain
    still holds no key and no chain-begun record, so the next run pins the
    heads again, replaces the record and mints.
    """
    key = read_key_file(data_dir / KEY_FILE)[1]
    if key is None:
        return True
    begun = keychain_get(chain_begun_account(data_dir))[0]
    if begun == "found":
        # The keychain knew this folder: a key there now was not its key.
        return True
    if begun != "missing" or pin is None:
        return False
    at = time.time()
    heads = pin()
    return heads is not None and keychain_put(
        folder_key_account(data_dir), kept_text(key, at, heads)
    )


def resolve_key(
    data_dir: Path | None, store: KeyStore = "keychain", pin: PinHeads | None = None
) -> Resolved:
    """Find the key new rows are signed with, making it on first use.

    ``data_dir`` None (a log held in memory) has no folder, so no key: its
    rows are unsigned and gone at exit. Only a "missing" answer mints a
    keychain key, after the switch record (rule B; ``pin`` records the
    heads). ``audit.key`` is used or made only with ``store`` data_folder,
    or when this computer has no keychain helper; any other keychain
    failure records rows unsigned (rule D).
    """
    if data_dir is None:
        return Resolved(None, False, False)
    with _RESOLVE_LOCK:
        if store == "data_folder":
            return _folder_only(data_dir)
        account = integrity_key_account(data_dir)
        answer, key = _keychain_key(account)
        read = answer
        if answer == "missing":
            if not _switch(data_dir, pin):
                log.warning("audit folder key not recorded in the OS keychain; rows unsigned")
                return Resolved(None, False, True, "error")
            answer, key = _keychain_mint(account)
        usable = answer not in ("locked", "unavailable")
        if key is not None:
            return Resolved(key, False, usable, read)
        if answer != "unavailable":
            log.warning("audit integrity key not read from the OS keychain; rows unsigned")
            return Resolved(None, False, usable, read)
        # No keychain helper on this computer: the data folder is the key store.
        path = data_dir / KEY_FILE
        state, from_file = read_key_file(path)
        if state == "unreadable":
            # Never replaced: rows it signed would no longer verify.
            return Resolved(None, True, usable, read)
        return Resolved(from_file or file_mint(path), False, usable, read)


def known_keys(
    data_dir: Path | None, current: IntegrityKey | None, store: KeyStore = "keychain"
) -> KeyRing:
    """Every key verification can use. Nothing is created.

    ``current`` is the key this store signs with. The keychain is read for
    this folder's account, the old shared one and the switch record,
    unless it is locked, or ``store`` is ``data_folder``.
    """
    if data_dir is None:
        return KeyRing((current,) if current is not None else (), None, False)
    if store == "data_folder":
        state, from_file = read_key_file(data_dir / KEY_FILE)
        return KeyRing((), from_file, state == "unreadable")
    found: list[IntegrityKey] = []
    kept: Kept | None = None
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
        kept = parse_kept(keychain_get(folder_key_account(data_dir))[1])
    state, from_file = read_key_file(data_dir / KEY_FILE)
    return KeyRing(tuple(found), from_file, state == "unreadable", kept)
