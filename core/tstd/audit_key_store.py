"""When this data folder's key store was first found unavailable (TD-5420).

A run that cannot use the key store (the keychain locked, failing, or with
no secret service running; or, with ``audit.key_store: data_folder``, an
``audit.key`` that cannot be read or made) cannot sign rows, or cannot
tell whether the log was chained before. Its rows are not shown to be
changed, only not verified, so the exports still hand them out, saying
since when (:mod:`tstd.audit_integrity`).

The time is kept in ``audit.key-store-unavailable`` in the data folder,
0600, written once and never replaced, so it stays the first time. It
holds a time and nothing else. It is removed when the chain begins with a
key over the folder's rows. Like ``audit.key``, it protects only against
someone who cannot write the data folder.
"""

from __future__ import annotations

import contextlib
import os
import time
from pathlib import Path

from .audit_files import publish_private
from .audit_key import Answer, Resolved
from .logging import get_logger

log = get_logger("tstd.audit_key_store")

UNAVAILABLE_FILE = "audit.key-store-unavailable"
#: The keychain answers after which this run could not use it.
_NOT_USABLE: frozenset[Answer] = frozenset({"locked", "no_service", "error"})
#: More than this is not a record this module wrote; it is not read whole.
_MAX = 256


def store_unavailable(found: Resolved) -> bool:
    """Whether the key store could not be used when ``found`` was resolved.

    Not a computer with no keychain at all (``unavailable``): there the
    folder is the key store, and only a key that could not be had counts.
    """
    return found.key is None or found.keychain_answer in _NOT_USABLE


def note_unavailable(data_dir: Path) -> None:
    """Record now as the first time, unless a time is recorded. Never raises."""
    path = data_dir / UNAVAILABLE_FILE
    if path.exists() or path.is_symlink():
        return
    try:
        publish_private(path, f"unavailable {int(time.time())}\n")
    except OSError as exc:
        log.warning(
            "the time the audit key store became unavailable could not be recorded",
            extra={"extra_fields": {"error": exc.strerror or type(exc).__name__}},
        )


def unavailable_since(data_dir: Path | None) -> float | None:
    """The recorded time, or None when there is none or it cannot be read."""
    if data_dir is None:
        return None
    path = data_dir / UNAVAILABLE_FILE
    try:
        with path.open("rb") as f:
            text = f.read(_MAX).decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    word, _, stamp = text.strip().partition(" ")
    if word != "unavailable" or not stamp.isdigit():
        return None
    return float(stamp)


def clear_unavailable(data_dir: Path) -> None:
    """The chain began with a key: the folder's key store is usable. Never raises."""
    with contextlib.suppress(OSError):
        os.unlink(data_dir / UNAVAILABLE_FILE)
