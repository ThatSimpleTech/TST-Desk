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
from collections.abc import Container, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from .data_writes import write_off_loop
from .git_raw import GitRawError, checked_git, filter_pins, run_git
from .git_stage import index_bytes, take_back, tracked_blobs
from .repo_checks import pre_commit
from .worktree import SessionWorktree, WorktreeChanges, WorktreeError, commit_all, uncommitted
from .worktree_commits import Head, WorkLine, branch_tip, head_of, is_ancestor
from .worktree_results import bring, own_tst, shown

UNCHECKED = "The repository's own check (pre-commit) did not run: you merged without it."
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
    count = len(found.paths)
    files = f"{count} changed file{'s' if count != 1 else ''}"
    plain = not found.ignored and all(n.here and n.branch == wt.branch for n in found.lines)
    if plain:
        parts = [files] if count else []
        if found.commits:
            parts.append(f"{found.commits} commit{'s' if found.commits != 1 else ''}")
        return (
            f"The worktree on {wt.branch} has {' and '.join(parts)}. "
            "Keep it, merge it back, or remove it."
        )
    rows = [files] if count else []
    for line in found.lines:
        elsewhere = "" if line.here else " (not checked out: Merge back leaves it there)"
        rows.append(line.words() + elsewhere)
    for where, entries in (
        ("git ignores", [e for e in found.ignored if not (e.own_repo or e.marked)]),
        ("git was told to leave alone", [e for e in found.ignored if e.marked]),
        (
            "in a repository of its own",
            [e for e in found.ignored if e.own_repo and not e.only_here],
        ),
    ):
        many = sum(len(entry.files) for entry in entries)
        if many:
            names = name_list([name for entry in entries for name in entry.names()])
            rows.append(f"{many} file{'s' if many != 1 else ''} {where}: {names}")
    inner = [name for entry in found.ignored if entry.only_here for name in entry.names()]
    if inner:
        rows.append(f"Work in a repository of its own that only this copy has: {name_list(inner)}")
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


class _Conflict(WorktreeError):
    """Both sides changed the same lines."""


async def _blank_notes(top: Path, taken: set[str], env: Mapping[str, str]) -> dict[str, bytes]:
    """Of *taken*, the note files the app made here itself, still with nothing in them.

    git would refuse to write over them, as it does not know them (TD-5605).
    """
    ours = [
        path
        for path in taken
        if "/.tst/memory/" in f"/{path}" and await asyncio.to_thread(own_tst, top, path)
    ]
    known = await tracked_blobs(top, ours, env)
    return {
        path: await asyncio.to_thread((top / path).read_bytes) for path in ours if path not in known
    }


async def _merge(top: Path, head: Head, env: Mapping[str, str]) -> str:
    """Merge *head* into the main checkout, or raise with nothing changed there."""
    name = shown(head.branch) if head.branch is not None else head.commit[:7]
    busy = await _unfinished(top, env)
    if busy is not None:
        raise WorktreeError(f"The main checkout is in the middle of {busy}. Finish it first.")
    # The main checkout's own uncommitted files, which git would not write over.
    changes = await checked_git(
        top, "diff", "--name-only", "--no-renames", "-z", f"HEAD...{head.commit}", env=env
    )
    taken = {os.fsdecode(path) for path in changes.split(b"\0") if path}
    in_the_way = [path for path in await uncommitted(top, env) if path in taken]
    if in_the_way:
        files = name_list([shown(path) for path in in_the_way])
        raise WorktreeError(
            f"The main checkout has changes of its own in {files}, not committed there. "
            "Commit or move them there first, or leave the file out here. Nothing was changed."
        )
    conflict = _Conflict(
        f"{name} would conflict with the main checkout. Keep the worktree and merge it by hand."
    )
    # By commit: a tag may have the branch's name, and git would take the tag.
    # Tried without the main checkout first. Git before 2.38 can't do that
    # (any other exit than 0 and 1): the merge itself says it then, and is
    # taken back (TD-5581).
    rc, _out, _err = await run_git(top, "merge-tree", "--write-tree", "HEAD", head.commit, env=env)
    if rc == 1:
        raise conflict
    pins = await filter_pins(top, env)
    blank = await _blank_notes(top, taken, env)
    for note in blank:
        await write_off_loop((top / note).unlink)
    rc, out, err = await run_git(
        top, *pins, "merge", "--no-edit", "-m", f"Merge {name} (TST Desk)", head.commit, env=env
    )
    if rc != 0:
        for note, text in blank.items():
            await write_off_loop((top / note).write_bytes, text)
        clash = await checked_git(top, "ls-files", "--unmerged", "-z", env=env)
        await run_git(top, "merge", "--abort", env=env)
        if clash:
            raise conflict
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
    wt: SessionWorktree,
    found: WorktreeChanges,
    message: str,
    env: Mapping[str, str],
    files: Container[str] | None = None,
    unchecked: bool = False,
) -> Settled:
    """Commit the worktree's changes and merge what it has checked out into the main checkout.

    Of the changes only *files*, when they are given: the ones the person
    ticked. What is left out keeps the folder. The repository's own
    pre-commit check sees them first (TD-5581), unless the person chose to
    merge without it (*unchecked*, TD-5608).

    Refused, with the main checkout untouched, when that check refuses,
    when the checkout is mid-merge or mid-rebase, when the merge would
    conflict, or when it has local changes the merge would overwrite. The
    copy is then as it was too, its files uncommitted, to choose from again;
    but after a conflict its branch has them, to be merged by hand.
    """
    top, folder = Path(wt.repo_top), Path(wt.path)
    there = await asyncio.to_thread(folder.is_dir)
    notes: list[str] = []

    async def check(repo: Path, index_env: Mapping[str, str]) -> None:
        notes.append(UNCHECKED if unchecked else await pre_commit(repo, index_env))

    before, made = b"", None
    if there:
        before = await index_bytes(folder, env)
        made = await commit_all(folder, message, env, only=files, check=check)
    head = await head_of(top, folder, env)
    own = await branch_tip(top, wt.branch, env)
    if head is None and own is not None:
        head = Head(own, wt.branch)
    said = []
    if head is not None and not await is_ancestor(top, head.commit, "HEAD", env):
        try:
            said.append(await _merge(top, head, env))
        except _Conflict:
            raise  # merged by hand it is, and that takes the commit
        except (WorktreeError, GitRawError):
            if made is not None:  # so that a file can still be left out (TD-5605)
                await take_back(folder, made, before, env)
            raise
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
    said += [note for note in notes if note and made is not None]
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
