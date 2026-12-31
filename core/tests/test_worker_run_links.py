"""A run is linked to the exact call that started it (TD-5423, review round 3).

Call ids repeat across replies (``call_0``), so nesting a worker's rows by
matching ``parent_call_id`` and guessing from order or time put runs under
the wrong call. The daemon now says which call started each run: one
``worker_run_started`` on the parent's log at spawn, while that call is
being dispatched, and the audit writer records the run on that call's own
``tool_calls`` row (``spawned_runs``). A card carries its run's id, and a
call stopped after the person approved it stays approved.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from tests.test_approval_worker import SHELL, _asking_parent
from tests.test_delegate import _bind_runtime, _workspace
from tests.test_delegate_background import _settled
from tests.test_worker_audit import DONE, READ, _recorded, _rows
from tests.test_worker_audit_cancel import _cards
from tests.test_workflow import _parent, _Provider, _repo_parent, _text
from tstd.approval_record import Approver
from tstd.mock import MockProvider
from tstd.policy import PolicyConfig
from tstd.protocol import ToolCall, ToolResult, WorkerRunStarted
from tstd.provider import ChatCompletionRequest
from tstd.session import Session
from tstd.tools.delegate import ChildTask, handle_delegate, run_child_task
from tstd.tools.workflow import handle_workflow
from tstd.worker_jobs import WorkerJobs


def _read_then_answer(request: ChatCompletionRequest) -> Any:
    if any(m.role == "tool" for m in request.messages):
        return _text("Goal: met") if request.messages[-1].role == "user" else _text("read it")
    return READ


async def _dispatched(parent: Session, call_id: str, name: str, run: Any) -> Any:
    """One call of the parent's own, as its loop logs and dispatches it."""
    await parent.event_log.add(
        ToolCall(session_id=parent.id, tool_call_id=call_id, name=name, arguments={}, seq=1)
    )
    out = await run
    await parent.event_log.add(
        ToolResult(session_id=parent.id, tool_call_id=call_id, status="success", output="ok", seq=1)
    )
    return out


def _started(parent: Session) -> list[WorkerRunStarted]:
    return [e for e in parent.event_log.all_events if isinstance(e, WorkerRunStarted)]


def _spawned(db: Path) -> list[tuple[Any, ...]]:
    return _rows(
        db,
        "SELECT name, tool_call_id, spawned_runs FROM tool_calls"
        " WHERE worker_id IS NULL ORDER BY id",
    )


async def test_two_background_delegates_both_call_0_each_name_their_own_run(
    tmp_path: Path,
) -> None:
    """Both delegates end before either run's first row; each row names its own run."""
    hold = asyncio.Event()
    parent = _parent(_workspace(tmp_path), _Provider(_read_then_answer, hold=hold))
    writer, db = await _recorded(parent, tmp_path)
    try:
        for task in ("read a", "read b"):
            await _dispatched(
                parent,
                "call_0",
                "delegate",
                handle_delegate(
                    parent, task=task, kind="research", background=True, tool_call_id="call_0"
                ),
            )
        # Both delegate calls ended before either run's first row.
        assert not [
            e
            for e in parent.event_log.all_events
            if isinstance(e, ToolCall | ToolResult) and e.worker_id
        ]
        hold.set()
        await _settled(parent, 2)
    finally:
        await writer.close()

    first, second = _started(parent)
    assert first.parent_call_id == second.parent_call_id == "call_0"
    assert first.worker_id != second.worker_id
    # Each was said while its own delegate call was being dispatched.
    log = parent.event_log.all_events
    own = [e for e in log if isinstance(e, ToolCall | ToolResult) and e.worker_id is None]
    at = log.index
    assert at(own[0]) < at(first) < at(own[1]) < at(own[2]) < at(second) < at(own[3])
    assert _spawned(db) == [
        ("delegate", "call_0", first.worker_id),
        ("delegate", "call_0", second.worker_id),
    ]
    runs = _rows(db, "SELECT worker_id FROM tool_calls WHERE worker_id IS NOT NULL")
    assert sorted(r[0] for r in runs) == sorted([first.worker_id, second.worker_id])
    jobs = parent.workers.all()
    assert [j.run_id for j in jobs] == [first.worker_id, second.worker_id]


