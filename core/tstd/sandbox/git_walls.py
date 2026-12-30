"""Which parts of a project's git a command in the closed-off space may write (TD-5592).

``git commit``, ``stash``, ``merge`` and ``rebase`` write all over ``.git``, so it is open in
a chat's lasting space. Shut in there is what tells git outside to run something, or where to
read that from: ``config`` and ``hooks``; ``commondir``, which sends git to another folder for
both; ``config.worktree``; ``worktrees`` and ``modules``, whose folders have settings of their
own. The open ``.git`` is a mount point, so it can't be renamed, and neither can they.

A wall needs something to stand on. What is missing is made before the space opens and goes
with it (``box_names``): an empty folder, a ``config.worktree`` with a remark in it, and a
``commondir`` that says ``.``, which is what git takes for granted without one.

A chat's own copy (a linked worktree) keeps its commits in the repository it came from. Of
that one the objects, the branches and their logs are open, and the copy's own folder.

Those settings can name more files to take settings from (``include.path``), often one of the
project that everybody shares. Such a file is shut too, wherever ``.git`` lies
(:func:`taken_in`).

A link is the way out that no mount can shut: git outside follows one in ``logs/HEAD`` and
writes into the file it leads to. Git makes none itself, so a new one is taken away
(:func:`links_in`).
"""

from __future__ import annotations

import contextlib
import os
import stat
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

HELD_TEXT = "# Held by TST Desk while its closed-off space is open.\n"
#: What a missing file says while it is held.
HELD_FILES = {"commondir": ".\n", "config.worktree": HELD_TEXT}
HELD_FOLDERS = ("hooks", "worktrees", "modules")


@dataclass(frozen=True)
class GitWalls:
    """What is open of one project's git, and what is shut in it. Later ones lie over earlier."""

    open: tuple[Path, ...]
    shut: tuple[Path, ...]
    #: The folders whose own entries, and those whose whole trees, must hold no new link.
    flat: tuple[Path, ...]
    deep: tuple[Path, ...]

    @property
    def missing(self) -> list[Path]:
        """What there is no wall for yet."""
        return [path for path in self.shut if not os.path.lexists(path)]

    @property
    def ready(self) -> bool:
        """Whether each wall has something real to stand on: a link could be replaced."""
        return all(_kind(path) in (stat.S_IFREG, stat.S_IFDIR) for path in self.shut)


def _kind(path: Path) -> int:
    with contextlib.suppress(OSError):
        return stat.S_IFMT(path.lstat().st_mode)
    return 0


def _is_folder(path: Path) -> bool:
    return _kind(path) == stat.S_IFDIR


def _is_file(path: Path) -> bool:
    return _kind(path) == stat.S_IFREG


def _named_in(file: Path, beside: Path, prefix: str = "") -> Path | None:
    """The folder or file that *file* names in its one line, seen from *beside*."""
    with contextlib.suppress(OSError):
        line = file.read_text(encoding="utf-8", errors="surrogateescape").strip()
        if line.startswith(prefix) and "\n" not in line:
            return (beside / line.removeprefix(prefix).strip()).resolve()
    return None


def _of_copy(project: Path) -> GitWalls | None:
    """The walls for a linked worktree, if it is one and its repository says so too."""
    private = _named_in(project / ".git", project, "gitdir:")
    if private is None or private.parent.name != "worktrees":
        return None
    common = private.parent.parent
    # ``.git`` lies in the project, so it may say anything: only what git itself wrote into
    # the repository opens a part of it.
    if (
        _named_in(private / "gitdir", private) != (project / ".git").resolve()
        or _named_in(private / "commondir", private) != common
        or not _is_file(common / "config")
    ):
        return None
    shared = [common / "objects", common / "refs", common / "logs" / "refs"]
    deep = [path for path in shared[1:] if _is_folder(path)]
    return GitWalls(
        open=(*(path for path in shared if _is_folder(path)), private),
        shut=tuple(private / name for name in ("commondir", "gitdir", "config.worktree")),
        flat=(private,),
        deep=(*deep, private / "logs"),
    )


