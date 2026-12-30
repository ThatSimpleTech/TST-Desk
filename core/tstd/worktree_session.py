"""A git worktree per session (TD-5126): the session side.

Which sessions get a worktree, what is copied into it, its setup command,
and what closing one does to the session. The git calls are in
:mod:`tstd.worktree`.

- A session or scheduled job opened on a folder in a git repository gets
  a worktree on ``tst/wt/<id>`` from the main checkout's ``HEAD``, unless
  ``worktree.enabled`` is off in Settings or in the folder's
  ``.tst/config.yaml``. The session then works in the worktree's copy of
  the folder; ``project_path`` is still the folder, so the rail groups the
  session with its project and New chat opens the next one there.
- The workspace config comes along when git does not track it, and a trust
  decision made on those exact bytes carries over (:mod:`tstd.worktree_config`).
- A folder the last commit lacks (new, untracked or ignored) gets no
  worktree: its copy there would be empty. The start screen says why.
  Ignored files ``.tst/worktree-include`` names are copied, and the
  config's ``worktree.setup`` runs once, only from a trusted file.
- Closing keeps, merges back or removes the worktree; an unchanged one is
  always removed. One with changes, commits on any branch or none, or
  results git ignores (TD-5532) is closed only with the user's choice, made
  with those in view. The session then works in the main checkout.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Container
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from .boundary_config import WorktreeSection
from .clip_text import one_line
from .config import ConfigError, WorktreeConfig
from .data_writes import write_off_loop
from .git_raw import GitRawError
from .kept_edits import after_a_kill
from .logging import get_logger
from .protocol import SessionWorktreeInfo, WorktreeState
from .repo_checks import CheckLacksSomething
from .session import Session
from .tools.shell import sanitized_env
from .workspace_trust import TrustStore, read_view
from .worktree import (
    INCLUDE_FILE,
    CloseAction,
    RepoSpot,
    SessionWorktree,
    WorktreeChanges,
    WorktreeError,
    add_worktree,
    branch_for,
    changes,
    check_out,
    check_out_part,
    copy_included,
    copy_notes,
    find_repo,
    folder_for,
    main_dirty_count,
    note_given,
    remove,
    run_setup,
)
from .worktree_close import merge_back, name_list, park, question
from .worktree_commits import stashes
from .worktree_config import carry_config

log = get_logger("tstd.worktree")

_FAILURES = (WorktreeError, GitRawError, OSError, TimeoutError)


class WorktreeCheckLacks(WorktreeError):
    """The repository's own check refused for want of something the copy lacks (TD-5608)."""


class WorktreeHasChanges(Exception):
    """Closing needs the user's choice: the worktree has changes."""

    def __init__(self, wt: SessionWorktree, found: WorktreeChanges) -> None:
        self.found = found
        super().__init__(question(wt, found))


@dataclass(frozen=True)
class WorkspaceWorktree:
    """The ``worktree`` section of a workspace's ``.tst/config.yaml``."""

    enabled: bool = True
    setup: str = ""  # from a file in force only
    setup_held: bool = False  # the file names a setup that is not in force


def _section(data: dict[str, Any] | None) -> WorktreeSection:
    raw = data.get("worktree") if isinstance(data, dict) else None
    try:
        return WorktreeSection.model_validate(raw or {})
    except ValidationError:
        return WorktreeSection()  # an invalid section applies nothing


def workspace_settings(project: str, trust: TrustStore | None) -> WorkspaceWorktree:
    """``enabled`` from the file as written; ``setup`` only once it is trusted."""
    try:
        view = read_view(project, trust)
    except ConfigError:
        return WorkspaceWorktree()
    written = _section(view.data)
    applied = _section(view.effective)
    setup = applied.setup.strip()
    return WorkspaceWorktree(
        enabled=written.enabled,
        setup=setup,
        setup_held=bool(written.setup.strip()) and not setup,
    )


def worktree_folder(config: WorktreeConfig, data_dir: Path) -> Path:
    """``worktree.folder``, or ``worktrees/`` in the data dir when it is empty."""
    folder = config.folder.strip()
    return Path(folder).expanduser() if folder else data_dir / "worktrees"


def info(wt: SessionWorktree | None) -> SessionWorktreeInfo | None:
    """The wire shape of a worktree."""
    if wt is None:
        return None
    return SessionWorktreeInfo(
        branch=wt.branch,
        path=str(wt.root),
        main_dirty=wt.main_dirty,
        setup=wt.setup,
        setup_note=wt.setup_note,
    )


