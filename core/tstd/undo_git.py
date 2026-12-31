"""Reading a repository's ``.git`` without git: branches, copies, and whose it is (TD-5585).

Not every computer has git, and the undo store must read a ``.git`` as it was
at a point as well as the one on the disk.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

#: Reads one file of the project as it was: its bytes, or None.
Reader = Callable[[bytes], bytes | None]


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


__all__ = ["Reader", "branch_ref", "commit_of", "head", "repository_of"]
