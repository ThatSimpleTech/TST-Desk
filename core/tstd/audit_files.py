"""Publishing a small private file in the data folder (TD-5420).

The audit key, the "chain begun" record and the notes are each written
whole, owner-only, and never over a file already there.
"""

from __future__ import annotations

import contextlib
import os
import tempfile
from pathlib import Path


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
