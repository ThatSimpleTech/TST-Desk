"""What helpers and calls that ran beside each other leave when TST Desk dies (TD-5587)."""

from __future__ import annotations

import json
import sqlite3
from functools import partial
from pathlib import Path

import pytest

from tests.test_goes_on import (
    _asked,
    _chat,
    _crash,
    _daemon,
    _ended,
    _loopback,
    _of,
    _results,
    work,
)
from tests.test_server_wait import _call, _say, _until
from tstd.mock import Script
from tstd.protocol import ApprovalRequest, SessionState, ToolCall, ToolResult, TurnComplete
from tstd.provider import ChatMessage, content_as_text
from tstd.session import Session
from tstd.turn_seal import CUT_BY_RESTART

__all__ = ["_loopback", "work"]  # the fixtures of that file

_TASK = "HELPERTASK: write h.txt"
_WRITES = "echo ran >> h.txt; while [ ! -e go ]; do sleep 0.05; done"


def _is_helper(messages: list[ChatMessage]) -> bool:
    return any(_TASK in content_as_text(m.content) for m in messages if m.role == "user")


def _sends_a_helper(messages: list[ChatMessage]) -> Script:
    if _is_helper(messages):
        return _call("shell", command=_WRITES)
    return _call("delegate", task=_TASK, kind="worker")


def _open_cards(session: Session) -> list[str]:
    """The cards that a window shows: a result takes one away."""
    found: list[str] = []
    for event in session.event_log.all_events:
        if isinstance(event, ApprovalRequest):
            found.append(event.tool_call_id)
        elif isinstance(event, ToolResult) and event.tool_call_id in found:
            found.remove(event.tool_call_id)
    return found


def _on_disk(data: Path, session: Session, ident: str) -> bool:
    log = data / "sessions" / session.id / "events.jsonl"
    lines = log.read_text("utf-8").splitlines()
    return any(ident in line and '"approval_request"' in line for line in lines)


async def _card(data: Path, session: Session, *, helper: bool) -> str:
    """The id of the next card, once it is on the disk. With *helper* it is the helper's
    own: sending it asked too, and that was approved."""
    while True:
        await _until(lambda: bool(session._pending_approvals), 30.0)
        ident = next(iter(session._pending_approvals))
        if ("/" in ident) is helper:
            await _until(partial(_on_disk, data, session, ident))
            return ident
        assert session.resolve_approval(ident, approved=True)
        # The helper's own may come at once, so there may be no moment without any.
        await _until(lambda sent=ident: sent not in session._pending_approvals)  # type: ignore[misc]


@pytest.mark.parametrize("goes_on", [True, False])
async def test_a_helpers_open_card_goes_when_its_run_is_gone(
    tmp_path: Path, work: Path, goes_on: bool
) -> None:
    async with _daemon(tmp_path / "d", _sends_a_helper, ask=True) as (daemon, _):
        first = await _asked(daemon, work, "Go.")
        ident = await _card(tmp_path / "d", first, helper=True)
        after = _crash(tmp_path / "d", tmp_path / "copy")
    if not goes_on:  # as an older version left it: the turn ends there
        (after / "sessions" / first.id / "turn.json").unlink()
    async with _daemon(after, [_say("I see.")], ask=True) as (daemon, _):
        await daemon._ensure_restored(first.id)
        session = _chat(daemon, first.id)
        assert (await _ended(session, 1)).failed is not goes_on
        assert _open_cards(session) == []
        told = [r for r in _of(session, ToolResult) if r.tool_call_id == ident]
        call = next(c for c in _of(session, ToolCall) if c.tool_call_id == ident)
        assert [(r.worker_id, r.parent_call_id) for r in told] == [
            (call.worker_id, call.parent_call_id)
        ]
        if goes_on:
            assert told[0].error_code == "approval_stopped" and "waited for" in told[0].output
    with sqlite3.connect(after / "audit.db") as db:
        wrote = "SELECT name, status FROM tool_calls WHERE tool_call_id = ?"
        assert db.execute(wrote, (ident,)).fetchall() == [("shell", "error")]
    assert not (work / "h.txt").exists()


