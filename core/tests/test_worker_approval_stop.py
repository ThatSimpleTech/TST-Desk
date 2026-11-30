"""A worker stopped at its approval card records the card ``stopped`` (TD-5423).

Review round 2: ``delegate_stop`` or a turn's end at an open card cancelled
the waiter before ``approval_recorder`` ran, so the child's row had its
``error`` result but no approval outcome, while Activity showed the card
cancelled. Now the card is recorded ``stopped`` (TD-5421's outcome for a
card Stop answered), by TST Desk when no person stopped the worker, or by
the connection whose Stop on that worker did, and linked to the row.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.test_approval_worker import DONE, SHELL
from tests.test_delegate import _bind_runtime, _parent_dispatcher
from tests.test_worker_audit import _calls, _recorded, _relayed, _rows
from tests.test_worker_audit_cancel import _cards
from tests.test_worktree import make_repo
from tstd.approval_record import Approver
from tstd.mock import MockProvider
from tstd.policy import PolicyConfig
from tstd.protocol import ApprovalRequest, SessionState, ToolResult, WorkerJobs
from tstd.session import Session
from tstd.tools.delegate import handle_delegate
from tstd.tools.delegate_background import delegate_stop
from tstd.tools.dispatch import ToolDispatcher


async def _asking_repo_parent(tmp_path: Path) -> tuple[Session, ToolDispatcher]:
    """A parent in a git repo that asks through the session, as the daemon wires it.

    A background worker that may write runs in its own worktree.
    """
    repo = make_repo(tmp_path / "repo")
    parent = Session(str(repo))
    parent.worktree_folder = tmp_path / "wts"
    dispatcher = _parent_dispatcher(repo)
    dispatcher.policy = PolicyConfig()
    parent.policy = dispatcher.policy
    dispatcher.approval_handler = parent.request_approval
    await parent.set_state("running")  # a card parks a session that is in a turn
    return parent, dispatcher


async def _stopped_at_card(tmp_path: Path, how: str) -> Path:
    parent, dispatcher = await _asking_repo_parent(tmp_path)
    _bind_runtime(parent, dispatcher, MockProvider(sequences={"test-worker": [SHELL, DONE]}))
    writer, db = await _recorded(parent, tmp_path)
    try:
        await handle_delegate(parent, task="run the tests", background=True, tool_call_id="c_bg")
        await _cards(parent, 1)
        await _stop(parent, how)
    finally:
        await writer.close()
    return db


async def _stop(parent: Session, how: str) -> None:
    if how == "delegate_stop":
        await delegate_stop(session=parent, worker_id="w-1")
    elif how == "turn_end":
        # What the loop does as a turn completes (loop._emit_turn_complete).
        await parent.workers.stop_all("the turn ended")
    else:
        await parent.workers.stop("w-1", "stopped from the window", by=Approver("window"))


def _approval_of_the_call(db: Path) -> tuple[object, ...]:
    [(name, call_id, _cls, status, worker_id, parent_call)] = _calls(db)
    assert (name, status, parent_call) == ("shell", "error", "c_bg")
    [(row_id,)] = _rows(db, "SELECT id FROM tool_calls")
    [(linked, linked_id, *rest)] = _rows(
        db, "SELECT tool_call, tool_call_id, outcome, approver_kind, reason FROM approvals"
    )
    assert (linked, linked_id) == (row_id, call_id)
    assert call_id.startswith(f"{worker_id}/")
    return tuple(rest)


async def test_delegate_stop_at_a_card_records_it_stopped_by_tst_desk(tmp_path: Path) -> None:
    db = await _stopped_at_card(tmp_path, "delegate_stop")
    assert _approval_of_the_call(db) == ("stopped", "tst_desk", None)


async def test_a_turn_end_at_a_card_records_it_stopped_by_tst_desk(tmp_path: Path) -> None:
    db = await _stopped_at_card(tmp_path, "turn_end")
    assert _approval_of_the_call(db) == ("stopped", "tst_desk", None)


async def test_the_windows_stop_on_the_worker_records_the_window(tmp_path: Path) -> None:
    db = await _stopped_at_card(tmp_path, "window")
    assert _approval_of_the_call(db) == ("stopped", "window", None)


def _holds(point: str) -> Callable[[object], bool]:
    """Which event on the parent's log a subscriber holds while the card opens."""
    if point == "card":
        return lambda e: isinstance(e, ApprovalRequest)
    if point == "state":
        return lambda e: isinstance(e, SessionState) and e.state == "awaiting_approval"
    return lambda e: (
        isinstance(e, WorkerJobs) and any(w.state == "awaiting_approval" for w in e.workers)
    )


@pytest.mark.parametrize("point", ["card", "state", "asking"])
async def test_a_stop_while_the_card_opens_records_it_stopped_once(
    tmp_path: Path, point: str
) -> None:
    """Review round 4: a stop while the card's event, the session's state or
    the worker's "asking" was still being logged answered the call
    ``cancelled`` (Activity showed it approved), wrote no approval and left
    the card pending and the session parked."""
    parent, dispatcher = await _asking_repo_parent(tmp_path)
    _bind_runtime(parent, dispatcher, MockProvider(sequences={"test-worker": [SHELL, DONE]}))
    writer, db = await _recorded(parent, tmp_path)
    held, release = asyncio.Event(), asyncio.Event()
    wanted = _holds(point)

    async def hold(event: object, _log: object) -> None:
        if not held.is_set() and wanted(event):
            held.set()
            await release.wait()

    parent.event_log.subscribe(hold)
    try:
        await handle_delegate(parent, task="run the tests", background=True, tool_call_id="c_bg")
        await asyncio.wait_for(held.wait(), 5)
        await delegate_stop(session=parent, worker_id="w-1")
    finally:
        release.set()
        await writer.close()
    [result] = [e for e in _relayed(parent, ToolResult)]
    assert (result.status, result.error_code) == ("error", "approval_stopped")
    assert _approval_of_the_call(db) == ("stopped", "tst_desk", None)
    assert not parent._pending_approvals
    assert parent.state == "running"
