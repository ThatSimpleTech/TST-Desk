"""Put what a chat's own copy holds somewhere before its folder goes (TD-5532).

Merging back takes what the copy has checked out, on whatever branch that
is, and copies the results git ignores into the main checkout. A helper's
copy leaves its work on its branch for the parent to take. Either way,
commits on no branch get one, and what can go nowhere else keeps the
folder on disk, by name.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from .data_writes import write_off_loop
from .git_raw import checked_git, filter_pins, run_git
from .worktree import SessionWorktree, WorktreeChanges, WorktreeError, commit_all, uncommitted
from .worktree_commits import Head, WorkLine, branch_tip, head_of, is_ancestor
from .worktree_results import bring, shown

#: Names spelled out in one message; the rest are a number.
_NAMES_SHOWN = 12


def name_list(names: Sequence[str]) -> str:
    more = len(names) - _NAMES_SHOWN
    listed = ", ".join(names[:_NAMES_SHOWN])
    return f"{listed} and {more} more" if more > 0 else listed


def question(wt: SessionWorktree, found: WorktreeChanges) -> str:
    """What closing *wt* would touch, and the choices.

    One sentence for uncommitted files and commits on its own branch. With
    work elsewhere or ignored results it is a line each, so nothing is
    removed that was not named (TD-5532).
    """
    files = f"{found.files} changed file{'s' if found.files != 1 else ''}"
    plain = not found.ignored and all(n.here and n.branch == wt.branch for n in found.lines)
    if plain:
        parts = [files] if found.files else []
        if found.commits:
            parts.append(f"{found.commits} commit{'s' if found.commits != 1 else ''}")
        return (
            f"The worktree on {wt.branch} has {' and '.join(parts)}. "
            "Keep it, merge it back, or remove it."
        )
    rows = [files] if found.files else []
    for line in found.lines:
        elsewhere = "" if line.here else " (not checked out: Merge back leaves it there)"
        rows.append(line.words() + elsewhere)
    for own_repo, where in ((False, "git ignores"), (True, "in a repository of its own")):
        entries = [entry for entry in found.ignored if entry.own_repo is own_repo]
        count = sum(len(entry.files) for entry in entries)
        if count:
            names = name_list([name for entry in entries for name in entry.names()])
            rows.append(f"{count} file{'s' if count != 1 else ''} {where}: {names}")
    listed = "\n".join(f"• {row}" for row in rows)
    return f"The worktree on {wt.branch} has:\n{listed}\nKeep it, merge it back, or remove it."


@dataclass(frozen=True)
class Settled:
    """What became of a copy's work."""

    note: str
    folder_stays: bool  # it has the only copy of something
    branch_stays: bool  # its own branch has commits nothing else has


async def _unfinished(top: Path, env: Mapping[str, str]) -> str | None:
    """The operation the main checkout is in the middle of, if any."""
    out = await checked_git(top, "rev-parse", "--git-dir", env=env)
    git_dir = top / os.fsdecode(out.strip())
    for name, what in (
        ("MERGE_HEAD", "a merge"),
        ("CHERRY_PICK_HEAD", "a cherry-pick"),
        ("REVERT_HEAD", "a revert"),
        ("rebase-merge", "a rebase"),
        ("rebase-apply", "a rebase"),
    ):
        if await asyncio.to_thread(os.path.lexists, git_dir / name):
            return what
    return None


async def _merge(top: Path, head: Head, env: Mapping[str, str]) -> str:
    """Merge *head* into the main checkout, or raise with nothing changed there."""
    name = shown(head.branch) if head.branch is not None else head.commit[:7]
    busy = await _unfinished(top, env)
    if busy is not None:
        raise WorktreeError(f"The main checkout is in the middle of {busy}. Finish it first.")
    # By commit: a tag may have the branch's name, and git would take the tag.
    rc, out, err = await run_git(
        top, "merge-tree", "--write-tree", "--quiet", "HEAD", head.commit, env=env
    )
    if rc == 1:
        raise WorktreeError(
            f"{name} would conflict with the main checkout. Keep the worktree and merge it by hand."
        )
    if rc != 0:
        raise WorktreeError(f"git merge-tree failed: {err.decode('utf-8', 'replace').strip()}")
    pins = await filter_pins(top, env)
    rc, _out, err = await run_git(
        top, *pins, "merge", "--no-edit", "-m", f"Merge {name} (TST Desk)", head.commit, env=env
    )
    if rc != 0:
        await run_git(top, "merge", "--abort", env=env)
        detail = err.decode("utf-8", "replace").strip() or os.fsdecode(out).strip()
        raise WorktreeError(f"git merge failed, nothing was changed: {detail}")
    if head.branch is None:
        return f"Merged the commits up to {name}, which were on no branch, into the main checkout."
    return f"Merged {name} into the main checkout."


