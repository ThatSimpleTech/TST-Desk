"""The integrity key as ``audit.key`` in the data folder (TD-5420).

Made only when this computer has no keychain helper, or with
``audit.key_store: data_folder``: created 0600, complete before it appears,
and never replaced once it exists (:mod:`tstd.audit_key`).
"""

from __future__ import annotations

import hashlib
import os
import re
import secrets
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from .audit_files import publish_private
from .logging import get_logger

log = get_logger("tstd.audit_key")

KEY_FILE = "audit.key"
KeySource = Literal["keychain", "file"]
FileState = Literal["absent", "ok", "unreadable"]

_KEY_RE = re.compile(r"^[0-9a-f]{64}$")
#: Opening never waits (a FIFO would block open() forever) and never follows a link.
_OPEN_FLAGS = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
#: A key file is 65 bytes; more than this is not a key, and is not read whole.
_MAX_KEY_FILE = 4096


@dataclass(frozen=True)
class IntegrityKey:
    """One HMAC key and where it was found. ``secret`` never leaves the process."""

    secret: bytes = field(repr=False)
    source: KeySource

    @property
    def key_id(self) -> str:
        """First 16 hex of SHA-256 over the key: names it without revealing it."""
        return hashlib.sha256(self.secret).hexdigest()[:16]


def parse_key(text: str, source: KeySource) -> IntegrityKey | None:
    value = text.strip()
    if not _KEY_RE.match(value):
        return None
    return IntegrityKey(bytes.fromhex(value), source)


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
    key = parse_key(text, "file")
    if key is None:
        log.warning(
            "audit integrity key file is not a key", extra={"extra_fields": {"path": str(path)}}
        )
        return "unreadable", None
    return "ok", key


def file_mint(path: Path) -> IntegrityKey | None:
    """Make ``audit.key``; None, logged, when it cannot be written."""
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