async def test_a_foreground_delegate_names_its_run_on_its_own_row(tmp_path: Path) -> None:
    parent = _parent(_workspace(tmp_path), _Provider(_read_then_answer))
    writer, db = await _recorded(parent, tmp_path)
    try:
        await _dispatched(
            parent, "call_0", "delegate", run_child_task(parent, ChildTask("t", call_id="call_0"))
        )
    finally:
        await writer.close()

    [started] = _started(parent)
    log = parent.event_log.all_events
    first_child = next(
        e for e in log if isinstance(e, ToolCall) and e.worker_id == started.worker_id
    )
    assert log.index(started) < log.index(first_child)
    assert _spawned(db) == [("delegate", "call_0", started.worker_id)]


# Review round 4: a provider's call id may hold dots, slashes or colons
# (``functions.workflow:0``); the checker's parent was read back out of its
# own id up to the first dot, so it named ``functions``.
@pytest.mark.parametrize("call_id", ["call_wf", "functions.workflow:0", "tools/workflow.1"])
async def test_a_workflow_call_names_its_task_and_its_checker(tmp_path: Path, call_id: str) -> None:
    def answer(request: ChatCompletionRequest) -> Any:
        if request.messages[-1].role != "tool":
            return READ
        if request.model == "test-validator":
            return _text("VERDICT: pass\nIt read the file.")
        return _text("notes say hello")

    parent = _parent(_workspace(tmp_path), _Provider(answer))
    writer, db = await _recorded(parent, tmp_path)
    try:
        await _dispatched(
            parent,
            call_id,
            "workflow",
            handle_workflow(parent, [{"task": "read notes.md"}], tool_call_id=call_id),
        )
    finally:
        await writer.close()

    task, check = _started(parent)
    assert task.parent_call_id == check.parent_call_id == call_id
    assert _spawned(db) == [("workflow", call_id, f"{task.worker_id} {check.worker_id}")]
    rows = _rows(
        db,
        "SELECT worker_id, parent_call_id FROM tool_calls WHERE worker_id IS NOT NULL ORDER BY id",
    )
    assert rows == [(task.worker_id, call_id), (check.worker_id, call_id)]
    relayed = [e for e in parent.event_log.all_events if isinstance(e, ToolCall) and e.worker_id]
    assert [e.parent_call_id for e in relayed] == [call_id, call_id]


async def test_a_run_whose_call_is_not_waiting_is_on_no_row(tmp_path: Path) -> None:
    """No delegate call waiting under the id: no row claims the run, not a guess."""
    parent, dispatcher = await _asking_parent(tmp_path)
    _bind_runtime(parent, dispatcher, MockProvider(sequences={"test-worker": [READ, DONE]}))
    writer, db = await _recorded(parent, tmp_path)
    try:
        await parent.event_log.add(
            ToolCall(
                session_id=parent.id, tool_call_id="call_0", name="fs_read", arguments={}, seq=1
            )
        )
        await parent.event_log.add(
            ToolResult(
                session_id=parent.id, tool_call_id="call_0", status="success", output="", seq=1
            )
        )
        await run_child_task(parent, ChildTask(task="t", call_id="call_0"))
    finally:
        await writer.close()

    assert [r[2] for r in _spawned(db)] == [None]


async def _asking_background_parent(tmp_path: Path, hold: asyncio.Event) -> Session:
    def answer(request: ChatCompletionRequest) -> Any:
        return SHELL if request.messages[-1].role != "tool" else _text("ran it")

    # A background writer needs a worktree of its own: a repository.
    _repo, parent = _repo_parent(tmp_path, _Provider(answer, hold=hold))
    runtime = parent.delegate_runtime
    assert runtime is not None
    runtime.dispatcher.policy = PolicyConfig()
    parent.policy = runtime.dispatcher.policy
    runtime.dispatcher.approval_handler = parent.request_approval
    await parent.set_state("running")
    return parent


