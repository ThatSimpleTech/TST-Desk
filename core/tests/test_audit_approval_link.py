"""Each approval names exactly the tool call it decided (TD-5421, review round 2).

Models repeat call ids across turns (``call_0`` every turn). Joined by
session and call id, a phone approval of a later call showed on an earlier
call nobody asked about, and the approver filter returned both. The writer
now holds the decision of a call still waiting on its result and writes it
with that call's row, naming its row id; any other is written at once,
naming none, and so is one whose call's result never comes.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from tstd.approval_record import ApprovalDecision, Approver
from tstd.audit import AuditStore
from tstd.audit_rows import read_all
from tstd.audit_wire import AuditFilters
from tstd.audit_writer import AuditWriter
from tstd.protocol import SessionState
from tstd.protocol import ToolCall as ToolCallEvent
from tstd.protocol import ToolResult as ToolResultEvent
from tstd.session import Session


@pytest.fixture
def store(tmp_path: Path) -> Iterator[AuditStore]:
    s = AuditStore(tmp_path / "audit.db")
    yield s
    s.close()


async def _call(session: Session, call_id: str, name: str, decision_class: str) -> None:
    await session.event_log.add(
        ToolCallEvent(
            session_id=session.id,
            tool_call_id=call_id,
            name=name,
            arguments={},
            decision_class=decision_class,  # type: ignore[arg-type]
            seq=1,
        )
    )


async def _result(session: Session, call_id: str) -> None:
    await session.event_log.add(
        ToolResultEvent(
            session_id=session.id, tool_call_id=call_id, status="success", output="ok", seq=1
        )
    )


def _decide(session: Session, call_id: str, approver: Approver, ts: float) -> None:
    # What Session._await_approval_resolution does once a card is answered.
    assert session.approval_recorder is not None
    session.approval_recorder(ApprovalDecision(call_id, "approved", approver, None, ts))


async def test_a_repeated_call_id_shows_the_approval_only_on_the_call_asked(
    store: AuditStore,
) -> None:
    session = Session("/tmp/ws")
    writer = AuditWriter(store)
    writer.start()
    writer.attach_session(session)
    # Turn 1: call_0 reads a file, unasked.
    await _call(session, "call_0", "fs_read", "A")
    await _result(session, "call_0")
    # Turn 2: the model says call_0 again; this one asks, and a phone approves.
    await _call(session, "call_0", "shell", "B")
    _decide(session, "call_0", Approver("phone", "Pixel"), 500.0)
    await _result(session, "call_0")
    await writer.close()

    calls = {r.tool: r for r in read_all(store, AuditFilters(kinds=["tool_call"]))}
    assert calls["fs_read"].approval_outcome is None and calls["fs_read"].approver_kind is None
    shell = calls["shell"]
    assert (shell.approval_outcome, shell.approver_kind, shell.approver) == (
        "approved",
        "phone",
        "Pixel",
    )
    assert shell.approval_ts == 500.0
    asked = read_all(store, AuditFilters(kinds=["tool_call"], approver="phone"))
    assert [r.tool for r in asked] == ["shell"]
    (approval,) = read_all(store, AuditFilters(kinds=["approval"]))
    assert approval.detail["tool_call"] == shell.id


async def test_an_approval_with_no_waiting_call_is_written_at_once_naming_none(
    store: AuditStore,
) -> None:
    session = Session("/tmp/ws")
    writer = AuditWriter(store)
    writer.start()
    writer.attach_session(session)
    await _call(session, "call_0", "fs_read", "A")
    await _result(session, "call_0")
    # An external import's card, or a worker's call: no call of this id waits.
    _decide(session, "external-import:/x", Approver("window"), 20.0)
    _decide(session, "call_0", Approver("cli"), 30.0)
    await writer._queue.join()
    try:
        rows = store._conn.execute(
            "SELECT tool_call_id, tool_call FROM approvals ORDER BY id"
        ).fetchall()
        assert rows == [("external-import:/x", None), ("call_0", None)]
        (call,) = read_all(store, AuditFilters(kinds=["tool_call"]))
        assert call.approver_kind is None  # a later approval never attaches to it
    finally:
        await writer.close()


async def test_an_approval_whose_result_never_comes_is_still_recorded(
    store: AuditStore,
) -> None:
    session = Session("/tmp/ws")
    writer = AuditWriter(store)
    writer.start()
    writer.attach_session(session)
    await _call(session, "call_0", "shell", "B")
    _decide(session, "call_0", Approver("window"), 40.0)
    await session.event_log.add(
        SessionState(session_id=session.id, state="cancelled", reason="stop", seq=1)
    )
    await _call(session, "call_1", "shell", "B")
    _decide(session, "call_1", Approver("cli"), 50.0)
    await writer.close()  # a shutdown writes what is still held
    conn = AuditStore(store.db_path)
    try:
        rows = conn._conn.execute(
            "SELECT tool_call_id, approver_kind, tool_call FROM approvals ORDER BY id"
        ).fetchall()
    finally:
        conn.close()
    assert rows == [("call_0", "window", None), ("call_1", "cli", None)]


async def test_two_waiting_calls_with_one_id_never_get_a_guessed_approval(
    store: AuditStore,
) -> None:
    """Round 3: a phone's approval of the shell call landed on the fs_read row."""
    session = Session("/tmp/ws")
    writer = AuditWriter(store)
    writer.start()
    writer.attach_session(session)
    # One reply, two calls sharing the id "": which one a decision is for is unknown.
    await _call(session, "", "fs_read", "A")
    await _call(session, "", "shell", "B")
    _decide(session, "", Approver("phone", "Pixel"), 500.0)
    await _result(session, "")
    await _result(session, "")
    await writer.close()

    calls = read_all(store, AuditFilters(kinds=["tool_call"]))
    assert all(r.approver_kind is None for r in calls), [(r.tool, r.approver_kind) for r in calls]
    (approval,) = read_all(store, AuditFilters(kinds=["approval"]))
    assert approval.detail["tool_call"] is None


async def test_a_call_left_by_a_failed_turn_does_not_make_its_reused_id_ambiguous(
    store: AuditStore,
) -> None:
    """Round 4: the next turn's lone call_0 lost its approval link to the abandoned one."""
    session = Session("/tmp/ws")
    writer = AuditWriter(store)
    writer.start()
    writer.attach_session(session)
    # Turn 1 fails while call_0 waits on its result.
    await _call(session, "call_0", "shell", "B")
    await session.event_log.add(SessionState(session_id=session.id, state="failed", seq=1))
    # Turn 2: a lone call_0 asks, and the window approves.
    await _call(session, "call_0", "fs_write", "B")
    _decide(session, "call_0", Approver("window"), 700.0)
    await _result(session, "call_0")
    await writer.close()

    calls = {r.tool: r for r in read_all(store, AuditFilters(kinds=["tool_call"]))}
    assert (calls["fs_write"].approval_outcome, calls["fs_write"].approver_kind) == (
        "approved",
        "window",
    )
