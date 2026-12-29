"""The objects of a project's own ``.git``, kept so that a ruined history comes back (TD-5585).

git never changes an object once it is written, and deletes one only when it
tidies up. So each is linked: a second name in the store, which takes no room
as long as git has the object too. The few other files of ``.git`` (branches,
the index, the settings) change, and are kept like the project's small files.

What git writes again by itself (``multi-pack-index``, ``commit-graph``) is
left out. A folder is listed only when its time says that something in it is
new, so a look at a large history costs a few hundred ``stat`` calls.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import stat
import time
from collections.abc import Callable
from pathlib import Path

from .undo_big import clone, room_for
from .undo_pack import digest
from .undo_scan import WINDOWS, Unreadable, racy

#: Reads one file of the project as it was: its bytes, or None.
Reader = Callable[[bytes], bytes | None]

_NOT_OBJECTS = (b"tmp_", b"incoming-", b"multi-pack-index", b"commit-graph")


def _is_object(folder: bytes, name: bytes) -> bool:
    if folder == b"info":
        return name == b"alternates"  # where a clone finds the rest of its objects
    return not name.startswith(_NOT_OBJECTS) and not name.endswith(b".lock")


class GitObjects:
    """The kept objects of one pack's repositories. The caller holds a lock around it."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self._seen: dict[bytes, int] = {}  # a folder of objects, and its time when it was listed

    def _home(self, objects: bytes) -> bytes:
        return os.fsencode(self.folder) + b"/" + digest(objects).hex().encode()

    def keep(self, objects: bytes) -> int:
        """Link what is new in the object store *objects* (absolute); how many were new."""
        home, new, stack = self._home(objects), 0, [b""]
        named = Path(os.fsdecode(home) + ".path")
        if not named.exists():
            named.parent.mkdir(parents=True, exist_ok=True)
            named.write_bytes(objects)
        while stack:
            rel = stack.pop()
            here = objects + b"/" + rel if rel else objects
            try:
                st = os.stat(here)
                # A folder's own time moves with every name in it, but not
                # with one in a folder below: those are looked at each time.
                known = self._seen.get(here) == st.st_mtime_ns
                if known and rel:
                    continue
                began = time.time_ns()
                with os.scandir(here) as listing:
                    entries = list(listing)
            except FileNotFoundError:
                continue
            except OSError as e:
                raise Unreadable("read") from e
            target = home + b"/" + rel if rel else home
            os.makedirs(target, exist_ok=True)
            kept = set(os.listdir(target))
            nested = False
            for entry in entries:
                if entry.is_dir(follow_symlinks=False):
                    nested = True
                    stack.append(rel + b"/" + entry.name if rel else entry.name)
                elif entry.name not in kept and _is_object(rel, entry.name):
                    new += _second_name(entry.path, target + b"/" + entry.name)
            if not nested and not racy(st, began):
                self._seen[here] = st.st_mtime_ns
        return new

    def stores_in(self, git: bytes) -> list[bytes]:
        """The object stores that were kept from the ``.git`` folder *git* (absolute)."""
        stores = [p.read_bytes() for p in self.folder.glob("*.path")]
        return [objects for objects in stores if objects.startswith(git + b"/")]

    def bring_back(self, objects: bytes) -> int:
        """Put back every kept object that the store *objects* lacks; how many it lacked."""
        home, back = self._home(objects), 0
        for here, _folders, names in os.walk(home):
            rel = os.path.relpath(here, home)
            target = objects if rel == b"." else objects + b"/" + rel.replace(b"\\", b"/")
            os.makedirs(target, exist_ok=True)
            there = set(os.listdir(target))
            for name in names:
                if name not in there:
                    back += _second_name(here + b"/" + name, target + b"/" + name)
        return back

    def drop(self, objects_gone_before: float | None) -> None:
        """Let go of objects that git deleted before that time; None lets go of all.

        A file's change time moves when git deletes its own name for it. Windows
        keeps no such time: there the objects stay until all are let go.
        """
        self._seen.clear()
        if objects_gone_before is None:
            shutil.rmtree(self.folder, ignore_errors=True)
            return
        if WINDOWS:
            return
        for here, _folders, names in os.walk(self.folder):
            for name in names:
                path = os.path.join(here, name)
                with contextlib.suppress(OSError):
                    st = os.lstat(path)
                    if st.st_nlink == 1 and st.st_ctime < objects_gone_before:
                        os.unlink(path)


