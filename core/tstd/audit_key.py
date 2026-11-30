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

The keychain calls are async and can block for their 5 s timeout, so
everything here is synchronous and meant for a worker thread (the audit
writer's), never the event loop.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import re
import secrets
import stat
import tempfile
import threading
from collections.abc import Callable, Coroutine
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, TypeVar

from . import keychain
from .logging import get_logger

log = get_logger("tstd.audit_key")

KEY_FILE = "audit.key"
#: The one shared account the first chained builds used; read, never written.
LEGACY_ACCOUNT = keychain.AUDIT_INTEGRITY_KEY_ACCOUNT
KeySource = Literal["keychain", "file"]
#: What the keychain said: a key, nothing there, locked or timed out, no
#: keychain on this computer, or anything else (an item that is not a key).
Answer = Literal["found", "missing", "locked", "unavailable", "error"]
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


def folder_id(data_dir: Path) -> str:
    """First 16 hex of SHA-256 over the data folder's absolute path."""
    path = str(data_dir.resolve())
    return hashlib.sha256(path.encode("utf-8", "surrogatepass")).hexdigest()[:16]


def integrity_key_account(data_dir: Path) -> str:
    return f"audit-integrity-key-{folder_id(data_dir)}"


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


def publish_private(path: Path, text: str) -> None:
    """Create ``path`` 0600 holding ``text``, complete before it appears.

    Written to a temporary file and flushed to disk first; ``os.link``
    publishes it only if ``path`` does not exist yet, so an existing file is
    never replaced and two processes racing keep the first. Raises OSError.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        try:
            os.link(tmp, path)
        except FileExistsError:
            return
        except OSError:
            _create_exclusive(path, text)
    finally:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
    _sync_dir(path.parent)


def _create_exclusive(path: Path, text: str) -> None:
    # A file system without hard links: O_EXCL still never replaces a file.
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())


def _sync_dir(folder: Path) -> None:
    # The new name survives a crash too. Not every platform can open a folder.
    with contextlib.suppress(OSError):
        fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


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


def resolve_key(data_dir: Path | None) -> Resolved:
    """Find the key new rows are signed with, making it on first use.

    ``data_dir`` None (a log held in memory) has no folder, so no key: its
    rows are unsigned and gone at exit. Only a "missing" answer mints a
    keychain key. The file key is made only when the keychain cannot be
    used at all; after any other keychain failure an existing file key is
    used, or rows are recorded unsigned.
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


def known_keys(data_dir: Path | None, current: IntegrityKey | None) -> KeyRing:
    """Every key verification can use. Nothing is created.

    ``current`` is the key this store signs with. The keychain is read for
    this folder's account and the old shared one, unless it is locked.
    """
    if data_dir is None:
        return KeyRing((current,) if current is not None else (), None, False)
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
    state, from_file = read_key_file(data_dir / KEY_FILE)
    return KeyRing(tuple(found), from_file, state == "unreadable")