async def _on_a_branch(
    top: Path, branch: str, lines: Iterable[WorkLine], env: Mapping[str, str]
) -> list[WorkLine]:
    """*lines*, each on a branch: one that no branch holds gets ``<branch>-2`` and on."""
    held = []
    number = 2
    for line in lines:
        while line.branch is None:
            name = f"{branch}-{number}"
            number += 1
            if await branch_tip(top, name, env) is None:
                await checked_git(top, "branch", "--no-track", name, line.tip, env=env)
                line = replace(line, branch=name)
        held.append(line)
    return held


def _not_taken(lines: Iterable[WorkLine], what: str) -> list[str]:
    return [f"Also {line.words()}, {what}; that branch stays." for line in lines]


async def _only_here(
    folder: Path, ignored: Sequence[str], env: Mapping[str, str]
) -> tuple[str, ...]:
    """Names of what nothing but the folder holds, its work being committed.

    A repository the agent made inside the copy is still uncommitted then:
    git takes no files from one.
    """
    return (*ignored, *(shown(path) for path in await uncommitted(folder, env)))


async def merge_back(
    wt: SessionWorktree, found: WorktreeChanges, message: str, env: Mapping[str, str]
) -> Settled:
    """Commit the worktree's changes and merge what it has checked out into the main checkout.

    Refused, with the main checkout untouched, when it is mid-merge or
    mid-rebase, when the merge would conflict, or when it has local
    changes the merge would overwrite.
    """
    top, folder = Path(wt.repo_top), Path(wt.path)
    there = await asyncio.to_thread(folder.is_dir)
    if there:
        await commit_all(folder, message, env)
    head = await head_of(top, folder, env)
    own = await branch_tip(top, wt.branch, env)
    if head is None and own is not None:
        head = Head(own, wt.branch)
    said = []
    if head is not None and not await is_ancestor(top, head.commit, "HEAD", env):
        said.append(await _merge(top, head, env))
    elif any(line.here for line in found.lines):
        said.append("The main checkout already had the commits checked out here.")
    rest = await _on_a_branch(top, wt.branch, (n for n in found.lines if not n.here), env)
    brought: list[str] = []
    left: tuple[str, ...] = ()
    if there:
        brought, behind = await write_off_loop(bring, found.ignored, folder, top)
        left = await _only_here(folder, behind, env)
    if brought:
        said.append(f"Copied what git ignores into the project: {name_list(brought)}.")
    if not said:
        said.append("Nothing was merged.")
    said += _not_taken(rest, "not merged")
    if left:
        said.append(f"The folder {wt.path} stays: it has the only copy of {name_list(left)}.")
    return Settled(
        note=" ".join(said),
        folder_stays=bool(left),
        branch_stays=own is not None and not await is_ancestor(top, own, "HEAD", env),
    )


@dataclass(frozen=True)
class Parked:
    """Where a helper's work is, once :func:`park` has seen to it."""

    branch: str  # holds what the copy had checked out
    commit: str | None
    others: tuple[str, ...]  # sentences about its other lines of commits
    only_here: tuple[str, ...]  # names of what just the folder holds


async def park(
    top: Path,
    folder: Path,
    branch: str,
    found: WorktreeChanges,
    message: str,
    env: Mapping[str, str],
) -> Parked:
    """Commit a helper's changes and see that a branch has them, for the parent to take.

    That is the copy's own *branch* wherever it can be: a helper that
    committed on a branch of its own, or on none, has *branch* moved up to
    there, so the review and the note that read it see the work.
    """
    await commit_all(folder, message, env)
    head = await head_of(top, folder, env)
    own = await branch_tip(top, branch, env)
    holds = branch
    if head is not None and head.commit != own:
        if own is None or await is_ancestor(top, own, head.commit, env):
            await checked_git(top, "branch", "--no-track", "-f", branch, head.commit, env=env)
        else:
            line = WorkLine(head.commit, 0, head.branch)
            holds = (await _on_a_branch(top, branch, [line], env))[0].branch or branch
    rest = await _on_a_branch(top, branch, (n for n in found.lines if not n.here), env)
    return Parked(
        branch=holds,
        commit=head.commit if head is not None else own,
        others=tuple(_not_taken(rest, f"not in {shown(holds)}")),
        only_here=await _only_here(folder, [n for e in found.ignored for n in e.names()], env),
    )


__all__ = ["Parked", "Settled", "merge_back", "name_list", "park", "question"]