def state_event(sess: Session, note: str = "") -> WorktreeState:
    return WorktreeState(session_id=sess.id, worktree=info(sess.worktree), note=note, seq=1)


def record_root(
    workspace_path: str, record: dict[str, Any] | None
) -> tuple[str, SessionWorktree | None]:
    """Where a stored session works: its worktree's copy of the folder, or the folder."""
    wt = SessionWorktree.from_record(record)
    return (str(wt.root), wt) if wt is not None else (workspace_path, None)


def _not_in_head(spot: RepoSpot) -> str:
    return f"{spot.prefix} is not in the last commit, so a worktree would not have its files."


@dataclass
class Opened:
    """What :func:`open_worktree` made: the worktree, the setup to run, a note."""

    worktree: SessionWorktree | None
    setup: str = ""
    note: str = ""


async def open_worktree(
    project: str,
    name: str,
    *,
    folder: Path,
    trust: TrustStore | None,
) -> Opened:
    """Make a worktree for a session opened on *project*, when one is wanted.

    No worktree, and no note, outside git or when the workspace turns it
    off. A git failure leaves the session in *project* with a note saying so.
    """
    settings = await asyncio.to_thread(workspace_settings, project, trust)
    if not settings.enabled:
        return Opened(None)
    env = sanitized_env()
    try:
        spot = await find_repo(Path(project), env)
    except _FAILURES:
        spot = None
    if spot is None:
        return Opened(None)
    if not spot.in_head:
        return Opened(
            None, note=f"No worktree for this session: {_not_in_head(spot)} It works in {project}."
        )
    path = folder_for(folder, spot.top, name)
    try:
        dirty = await main_dirty_count(spot.top, env)
        # TD-5187: the folder now, its files after the session opens. Only
        # the config folder comes first: the wall is built from it.
        await add_worktree(spot, path, branch_for(name), env, checkout=False)
        await check_out_part(path, f"{spot.prefix}/.tst" if spot.prefix else ".tst", env)
    except _FAILURES as e:
        log.warning(
            "worktree not made",
            extra={"extra_fields": {"workspace_path": project, "error": str(e)}},
        )
        return Opened(None, note=f"No worktree for this session ({e}). It works in {project}.")
    wt = SessionWorktree(
        path=str(path),
        branch=branch_for(name),
        project=project,
        repo_top=str(spot.top),
        prefix=spot.prefix,
        base=spot.head,
        main_dirty=dirty,
        filled=False,
    )
    notes = [f"Working in a new worktree on {wt.branch}."]
    try:
        wt.config_tracked = await write_off_loop(carry_config, project, wt.root, trust)
        await copy_notes(spot.top, Path(project), path, spot.prefix, env)
        copied = await copy_included(spot.top, Path(project) / INCLUDE_FILE, path, env)
        if copied:
            notes.append(
                f"Copied {copied} ignored file{'s' if copied != 1 else ''} "
                f"from {INCLUDE_FILE.as_posix()}."
            )
    except _FAILURES as e:
        notes.append(f"Copying ignored files failed: {e}")
    if settings.setup:
        wt.setup = "running"
    elif settings.setup_held:
        wt.setup = "skipped"
        wt.setup_note = (
            "worktree.setup is in a workspace config that is not trusted yet, so it did not run."
        )
    return Opened(wt, setup=settings.setup, note=" ".join(notes))


def start_setup(
    sess: Session,
    command: str,
    timeout: float,
    on_done: Callable[[Session], Awaitable[None]],
    on_files: Callable[[Session], Awaitable[None]] | None = None,
) -> asyncio.Task[None]:
    """Check out the files, then run the setup command, in the background.

    The session's first turn waits for both; its ``session_start`` hooks
    wait for the files (TD-5187). A checkout that fails leaves ``filled``
    False with the reason in ``setup_note``, and ``on_done`` runs before
    anything waiting is let go, so the daemon can move the session back to
    its folder first. ``on_files`` runs once the files are there, before the
    first turn or the setup command sees them (TD-5529).
    """
    ready = asyncio.Event()
    files = asyncio.Event()
    sess.worktree_ready = ready
    sess.worktree_files = files
    wt = sess.worktree
    assert wt is not None
    # A setup trusted later runs in a copy the agent has worked in: what is
    # there by then may be a result, so only the first run records.
    fresh = not wt.filled

    async def _run() -> None:
        try:
            if not wt.filled:
                try:
                    await check_out(Path(wt.path), sanitized_env())
                    wt.filled = True
                except _FAILURES as e:
                    wt.setup, wt.setup_note = "failed", f"Its files could not be checked out: {e}"
                    await on_done(sess)
                    return
                if on_files is not None:
                    await on_files(sess)
            files.set()
            if command:
                ok, note = False, "Setup was stopped."
                try:
                    ok, note = await run_setup(command, wt.root, sanitized_env(), timeout)
                except OSError as e:
                    note = f"Setup did not run: {e}"
                finally:
                    wt.setup, wt.setup_note = ("ok" if ok else "failed"), note
            if fresh:
                await _note_given(wt)
            await on_done(sess)
        finally:
            files.set()
            ready.set()

    return asyncio.create_task(_run())


