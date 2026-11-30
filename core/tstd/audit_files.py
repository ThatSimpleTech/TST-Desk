"""Small private files in the data folder (TD-5420): publishing and reading them.

The audit key, the "chain begun" record and the notes are each written
whole, owner-only, and never over a file already there.

Review round 5, defect 3: every audit side file (the outages file, the
keychain-keyed record, the note) is opened only as a regular file, without
waiting (a FIFO would block ``open`` or ``read`` forever) and without
following a symbolic link (one to ``/dev/zero`` would be read without
limit), and read only up to a size cap. One that is not a regular file is
never read or written: the caller ignores it and Doctor names it.
"""

from __future__ import annotations

import contextlib
import errno
import os
import stat
import tempfile
from pathlib import Path
from typing import Literal

#: What is at a side file's path: nothing, a regular file read whole, something
#: that is not a regular file, a regular file that cannot be read, or one
#: larger than its cap (not read).
SideState = Literal["absent", "ok", "not_regular", "unreadable", "too_large"]

_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_READ = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | _NOFOLLOW
_APPEND = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NONBLOCK", 0) | _NOFOLLOW


def side_kind(path: Path) -> SideState:
    """What is at ``path``, from its own entry (a link is not followed). Opens nothing."""
    try:
        mode = os.lstat(path).st_mode
    except FileNotFoundError:
        return "absent"
    except OSError:
        return "unreadable"
    return "ok" if stat.S_ISREG(mode) else "not_regular"


def read_side_file(path: Path, cap: int) -> tuple[SideState, bytes]:
    """``path``'s bytes when it is a regular file of at most ``cap`` bytes. Never blocks.

    The type is checked before opening and again on the open file, so a
    file swapped for a FIFO in between is not read either.
    """
    kind = side_kind(path)
    if kind != "ok":
        return kind, b""
    try:
        fd = os.open(path, _READ)
    except FileNotFoundError:
        return "absent", b""
    except OSError as exc:
        return ("not_regular" if exc.errno == errno.ELOOP else "unreadable"), b""
    try:
        with os.fdopen(fd, "rb") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                return "not_regular", b""
            data = f.read(cap + 1)
    except OSError:
        return "unreadable", b""
    return ("too_large", b"") if len(data) > cap else ("ok", data)


def append_side_file(path: Path, text: str) -> None:
    """Append ``text`` to ``path`` (made 0600), a regular file only. Never blocks; raises OSError.

    A FIFO, a device or a link is refused before opening, and again once
    open, before anything is written.
    """
    if side_kind(path) == "not_regular":
        raise OSError(errno.EINVAL, "not a regular file")
    fd = os.open(path, _APPEND, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(errno.EINVAL, "not a regular file")
        os.write(fd, text.encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)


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
    sync_dir(path.parent)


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


def sync_dir(folder: Path) -> None:
    # The new name survives a crash too. Not every platform can open a folder.
    with contextlib.suppress(OSError):
        fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
