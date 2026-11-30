"""A relayed event reaches every subscriber or none, whatever cancels the worker (TD-5423).

Review round 2: the daemon's persistence subscribes to the parent's log
before the audit writer. A cancel of the worker while persistence saved
(or waited on its lock) stopped the relayed add there, so the writer never
saw the event: a result that ran had no row, a call's row was
``<unknown>``, and a decision was lost. Here a slow subscriber stands in
for persistence, registered before the writer, and the worker is
cancelled while it holds each kind of event.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from tests.test_worker_audit import (
    DONE,
    READ,
    _call,
    _calls,
    _delegate_parent,
    _Ledger,
    _recorded,
    _rows,
)
from tstd.protocol import DaemonEvent, DecisionLogged, ToolCall, ToolResult
from tstd.session import Session, SessionEventLog
from tstd.tools.delegate import ChildTask, run_child_task


class _SlowSave:
    """Holds the first relayed event of *kind*, as a save waiting on its lock does."""

    def __init__(self, kind: type) -> None:
        self.kind = kind
        self.holding = asyncio.Event()
        self.release = asyncio.Event()

    async def __call__(self, event: DaemonEvent, log: SessionEventLog) -> None:
        relayed = getattr(event, "worker_id", None) is not None
        if isinstance(event, self.kind) and relayed and not self.holding.is_set():
            self.holding.set()
            await self.release.wait()


async def _cancel_while_saving(parent: Session, tmp_path: Path, kind: type) -> Path:
    slow = _SlowSave(kind)
    parent.event_log.subscribe(slow)  # before the writer, as the daemon wires them
    writer, db = await _recorded(parent, tmp_path)
    try:
        running = asyncio.create_task(run_child_task(parent, ChildTask(task="t", call_id="c_s")))
        await asyncio.wait_for(slow.holding.wait(), 10)
        running.cancel()  # delegate_stop, or the turn's end stopping a background worker
        for _ in range(5):
            await asyncio.sleep(0)
        slow.release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(running, 10)
    finally:
        await writer.close()
    return db


async def test_a_call_announced_during_a_cancel_keeps_its_row(tmp_path: Path) -> None:
    parent, _ = _delegate_parent(tmp_path, READ, DONE)
    db = await _cancel_while_saving(parent, tmp_path, ToolCall)

    [(name, call_id, cls, status, worker_id, parent_call)] = _calls(db)
    assert (name, cls, status, parent_call) == ("fs_read", "A", "error", "c_s")
    assert call_id.startswith(f"{worker_id}/")
    [args] = _rows(db, "SELECT arguments FROM tool_calls")
    assert "notes.md" in args[0]


async def test_a_result_delivered_during_a_cancel_keeps_its_row(tmp_path: Path) -> None:
    parent, _ = _delegate_parent(tmp_path, READ, DONE)
    db = await _cancel_while_saving(parent, tmp_path, ToolResult)

    [(name, _id, _cls, status, _worker, _parent)] = _calls(db)
    assert (name, status) == ("fs_read", "success")
    # Answered once: the run's settle did not answer it again.
    results = [e for e in parent.event_log.all_events if isinstance(e, ToolResult)]
    assert [(r.status, r.worker_id is not None) for r in results] == [("success", True)]


async def test_a_decision_relayed_during_a_cancel_keeps_its_row(tmp_path: Path) -> None:
    write = _call("fs_write", '{"path": "out.md", "content": "x"}')
    parent, dispatcher = _delegate_parent(tmp_path, write, DONE)
    dispatcher.ledger = _Ledger()  # type: ignore[assignment]
    db = await _cancel_while_saving(parent, tmp_path, DecisionLogged)

    [(worker_id, parent_call)] = _rows(db, "SELECT worker_id, parent_call_id FROM decisions")
    [call] = _calls(db)
    assert (worker_id, parent_call) == (call[4], "c_s")