async def test_each_card_names_its_run_and_marks_that_worker_waiting(tmp_path: Path) -> None:
    """Two background workers both from call_0: each card is its own run's."""
    hold = asyncio.Event()
    parent = await _asking_background_parent(tmp_path, hold)
    for task in ("a", "b"):
        await handle_delegate(parent, task=task, background=True, tool_call_id="call_0")
    first, second = _started(parent)
    hold.set()
    cards = await _cards(parent, 2)
    try:
        assert {(c.worker_id, c.parent_call_id) for c in cards} == {
            (first.worker_id, "call_0"),
            (second.worker_id, "call_0"),
        }
        for card in cards:
            assert card.worker is not None and card.worker.id == card.worker_id
            assert card.tool_call_id.startswith(f"{card.worker_id}/")
        # Each worker shows as waiting on its own card, not the first with the id.
        assert [j.state for j in parent.workers.all()] == ["awaiting_approval"] * 2
    finally:
        await parent.workers.stop_all()


async def test_a_call_stopped_after_its_approval_stays_approved(tmp_path: Path) -> None:
    """Approved, then the run is stopped mid-call: ``cancelled``, and the audit says approved."""
    parent, dispatcher = await _asking_parent(tmp_path)
    _bind_runtime(parent, dispatcher, MockProvider(sequences={"test-worker": [SHELL, DONE]}))
    running_shell = asyncio.Event()

    async def slow_shell(**_: Any) -> str:
        running_shell.set()
        await asyncio.Event().wait()
        return "never"

    dispatcher.register_handler("shell", slow_shell)
    writer, db = await _recorded(parent, tmp_path)
    try:
        running = asyncio.create_task(run_child_task(parent, ChildTask(task="t", call_id="c_s")))
        [card] = await _cards(parent, 1)
        parent.resolve_approval(card.tool_call_id, approved=True)
        await asyncio.wait_for(running_shell.wait(), 10)
        running.cancel()  # delegate_stop, or the turn's end
        await asyncio.gather(running, return_exceptions=True)
    finally:
        await writer.close()

    [result] = [e for e in parent.event_log.all_events if isinstance(e, ToolResult)]
    assert (result.tool_call_id, result.error_code) == (card.tool_call_id, "cancelled")
    assert result.output.startswith("Not finished")
    [(outcome,)] = _rows(db, "SELECT outcome FROM approvals")
    assert outcome == "approved"


async def test_a_second_stop_does_not_change_who_stopped_it() -> None:
    """worker_jobs: a second stop landing before the first cancel finished (review round 3)."""

    async def emit(_: Any) -> None:
        return None

    jobs = WorkerJobs(emit, emit)
    job = jobs.new(call_id="call_0", label="l", kind="worker", task="t", agent=None)
    gate = asyncio.Event()

    async def work() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            await gate.wait()  # the cancel takes a while to finish

    job.handle = asyncio.create_task(work())
    job.state = "running"
    await asyncio.sleep(0)
    window = Approver("window", "this computer")
    first = asyncio.create_task(jobs.stop(job.id, "stopped", window))
    await asyncio.sleep(0)
    second = asyncio.create_task(jobs.stop(job.id, "the turn ended"))
    await asyncio.sleep(0)
    gate.set()
    await asyncio.gather(first, second)
    assert (job.stopped, job.stopped_by) == ("stopped", window)


async def test_two_delegates_in_one_reply_sharing_an_id_name_no_run(tmp_path: Path) -> None:
    """Both calls wait under ``call_0`` as each run starts: no row names either run.

    Activity leaves both runs alone too (timeline-workers.test.ts), rather
    than both under the second call (review round 4).
    """
    parent = _parent(_workspace(tmp_path), _Provider(_read_then_answer))
    writer, db = await _recorded(parent, tmp_path)
    try:
        for _ in range(2):
            await parent.event_log.add(
                ToolCall(
                    session_id=parent.id,
                    tool_call_id="call_0",
                    name="delegate",
                    arguments={},
                    seq=1,
                )
            )
        for task in ("read a", "read b"):
            await run_child_task(parent, ChildTask(task, call_id="call_0"))
            await parent.event_log.add(
                ToolResult(
                    session_id=parent.id,
                    tool_call_id="call_0",
                    status="success",
                    output="ok",
                    seq=1,
                )
            )
    finally:
        await writer.close()

    assert len(_started(parent)) == 2
    assert [r[2] for r in _spawned(db)] == [None, None]
