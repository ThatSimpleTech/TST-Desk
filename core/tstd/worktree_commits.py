"""Where the commits made in a chat's own copy are (TD-5532).

The copy starts on a branch TST Desk made, but an agent often makes a
branch of its own, or checks out a tag or an older commit and works from
there on no branch at all. So a copy is judged by where it stands, and by
the places it stood and committed before it moved on: git's log of the
copy's ``HEAD`` names those. That log goes with the copy, and with it the
last trace of a commit no branch holds.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from .git_raw import checked_git, run_git
from .worktree_results import shown

_HEADS = "refs/heads/"
#: How git's log of ``HEAD`` words a checkout or switch, in every language.
_MOVED = "checkout: moving from "
#: And a branch put on another commit: by a reset, or started again there
#: (``checkout -B``, ``switch -C``).
_NO_BRANCH = "(no branch)"  # git's own words, in every language
_RESET = ("reset: moving to ", "branch: Reset to ")
#: And the first commit of a branch with no past (``checkout --orphan``), the
#: only trace of the move there (TD-5581).
_BEGUN = "commit (initial)"


@dataclass(frozen=True)
class Head:
    """What a copy has checked out: a commit, and the branch if there is one."""

    commit: str
    branch: str | None


@dataclass(frozen=True)
class WorkLine:
    """Commits made in the copy, and the branch that holds them."""

    tip: str
    commits: int
    branch: str | None = None  # None: no branch holds them
    subject: str = ""  # of the last one, when no branch names them
    here: bool = False  # what the copy has checked out, so what a merge takes

    def words(self) -> str:
        many = f"{self.commits} commit{'s' if self.commits != 1 else ''}"
        if self.branch is not None:
            return f"{many} on the branch {shown(self.branch)}"
        return f"{many} on no branch: {self.tip[:7]} {self.subject}".rstrip()


async def head_of(repo_top: Path, path: Path, env: Mapping[str, str]) -> Head | None:
    """The copy's ``HEAD``, read from the repository: a folder deleted by hand has one too.

    ``None`` when git knows no such copy, or it stands before a first commit.
    """
    end = b"\0"
    rc, out, _err = await run_git(repo_top, "worktree", "list", "--porcelain", "-z", env=env)
    if rc != 0:  # git before 2.36 has no -z here (TD-5581)
        end = b"\n"
        out = await checked_git(repo_top, "worktree", "list", "--porcelain", env=env)
    wanted = await asyncio.to_thread(os.path.realpath, path)
    for block in out.split(end * 2):
        fields = dict(os.fsdecode(line).partition(" ")[::2] for line in block.split(end) if line)
        where = fields.get("worktree")
        if where is None or await asyncio.to_thread(os.path.realpath, where) != wanted:
            continue
        commit = fields.get("HEAD", "")
        if not commit.strip("0"):
            return None
        branch = fields.get("branch", "")
        return Head(commit, branch.removeprefix(_HEADS) if branch.startswith(_HEADS) else None)
    return None


async def branch_tip(repo_top: Path, branch: str, env: Mapping[str, str]) -> str | None:
    rc, out, _err = await run_git(
        repo_top, "rev-parse", "--verify", "-q", f"{_HEADS}{branch}^{{commit}}", env=env
    )
    return out.decode().strip() if rc == 0 and out.strip() else None


async def is_ancestor(repo_top: Path, old: str, new: str, env: Mapping[str, str]) -> bool:
    rc, _out, _err = await run_git(repo_top, "merge-base", "--is-ancestor", old, new, env=env)
    return rc == 0


async def _count(
    repo_top: Path, since: str, tip: str, besides: list[str], env: Mapping[str, str]
) -> int:
    """Commits on *tip* that neither *since* nor any of *besides* has."""
    out = await checked_git(repo_top, "rev-list", "--count", tip, "--not", since, *besides, env=env)
    return int(out)


async def _named(repo_top: Path, tip: str, hint: str, env: Mapping[str, str]) -> str | None:
    """A branch that holds *tip*: *hint* if it does, else the first by name."""
    out = await checked_git(
        repo_top, "for-each-ref", "--contains", tip, "--format=%(refname)", _HEADS, env=env
    )
    names = [n.removeprefix(_HEADS) for n in os.fsdecode(out).splitlines() if n]
    return hint if hint in names else next(iter(names), None)


async def _left_places(path: Path, base: str, env: Mapping[str, str]) -> list[tuple[str, str, str]]:
    """``(arrived at, left at, branch or commit left)`` for each place ``HEAD`` moved on from.

    A checkout leaves a place, and so does a branch begun with no past, and
    a reset, or a branch started again elsewhere, that takes commits off the
    branch. Not when the same
    files were committed again after it: that is how several commits are
    made into one. An amend or a rebase writes its commits anew, so what
    they replace is not counted.
    """
    rc, out, _err = await run_git(
        path, "log", "-g", "-z", "--format=%H %T %gs", "HEAD", "--", env=env
    )
    if rc != 0:
        return []  # the user keeps no such log: only where it stands is known
    log = [e.split(" ", 2) for e in reversed(os.fsdecode(out).split("\0")) if e]  # oldest first
    places = []
    arrived = at = base
    files = ""
    for i, (commit, tree, what) in enumerate(log):
        if what.startswith(_MOVED):
            places.append((arrived, at, what.removeprefix(_MOVED).partition(" to ")[0]))
            arrived = commit
        elif what.startswith(_BEGUN):
            places.append((arrived, at, ""))
            arrived = base
        elif (
            what.startswith(_RESET)
            and files not in [later for _commit, later, _what in log[i:]]
            and not await is_ancestor(path, at, commit, env)
        ):
            places.append((arrived, at, ""))
        at, files = commit, tree
    return places


async def work_lines(
    repo_top: Path, path: Path, branch: str, base: str, env: Mapping[str, str]
) -> tuple[WorkLine, ...]:
    """Every line of commits the copy holds that its starting commit *base* did not.

    First what is checked out, then the copy's own *branch*, then what was
    committed at a place the copy has left since.
    """
    found: list[WorkLine] = []
    seen: list[str] = []

    async def add(since: str, tip: str, hint: str, *, here: bool = False) -> None:
        commits = await _count(repo_top, since, tip, seen, env)
        if commits == 0:
            return
        name = await _named(repo_top, tip, hint, env)
        subject = ""
        if name is None:
            out = await checked_git(repo_top, "log", "-1", "--format=%s", tip, "--", env=env)
            subject = shown(os.fsdecode(out).strip())
        found.append(WorkLine(tip, commits, name, subject, here))
        seen.append(tip)

    head = await head_of(repo_top, path, env)
    if head is not None:
        await add(base, head.commit, head.branch or "", here=True)
    own = await branch_tip(repo_top, branch, env)
    if own is not None:
        await add(base, own, branch)
    if await asyncio.to_thread(path.is_dir):
        for since, tip, hint in await _left_places(path, base, env):
            await add(since, tip, hint)
    return tuple(found)


async def _been_on(path: Path, env: Mapping[str, str]) -> tuple[int, set[str]]:
    """When the copy at *path* was made, and the branches it left for another place."""
    rc, out, _err = await run_git(
        path, "log", "-g", "-z", "--date=unix", "--format=%gd %gs", "HEAD", "--", env=env
    )
    if rc != 0:
        return 0, set()
    since, left = 0, set()
    for entry in os.fsdecode(out).split("\0"):  # newest first
        when, _space, what = entry.partition(" ")
        with contextlib.suppress(ValueError):
            since = int(when.partition("{")[2].rstrip("}"))
        if what.startswith(_MOVED):
            left |= {*what.removeprefix(_MOVED).split(" to ", 1), _NO_BRANCH}
    return since, left


async def stashes(
    repo_top: Path, path: Path, branches: Iterable[str], env: Mapping[str, str]
) -> int:
    """How many entries of the project's stash list were made in the copy at *path*.

    ``git stash`` in a copy puts the work in the list the whole project
    shares, so it outlives the copy (TD-5581). An entry names the branch it
    was made on: one of *branches*, or one the copy has been on (TD-5605).
    """
    rc, out, _err = await run_git(
        repo_top, "log", "-g", "-z", "--format=%ct %gs", "refs/stash", "--", env=env
    )
    if rc != 0:
        return 0  # no list
    since, left = await _been_on(path, env) if await asyncio.to_thread(path.is_dir) else (0, set())
    made_on = tuple(f"{how} {name}: " for name in {*branches, *left} for how in ("WIP on", "On"))
    entries = (entry.partition(" ") for entry in os.fsdecode(out).split("\0") if entry)
    return sum(int(when) >= since and what.startswith(made_on) for when, _space, what in entries)


__all__ = ["Head", "WorkLine", "branch_tip", "head_of", "is_ancestor", "stashes", "work_lines"]
