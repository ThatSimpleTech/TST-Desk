"""The files a turn's git commands could not merge, for how the job ends (TD-5580).

``git merge``, ``pull``, ``rebase``, ``cherry-pick`` and ``stash pop`` can leave a file
with both versions in it, between ``<<<<<<<`` and ``>>>>>>>``. The command's exit code may
be behind a pipe, and the agent may say nothing of it, so a job ended as done with files
that no program can read. git's index knows such a file until somebody adds it. A file
that git could not merge before the turn's first such command is the person's own matter,
and is not named.
"""

from __future__ import annotations

import os
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path
from typing import Any

from .git_raw import run_git
from .shell_edits import line_writes
from .step_undo import MAX_COPY_BYTES

#: Why the ending names such a file.
UNMERGED = "git could not merge it, and the conflict is still open"


class UnmergedFiles:
    """What git could not merge in this turn, by the project it stands in."""

    def __init__(self) -> None:
        #: The files that still hold a conflict of this turn's.
        self.left: list[Path] = []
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
        return {"left": [str(file) for file in self.left], "projects": projects}

    def go_on(self, place: Mapping[str, Any]) -> None:
        """Go on from *place* after a restart."""
        self.left = [Path(file) for file in place.get("left", ())]
        for top, (before, own) in place.get("projects", {}).items():
            self._before[Path(top)], self._own[Path(top)] = frozenset(before), set(own)

    async def before(self, calls: Sequence[tuple[str, Mapping[str, Any]]], root: Path) -> None:
        """Note what is unmerged where *calls* are about to let git change files."""
        for folder in _by_git(calls, root):
            top = await _top(folder)
            if top is not None and top not in self._before:
                self._before[top] = await _unmerged(top)

    async def after(self, calls: Sequence[tuple[str, Mapping[str, Any]]], root: Path) -> None:
        """Look again once *calls* have run, when git was among them or something is left."""
        if not self._before:
            return
        reads_job = any(name == "shell_job_output" for name, _ in calls)
        if not (self.left or reads_job or _by_git(calls, root)):
            return
        left: list[Path] = []
        for top, before in self._before.items():
            now = await _unmerged(top)
            own = self._own.setdefault(top, set())
            own |= now - before
            left += [top / file for file in sorted(own) if file in now or _has_marks(top / file)]
        self.left = left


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
        if file.is_symlink() or file.stat().st_size > MAX_COPY_BYTES:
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