def git_walls(project: Path) -> GitWalls | None:
    """The walls for the repository of *project*; None where all of ``.git`` stays shut.

    It does when it isn't a repository of the project's own: empty or half made, a link, or
    a submodule, whose git lies in another project.
    """
    git = project / ".git"
    if _is_file(git):
        return _of_copy(project)
    if not (_is_folder(git) and _is_file(git / "config") and os.path.lexists(git / "HEAD")):
        return None
    return GitWalls(
        open=(git,),
        shut=tuple(git / name for name in ("config", *HELD_FOLDERS, *HELD_FILES)),
        flat=(git,),
        deep=(git / "logs", git / "refs"),
    )


def above(folder: Path) -> Path | None:
    """The top of the repository that *folder* lies in."""
    return next((p for p in (folder, *folder.parents) if os.path.lexists(p / ".git")), None)


def common_folder(top: Path) -> Path | None:
    """The git folder that *top* says it has, and that all copies of it share."""
    mark = top / ".git"
    with contextlib.suppress(OSError, UnicodeDecodeError):
        if mark.is_dir():
            return mark.resolve()
        line = mark.read_text(encoding="utf-8").strip()
        if line.startswith("gitdir:"):
            private = (top / line.removeprefix("gitdir:").strip()).resolve()
            common = private / "commondir"
            return (private / common.read_text().strip()).resolve() if common.exists() else private
    return None


@dataclass(frozen=True)
class Taken:
    """The files of a project that its git takes settings from, there or not."""

    files: tuple[Path, ...] = ()
    #: The folders on the way to them, outermost first: renamed, one could make room for another.
    ways: tuple[Path, ...] = ()

    @property
    def missing(self) -> list[Path]:
        """What can be held in its place until the space ends."""
        return [p for p in self.files if not os.path.lexists(p) and _is_folder(p.parent)]


def taken_in(project: Path) -> Taken:
    """What the settings of git in *project* include that a command in there could write."""
    project = project.resolve()
    top = above(project)
    common = common_folder(top) if top is not None else None
    if common is None:
        return Taken()
    files: dict[Path, None] = {}
    look = [common / "config", project / ".git" / "config.worktree"]
    while look:
        file = look.pop()
        for name in _includes(file):
            path = Path(os.path.normpath(file.parent / Path(name).expanduser()))
            # A link on the way there can't be held in its place.
            if path in files or not path.is_relative_to(project) or path.resolve() != path:
                continue
            files[path] = None
            look.append(path)
    ways = {way for path in files for way in path.parents if way != project}
    return Taken(
        tuple(files),
        tuple(sorted((way for way in ways if way.is_relative_to(project)), key=lambda w: w.parts)),
    )


def _includes(file: Path) -> list[str]:
    """The names of the files that the settings in *file* include, under a condition too."""
    from ..git_safe import git_command  # it puts these walls in front of git

    with contextlib.suppress(OSError):
        if b"include" not in file.read_bytes().lower():
            return []
        names = r"^include(if\..*)?\.path$"
        said = subprocess.run(
            git_command("config", "--file", str(file), "-z", "--get-regexp", names),
            capture_output=True,
            stdin=subprocess.DEVNULL,
            check=False,
        )
        rows = os.fsdecode(said.stdout).split("\0")
        return [row.partition("\n")[2] for row in rows if "\n" in row]
    return []


def _entries(folder: Path, deep: bool) -> Iterator[os.DirEntry[str]]:
    folders = [os.fspath(folder)]
    while folders:
        with contextlib.suppress(OSError), os.scandir(folders.pop()) as entries:
            for entry in entries:
                yield entry
                if deep and entry.is_dir(follow_symlinks=False):
                    folders.append(entry.path)


def links_in(walls: GitWalls) -> set[str]:
    """Every link where git writes without asking what stands there."""
    trees = [(folder, False) for folder in walls.flat] + [(folder, True) for folder in walls.deep]
    return {
        entry.path
        for folder, deep in trees
        for entry in _entries(folder, deep)
        if entry.is_symlink()
    }


__all__ = [
    "HELD_FILES",
    "HELD_FOLDERS",
    "HELD_TEXT",
    "GitWalls",
    "Taken",
    "above",
    "common_folder",
    "git_walls",
    "links_in",
    "taken_in",
]
