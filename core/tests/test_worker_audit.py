"""A worker's tool calls are in the audit log and on its parent's log (TD-5423).

A ``delegate`` child, a ``workflow`` task and its checker each record every
tool call, its class, the approval outcome and its result with
``worker_id`` and ``parent_call_id``, through the parent's audit writer.
The calls are relayed onto the parent's event log, so a window attached to
the parent sees them; every one went through the decision classifier.
"""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from tests.test_approval_worker import SHELL, _asking_parent, _first_card
from tests.test_delegate import _bind_runtime, _parent_dispatcher, _workspace
from tests.test_workflow import _parent, _Provider
from tstd.audit import AuditStore, audit_db_path
from tstd.audit_queries import export_rows
from tstd.audit_rows import read_all
from tstd.audit_wire import AuditFilters
from tstd.audit_writer import AuditWriter
from tstd.autonomy.ledger import LedgerEntry
from tstd.mock import MockProvider, Script
from tstd.protocol import DecisionLogged, ToolCall, ToolResult
from tstd.provider import ChatCompletionRequest
from tstd.session import Session
from tstd.tools.delegate import ChildTask, run_child_task
from tstd.tools.dispatch import ToolDispatcher
from tstd.tools.workflow import handle_workflow

READ = Script(kind="tool_call", tool_name="fs_read", tool_arguments='{"path": "notes.md"}')
LIST = Script(kind="tool_call", tool_name="fs_list", tool_arguments='{"path": "."}')
DONE = Script(kind="text", content="done")


def _call(tool: str, args: str) -> Script:
    return Script(kind="tool_call", tool_name=tool, tool_arguments=args)


async def _recorded(parent: Session, tmp_path: Path) -> tuple[AuditWriter, Path]:
    db = audit_db_path(tmp_path)
    writer = AuditWriter(AuditStore(db))
    writer.start()
    writer.attach_session(parent)
    tracker = parent.cost_tracker
    if tracker is not None:
        # As the parent loop wires it (TD-902): every model call reaches the writer.
        tracker.add_listener(lambda rec, cls: writer.record_model_call(parent.id, rec, cls))
    return writer, db


def _rows(db: Path, sql: str) -> list[tuple[Any, ...]]:
    conn = sqlite3.connect(db)
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


def _calls(db: Path) -> list[tuple[Any, ...]]:
    return _rows(
        db,
        "SELECT name, tool_call_id, decision_class, status, worker_id, parent_call_id"
        " FROM tool_calls ORDER BY id",
    )


def _relayed(parent: Session, kind: type) -> list[Any]:
    return [
        e for e in parent.event_log.all_events if isinstance(e, kind) and e.worker_id is not None
    ]


class _Ledger:
    """Takes every decision, as the workspace ledger does for one with a commit."""

    def __init__(self) -> None:
        self.entries: list[LedgerEntry] = []

    async def append(self, entry: LedgerEntry) -> None:
        self.entries.append(entry)


def _delegate_parent(tmp_path: Path, *scripts: Script) -> tuple[Session, ToolDispatcher]:
    ws = _workspace(tmp_path)
    parent = Session(str(ws))
    dispatcher = _parent_dispatcher(ws)
    _bind_runtime(parent, dispatcher, MockProvider(sequences={"test-worker": list(scripts)}))
    return parent, dispatcher


async def test_a_delegate_with_two_tool_calls_records_both_with_ids(tmp_path: Path) -> None:
    parent, _ = _delegate_parent(tmp_path, READ, LIST, DONE)
    writer, db = await _recorded(parent, tmp_path)
    try:
        await run_child_task(parent, ChildTask(task="look around", call_id="call_d1"))
    finally:
        await writer.close()

    rows = _calls(db)
    assert [r[0] for r in rows] == ["fs_read", "fs_list"]
    worker_ids = {r[4] for r in rows}
    assert len(worker_ids) == 1 and None not in worker_ids
    for _name, call_id, decision_class, status, worker, parent_call in rows:
        assert call_id.startswith(f"{worker}/")
        assert decision_class in ("A", "B") and status == "success"
        assert parent_call == "call_d1"
    # Its model calls name the run too (the usage export's two columns).
    models = _rows(db, "SELECT worker_id, parent_call_id FROM model_calls")
    assert models and set(models) == {(rows[0][4], "call_d1")}
    store = AuditStore(db)
    try:
        assert store.verify_chain().ok
        usage = export_rows(store)
        assert {(r["worker_id"], r["parent_call_id"]) for r in usage} == {(rows[0][4], "call_d1")}
        view = [r for r in read_all(store, AuditFilters(kinds=["tool_call"]))]
        assert {(r.worker_id, r.parent_call_id) for r in view} == {(rows[0][4], "call_d1")}
    finally:
        store.close()