def _second_name(source: bytes, target: bytes) -> int:
    """Link, else clone, else copy. 0 when git deleted the object just now."""
    try:
        os.link(source, target, follow_symlinks=False)
        return 1
    except FileNotFoundError:
        return 0
    except (OSError, NotImplementedError):
        pass
    try:
        if clone(source, target):
            return 1
        size = os.lstat(source)
        if not stat.S_ISREG(size.st_mode):
            return 0
        if not room_for(Path(os.fsdecode(target)).parent, size.st_size):
            raise Unreadable("room")
        half = target + b".half"  # a kill must not leave half an object under its name
        shutil.copyfile(source, half)
        shutil.copymode(source, half)
        os.replace(half, target)
    except FileNotFoundError:
        return 0
    return 1


def branch_ref(read: Reader, folder: bytes) -> bytes | None:
    """The branch that the repository or copy *folder* stands on: ``refs/heads/…``."""
    line = (read(folder + b"/HEAD") or b"").strip()
    return line[5:].strip() if line.startswith(b"ref: ") else None


def commit_of(read: Reader, git: bytes, ref: bytes) -> bytes | None:
    """The commit of a branch in the repository *git*; None before its first."""
    loose = read(git + b"/" + ref)
    if loose is not None:
        return loose.strip()
    for row in (read(git + b"/packed-refs") or b"").splitlines():
        commit, _, name = row.partition(b" ")
        if name == ref:
            return commit
    return None


def head(read: Reader, git: bytes) -> tuple[str | None, str | None]:
    """The branch and the commit that the repository *git* (``…/.git``) stood on."""
    text = read(git + b"/HEAD")
    if text is None:
        return None, None
    ref = branch_ref(read, git)
    if ref is None:
        return None, text.strip().decode("ascii", "replace")  # no branch: a commit by itself
    commit = commit_of(read, git, ref)
    branch = ref.removeprefix(b"refs/heads/").decode("utf-8", "replace")
    return branch, commit.decode("ascii", "replace") if commit else None


def other_copies(git: bytes) -> dict[bytes, tuple[bytes | None, bytes | None]]:
    """The repository's other copies that are there now, each with its branch and its commit."""

    def read(path: bytes) -> bytes | None:
        try:
            with open(path, "rb") as handle:
                return handle.read()
        except OSError:
            return None

    try:
        names = os.listdir(git + b"/worktrees")
    except OSError:
        return {}
    found = {}
    for name in names:
        ref = branch_ref(read, git + b"/worktrees/" + name)
        found[name] = (ref, commit_of(read, git, ref) if ref else None)
    return found


def repository_of(folder: Path) -> Path:
    """Which repository *folder* belongs to: its common ``.git``, or the folder itself.

    Read from the disk without git, which not every computer has. A chat's own
    copy names its repository in ``.git`` (a file) and ``commondir``.
    """
    for here in (folder, *folder.parents):
        mark = here / ".git"
        try:
            if mark.is_dir():
                return mark.resolve() if (mark / "HEAD").exists() else folder
            if not mark.is_file():
                continue
            named = mark.read_text(encoding="utf-8", errors="surrogateescape")
            private = here / named.partition("gitdir:")[2].strip()
            common = private / "commondir"
            if common.is_file():
                return (private / common.read_text(encoding="utf-8").strip()).resolve()
            return private.resolve()
        except (OSError, ValueError):
            return folder
    return folder


__all__ = ["GitObjects", "branch_ref", "head", "other_copies", "repository_of"]
