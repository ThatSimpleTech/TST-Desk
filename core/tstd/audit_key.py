"""The key that signs audit rows (TD-5420).

The HMAC key lives in the OS keychain under ``audit-integrity-key``: 64 hex
characters from :func:`secrets.token_hex`, made the first time a row is
signed. When the keychain cannot be used (no Secret Service, locked, timed
out) the key is ``audit.key`` in the data folder instead, created 0600 and
atomically. When neither works, rows are still recorded, unsigned: the
audit log never stops for a missing key store.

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
import tempfile
import threading
from collections.abc import Callable, Coroutine
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, TypeVar

from . import keychain
from .logging import get_logger

log = get_logger("tstd.audit_key")

KEY_FILE = "audit.key"
KeySource = Literal["keychain", "file"]

_KEY_RE = re.compile(r"^[0-9a-f]{64}$")
# One resolution at a time in this process: a writer and a Doctor reader
# opening together must not each mint a keychain key, one replacing the other.
_RESOLVE_LOCK = threading.Lock()

_T = TypeVar("_T")


@dataclass(frozen=True)
class IntegrityKey:
    """One HMAC key and where it was found. ``secret`` never leaves the process."""

    secret: bytes
    source: KeySource

    @property
    def key_id(self) -> str:
        """First 16 hex of SHA-256 over the key: names it without revealing it."""
        return hashlib.sha256(self.secret).hexdigest()[:16]


def _parse(text: str, source: KeySource) -> IntegrityKey | None:
    value = text.strip()
    if not _KEY_RE.match(value):
        return None
    return IntegrityKey(bytes.fromhex(value), source)


def _blocking(factory: Callable[[], Coroutine[Any, Any, _T]]) -> _T:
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


class _Locked(Exception):
    """The keychain is locked or did not answer in time: do not ask it again now."""


def _keychain_read() -> IntegrityKey | None:
    """The keychain's key; None if absent or unusable. Raises :class:`_Locked`."""
    try:
        return _parse(_blocking(keychain.get_audit_integrity_key), "keychain")
    except keychain.KeychainLockedError as exc:
        # Each further call would wait out the same 5 s timeout.
        raise _Locked from exc
    except Exception as exc:  # any other failure means "try to make one, else the file"
        log.info(
            "audit integrity key not read from the OS keychain",
            extra={"extra_fields": {"error": type(exc).__name__}},
        )
        return None


def _keychain_key() -> IntegrityKey | None:
    try:
        return _keychain_read()
    except _Locked:
        log.info("audit integrity key not read: the OS keychain is locked")
        return None


def _keychain_mint() -> IntegrityKey | None:
    """Store a fresh key in the keychain if it has none, and read it back.

    A key that exists but could not be read is never replaced: the rows it
    signed would no longer verify. Reading back confirms the store worked
    and picks up a key another process stored first.
    """
    try:
        if _blocking(keychain.audit_integrity_key_is_stored):
            return None
        fresh = secrets.token_hex(32)
        _blocking(lambda: keychain.store_audit_integrity_key(fresh))
    except Exception as exc:  # unavailable or locked: the file takes over
        log.info(
            "audit integrity key not stored in the OS keychain",
            extra={"extra_fields": {"error": type(exc).__name__}},
        )
        return None
    return _keychain_key()


def _file_read(path: Path) -> IntegrityKey | None:
    try:
        return _parse(path.read_text(encoding="utf-8"), "file")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        log.warning(
            "audit integrity key file not readable",
            extra={"extra_fields": {"path": str(path), "error": type(exc).__name__}},
        )
        return None


def _file_mint(path: Path) -> IntegrityKey | None:
    """Write a fresh key to ``path`` (0600, complete before it appears).

    ``os.link`` publishes it only if no key file exists yet, so two
    processes racing keep one key; a damaged file is replaced.
    """
    fresh = secrets.token_hex(32)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".audit-key.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(fresh + "\n")
            os.chmod(tmp, 0o600)
            if path.exists():
                os.replace(tmp, path)
            else:
                try:
                    os.link(tmp, path)
                except FileExistsError:
                    pass
                except OSError:
                    # A file system without hard links.
                    os.replace(tmp, path)
        finally:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
    except OSError as exc:
        log.warning(
            "audit integrity key file could not be written; rows stay unsigned",
            extra={
                "extra_fields": {"path": str(path), "error": exc.strerror or type(exc).__name__}
            },
        )
        return None
    return _file_read(path)


def resolve_key(data_dir: Path | None) -> IntegrityKey | None:
    """The key new rows are signed with, made on first use; None if none can be kept.

    ``data_dir`` None (a log held in memory) has no file to fall back to.
    """
    with _RESOLVE_LOCK:
        try:
            key = _keychain_read() or _keychain_mint()
        except _Locked:
            key = None
        if key is not None or data_dir is None:
            return key
        path = data_dir / KEY_FILE
        return _file_read(path) or _file_mint(path)


def known_keys(
    data_dir: Path | None, current: IntegrityKey | None
) -> tuple[list[IntegrityKey], bool]:
    """Every key verification can use, and whether the keychain answered with one.

    Nothing is created. ``current`` is the key this store signs with.
    """
    from_keychain = _keychain_key()
    found = [k for k in (current, from_keychain) if k is not None]
    if data_dir is not None:
        from_file = _file_read(data_dir / KEY_FILE)
        if from_file is not None:
            found.append(from_file)
    return found, from_keychain is not None