async def _note_given(wt: SessionWorktree) -> None:
    """Best effort: without the record more is named at the close, never less."""
    try:
        await note_given(wt, sanitized_env())
    except _FAILURES as e:
        log.warning(
            "worktree's first files not recorded",
            extra={"extra_fields": {"path": wt.path, "error": str(e)}},
        )


async def finish_checkout(wt: SessionWorktree) -> None:
    """Check out a ``--no-checkout`` worktree's files now (TD-5187).

    For a restart that cut the background checkout off. When it fails the
    worktree is left as it is, with a note, and no longer counts as busy,
    so the user can still close or remove it.
    """
    if wt.filled:
        return
    try:
        await check_out(Path(wt.path), sanitized_env())
        await _note_given(wt)
    except _FAILURES as e:
        log.warning(
            "worktree checkout not finished",
            extra={"extra_fields": {"path": wt.path, "error": str(e)}},
        )
        wt.setup = "failed"
        wt.setup_note = f"A restart cut its checkout off, and finishing it failed: {e}"
    wt.filled = True


async def bring_back(wt: SessionWorktree) -> None:
    """Put back what the repository's own check had aside when the app was killed (TD-5605)."""
    folder = Path(wt.path)
    try:
        if await asyncio.to_thread(folder.is_dir):
            back = await after_a_kill(folder, sanitized_env())
            if back:
                log.warning(
                    "files a cut check had aside are back",
                    extra={"extra_fields": {"path": wt.path, "files": len(back)}},
                )
    except _FAILURES as e:
        log.warning(
            "worktree not looked through",
            extra={"extra_fields": {"path": wt.path, "error": str(e)}},
        )


async def discard(wt: SessionWorktree) -> None:
    """Remove a worktree whose checkout failed, with its branch. Best effort."""
    try:
        await remove(wt, sanitized_env(), delete_branch=True)
    except _FAILURES as e:
        log.warning(
            "worktree not removed", extra={"extra_fields": {"path": wt.path, "error": str(e)}}
        )


async def settle(wt: SessionWorktree) -> bool:
    """Remove *wt* when it has no changes. True when it was removed.

    Nobody is there to ask, so the log says what stayed and where.
    """
    env = sanitized_env()
    await bring_back(wt)
    try:
        found = await changes(wt, env)
        if found.changed:
            log.info(
                "worktree kept",
                extra={"extra_fields": {"path": wt.path, "holds": question(wt, found)}},
            )
            return False
        await remove(wt, env, delete_branch=True)
    except _FAILURES as e:
        log.warning(
            "worktree not settled", extra={"extra_fields": {"path": wt.path, "error": str(e)}}
        )
        return False
    return True


async def _put_aside(wt: SessionWorktree, found: WorktreeChanges, env: dict[str, str]) -> str:
    """The sentence about work ``git stash`` put in the project's list, or nothing."""
    branches = {wt.branch, *(line.branch for line in found.lines if line.branch)}
    many = await stashes(Path(wt.repo_top), Path(wt.path), branches, env)
    if not many:
        return ""
    return (
        f" The project's `git stash list` has {many} entr{'ies' if many != 1 else 'y'} made in it."
    )


