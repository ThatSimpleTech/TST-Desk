"""The key that signs audit rows (TD-5420).

The HMAC key lives in the OS keychain under an account of its own for each
data folder, ``audit-integrity-key-<folder id>``: 64 hex characters from
:func:`secrets.token_hex`, made the first time a row is signed. It is made
only when the keychain answers that the account holds nothing; any other
answer never replaces what may be there.

When the keychain cannot be used (none on this computer, locked, timed out,
or it would not store the key) the key is ``audit.key`` in the data folder
instead, created 0600, complete before it appears, and never replaced once
it exists. When neither works, rows are still recorded, unsigned: the audit
log never stops for a missing key store.

``audit.key_store: data_folder`` (a deliberate choice, never a fallback)
keeps the key in ``audit.key`` alone: the keychain is never asked. When a
keychain key is first made for a folder that already has a readable
``audit.key`` (back to ``keychain`` after ``data_folder``, or a keychain
that could not be used before), that file key is copied into the keychain
first, under ``audit-folder-key-<folder id>``, so the rows it signed still
verify; a key put in the folder after that is never trusted.

The keychain calls are async and can block for their 5 s timeout, so
everything here is synchronous and meant for a worker thread (the audit
writer's), never the event loop.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import secrets
import stat
import threading
from collections.abc import Callable, Coroutine
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, TypeVar

from . import keychain
from .audit_files import publish_private
from .logging import get_logger

log = get_logger("tstd.audit_key")

KEY_FILE = "audit.key"
#: The one shared account the first chained builds used; read, never written.
LEGACY_ACCOUNT = keychain.AUDIT_INTEGRITY_KEY_ACCOUNT
KeySource = Literal["keychain", "file"]
#: Where the key is kept: the OS keychain (the default), or ``audit.key`` by choice.
KeyStore = Literal["keychain", "data_folder"]
#: What the keychain said: a key, nothing there, locked or timed out, no
#: keychain on this computer, no secret service running (Linux; decided as
#: "error", only named apart for Doctor), or anything else.
Answer = Literal["found", "missing", "locked", "unavailable", "no_service", "error"]
FileState = Literal["absent", "ok", "unreadable"]

_KEY_RE = re.compile(r"^[0-9a-f]{64}$")
# One acquisition at a time in this process: a writer and a Doctor reader
# opening together must not each mint a keychain key, one replacing the other.
_RESOLVE_LOCK = threading.Lock()

_T = TypeVar("_T")


@dataclass(frozen=True)
class IntegrityKey:
    """One HMAC key and where it was found. ``secret`` never leaves the process."""

    secret: bytes = field(repr=False)
    source: KeySource

    @property
    def key_id(self) -> str:
        """First 16 hex of SHA-256 over the key: names it without revealing it."""
        return hashlib.sha256(self.secret).hexdigest()[:16]


@dataclass(frozen=True)
class KeyRing:
    """Every key verification may use. Nothing is created to fill it."""

    keychain: tuple[IntegrityKey, ...]
    file: IntegrityKey | None
    file_unreadable: bool
    #: The folder key the keychain kept when its own key was first made.
    folder_kept: IntegrityKey | None = None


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


def _parse(text: str, source: KeySource) -> IntegrityKey | None:
    value = text.strip()
    if not _KEY_RE.match(value):
        return None
    return IntegrityKey(bytes.fromhex(value), source)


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


def _keychain_key(account: str) -> tuple[Answer, IntegrityKey | None]:
    answer, value = keychain_get(account)
    if value is None:
        return answer, None
    key = _parse(value, "keychain")
    # An item that is there but is not a key is never replaced.
    return ("found", key) if key is not None else ("error", None)


def _keychain_mint(account: str) -> tuple[Answer, IntegrityKey | None]:
    """Store a fresh key, then use what the keychain holds after.

    Called only after a "missing" answer, under :data:`_RESOLVE_LOCK`.
    Reading back confirms the store worked and picks up a key another
    process stored first.
    """
    try:
        blocking(lambda: keychain.store_audit_secret(account, secrets.token_hex(32)))
    except keychain.KeychainLockedError:
        return "locked", None
    except Exception as exc:  # it would not keep a key: the file takes over
        log.info(
            "audit integrity key not stored in the OS keychain",
            extra={"extra_fields": {"error": type(exc).__name__}},
        )
        return "unavailable", None
    answer, key = _keychain_key(account)
    # Stored, but not readable back: it cannot sign, and is not replaced.
    return answer if key is not None or answer != "missing" else "unavailable", key


#: Opening never waits (a FIFO would block open() forever) and never follows a link.
_OPEN_FLAGS = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
#: A key file is 65 bytes; more than this is not a key, and is not read whole.
_MAX_KEY_FILE = 4096


def _unreadable(path: Path, why: str) -> tuple[FileState, None]:
    log.warning(
        "audit integrity key file not readable",
        extra={"extra_fields": {"path": str(path), "error": why}},
    )
    return "unreadable", None


def read_key_file(path: Path) -> tuple[FileState, IntegrityKey | None]:
    """The key in ``path``. Anything there that is not a readable key is unreadable.

    Only a regular file is opened: a FIFO, device, folder or symbolic link
    at that path is unreadable (and, like any unreadable key file, never
    replaced). The type is checked before opening and again on the open file.
    """
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return _unreadable(path, "not a regular file")
        fd = os.open(path, _OPEN_FLAGS)
    except FileNotFoundError:
        return "absent", None
    except OSError as exc:
        return _unreadable(path, type(exc).__name__)
    try:
        with os.fdopen(fd, "rb") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                return _unreadable(path, "not a regular file")
            text = f.read(_MAX_KEY_FILE).decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return _unreadable(path, type(exc).__name__)
    key = _parse(text, "file")
    if key is None:
        log.warning(
            "audit integrity key file is not a key", extra={"extra_fields": {"path": str(path)}}
        )
        return "unreadable", None
    return "ok", key


def _file_mint(path: Path) -> IntegrityKey | None:
    try:
        publish_private(path, secrets.token_hex(32) + "\n")
    except OSError as exc:
        log.warning(
            "audit integrity key file could not be written; rows stay unsigned",
            extra={
                "extra_fields": {"path": str(path), "error": exc.strerror or type(exc).__name__}
            },
        )
        return None
    return read_key_file(path)[1]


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


def _keep_folder_key(data_dir: Path) -> None:
    """Copy a readable ``audit.key`` into the keychain before its own key is made.

    Only here, when the keychain has just answered that it holds no key for
    this folder, and holds no record that its chain began either: it knows
    nothing of this folder, so the file key was its only key. The rows that
    key signed then still verify once the keychain's key signs. A keychain
    that lost only its key item copies nothing (a key put in the folder then
    must not be trusted). Never replaces what the account holds.
    """
    key = read_key_file(data_dir / KEY_FILE)[1]
    account = folder_key_account(data_dir)
    if key is None or keychain_get(chain_begun_account(data_dir))[0] != "missing":
        return
    if keychain_get(account)[0] != "missing":
        return
    try:
        blocking(lambda: keychain.store_audit_secret(account, key.secret.hex()))
    except Exception as exc:  # its rows then fail as signed with a folder key
        log.info(
            "audit folder key not copied to the OS keychain",
            extra={"extra_fields": {"error": type(exc).__name__}},
        )


def _folder_only(data_dir: Path) -> Resolved:
    """``audit.key_store: data_folder``: the file key, made if missing; no keychain."""
    path = data_dir / KEY_FILE
    state, key = read_key_file(path)
    if state == "absent":
        key = _file_mint(path)
    return Resolved(key, state == "unreadable", False)


def resolve_key(data_dir: Path | None, store: KeyStore = "keychain") -> Resolved:
    """Find the key new rows are signed with, making it on first use.

    ``data_dir`` None (a log held in memory) has no folder, so no key: its
    rows are unsigned and gone at exit. Only a "missing" answer mints a
    keychain key. The file key is made only when the keychain cannot be
    used at all, or ``store`` is ``data_folder``; after any other keychain
    failure an existing file key is used, or rows are recorded unsigned.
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
            _keep_folder_key(data_dir)
            answer, key = _keychain_mint(account)
        usable = answer not in ("locked", "unavailable")
        if key is not None:
            return Resolved(key, False, usable, read)
        path = data_dir / KEY_FILE
        state, from_file = read_key_file(path)
        if state == "unreadable":
            # Never replaced: rows it signed would no longer verify.
            return Resolved(None, True, usable, read)
        if from_file is not None:
            return Resolved(from_file, False, usable, read)
        if not usable:
            return Resolved(_file_mint(path), False, usable, read)
        log.warning("audit integrity key not read from the OS keychain; new rows stay unsigned")
        return Resolved(None, False, usable, read)


def known_keys(
    data_dir: Path | None, current: IntegrityKey | None, store: KeyStore = "keychain"
) -> KeyRing:
    """Every key verification can use. Nothing is created.

    ``current`` is the key this store signs with. The keychain is read for
    this folder's account, the old shared one and the folder key it kept,
    unless it is locked, or ``store`` is ``data_folder``.
    """
    if data_dir is None:
        return KeyRing((current,) if current is not None else (), None, False)
    if store == "data_folder":
        state, from_file = read_key_file(data_dir / KEY_FILE)
        return KeyRing((), from_file, state == "unreadable")
    found: list[IntegrityKey] = []
    kept: IntegrityKey | None = None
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
        kept = _keychain_key(folder_key_account(data_dir))[1]
    state, from_file = read_key_file(data_dir / KEY_FILE)
    return KeyRing(tuple(found), from_file, state == "unreadable", kept)