async def test_the_parents_log_carries_the_relayed_calls_and_results(tmp_path: Path) -> None:
    parent, _ = _delegate_parent(tmp_path, READ, LIST, DONE)
    await run_child_task(parent, ChildTask(task="look around", call_id="call_d2"))

    calls = _relayed(parent, ToolCall)
    results = _relayed(parent, ToolResult)
    assert [c.name for c in calls] == ["fs_read", "fs_list"]
    assert [r.tool_call_id for r in results] == [c.tool_call_id for c in calls]
    assert all(c.session_id == parent.id and c.parent_call_id == "call_d2" for c in calls)
    assert all(c.decision_class is not None for c in calls)
    assert len({e.worker_id for e in (*calls, *results)}) == 1
    assert "hello from notes" in results[0].output
    # Each call is announced before its result.
    seqs = [e.seq for e in parent.event_log.all_events if e in (*calls, *results)]
    assert seqs == sorted(seqs)
    order = [type(e) for e in parent.event_log.all_events if e in (*calls, *results)]
    assert order == [ToolCall, ToolResult, ToolCall, ToolResult]


async def test_every_child_call_goes_through_the_classifier(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent, dispatcher = _delegate_parent(tmp_path, READ, LIST, DONE)
    classifier = dispatcher.classifier
    assert classifier is not None
    seen: list[str] = []
    real = classifier.classify

    async def spy(request: Any) -> Any:
        seen.append(request.tool_name)
        return await real(request)

    monkeypatch.setattr(classifier, "classify", spy)
    await run_child_task(parent, ChildTask(task="look around", call_id="call_d3"))
    # Once for the relayed event, once at the dispatcher's gate (AGENTS §2.6).
    assert seen.count("fs_read") >= 2 and seen.count("fs_list") >= 2


async def test_a_refused_child_call_records_its_decision(tmp_path: Path) -> None:
    escape = _call("fs_write", '{"path": "../outside.txt", "content": "x"}')
    steering = _call("fs_write", '{"path": "AGENTS.md", "content": "new rules"}')
    parent, _ = _delegate_parent(tmp_path, escape, steering, DONE)
    writer, db = await _recorded(parent, tmp_path)
    try:
        await run_child_task(parent, ChildTask(task="write things", call_id="call_r1"))
    finally:
        await writer.close()

    rows = _calls(db)
    assert [(r[0], r[2], r[3], r[5]) for r in rows] == [
        ("fs_write", "C", "refused", "call_r1"),
        ("fs_write", "C", "refused", "call_r1"),
    ]
    assert all(r[4] is not None for r in rows)
    assert not (tmp_path / "outside.txt").exists()
    assert (tmp_path / "ws" / "AGENTS.md").read_text(encoding="utf-8") == "root rules\n"


async def test_a_child_decision_is_relayed_and_recorded_with_its_ids(tmp_path: Path) -> None:
    write = _call("fs_write", '{"path": "out.md", "content": "x"}')
    parent, dispatcher = _delegate_parent(tmp_path, write, DONE)
    dispatcher.ledger = _Ledger()  # type: ignore[assignment]
    writer, db = await _recorded(parent, tmp_path)
    try:
        await run_child_task(parent, ChildTask(task="write", call_id="call_l1"))
    finally:
        await writer.close()

    [decision] = _relayed(parent, DecisionLogged)
    assert decision.session_id == parent.id and decision.parent_call_id == "call_l1"
    [(worker_id, parent_call)] = _rows(db, "SELECT worker_id, parent_call_id FROM decisions")
    assert (worker_id, parent_call) == (decision.worker_id, "call_l1")
    [call] = _calls(db)
    assert call[4] == worker_id


async def test_a_child_calls_approval_names_the_workers_own_row(tmp_path: Path) -> None:
    parent, dispatcher = await _asking_parent(tmp_path)
    _bind_runtime(parent, dispatcher, MockProvider(sequences={"test-worker": [SHELL, DONE]}))
    writer, db = await _recorded(parent, tmp_path)
    try:
        running = asyncio.create_task(run_child_task(parent, ChildTask(task="t", call_id="c_a1")))
        card = await _first_card(parent)
        parent.resolve_approval(card.tool_call_id, approved=True)
        await asyncio.wait_for(running, 10)
    finally:
        await writer.close()

    [(row_id, call_id, worker_id)] = _rows(db, "SELECT id, tool_call_id, worker_id FROM tool_calls")
    assert call_id == card.tool_call_id and worker_id is not None
    [(tool_call, outcome)] = _rows(db, "SELECT tool_call, outcome FROM approvals")
    assert (tool_call, outcome) == (row_id, "approved")


def _workflow_answer(request: ChatCompletionRequest) -> Script:
    """Each child reads once and answers; the checker answers with a verdict."""
    if request.messages[-1].role != "tool":
        return READ
    if request.model == "test-validator":
        return Script(kind="text", content="VERDICT: pass\nIt read the file.")
    return Script(kind="text", content="notes say hello")


async def test_a_workflow_task_and_its_checker_record_their_calls(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    parent = _parent(ws, _Provider(_workflow_answer))
    writer, db = await _recorded(parent, tmp_path)
    try:
        await handle_workflow(parent, [{"task": "read notes.md"}], tool_call_id="call_wf")
    finally:
        await writer.close()

    rows = _calls(db)
    assert [r[0] for r in rows] == ["fs_read", "fs_read"]
    assert {r[5] for r in rows} == {"call_wf"}
    # The task and its checker are two runs under one workflow call, each
    # call under its own run's id.
    task_row, check_row = rows
    assert task_row[4] is not None and check_row[4] is not None
    assert task_row[4] != check_row[4]
    assert all(r[1].startswith(f"{r[4]}/") for r in rows)
    assert all(r[2] is not None and r[3] == "success" for r in rows)
    calls = _relayed(parent, ToolCall)
    assert {c.parent_call_id for c in calls} == {"call_wf"} and len(calls) == 2
    store = AuditStore(db)
    try:
        assert store.verify_chain().ok
    finally:
        store.close()


def test_a_workers_class_b_decision_does_not_feed_the_drift_check() -> None:
    """Relayed child decisions are skipped, as before the relay existed (no unasked change)."""
    from tstd.loop import note_class_b
    from tstd.protocol import DecisionLogged
    from tstd.session import Session

    session = Session("/tmp/ws")
    child = DecisionLogged(
        session_id=session.id,
        decision_class="B",
        what="w",
        why="y",
        worker_id="run-1",
        parent_call_id="call_0",
        seq=1,
    )
    note_class_b(session, child)
    assert session.autonomy_class_b is False
    own = child.model_copy(update={"worker_id": None, "parent_call_id": None})
    note_class_b(session, own)
    assert session.autonomy_class_b is True


async def test_a_workers_web_fetch_question_pass_is_its_runs_spend() -> None:
    """TD-5423 review round 5: web_fetch's question pass was recorded as the session's own."""
    from types import SimpleNamespace

    from tstd.tools.delegate_relay import WorkerTag
    from tstd.tools.web_extract import _record_cost

    seen: list[dict[str, object]] = []

    class Spy:
        def record(self, *args: object, **kwargs: object) -> float:
            seen.append(kwargs)
            return 0.0

    child = SimpleNamespace(
        cost_tracker=Spy(), worker_tag=WorkerTag(worker_id="run-2", parent_call_id="call_d2")
    )
    await _record_cost(child, object(), None)  # type: ignore[arg-type]
    assert (seen[0]["worker_id"], seen[0]["parent_call_id"]) == ("run-2", "call_d2")
