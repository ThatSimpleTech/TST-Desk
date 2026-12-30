"""A git worktree per session (TD-5126): the git side.

Two sessions in one repository used to share one working tree, so each
saw the other's half-made edits and a test run in one broke the other.
Now a session in a git repository gets its own worktree, on a new branch
from the main checkout's ``HEAD``, in a folder outside the repository.

Every git call goes through :func:`tstd.git_raw.run_git`, so hooks,
fsmonitor and implicit bare repos stay off (TD-5108), and every call
that writes or reads the working tree pins the configured filter drivers
off (TD-5157). The checkout of a new worktree is one of those calls: a
file a filter would rewrite (git-lfs, for one) is checked out as git
stores it. ``worktree.setup`` (``git lfs pull``, say) is the user's way
to run their own filters there.

This module knows git and the file system only. What a worktree holds is
counted here (its commits by :mod:`tstd.worktree_commits`, the files git
ignores by :mod:`tstd.worktree_results`), and :mod:`tstd.worktree_close`
puts it somewhere before the folder goes. Which sessions get a worktree,
and what happens to the session around these calls, is
:mod:`tstd.worktree_session`.
"""

from __future__ import annotations

import asyncio
import os
import re
from collections.abc import Container, Mapping
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, Literal

from . import kept_edits
from .clip_text import keep_end
from .data_writes import write_off_loop
from .git_raw import GitRawError, checked_git, filter_pins, run_git
from .git_stage import IndexCheck, commit_on_head
from .held_folder import copy_entry, held
from .memory_store import memory_dir
from .proc_lifecycle import finish_subprocess
from .worktree_commits import WorkLine, work_lines
from .worktree_results import (
    IgnoredResult,
    ignored_results,
    inner_repos,
    marked_edits,
    names_to_tick,
    own_tst,
    record_given,
)

#: Branches the daemon creates for worktrees: ``tst/wt/<name>``.
BRANCH_PREFIX = "tst/wt/"
#: Gitignore-syntax list of ignored files to copy into each new worktree.
INCLUDE_FILE = Path(".tst") / "worktree-include"
#: The workspace config, copied over when the repository does not track it.
WORKSPACE_CONFIG = Path(".tst") / "config.yaml"

_ADD_TIMEOUT = 300.0
#: The most ``check_out`` may take: its three git calls' own timeouts.
CHECK_OUT_LIMIT = 3 * _ADD_TIMEOUT
_SETUP_NOTE_CHARS = 2000

SetupState = Literal["none", "running", "ok", "failed", "skipped"]
CloseAction = Literal["keep", "merge", "remove"]


class WorktreeError(RuntimeError):
    """A worktree step failed; the message is fit to show the user."""


@dataclass(frozen=True)
class RepoSpot:
    """Where a workspace sits in its repository."""

    top: Path  # the main checkout's top folder
    prefix: str  # the workspace below ``top``, posix, "" at the top
    head: str  # the commit ``HEAD`` names
    in_head: bool = True  # ``HEAD`` has ``prefix``; a worktree would have its files


