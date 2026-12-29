"""Drift revert and consecutive-drift streak (TD-4202, spec §12.6).

A supervisor check that reports ``drift_detected`` restores the working
tree and the ``tst/auto/<slug>`` tip to the last *passing* checkpoint,
logs why, and pins the next turn to brain. Two detections in a row stop
the run with ``breaker:drift`` so the existing wake-up path notifies.

Interactive verify (TD-4204) does not import or call this module.
"""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from ..git_raw import checked_git
from ..git_restore import restore_blobs
from ..git_safe import git_command
from ..logging import get_logger
from ..proc_lifecycle import finish_subprocess
from ..protocol import VerifyResult
from .checkpoint import auto_branch, auto_ref

if TYPE_CHECKING:
    from ..session import Session

log = get_logger("tstd.autonomy.revert")

DRIFT_STOP = "breaker:drift"
#: What the window shows when the supervising model gave no readable answer.
NOT_CHECKED = (
    "The unattended run's check gave no answer that could be read, so the work since the last "
    "check was not checked. The run goes on, the last good point stays where it was, and the "
    "next check covers this part too."
)
_GIT_TIMEOUT = 30.0
_PROTECTED_REFS = frozenset({"refs/heads/main", "refs/heads/master", "HEAD"})


@dataclass(frozen=True)
class RevertOutcome:
    """Result of pointing the auto-branch and worktree at last good."""

    status: Literal["reverted", "no_checkpoint", "error"]
    good_sha: str | None = None
    branch: str | None = None
    reason: str = ""
    restored: tuple[str, ...] = ()
    deleted: tuple[str, ...] = ()
    #: git-lfs paths written as a pointer: the object is not in the local store.
    pointers: tuple[str, ...] = ()
    #: The commit that holds the work as it was before.
    undone_sha: str | None = None


async def apply_drift_result(session: Session, result: object | None) -> bool:
    """Apply this turn's drift check. ``True`` means the run must stop.

    ``result is None`` means no check ran this turn — streak and last-good
    are left alone. So does a check with no readable answer (TD-5520): the
    run goes on, nobody approved the work, and the window says so. A clean
    check resets the streak and records the auto tip as last good. Drift
    increments the streak, reverts when a last good SHA exists, and re-plans
    on brain unless the streak reaches 2.
    """
    if result is None:
        return False
    if bool(getattr(result, "unparseable", False)):
        await session.event_log.add(
            VerifyResult(
                session_id=session.id, verdict="error", summary=NOT_CHECKED, cost=0.0, seq=1
            )
        )
        return False
    if not bool(getattr(result, "drift_detected", False)):
        session.autonomy_drift_streak = 0
        session.autonomy_last_good_sha = await _tip_sha(session)
        return False

    outcome = await revert_to_last_good(session)
    session.autonomy_drift_streak += 1
    if outcome.status == "reverted" and outcome.good_sha is not None:
        session.autonomy_last_check_sha = outcome.good_sha
    log.info(
        "autonomy drift revert",
        extra={
            "extra_fields": {
                "session_id": session.id,
                "streak": session.autonomy_drift_streak,
                "status": outcome.status,
                "good_sha": outcome.good_sha,
                "branch": outcome.branch,
                "reason": outcome.reason or _drift_reason(result),
                "serves_objective": getattr(result, "serves_objective", None),
                "class_a_drifted": getattr(result, "class_a_drifted", None),
                "progress_real": getattr(result, "progress_real", None),
                "lfs_pointers": list(outcome.pointers),
            }
        },
    )
    if session.autonomy_drift_streak >= 2:
        session.autonomy_stop_reason = DRIFT_STOP
        return True
    session.autonomy_note = _undone_note(outcome, result)
    _force_brain(session)
    return False


#: The files the note names for each of what was put back and what was taken away.
_NAMED_FILES = 20


def _undone_note(outcome: RevertOutcome, result: object) -> str:
    """What the next step is told of files that went back (TD-5579); empty when none did.

    The agent went on from files that were gone or old again.
    """
    if not outcome.restored and not outcome.deleted:
        return ""

    def named(files: tuple[str, ...]) -> str:
        more = f" and {len(files) - _NAMED_FILES} more" if len(files) > _NAMED_FILES else ""
        return ", ".join(files[:_NAMED_FILES]) + more

    parts = [
        f"TST Desk's check of this run judged the last steps wrong ({_drift_reason(result)}) "
        f"and put the files back as they were at the last good point, commit "
        f"{(outcome.good_sha or '')[:12]}."
    ]
    if outcome.restored:
        parts.append(f"Back to their older state: {named(outcome.restored)}.")
    if outcome.deleted:
        parts.append(f"Gone, because they were made since: {named(outcome.deleted)}.")
    if outcome.undone_sha:
        parts.append(f"The state before that is still in git as commit {outcome.undone_sha[:12]}.")
    parts.append("Read these files again before you build on them.")
    return " ".join(parts)


async def revert_to_last_good(session: Session) -> RevertOutcome:
    """Restore the auto-branch and its drifted paths to last good.

    No last-good SHA is a no-op (fail closed: do not invent a tree),
    still counted as a drift by the caller.
    """
    good = session.autonomy_last_good_sha
    if not good:
        return RevertOutcome(
            status="no_checkpoint",
            reason="no last good checkpoint; no-op revert",
        )
    charter = session.charter
    if charter is None:
        return RevertOutcome(status="error", good_sha=good, reason="no charter")
    try:
        branch = auto_branch(charter.slug)
    except ValueError as e:
        return RevertOutcome(status="error", good_sha=good, reason=str(e))
    try:
        return await restore_auto_branch(Path(session.workspace_path), good_sha=good, branch=branch)
    except Exception as e:
        log.exception(
            "drift revert failed",
            extra={"extra_fields": {"session_id": session.id, "error": str(e)}},
        )
        return RevertOutcome(
            status="error",
            good_sha=good,
            branch=branch,
            reason=str(e),
        )