async def test_a_card_of_a_turn_that_ended_there_is_gone_too(tmp_path: Path, work: Path) -> None:
    asks = [_call("shell", command="echo ran >> h.txt")]
    async with _daemon(tmp_path / "d", asks, ask=True) as (daemon, _):
        first = await _asked(daemon, work, "Go.")
        await _card(tmp_path / "d", first, helper=False)
        after = _crash(tmp_path / "d", tmp_path / "copy")
    (after / "sessions" / first.id / "turn.json").unlink()
    async with _daemon(after, [], ask=True) as (daemon, _):
        await daemon._ensure_restored(first.id)
        session = _chat(daemon, first.id)
        assert _of(session, TurnComplete)[-1].failed
        assert _open_cards(session) == []


async def test_a_second_crash_in_a_helpers_approved_call_waits_for_the_person(
    tmp_path: Path, work: Path
) -> None:
    data = tmp_path / "d"
    sid = ""
    for crash in (1, 2):
        async with _daemon(data, _sends_a_helper, ask=True) as (daemon, _):
            if not sid:
                sid = (await _asked(daemon, work, "Go.")).id
            session = _chat(daemon, sid)
            ident = await _card(data, session, helper=True)
            assert session.resolve_approval(ident, approved=True)
            await _until(
                lambda n=crash: (
                    (work / "h.txt").exists()  # type: ignore[misc]
                    and (work / "h.txt").read_text().count("ran") == n
                ),
                30.0,
            )
            data = _crash(data, tmp_path / f"copy{crash}")
    async with _daemon(data, _sends_a_helper, ask=True) as (daemon, _):
        session = _chat(daemon, sid)
        await _until(lambda: session.state == "paused", 30.0)
        why = str(_of(session, SessionState)[-1].reason)
        assert "crashed twice" in why and "delegate" in why
        assert (work / "h.txt").read_text().count("ran") == 2


@pytest.mark.parametrize("quick_first", [True, False])
async def test_what_ended_beside_a_call_that_was_cut_is_not_lost(
    tmp_path: Path, work: Path, quick_first: bool
) -> None:
    """Plan B 2.8: each result is saved as it comes, whichever of the calls it belongs to."""
    quick = ("delegate", json.dumps({"task": "QUICK: read b.txt", "kind": "research"}))
    slow = ("delegate", json.dumps({"task": "SLOW: read a.txt", "kind": "research"}))
    both = (quick, slow) if quick_first else (slow, quick)

    def model(messages: list[ChatMessage]) -> Script:
        said = " ".join(content_as_text(m.content) for m in messages if m.role == "user")
        if "QUICK" in said:
            return _say("REPORT: b.txt says plum.")
        if "SLOW" in said:
            return Script(kind="stream", content="a b c", chunk_delay=30)
        if any(m.role == "tool" for m in messages):
            return _say("I see.")
        return Script(kind="tool_call", tool_batch=both)

    async with _daemon(tmp_path / "d", model) as (daemon, _):
        first = await _asked(daemon, work, "Send two.")
        await _until(lambda: bool(_results(first)), 30.0)
        assert "plum" in _results(first)[0][0]
        after = _crash(tmp_path / "d", tmp_path / "copy")
    async with _daemon(after, model) as (daemon, mock):
        session = _chat(daemon, first.id)
        assert not (await _ended(session, 1)).failed
        read = [content_as_text(m.content) for m in mock.calls[-1].messages if m.role == "tool"]
        read = read if quick_first else read[::-1]
        assert "plum" in read[0] and read[1].startswith(CUT_BY_RESTART)
        assert len(_results(session)) == 2, "each has one result in the chat"
