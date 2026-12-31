"""What TST Desk writes itself in a project's ``.tst`` folder (TD-5581).

The log of decisions and the copies of attached pictures name commands and
folders of this computer, and the agent's or the person's next ``git add -A``
took them into a commit. The first time one is written in a git project, the
project's ``.git/info/exclude`` is told to leave them out: that file is this
clone's own and no part of the project. Rules, skills, settings and notes are
the project's and stay visible, and a file the project already tracks is
tracked as before.

Only files are read and written here, no git is run.
"""

from __future__ import annotations

import os
from pathlib import Path

from .held_folder import held
from .logging import get_logger

log = get_logger("tstd.own_files")

#: Below ``.tst``: the log of decisions, each chat's throwaway folder and the
#: copies of attached pictures.
LEFT_OUT = ("autonomy/DECISIONS.md", "scratch/", "attachments/")
_LEAD = "# TST Desk's own files, no part of the project"


def _common_git_dir(folder: Path) -> Path | None:
    """The git folder of the repository *folder* lies in, shared by its worktrees."""
    for at in (folder, *folder.parents):
        found = at / ".git"
        if not found.exists():
            continue
        if found.is_file():
            pointer = found.read_text(encoding="utf-8").removeprefix("gitdir:").strip()
            found = at / pointer
        common = found / "commondir"
        if common.is_file():
            found = found / common.read_text(encoding="utf-8").strip()
        found = Path(os.path.realpath(found))
        return found if (found / "HEAD").is_file() else None
    return None


def leave_out_of_commits(workspace: str | Path) -> None:
    """Name :data:`LEFT_OUT` in the ``info/exclude`` of *workspace*'s repository.

    Lines already there are not written again. Never raises: the file that is
    being written matters more than its place in git's lists.
    """
    try:
        git = _common_git_dir(Path(os.path.realpath(workspace)))
        if git is None:
            return
        exclude = git / "info" / "exclude"
        if Path(os.path.realpath(exclude)) != exclude:  # a link: not this repository's file
            return
        text = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
        there = set(text.splitlines())
        lines = [f"**/.tst/{own}" for own in LEFT_OUT]
        missing = [line for line in lines if line not in there]
        if not missing:
            return
        start = "\n" if text and not text.endswith("\n") else ""
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        with held(exclude.parent, git, make=True) as folder:
            fd = os.open(folder / exclude.name, flags, 0o666)
        with open(fd, "a", encoding="utf-8", newline="\n") as f:
            f.write(start + "\n".join([_LEAD, *missing]) + "\n")
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        fields = {"extra_fields": {"error": str(exc)}}
        log.warning("could not leave the app's own files out of commits", extra=fields)


def without_own_lines(exclude: bytes) -> bytes:
    """An ``info/exclude`` without what :func:`leave_out_of_commits` wrote into it."""
    own = {_LEAD, *(f"**/.tst/{name}" for name in LEFT_OUT)}
    return b"\n".join(line for line in exclude.splitlines() if line.decode("latin-1") not in own)


def leave_out_old_log(workspace: str | Path) -> None:
    """The same for a project whose log of decisions an older version began."""
    if (Path(workspace) / ".tst" / LEFT_OUT[0]).is_file():
        leave_out_of_commits(workspace)