async def close(
    wt: SessionWorktree,
    action: CloseAction | None,
    *,
    title: str,
    files: Container[str] | None = None,
    unchecked: bool = False,
) -> str:
    """Keep, merge back or remove *wt*. Returns what happened, in a sentence.

    *files* are the uncommitted ones to merge back, None for all (TD-5581).
    *unchecked* merges them without the repository's own check, which only a
    person's own click asks for (TD-5608).

    Raises:
        WorktreeHasChanges: *wt* has changes and *action* is None.
        WorktreeCheckLacks: that check refused, and seems to need something
            the copy does not have.
        WorktreeError: git refused; nothing that matters was changed.
    """
    env = sanitized_env()
    await bring_back(wt)
    try:
        found = await changes(wt, env)
        aside = await _put_aside(wt, found, env)
        if not found.changed:
            await remove(wt, env, delete_branch=True)
            return f"Removed the worktree on {wt.branch}: it had no changes.{aside}"
        if action is None:
            raise WorktreeHasChanges(wt, found)
        if action == "keep":
            return f"Kept the worktree at {wt.path} on {wt.branch}.{aside}"
        if action == "merge":
            message = f"{title}\n\nTST Desk session on {wt.branch}."
            done = await merge_back(wt, found, message, env, files, unchecked)
            if not done.folder_stays:
                await remove(wt, env, delete_branch=not done.branch_stays)
            return done.note + aside
        await remove(wt, env, delete_branch=True)
        note = f"Removed the worktree on {wt.branch} and its changes."
        others = [n.branch for n in found.lines if n.branch and n.branch != wt.branch]
        if others:
            note += f" Still in the repository: {name_list(others)}."
        return note + aside
    except CheckLacksSomething as e:
        raise WorktreeCheckLacks(str(e)) from e
    except (GitRawError, OSError, TimeoutError) as e:
        raise WorktreeError(str(e)) from e


async def open_child(parent: Session, child_id: str) -> SessionWorktree:
    """A delegate child's own worktree, from the parent's ``HEAD`` (TD-5126).

    Raises:
        WorktreeError: worktrees are off here, or this is not a git repository.
    """
    folder = parent.worktree_folder
    if folder is None:
        raise WorktreeError("worktrees are off on this computer")
    env = sanitized_env()
    try:
        spot = await find_repo(Path(parent.workspace_path), env)
        if spot is None:
            raise WorktreeError("this workspace is not a git repository with a commit")
        if not spot.in_head:
            raise WorktreeError(_not_in_head(spot))
        name = f"{parent.id[:8]}-{child_id[:8]}"
        path = folder_for(folder, spot.top, name)
        await add_worktree(spot, path, branch_for(name), env)
    except (GitRawError, OSError, TimeoutError) as e:
        raise WorktreeError(str(e)) from e
    wt = SessionWorktree(
        path=str(path),
        branch=branch_for(name),
        project=parent.workspace_path,
        repo_top=str(spot.top),
        prefix=spot.prefix,
        base=spot.head,
    )
    wt.config_tracked = await write_off_loop(
        carry_config, parent.workspace_path, wt.root, parent.trust_store
    )
    return wt


async def settle_child(wt: SessionWorktree, task: str) -> str:
    """Put a finished child's work on its branch and remove the folder.

    Changes are committed on the child's branch, which stays for the
    parent to review and merge; an unchanged branch is deleted too.
    """
    env = sanitized_env()
    try:
        found = await changes(wt, env)
        if not found.changed:
            aside = await _put_aside(wt, found, env)
            await remove(wt, env, delete_branch=True)
            return f"The worker changed nothing in its worktree, so it was removed.{aside}"
        aside = await _put_aside(wt, found, env)
        line = one_line(task.strip().partition("\n")[0], 72, "") or "delegated task"
        message = f"{line}\n\nTST Desk delegate on {wt.branch}."
        done = await park(Path(wt.repo_top), Path(wt.path), wt.branch, found, message, env)
        if not done.only_here:
            await remove(wt, env, delete_branch=False)
    except (WorktreeError, GitRawError, OSError, TimeoutError) as e:
        return f"The worker's worktree at {wt.path} could not be tidied: {e}"
    said = []
    if done.commit != wt.base:
        said.append(
            f"The worker's changes are committed on branch {done.branch}, not in your files. "
            f"Review with `git diff HEAD...{done.branch}` and take them with "
            f"`git merge {done.branch}`."
        )
    said += done.others
    if done.only_here:
        said.append(
            f"The worker's folder {wt.path} stays: only it has {name_list(done.only_here)}; "
            "no branch does. Copy what you need, then remove the folder with "
            f"`git worktree remove --force {wt.path}`."
        )
    return " ".join(said) + aside


def rehome(sess: Session) -> SessionWorktree | None:
    """Forget the session's worktree; returns it. The caller moves the session."""
    wt = sess.worktree
    sess.worktree = None
    sess.worktree_ready = None
    sess.worktree_files = None
    return wt


__all__ = [
    "Opened",
    "WorkspaceWorktree",
    "WorktreeCheckLacks",
    "WorktreeHasChanges",
    "close",
    "discard",
    "finish_checkout",
    "info",
    "open_child",
    "open_worktree",
    "record_root",
    "rehome",
    "settle",
    "settle_child",
    "start_setup",
    "state_event",
    "workspace_settings",
    "worktree_folder",
]
