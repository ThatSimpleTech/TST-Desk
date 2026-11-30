"""Every relayed child call gets one result and one row, and runs never mix (TD-5423).

Review round 1: a child's results went onto the parent's log only once its
whole batch returned, so a run cancelled at an approval card or crashing
mid-batch left its announced calls with no ``tool_result`` and no audit
row, even the ones that had already run. And a relayed call's id was
``<parent id>/<child id>``: two live runs under one parent id (``call_0``
in successive replies, background workers) shared it, so the writer paired
one run's result with the other's call, an approval linked to no row, and
one of two cards was orphaned.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from tests.test_approval_worker import SHELL, _asking_parent
from tests.test_delegate import _bind_runtime
from tests.test_worker_audit import DONE, READ, _calls, _recorded, _relayed, _rows
from tstd.mock import MockProvider, Script
from tstd.protocol import ApprovalRequest, ToolCall, ToolResult
from tstd.session import Session
from tstd.tools.delegate import ChildTask, run_child_task
from tstd.tools.dispatch import ToolDispatcher
from tstd.tools.results import HandlerFailed

READ_THEN_SHELL = Script(
    kind="tool_call",
    tool_batch=(("fs_read", '{"path": "notes.md"}'), ("shell", '{"command": "make test"}')),
)
READ_THEN_WRITE = Script(
    kind="tool_call",
    tool_batch=(
        ("fs_read", '{"path": "notes.md"}'),
        ("fs_write", '{"path": "o.md", "content": "x"}'),
    ),
)


async def _cards(parent: Session, n: int) -> list[ApprovalRequest]:
    for _ in range(500):
        cards = [e for e in parent.event_log.all_events if isinstance(e, ApprovalRequest)]
        if len(cards) >= n:
            return cards
        await asyncio.sleep(0.01)
    raise AssertionError(f"{n} approval card(s) were not raised")


def _one_result_each(parent: Session) -> list[ToolResult]:
    """The relayed results, checked to answer each relayed call exactly once."""
    calls = [c.tool_call_id for c in _relayed(parent, ToolCall)]
    results = _relayed(parent, ToolResult)
    assert sorted(r.tool_call_id for r in results) == sorted(calls)
    return results


async def test_a_run_cancelled_at_its_card_records_the_call(tmp_path: Path) -> None:
    parent, dispatcher = await _asking_parent(tmp_path)
    _bind_runtime(parent, dispatcher, MockProvider(sequences={"test-worker": [SHELL, DONE]}))
    writer, db = await _recorded(parent, tmp_path)
    try:
        running = asyncio.create_task(run_child_task(parent, ChildTask(task="t", call_id="c_x")))
        [card] = await _cards(parent, 1)
        await parent.cancel()  # the session's cancel wakes the card under the child
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(running, 10)
    finally:
        await writer.close()

    [result] = _one_result_each(parent)
    assert result.tool_call_id == card.tool_call_id
    # Its card was still open: nobody approved it and it never ran (round 3).
    assert (result.status, result.error_code) == ("error", "approval_stopped")
    assert result.output.startswith("Not run")
    [(name, call_id, _cls, status, worker_id, parent_call)] = _calls(db)
    assert (name, call_id, status, parent_call) == ("shell", card.tool_call_id, "error", "c_x")
    assert worker_id == result.worker_id


async def test_a_run_stopped_after_one_of_two_calls_records_both(tmp_path: Path) -> None:
    parent, dispatcher = await _asking_parent(tmp_path)
    mock = MockProvider(sequences={"test-worker": [READ_THEN_SHELL, DONE]})
    _bind_runtime(parent, dispatcher, mock)
    writer, db = await _recorded(parent, tmp_path)
    try:
        running = asyncio.create_task(run_child_task(parent, ChildTask(task="t", call_id="c_y")))
        await _cards(parent, 1)
        running.cancel()  # delegate_stop, or the turn's end stopping a background worker
        with pytest.raises(asyncio.CancelledError):
            await running
    finally:
        await writer.close()

    results = _one_result_each(parent)
    assert [(r.status, r.error_code) for r in results] == [
        ("success", None),
        ("error", "approval_stopped"),
    ]
    assert "hello from notes" in results[0].output
    rows = _calls(db)
    assert [(r[0], r[3]) for r in rows] == [("fs_read", "success"), ("shell", "error")]
    assert {r[4] for r in rows} == {results[0].worker_id}


async def test_a_crash_in_dispatch_records_every_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent, dispatcher = await _asking_parent(tmp_path)
    mock = MockProvider(sequences={"test-worker": [READ_THEN_WRITE, DONE]})
    _bind_runtime(parent, dispatcher, mock)
    real = ToolDispatcher.dispatch

    async def crashing(self: ToolDispatcher, call_id: str, name: str, *a: Any, **k: Any) -> Any:
        if name == "fs_write":
            raise RuntimeError("dispatch broke")
        return await real(self, call_id, name, *a, **k)

    monkeypatch.setattr(ToolDispatcher, "dispatch", crashing)
    writer, db = await _recorded(parent, tmp_path)
    try:
        with pytest.raises(HandlerFailed):
            await run_child_task(parent, ChildTask(task="t", call_id="c_z"))
    finally:
        await writer.close()

    results = _one_result_each(parent)
    assert [(r.status, r.error_code) for r in results] == [
        ("success", None),
        ("error", "worker_failed"),
    ]
    assert "RuntimeError" in results[1].output
    assert [(r[0], r[3]) for r in _calls(db)] == [("fs_read", "success"), ("fs_write", "error")]


async def test_two_runs_under_one_parent_id_keep_their_own_rows(tmp_path: Path) -> None:
    """The review's repro: one run's fs_read was lost, saved as ``<unknown>``."""
    parent, dispatcher = await _asking_parent(tmp_path)
    mock = MockProvider(sequences={"test-worker": [SHELL, READ, DONE, DONE]})
    _bind_runtime(parent, dispatcher, mock)
    writer, db = await _recorded(parent, tmp_path)
    try:
        # A background worker from call_0 waits on its card; the next reply's
        # delegate is call_0 again and reads a file meanwhile.
        asking = asyncio.create_task(run_child_task(parent, ChildTask(task="a", call_id="call_0")))
        [card] = await _cards(parent, 1)
        await asyncio.wait_for(run_child_task(parent, ChildTask(task="b", call_id="call_0")), 10)
        parent.resolve_approval(card.tool_call_id, approved=True)
        await asyncio.wait_for(asking, 10)
    finally:
        await writer.close()

    _one_result_each(parent)
    rows = _rows(db, "SELECT id, name, tool_call_id, worker_id, parent_call_id FROM tool_calls")
    assert sorted(r[1] for r in rows) == ["fs_read", "shell"]
    assert len({r[3] for r in rows}) == 2 and {r[4] for r in rows} == {"call_0"}
    # Each id is its own run's: no row took the other run's name or worker.
    assert all(r[2].startswith(f"{r[3]}/") for r in rows)
    shell_row = next(r for r in rows if r[1] == "shell")
    [(linked, outcome)] = _rows(db, "SELECT tool_call, outcome FROM approvals")
    assert (linked, outcome) == (shell_row[0], "approved")


async def test_two_runs_under_one_parent_id_each_get_their_card(tmp_path: Path) -> None:
    """Cards are keyed by call id: one shared id orphaned a card and hung its worker."""
    parent, dispatcher = await _asking_parent(tmp_path)
    mock = MockProvider(sequences={"test-worker": [SHELL, SHELL, DONE, DONE]})
    _bind_runtime(parent, dispatcher, mock)
    writer, db = await _recorded(parent, tmp_path)
    try:
        runs = [
            asyncio.create_task(run_child_task(parent, ChildTask(task=t, call_id="call_0")))
            for t in ("a", "b")
        ]
        cards = await _cards(parent, 2)
        assert len({c.tool_call_id for c in cards}) == 2
        for card in cards:
            parent.resolve_approval(card.tool_call_id, approved=True)
        await asyncio.wait_for(asyncio.gather(*runs), 10)
    finally:
        for run in runs:
            run.cancel()
        await writer.close()

    _one_result_each(parent)
    rows = _rows(db, "SELECT id, tool_call_id, worker_id FROM tool_calls")
    assert len(rows) == 2 and len({r[2] for r in rows}) == 2
    linked = _rows(db, "SELECT tool_call, outcome FROM approvals ORDER BY tool_call")
    assert linked == sorted((r[0], "approved") for r in rows)
