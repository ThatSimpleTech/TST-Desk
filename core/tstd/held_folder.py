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


def _rel_under(path: Path, top: Path) -> Path | None:
    """*path* relative to *top* without following symlinks below *top*; None if outside."""
    abs_path = Path(os.path.abspath(path))
    for base in (Path(os.path.abspath(top)), top.resolve()):
        if abs_path.is_relative_to(base):
            return abs_path.relative_to(base)
    return None


def _has_link(path: Path, top: Path) -> bool:
    """Whether any component of *path* below *top* (including *path* itself) is a symlink."""
    rel = _rel_under(path, top)
    if rel is None:
        return True
    cur = top.resolve()
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            return True
    return False


@contextlib.contextmanager
def held(folder: Path, top: Path, *, make: bool = False, follow: bool = True) -> Iterator[Path]:
    """*folder* below *top*, under a name to use until the end. *make* it if it is missing.

    When *follow* is true (default), a link on the way counts where it leads when this is called,
    if that is below *top*. When *follow* is false, no symlink below *top* is followed at all.

    Raises:
        NotADirectoryError: A link leads out of *top*, or stands where a folder must be.
        FileNotFoundError: It isn't there.
    """
    if not _LINUX:
        if not follow and _has_link(folder, top):
            raise NotADirectoryError(errno.ENOTDIR, "a link is in the way", str(folder))
        if make:
            folder.mkdir(parents=True, exist_ok=True)
        yield folder
        return
    whole = top.resolve()
    if follow:
        real = folder.resolve()
        if not real.is_relative_to(whole):
            raise NotADirectoryError(errno.ENOTDIR, "a link leads out of the project", str(folder))
        parts = real.relative_to(whole).parts
    else:
        rel = _rel_under(folder, top)
        if rel is None:
            raise NotADirectoryError(errno.ENOTDIR, "a link leads out of the project", str(folder))
        parts = rel.parts
    here = reach(os.fsencode(whole))
    try:
        for part in map(os.fsencode, parts):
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
    """Whether a link redirects the app's own *path* in *top*.

    A commit made in a space or cloned from elsewhere can hold symlinks — either leading outside
    *top* or pointing into guarded files inside *top* (such as ``.git/hooks`` or ``AGENTS.md``).
    Without a space, a person's own symlink to a folder outside *top* is still followed, while an
    in-project symlink under *top* is never followed.
    """
    from .sandbox.git_outside import has_walls

    whole = top.resolve()
    try:
        real = path.resolve()
    except RuntimeError:
        return True
    if has_walls(top):
        return not real.is_relative_to(whole) or _has_link(path, top)
    return real.is_relative_to(whole) and _has_link(path, top)


def _has_dangling_link(path: Path) -> bool:
    """Whether any prefix of *path* is a symlink whose target does not exist."""
    cur = Path(os.path.abspath(path))
    return any(p.is_symlink() and not p.exists() for p in (cur, *cur.parents))


def open_own(path: Path, top: Path, flags: int) -> int:
    """Open the app's own file *path* of the project *top* for writing, its folder made.

    Opens part-by-part from *top* without following symlinks below *top* (and with ``O_NOFOLLOW``
    on the leaf), except when no closed-off space has opened for *top* and a folder link leads to
    a person's own directory outside *top*.

    Raises:
        OSError: Among others where :func:`leads_out` holds.
    """
    from .sandbox.git_outside import has_walls, walled_root

    flags |= os.O_CREAT | getattr(os, "O_BINARY", 0)
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    whole = top.resolve()
    walled = has_walls(top)
    if walled:
        wall = walled_root(top)
        if wall is not None and (not whole.is_relative_to(wall.resolve()) or _has_link(top, wall)):
            raise NotADirectoryError(errno.ENOTDIR, "a link leads out of the project", str(path))
    try:
        inside = path.resolve().is_relative_to(whole)
    except RuntimeError:
        inside = True
    if not walled and not inside:
        path.parent.mkdir(parents=True, exist_ok=True)
        return os.open(path, flags | nofollow, 0o666)
    rel = _rel_under(path, top)
    if rel is None or not rel.parts:
        raise NotADirectoryError(errno.ENOTDIR, "a link leads out of the project", str(path))
    if not walled and not whole.exists() and not _has_dangling_link(top):
        whole.mkdir(parents=True, exist_ok=True)
    with held(whole / rel.parent, whole, make=True, follow=False) as folder:
        return os.open(folder / rel.name, flags | nofollow, 0o666)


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