async def restore_auto_branch(
    workspace: Path,
    *,
    good_sha: str,
    branch: str,
) -> RevertOutcome:
    """Move ``tst/auto/<slug>`` to *good_sha* and restore drifted paths.

    The blobs are written by ``git_restore`` rather than
    ``checkout-index``, so no smudge filter runs (TD-5157); HEAD, the
    user's index, and ``refs/heads/main`` are never written. Paths the
    auto-branch added go first, so a file and a folder can swap back.
    """
    ref = auto_ref(branch)
    if ref in _PROTECTED_REFS:
        raise ValueError(f"refusing to write protected ref: {ref!r}")
    tip = await _rev_parse(workspace, ref)
    restore, delete = await _drifted_paths(workspace, good_sha, tip)
    written = await restore_blobs(workspace, good_sha, restore, remove=delete, env=_git_env())
    rc, _, err = await _git(workspace, "update-ref", ref, good_sha)
    if rc != 0:
        return RevertOutcome(
            status="error",
            good_sha=good_sha,
            branch=branch,
            reason=err.strip() or "git update-ref failed",
            restored=written.restored,
            deleted=written.removed,
            pointers=written.pointers,
            undone_sha=tip,
        )
    return RevertOutcome(
        status="reverted",
        good_sha=good_sha,
        branch=branch,
        reason="reverted to last good checkpoint",
        restored=written.restored,
        deleted=written.removed,
        pointers=written.pointers,
        undone_sha=tip,
    )


def _force_brain(session: Session) -> None:
    router = session.router
    if router is None:
        return
    router.set_tier("brain")


def _drift_reason(result: object) -> str:
    parts: list[str] = []
    if getattr(result, "serves_objective", True) is False:
        parts.append("does not serve the objective")
    if getattr(result, "class_a_drifted", False) is True:
        parts.append("Class A drifted from intent")
    if getattr(result, "progress_real", True) is False:
        parts.append("progress is not real")
    if getattr(result, "unparseable", False) is True:
        parts.append("unparseable validator answer")
    return "; ".join(parts) or "drift detected"


async def _tip_sha(session: Session) -> str | None:
    if session.autonomy_last_check_sha:
        return session.autonomy_last_check_sha
    charter = session.charter
    if charter is None:
        return None
    try:
        ref = auto_ref(auto_branch(charter.slug))
    except ValueError:
        return None
    return await _rev_parse(Path(session.workspace_path), ref)


async def _drifted_paths(
    workspace: Path, good_sha: str, tip: str | None
) -> tuple[list[str], list[str]]:
    """Paths the auto-branch moved since *good_sha*. User-only dirt is left."""
    if tip is None or tip == good_sha:
        return [], []
    restore: list[str] = []
    delete: list[str] = []
    for code, path in await _name_status(workspace, good_sha, tip):
        if _safe_rel(workspace, path) is None:
            continue
        if code == "A":
            delete.append(path)
        else:
            restore.append(path)
    return restore, delete


def _safe_rel(workspace: Path, rel: str) -> Path | None:
    if not rel or rel.startswith("/") or ".." in Path(rel).parts:
        return None
    root = workspace.resolve()
    target = (workspace / rel).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return None
    return target


async def _name_status(workspace: Path, a: str, b: str | None = None) -> list[tuple[str, str]]:
    """``(status letter, path)`` rows; ``-z`` so a name comes back as git stores it.

    Without ``-z`` git quotes a name with a byte outside ASCII
    (``core.quotePath``), and the quoted form names no file. A failed
    diff raises: the revert cannot tell what drifted.
    """
    args = ["diff", "-z", "--name-status", "--no-renames", a]
    if b is not None:
        args.append(b)
    out = await checked_git(workspace, *args, env=_git_env())
    fields = out.split(b"\0")
    rows: list[tuple[str, str]] = []
    for code, raw in zip(fields[0::2], fields[1::2], strict=False):
        if code and raw:
            rows.append((code.decode("ascii", errors="replace")[:1], os.fsdecode(raw)))
    return rows


async def _rev_parse(workspace: Path, ref: str) -> str | None:
    if ref in _PROTECTED_REFS:
        return None
    rc, out, _ = await _git(workspace, "rev-parse", "--verify", "-q", ref)
    sha = out.strip()
    return sha if rc == 0 and sha else None


def _git_env() -> dict[str, str]:
    from ..tools.shell import sanitized_env

    env = sanitized_env()
    for var in (
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_COMMON_DIR",
    ):
        env.pop(var, None)
    return env


async def _git(
    workspace: Path, *args: str, env: dict[str, str] | None = None
) -> tuple[int, str, str]:
    if args and args[0] == "update-ref" and len(args) >= 2 and args[1] in _PROTECTED_REFS:
        return 1, "", f"refusing to write protected ref: {args[1]}"
    if env is None:
        env = _git_env()
    try:
        proc = await asyncio.create_subprocess_exec(
            *git_command("-C", str(workspace), *args),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
    except OSError as e:
        return 1, "", str(e)
    try:
        out_b, err_b = await finish_subprocess(proc, timeout=_GIT_TIMEOUT)
    except TimeoutError:
        return 1, "", "git timed out"
    rc = proc.returncode if proc.returncode is not None else -1
    return rc, out_b.decode("utf-8", errors="replace"), err_b.decode("utf-8", errors="replace")
