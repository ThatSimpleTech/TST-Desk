"""After a restart: background workers that were running are interrupted (TD-5299).

A worker is a task in the daemon and dies with it. On revive the last
``worker_jobs`` list comes back with every live worker marked
``interrupted``. A worker that had its own worktree has what was in the
folder committed on its branch and the folder removed, as a settled child's
would be; a folder with the only copy of a file git ignores stays (TD-5532).
Nothing is re-run: that would spend without the person asking.
The next turn's first model call is told, also of a worker that had settled
before the model heard of it (TD-5605): the chat said its result would come.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Sequence
from pathlib import Path

from .clip_text import one_line
from .git_raw import GitRawError, checked_git, run_git
from .logging import get_logger
from .protocol import (
    ApprovalRequest,
    DaemonEvent,
    ToolCall,
    ToolResult,
    TurnRetried,
    UserTurn,
    WorkerJobs,
    WorkerResult,
)
from .session import Session
from .tools.shell import sanitized_env
from .turn_retry import last_turn
from .turn_seal import CUT_BY_RESTART, CUT_CODE
from .worker_jobs import LIVE_STATES, note_head
from .worktree import BRANCH_PREFIX, SessionWorktree, WorktreeError, changes
from .worktree_close import name_list, park

log = get_logger("tstd.worker_restore")

CUT_AT_CARD = "Not run: TST Desk restarted while this call waited for approval."


async def _settle_folder(path: Path, branch: str | None, task: str) -> str:
    env = sanitized_env()
    if not await asyncio.to_thread(path.is_dir):
        return ""
    try:
        line = one_line(task.strip().partition("\n")[0], 72, "") or "delegated task"
        out = await checked_git(
            path, "rev-parse", "--path-format=absolute", "--git-common-dir", env=env
        )
        top = Path(os.fsdecode(out).strip()).parent
        tips = [(await checked_git(at, "rev-parse", "HEAD", env=env)).strip() for at in (path, top)]
        base = await checked_git(top, "merge-base", *(t.decode() for t in tips), env=env)
        wt = SessionWorktree(
            path=str(path),
            branch=branch or f"{BRANCH_PREFIX}{path.name}",
            project=str(top),
            repo_top=str(top),
            prefix="",
            base=base.decode().strip(),
        )
        done = await park(
            top,
            path,
            wt.branch,
            await changes(wt, env),
            f"{line}\n\nTST Desk delegate, interrupted by a restart.",
            env,
        )
        if done.only_here:
            kept = f"The folder {path} stays: only it has {name_list(done.only_here)}."
        else:
            await run_git(top, "worktree", "remove", "--force", "--force", str(path), env=env)
            kept = ""
    except (WorktreeError, GitRawError, OSError, TimeoutError) as e:
        return f"The worker's worktree at {path} could not be tidied: {e}"
    if not kept:
        said = "What it had changed is committed on its branch; the folder was removed."
    else:
        said = f"What it had changed is committed on its branch. {kept}"
    return " ".join([said, *done.others])


def _untold(session: Session, events: Sequence[DaemonEvent]) -> dict[str, str]:
    """The last turn's settled workers whose note the model never got, with their summary.

    A turn ends only when every note was given, so none of an earlier turn's is owed.
    """
    began = max(
        (
            at
            for at, event in enumerate(events)
            if isinstance(event, TurnRetried)
            or (isinstance(event, UserTurn) and event.steer is None)
        ),
        default=0,
    )
    owed: dict[str, str] = {}
    for event in events[began:]:
        if isinstance(event, WorkerJobs):
            for worker in event.workers:
                if worker.state in LIVE_STATES:
                    owed.setdefault(worker.worker_id, "")
        elif isinstance(event, WorkerResult):
            owed[event.worker_id] = event.summary
    told = [m.content for m in session.conversation if m.role == "user" and m.steer]
    return {
        worker: summary
        for worker, summary in owed.items()
        if not any(isinstance(text, str) and text.startswith(note_head(worker)) for text in told)
    }


def calls_left_open(events: Sequence[DaemonEvent], *, sealed: bool) -> list[ToolCall]:
    """The calls that nothing will ever answer, because their run died with the old daemon
    (TD-5587): a helper's, and in a turn that ended there, *sealed*, the agent's own that had
    a card. Their cards stayed open in the chat for good."""
    mine = last_turn(events) if sealed else None
    left: dict[str, ToolCall] = {}
    cards: set[str] = set()
    for event in events:
        if isinstance(event, ToolCall):
            if event.worker_id is not None or (mine is not None and event.seq > mine.seq):
                left[event.tool_call_id] = event
                cards.discard(event.tool_call_id)
        elif isinstance(event, ApprovalRequest):
            cards.add(event.tool_call_id)
        elif isinstance(event, ToolResult):
            left.pop(event.tool_call_id, None)
    return [c for ident, c in left.items() if c.worker_id is not None or ident in cards]


async def close_calls(session: Session, calls: Sequence[ToolCall]) -> None:
    """Answer *calls* in the chat, as a helper that is stopped answers its own."""
    place = session.turn_place
    asked = tuple(place.file.asks) if place is not None else ()
    for call in calls:
        waited = call.tool_call_id in asked
        await session.event_log.add(
            ToolResult(
                session_id=session.id,
                tool_call_id=call.tool_call_id,
                status="error",
                output=CUT_AT_CARD if waited else CUT_BY_RESTART,
                error_code="approval_stopped" if waited else CUT_CODE,
                worker_id=call.worker_id,
                parent_call_id=call.parent_call_id,
                seq=1,
            )
        )
        if place is not None:
            await place.card_closed(call.tool_call_id)


async def restore_workers(session: Session, events: Sequence[DaemonEvent]) -> int:
    """Mark the old daemon's live workers interrupted. Returns how many."""
    last = next((e for e in reversed(events) if isinstance(e, WorkerJobs)), None)
    if last is None:
        return 0
    cut = session.workers.restore(last.workers, _untold(session, events))
    for job in cut:
        if job.worktree_path:
            job.summary = await _settle_folder(Path(job.worktree_path), job.branch, job.task)
            job.worktree_path = None
    if cut:
        await session.workers.changed(cut[0])
        log.info(
            "background workers interrupted by a restart",
            extra={"extra_fields": {"session_id": session.id, "workers": len(cut)}},
        )
    return len(cut)
