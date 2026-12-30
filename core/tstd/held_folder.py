"""A folder of the project held open while the app writes in it (TD-5592).

A program in a chat's closed-off space can put a link where a folder of the project was, after
the app looked at the path and before it writes, and swap the two in a loop until it hits. The
app writes outside the space, so the file would land wherever the link leads. Here the way to
the folder is opened part by part and never through a link (``undo_place``), and whatever takes
its place meanwhile, the name one gets goes on leading to that folder.

That name works where a space does, on Linux. Elsewhere it is the folder's own.
"""

from __future__ import annotations

import contextlib
import errno
import os
import secrets
import shutil
import sys
from collections.abc import Iterator
from pathlib import Path

from .undo_place import reach

_LINUX = sys.platform == "linux"
_NEW = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)


@contextlib.contextmanager
def held(folder: Path, top: Path, *, make: bool = False) -> Iterator[Path]:
    """*folder* below *top*, under a name to use until the end. *make* it if it is missing.

    A link on the way counts where it leads when this is called, if that is below *top*.

    Raises:
        NotADirectoryError: A link leads out of *top*, or took a folder's place just now.
        FileNotFoundError: It isn't there.
    """
    if not _LINUX:
        if make:
            folder.mkdir(parents=True, exist_ok=True)
        yield folder
        return
    whole, real = top.resolve(), folder.resolve()
    if not real.is_relative_to(whole):
        raise NotADirectoryError(errno.ENOTDIR, "a link leads out of the project", str(folder))
    here = reach(os.fsencode(whole))
    try:
        for part in map(os.fsencode, real.relative_to(whole).parts):
            if make and here.lstat(part) is None:
                with contextlib.suppress(FileExistsError):
                    here.mkdir(part)
            try:
                deeper = here.folder(part)
            except NotADirectoryError as e:
                raise NotADirectoryError(e.errno, e.strerror, str(folder)) from None
            here.close()
            here = deeper
        yield Path(os.fsdecode(here.path(b"")))
    finally:
        here.close()


def put(folder: Path, name: str, data: bytes) -> None:
    """Write the file *name* in the folder, over what is there: a link too, and not through it."""
    half = folder / f".{name}.{secrets.token_hex(4)}.tmp"
    try:
        with os.fdopen(os.open(half, _NEW, 0o666), "wb") as file:
            file.write(data)
        os.replace(half, folder / name)
    except BaseException:
        with contextlib.suppress(OSError):
            half.unlink()
        raise


def not_through(path: Path, top: Path) -> str:
    """What the person is told where :func:`leads_out` holds."""
    name = path.relative_to(top).as_posix()
    return f"{name} lies behind a link that leads out of the project. TST Desk does not write there"


def leads_out(path: Path, top: Path) -> bool:
    """Whether a link leads *path* out of the project *top*, where a space is or was open.

    A commit made in there can hold any link, and a merge puts it in the project. Without a
    space a link is the person's own, and the app follows it.
    """
    from .sandbox.git_outside import has_walls

    return has_walls(top) and not path.resolve().is_relative_to(top.resolve())


def open_own(path: Path, top: Path, flags: int) -> int:
    """Open the app's own file *path* of the project *top* for writing, its folder made.

    Raises:
        OSError: Among others where :func:`leads_out` holds.
    """
    from .sandbox.git_outside import has_walls

    flags |= os.O_CREAT | getattr(os, "O_BINARY", 0)
    if not has_walls(top):
        path.parent.mkdir(parents=True, exist_ok=True)
        return os.open(path, flags, 0o666)
    real = path.resolve()
    with held(real.parent, top, make=True) as folder:
        return os.open(folder / real.name, flags | os.O_NOFOLLOW, 0o666)


def write_own(path: Path, top: Path, text: str) -> None:
    """Write the app's own file *path* as :func:`open_own` opens it."""
    fd = open_own(path, top, os.O_WRONLY | os.O_TRUNC)
    with open(fd, "w", encoding="utf-8") as file:
        file.write(text)


def copy_entry(source: Path, target: Path) -> None:
    """Copy a file with its rights and times to *target*, which is new; a link as a link.

    What a link leads to is neither read nor written, also when it comes just now.
    """
    if not _LINUX:
        shutil.copy2(source, target, follow_symlinks=False)
        return
    try:
        # Not to wait for a pipe that nobody writes to.
        come = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as e:
        if e.errno != errno.ELOOP:
            raise
        os.symlink(os.readlink(source), target)
        return
    try:
        go = os.open(target, _NEW, 0o600)
        try:
            shutil.copy2(f"/proc/self/fd/{come}", f"/proc/self/fd/{go}")
        finally:
            os.close(go)
    finally:
        os.close(come)


__all__ = ["copy_entry", "held", "leads_out", "not_through", "open_own", "put", "write_own"]