@dataclass
class SessionWorktree:
    """One session's worktree, as the daemon keeps and persists it."""

    path: str  # the worktree's top folder
    branch: str
    project: str  # the workspace the user opened; the rail groups by it
    repo_top: str  # the main checkout's top folder
    prefix: str  # the project below ``repo_top``; the session works there
    base: str  # the commit the branch started from
    main_dirty: int = 0  # changed paths in the main checkout at creation
    setup: SetupState = "none"
    setup_note: str = ""
    # git tracks the workspace config here. When it does not, the worktree
    # holds a copy of the project's file and TST Desk saves to the project's.
    config_tracked: bool = False
    # TD-5187: False until the files are checked out. ``git worktree add``
    # makes the folder at once; the checkout runs after the session opens.
    filled: bool = True

    @property
    def busy(self) -> bool:
        """The checkout or the setup command is still running."""
        return self.setup == "running" or not self.filled

    @property
    def root(self) -> Path:
        """The session's working folder: the project's spot in the worktree."""
        return Path(self.path) / self.prefix if self.prefix else Path(self.path)

    def to_record(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_record(cls, data: Mapping[str, Any] | None) -> SessionWorktree | None:
        """Rebuild from a store row; ``None`` for no row or a garbled one."""
        if not isinstance(data, Mapping):
            return None
        try:
            found = cls(**{k: data[k] for k in cls.__dataclass_fields__ if k in data})
        except TypeError:
            return None
        if found.setup == "running":
            # A restart cut the setup command off: say so rather than spin.
            found = replace(found, setup="failed", setup_note="Setup was cut off by a restart.")
        return found


@dataclass(frozen=True)
class WorktreeChanges:
    """What a worktree holds that its base did not."""

    paths: tuple[str, ...]  # uncommitted, untracked included, ignored not
    lines: tuple[WorkLine, ...] = ()  # its commits, wherever they are (TD-5532)
    ignored: tuple[IgnoredResult, ...] = ()  # results git says nothing about (TD-5532)

    @property
    def files(self) -> int:
        return len(self.paths)

    @property
    def commits(self) -> int:
        return sum(line.commits for line in self.lines)

    @property
    def changed(self) -> bool:
        return bool(self.files or self.lines or self.ignored)


def branch_for(name: str) -> str:
    return f"{BRANCH_PREFIX}{name}"


def folder_for(folder: Path, top: Path, name: str) -> Path:
    """``<folder>/<repo folder name>-<name>``, the name made path-safe."""
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", top.name).strip("-.") or "repo"
    return folder / f"{stem}-{name}"


async def find_repo(workspace: Path, env: Mapping[str, str]) -> RepoSpot | None:
    """The workspace's repository, or ``None`` when there is no worktree to make.

    ``None`` for a folder outside git, a bare repository, and a repository
    with no commit yet (there is no ``HEAD`` to branch from). ``in_head``
    is False for a folder ``HEAD`` does not have (new, untracked or
    ignored): a worktree's copy of it would be empty.
    """
    rc, out, _err = await run_git(
        workspace, "rev-parse", "--is-inside-work-tree", "--show-toplevel", "--show-prefix", env=env
    )
    if rc != 0:
        return None
    lines = os.fsdecode(out).splitlines()
    if len(lines) < 2 or lines[0].strip() != "true":
        return None
    prefix = lines[2].strip().rstrip("/") if len(lines) > 2 else ""
    rc, out, _err = await run_git(
        workspace, "rev-parse", "--verify", "-q", "HEAD^{commit}", env=env
    )
    if rc != 0 or not out.strip():
        return None
    head = out.decode().strip()
    top = await asyncio.to_thread(Path(lines[1].strip()).resolve)
    in_head = True
    if prefix:
        # ``<rev>:<path>`` reads the path from the top, whatever the cwd.
        rc, out, _err = await run_git(top, "cat-file", "-t", f"{head}:{prefix}", env=env)
        in_head = rc == 0 and out.strip() == b"tree"
    return RepoSpot(top=top, prefix=prefix, head=head, in_head=in_head)


async def _status(
    top: Path, env: Mapping[str, str], *, ignored: bool = False
) -> list[tuple[str, str]]:
    """``(XY, path)`` per changed path: untracked listed file by file.

    TST Desk's own untracked ``.tst`` files are left out. The ``.tst/memory``
    templates, the copied ``.tst/config.yaml``, the decisions ledger and
    attachment copies appear in every worktree. They neither make one
    "changed" nor travel back in a merge, where an untracked copy in the
    main checkout would stop it. Anything else there is the person's and
    counts: a rule, a skill, a note, a plan (TD-5581).

    With *ignored*, ignored paths come too, as ``!!``: a folder git ignores
    whole is one path, ending in ``/``.
    """
    pins = await filter_pins(top, env)
    out = await checked_git(
        top,
        *pins,
        "status",
        "--porcelain=v1",
        "-z",
        "--no-renames",
        "--untracked-files=all",
        "--ignore-submodules=dirty",
        *(("--ignored=matching",) if ignored else ()),
        env=env,
    )
    found: list[tuple[str, str]] = []
    for entry in out.split(b"\0"):
        if len(entry) > 3:
            xy, path = entry[:2].decode("ascii", "replace"), os.fsdecode(entry[3:])
            if xy != "??" or not own_tst(top, path):
                found.append((xy, path))
    return found


async def _ignored_entries(top: Path, env: Mapping[str, str]) -> list[str]:
    return [path for xy, path in await _status(top, env, ignored=True) if xy == "!!"]


async def note_given(wt: SessionWorktree, env: Mapping[str, str]) -> None:
    """Record what git ignores in *wt* before the agent's first turn (TD-5532).

    What ``.tst/worktree-include`` copied in and what the setup command
    made is no result of the chat, as long as nobody changes it.
    """
    top = Path(wt.path)
    entries = [
        *await _ignored_entries(top, env),
        *await inner_repos(top, env),
        *await marked_edits(top, env),
    ]
    await record_given(top, entries, env)


async def main_dirty_count(top: Path, env: Mapping[str, str]) -> int:
    """Changed paths in the main checkout that a new worktree will not have."""
    return len(await _status(top, env))


async def add_worktree(
    spot: RepoSpot, path: Path, branch: str, env: Mapping[str, str], *, checkout: bool = True
) -> None:
    """``git worktree add -b <branch> <path> <HEAD>`` with filter drivers pinned off.

    ``checkout=False`` adds ``--no-checkout``: the folder and branch only,
    in milliseconds. :func:`check_out` fills it in later (TD-5187).
    """
    if await asyncio.to_thread(path.exists):
        raise WorktreeError(f"{path} already exists")
    await write_off_loop(path.parent.mkdir, parents=True, exist_ok=True)
    pins = await filter_pins(spot.top, env)
    rc, _out, err = await run_git(
        spot.top,
        *pins,
        "worktree",
        "add",
        "--quiet",
        *(() if checkout else ("--no-checkout",)),
        "-b",
        branch,
        str(path),
        spot.head,
        env=env,
        timeout=_ADD_TIMEOUT,
    )
    if rc != 0:
        detail = err.decode("utf-8", "replace").strip()
        raise WorktreeError(
            f"git worktree add failed: {detail}" if detail else "git worktree add failed"
        )


async def check_out_part(wt_top: Path, rel: str, env: Mapping[str, str]) -> bool:
    """Check out one folder of ``HEAD`` into a ``--no-checkout`` worktree.

    False when ``HEAD`` has no such folder. The session's config lives in
    ``.tst``, and the wall is built from it before the rest is checked out.
    """
    pins = await filter_pins(wt_top, env)
    rc, _out, _err = await run_git(
        wt_top, *pins, "checkout", "--quiet", "HEAD", "--", rel, env=env, timeout=_ADD_TIMEOUT
    )
    return rc == 0


async def check_out(wt_top: Path, env: Mapping[str, str]) -> None:
    """Check out every file of ``HEAD`` into a ``--no-checkout`` worktree.

    The index becomes ``HEAD``'s, so the worktree reads as clean. A file
    already there is left alone: the ``.tst`` folder checked out first, a
    setting saved to it since, or an ignored file copied in. A tracked file
    changed that way then shows as a change, which it is.
    """
    pins = await filter_pins(wt_top, env)
    await checked_git(wt_top, *pins, "read-tree", "HEAD", env=env, timeout=_ADD_TIMEOUT)
    listed = await checked_git(wt_top, "ls-files", "-z", env=env, timeout=_ADD_TIMEOUT)
    names = [n for n in listed.split(b"\0") if n]
    missing = await asyncio.to_thread(
        lambda: [n for n in names if not os.path.lexists(wt_top / os.fsdecode(n))]
    )
    if not missing:
        return
    rc, _out, err = await run_git(
        wt_top,
        *pins,
        "checkout-index",
        "--stdin",
        "-z",
        env=env,
        stdin=b"".join(n + b"\0" for n in missing),
        timeout=_ADD_TIMEOUT,
    )
    if rc != 0:
        detail = err.decode("utf-8", "replace").strip()
        raise WorktreeError(f"git checkout failed: {detail}" if detail else "git checkout failed")


async def copy_included(main_top: Path, include: Path, wt_top: Path, env: Mapping[str, str]) -> int:
    """Copy ignored files that ``include`` names from the main checkout. Returns the count.

    ``include`` uses gitignore syntax, read from the repository's top like
    ``.git/info/exclude``. A file is copied only when git also ignores it,
    so a tracked or plain untracked file is never duplicated. A file the
    worktree already has is left alone; a symlink is copied as a link.
    """
    if not await asyncio.to_thread(include.is_file):
        return 0
    out = await checked_git(
        main_top,
        "ls-files",
        "-z",
        "--others",
        "--ignored",
        f"--exclude-from={include}",
        env=env,
    )
    candidates = [os.fsdecode(n) for n in out.split(b"\0") if n and not n.endswith(b"/")]
    return await _copy_ignored(main_top, wt_top, candidates, env)


async def copy_notes(
    main_top: Path, project: Path, wt_top: Path, prefix: str, env: Mapping[str, str]
) -> int:
    """Copy the project's notes git ignores (TD-5605). Returns the count.

    A note git knows comes with the checkout. With ``.tst/`` in a
    ``.gitignore`` none does, and a chat in its own copy never saw them.
    """
    notes = await asyncio.to_thread(lambda: sorted(memory_dir(project).glob("*.md")))
    below = [
        "/".join((*filter(None, [prefix]), note.relative_to(project).as_posix())) for note in notes
    ]
    return await _copy_ignored(main_top, wt_top, below, env)


async def _copy_ignored(
    main_top: Path, wt_top: Path, candidates: list[str], env: Mapping[str, str]
) -> int:
    if not candidates:
        return 0
    rc, out, err = await run_git(
        main_top,
        "check-ignore",
        "-z",
        "--stdin",
        env=env,
        stdin=b"".join(os.fsencode(c) + b"\0" for c in candidates),
    )
    if rc not in (0, 1):
        raise WorktreeError(f"git check-ignore failed: {err.decode('utf-8', 'replace').strip()}")
    ignored = [os.fsdecode(n) for n in out.split(b"\0") if n]
    return await write_off_loop(_copy_files, main_top, wt_top, ignored)


def _copy_files(src_top: Path, dst_top: Path, rels: list[str]) -> int:
    copied = 0
    for rel in rels:
        parts = Path(rel).parts
        if not parts or ".." in parts or Path(rel).is_absolute():
            continue
        src, dst = src_top / rel, dst_top / rel
        if os.path.lexists(dst) or not os.path.lexists(src):
            continue
        with held(src.parent, src_top) as come, held(dst.parent, dst_top, make=True) as go:
            copy_entry(come / src.name, go / dst.name)
        copied += 1
    return copied


async def run_setup(
    command: str,
    cwd: Path,
    env: Mapping[str, str],
    timeout: float,  # noqa: ASYNC109 - passed to finish_subprocess
) -> tuple[bool, str]:
    """Run the setup command once in *cwd*. ``(ok, the output's tail)``."""
    proc = await asyncio.create_subprocess_shell(
        command,
        cwd=str(cwd),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        env=dict(env),
    )
    try:
        out, _err = await finish_subprocess(proc, timeout=timeout)
    except TimeoutError:
        return False, f"Setup stopped after {int(timeout)} s: {command}"
    text = keep_end(out.decode("utf-8", "replace").strip(), _SETUP_NOTE_CHARS)
    if proc.returncode == 0:
        return True, text
    return False, f"Setup exited with {proc.returncode}: {command}\n{text}".strip()


async def changes(wt: SessionWorktree, env: Mapping[str, str]) -> WorktreeChanges:
    """What *wt* holds: uncommitted paths, commits wherever they are, ignored results.

    A worktree folder deleted by hand has no files left to count.
    """
    top, here = Path(wt.repo_top), Path(wt.path)
    lines = await work_lines(top, here, wt.branch, wt.base, env)
    if not await asyncio.to_thread(here.is_dir):
        return WorktreeChanges(paths=(), lines=lines)
    listed = await _status(here, env, ignored=True)
    unseen = [*(p for xy, p in listed if xy == "!!"), *await inner_repos(here, env)]
    ignored = await ignored_results(here, top, unseen, env, await marked_edits(here, env))
    paths = tuple(path for xy, path in listed if xy != "!!")
    return WorktreeChanges(paths=paths, lines=lines, ignored=ignored)


async def uncommitted(wt_top: Path, env: Mapping[str, str]) -> list[str]:
    """The changed paths in a worktree that are in no commit."""
    return [path for _xy, path in await _status(wt_top, env)]


async def uncommitted_paths(wt_top: Path, env: Mapping[str, str]) -> list[tuple[str, bool]]:
    """The same, each with whether git does not know the file yet."""
    return [(path, xy == "??") for xy, path in await _status(wt_top, env)]


async def commit_all(
    wt_top: Path,
    message: str,
    env: Mapping[str, str],
    *,
    only: Container[str] | None = None,
    check: IndexCheck | None = None,
) -> str | None:
    """Commit every uncommitted path in a worktree on its branch; ``None`` when clean.

    *only* names the ones to take, as the person saw them (:func:`names_to_tick`):
    what they left out, or was not there yet, stays uncommitted (TD-5581).
    *check* sees the files as they are about to be committed, and may refuse.
    """
    named = names_to_tick(await uncommitted(wt_top, env))
    paths = [wt_top / path for name, path in named.items() if only is None or name in only]
    if not paths:
        return None
    return await commit_on_head(wt_top, paths, message, env=env, check=check)


async def remove(wt: SessionWorktree, env: Mapping[str, str], *, delete_branch: bool) -> None:
    """Remove the worktree folder (and the branch when asked), forcing past changes."""
    top = Path(wt.repo_top)
    if await asyncio.to_thread(Path(wt.path).exists):
        rc, _out, err = await run_git(
            top, "worktree", "remove", "--force", "--force", wt.path, env=env
        )
        if rc != 0:
            detail = err.decode("utf-8", "replace").strip()
            raise WorktreeError(f"git worktree remove failed: {detail}")
    await run_git(top, "worktree", "prune", env=env)
    await write_off_loop(kept_edits.drop, kept_edits.folder_for(Path(wt.path)))
    if delete_branch:
        rc, _out, err = await run_git(top, "branch", "-D", wt.branch, env=env)
        if rc != 0 and b"not found" not in err:
            raise WorktreeError(f"git branch -D failed: {err.decode('utf-8', 'replace').strip()}")


__all__ = [
    "BRANCH_PREFIX",
    "INCLUDE_FILE",
    "WORKSPACE_CONFIG",
    "CloseAction",
    "GitRawError",
    "RepoSpot",
    "SessionWorktree",
    "SetupState",
    "WorktreeChanges",
    "WorktreeError",
    "add_worktree",
    "branch_for",
    "changes",
    "check_out",
    "check_out_part",
    "commit_all",
    "copy_included",
    "copy_notes",
    "find_repo",
    "folder_for",
    "main_dirty_count",
    "note_given",
    "remove",
    "run_setup",
    "uncommitted",
]
