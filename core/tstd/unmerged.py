"""The files a turn's git commands could not merge, for how the job ends (TD-5580).

``git merge``, ``pull``, ``rebase``, ``cherry-pick`` and ``stash pop`` can leave a file
with both versions in it, between ``<<<<<<<`` and ``>>>>>>>``. The command's exit code may
be behind a pipe, and the agent may say nothing of it, so a job ended as done with files
that no program can read. git's index knows such a file until somebody adds it. A file
that git could not merge before the turn's first such command is the person's own matter,
and is not named.

One that the last ending named stays named until it is solved (TD-5605): as this job's when
the message goes on with it or speaks of the file, and once as from before under another job.
"""

from __future__ import annotations

import os
import re
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path
from typing import Any

from .file_changes import MAX_READ_BYTES
from .git_raw import run_git
from .shell_edits import line_writes
from .shell_jobs import JOB_READERS

#: Why the ending names such a file.
UNMERGED = "git could not merge it, and the conflict is still open"
#: How the ending cuts a long list of them (work_checks.py, ``named_files``).
_MORE = re.compile(r" and \d+ more\Z")


class UnmergedFiles:
    """What git could not merge in this turn, by the project it stands in."""

    def __init__(self) -> None:
        #: The files that still hold a conflict of this turn's.
        self.left: list[Path] = []
        #: Those of an earlier job, still open, that this one has nothing to do with.
        self.older: list[Path] = []
        #: Whether a command of this turn let git change files.
        self.worked = False
        # What git had not merged when the turn's first command came to a project.
        self._before: dict[Path, frozenset[str]] = {}
        # What it could not merge since.
        self._own: dict[Path, set[str]] = {}

    def place(self) -> dict[str, Any]:
        """It as the chat's row holds it."""
        projects = {
            str(top): [sorted(before), sorted(self._own.get(top, ()))]
            for top, before in self._before.items()
        }
        return {
            "left": [str(file) for file in self.left],
            "older": [str(file) for file in self.older],
            "worked": self.worked,
            "projects": projects,
        }

    def go_on(self, place: Mapping[str, Any]) -> None:
        """Go on from *place* after a restart."""
        self.left = [Path(file) for file in place.get("left", ())]
        self.older = [Path(file) for file in place.get("older", ())]
        self.worked = bool(place.get("worked", self.left))
        for top, (before, own) in place.get("projects", {}).items():
            self._before[Path(top)], self._own[Path(top)] = frozenset(before), set(own)

    async def carry(self, text: str, root: Path, *, own: bool) -> None:
        """Take over the files that the last ending named as *text* and that still hold a
        conflict: as this job's when it is *own*, or as from before."""
        cut = _MORE.search(text) is not None
        for name in _MORE.sub("", text).split(", "):
            top = await _top(_standing(root / name.lstrip("\u2026")))
            if top is None:
                continue
            now, file = await _unmerged(top), root / name
            files = {f for f in now if cut or f"{top / f}".endswith(name.lstrip("\u2026"))}
            if file.is_relative_to(top) and _has_marks(file):
                files.add(file.relative_to(top).as_posix())
            if own and files:
                self._before.setdefault(top, now - files)
                self._own.setdefault(top, set()).update(files)
            into = self.left if own else self.older
            into += [top / f for f in sorted(files) if top / f not in into]

    async def before(self, calls: Sequence[tuple[str, Mapping[str, Any]]], root: Path) -> None:
        """Note what is unmerged where *calls* are about to let git change files."""
        for folder in _by_git(calls, root):
            self.worked = True
            top = await _top(folder)
            if top is not None and top not in self._before:
                self._before[top] = await _unmerged(top)

    async def after(self, calls: Sequence[tuple[str, Mapping[str, Any]]], root: Path) -> None:
        """Look again once *calls* have run, when git was among them or something is left."""
        if self.older:
            tops = {file: await _top(_standing(file)) for file in self.older}
            open_now = {top / f for top in {*tops.values()} if top for f in await _unmerged(top)}
            self.older = [file for file in self.older if file in open_now or _has_marks(file)]
        if not self._before:
            return
        reads_job = any(name in JOB_READERS for name, _ in calls)
        if not (self.left or reads_job or _by_git(calls, root)):
            return
        left: list[Path] = []
        for top, before in self._before.items():
            now = await _unmerged(top)
            own = self._own.setdefault(top, set())
            own |= now - before
            left += [top / file for file in sorted(own) if file in now or _has_marks(top / file)]
        self.left = left
        self.older = [file for file in self.older if file not in left]


def _by_git(calls: Sequence[tuple[str, Mapping[str, Any]]], root: Path) -> Collection[Path]:
    """The folders where *calls* let git change files that they do not name."""
    commands = [str(a.get("command") or "") for name, a in calls if name == "shell"]
    return dict.fromkeys(
        root / write.file
        for command in commands
        if "git" in command
        for write in line_writes(command, root).writes
        if write.by_git
    )


async def _git(folder: Path, *args: str) -> bytes:
    """What git prints, or nothing when it cannot say."""
    from .tools.shell import sanitized_env

    try:
        code, out, _ = await run_git(folder, *args, env=sanitized_env())
    except (OSError, TimeoutError):  # no git, no such folder
        return b""
    return out if code == 0 else b""


def _standing(file: Path) -> Path:
    """The folder of *file*, or the nearest one above it that is there."""
    return next((folder for folder in file.parents if folder.is_dir()), file.parent)


async def _top(folder: Path) -> Path | None:
    said = os.fsdecode(await _git(folder, "rev-parse", "--show-toplevel")).strip("\r\n")
    return Path(said) if said else None


async def _unmerged(top: Path) -> frozenset[str]:
    """The files of the project *top* that git has not merged. Read from its index alone."""
    listed = os.fsdecode(await _git(top, "ls-files", "--unmerged", "-z"))
    return frozenset(entry.partition("\t")[2] for entry in listed.split("\0") if entry)


def _has_marks(file: Path) -> bool:
    """Whether both versions stand in *file*, one below the other, as git writes them."""
    try:
        if file.is_symlink() or file.stat().st_size > MAX_READ_BYTES:
            return False
        lines = file.read_bytes().splitlines()
    except OSError:
        return False
    seen = 0
    for line in lines:
        if line.startswith(b"<<<<<<< "):
            seen = 1
        elif seen == 1 and line == b"=======":
            seen = 2
        elif seen == 2 and line.startswith(b">>>>>>> "):
            return True
    return False
