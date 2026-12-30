"""A worktree session's workspace config and its trust (TD-5126).

When git does not track ``.tst/config.yaml``, it is the project's own
local file: a worktree holds a copy, because the wall, the policy and the
trust gate read the config from the session's working folder. The copy
follows the project's file. TST Desk saves Always allow, Revoke, a spend
cap and import approvals into the project's file, as it did before
worktrees, and then refreshes the copy; a session's start or revival
refreshes it too. A tracked config is the branch's own file: a save there
is a change the worktree carries back in a merge.

A trust decision (TD-5113) covers the bytes the card showed, wherever
they sit: the project's file and every worktree copy holding the same
bytes are decided together, so the next session neither asks again nor
skips its ``worktree.setup``.
"""

from __future__ import annotations

import hashlib
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING

from .boundary_config import workspace_config_path
from .held_folder import held, put
from .workspace_trust import TrustStore, same_workspace
from .worktree import SessionWorktree

if TYPE_CHECKING:
    from .session import Session


def _sha(folder: str | Path) -> str | None:
    try:
        return hashlib.sha256(workspace_config_path(folder).read_bytes()).hexdigest()
    except OSError:
        return None


def carry_trust(project: str, root: Path, trust: TrustStore | None) -> None:
    """Record for *root* the decision made on the same bytes in *project*."""
    if trust is None:
        return
    digest = _sha(root)
    if digest is None:
        return
    state = trust.state_for(project, digest)
    if state in ("trusted", "declined"):
        trust.record(root, digest, "trusted" if state == "trusted" else "declined")


def _copy_over(src: Path, dst: Path, top: Path) -> None:
    """Copy the settings over what is at *dst* in the worktree *top*: over a link that a commit
    brought, too. The project's own folder in it may be missing: a new worktree is empty yet."""
    with held(dst.parent, top, make=True, follow=False) as folder:
        put(folder, dst.name, src.read_bytes())


def _remove_copy(dst: Path, top: Path) -> None:
    """Remove an untracked worktree config copy without following any symlink below *top*."""
    try:
        with held(dst.parent, top, make=False, follow=False) as folder:
            target = folder / dst.name
            if target.is_file() and not target.is_symlink():
                target.unlink()
    except (FileNotFoundError, NotADirectoryError):
        return


def carry_config(project: str, wt: SessionWorktree, trust: TrustStore | None) -> bool:
    """Copy an untracked workspace config into a new worktree, with its trust.

    Returns:
        True when git tracks the config: the checkout already had it.
    """
    src, dst = workspace_config_path(project), workspace_config_path(wt.root)
    tracked = dst.exists()
    if not tracked and src.is_file():
        _copy_over(src, dst, Path(wt.path))
    carry_trust(project, wt.root, trust)
    return tracked


def refresh_config(wt: SessionWorktree, trust: TrustStore | None) -> None:
    """Make an untracked config's copy match the project's file again.

    A tracked config is left alone, and so is a worktree folder that is
    gone, also when it goes just now: its checkout failed while the chat
    opened, or somebody closed it. With no project file, the copy goes too:
    the project has no settings, so the worktree has none.
    """
    top = Path(wt.path)
    if wt.config_tracked or not top.is_dir():
        return
    src, dst = workspace_config_path(wt.project), workspace_config_path(wt.root)
    try:
        if src.is_file():
            if sys.platform != "linux":
                _make_inside(top, dst.parent)
            _copy_over(src, dst, top)
        else:
            _remove_copy(dst, top)
    except FileNotFoundError:
        if top.is_dir():
            raise
        return
    carry_trust(wt.project, wt.root, trust)


def _make_inside(top: Path, folder: Path) -> None:
    """Make *folder* and what is missing above it, but never *top*: when that is gone, the
    worktree was removed, and nothing may bring its folder back."""
    for part in folder.relative_to(top).parts:
        top = top / part
        top.mkdir(exist_ok=True)


def config_home(sess: Session) -> str:
    """The folder whose ``.tst/config.yaml`` TST Desk saves this session's settings to."""
    wt = sess.worktree
    return wt.project if wt is not None and not wt.config_tracked else sess.workspace_path


def same_config_folders(
    project: str, decided: str, sha256: str, worktrees: Iterable[SessionWorktree]
) -> list[str]:
    """Folders besides *decided* whose config is exactly the bytes *sha256* names.

    The candidates are the project folder and its worktrees' copies of it.
    """
    found: list[str] = []
    for folder in (
        project,
        *(str(wt.root) for wt in worktrees if same_workspace(wt.project, project)),
    ):
        if same_workspace(folder, decided) or any(same_workspace(folder, f) for f in found):
            continue
        if _sha(folder) == sha256:
            found.append(folder)
    return found


__all__ = [
    "carry_config",
    "carry_trust",
    "config_home",
    "refresh_config",
    "same_config_folders",
]
