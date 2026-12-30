"""An answer belongs to one call, also where a helper's model repeats its ids (TD-5593, W2A-5)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.free_chats import ended, lines
from tests.test_asks_at_end import Scripted, answer, at_end, folder, listed, run, say
from tests.test_goes_on import _asked, _daemon, _loopback, work
from tests.test_server_wait import _call, _say, _until
from tstd.approval_record import Approver
from tstd.held_asks import call_key
from tstd.mock import Script
from tstd.protocol import AnswerHeldAsks, ApprovalRequest, Approve, HeldAsk, ToolCall, ToolResult
from tstd.provider import ChatMessage, content_as_text

__all__ = ["_loopback", "folder", "lines", "work"]

TASK = "HELPERTASK: tidy up"


def _tidies(messages: list[ChatMessage]) -> Script:
    """The mock gives each call of the helper the same id."""
    if not any(TASK in content_as_text(m.content) for m in messages if m.role == "user"):
        done = any(m.role == "tool" for m in messages)
        return _say("Done.") if done else _call("delegate", task=TASK, kind="worker")
    ran = sum(m.role == "tool" for m in messages)
    return [
        _call("shell", command="echo one > one.txt"),
        _call("shell", command="rm -r photos"),
        _say("Tidy."),
    ][ran]


async def test_a_late_approve_is_none_for_the_helpers_next_call(tmp_path: Path, work: Path) -> None:
    """The phone had no net: its Approve arrives when the next card is open."""
    (work / "photos").mkdir()
    async with _daemon(tmp_path / "d", _tidies, ask=True) as (daemon, _):
        chat = await _asked(daemon, work, "Go.")

        async def card(n: int) -> str:
            def cards() -> list[ApprovalRequest]:
                return [e for e in chat.event_log.all_events if isinstance(e, ApprovalRequest)]

            await _until(lambda: len(cards()) == n and bool(chat._pending_approvals), 30.0)
            return cards()[-1].tool_call_id

        assert chat.resolve_approval(await card(1), approved=True)  # sending the helper
        first = await card(2)
        assert chat.resolve_approval(first, approved=True)
        second = await card(3)
        assert second != first
        late = Approve(session_id=chat.id, tool_call_id=first)
        told = json.loads(str(await daemon._dispatch_parsed(late, None)))
        assert (told["type"], told["code"]) == ("error", "no_pending_approval")
        assert second in chat._pending_approvals and (work / "photos").exists()

        assert chat.resolve_approval(second, approved=False)
        await _until(lambda: not chat.turn_in_flight, 30.0)
        assert (work / "photos").exists()
        # Every call of the log has one result, under its own id.
        log = chat.event_log.all_events
        called = [e.tool_call_id for e in log if isinstance(e, ToolCall) and e.name == "shell"]
        ended_ = [e.tool_call_id for e in log if isinstance(e, ToolResult)]
        assert len(called) == len(set(called)) == 2 and all(ended_.count(i) == 1 for i in called)


@pytest.mark.usefixtures("lines")
async def test_an_answer_that_comes_late_is_none_to_what_waits_now(
    tmp_path: Path, folder: Path
) -> None:
    """One phone answered, another still shows the first list. The call's own id is the same."""
    async with at_end(tmp_path / "data", folder, Scripted(say("Hi."))) as (_, chat):

        async def holds(command: str) -> HeldAsk:
            arguments = {"command": command}
            ask = HeldAsk(
                id="run-1/call_0",
                tool_call_id="run-1/call_0",
                kind="call",
                tool_name="shell",
                summary=f"Run `{command}`",
                arguments=arguments,
                decision_class="B",
            )
            await chat.asks.hold(ask, call_key("shell", arguments))
            return chat.asks.waiting[-1]

        first = await holds("ls")
        yes = AnswerHeldAsks(session_id=chat.id, allow=[first.id])
        answered = chat.asks.answer(yes, Approver("window"))
        assert not isinstance(answered, str)
        await chat.asks.take(answered[0])
        second = await holds("rm -r photos")
        assert second.id != first.id and second.tool_call_id == first.tool_call_id
        assert isinstance(chat.asks.answer(yes, Approver("phone")), str), "an error, not a yes"


@pytest.mark.usefixtures("lines")
async def test_the_id_of_what_waits_comes_through_the_log_whole(
    tmp_path: Path, folder: Path
) -> None:
    """The log hides what looks like a key: an answer by such an id would find nothing."""
    model = Scripted(run("touch one.txt"), say("Waits."), say("Fine."))
    async with at_end(tmp_path / "data", folder, model) as (d, chat):
        await chat.add_user_message("Make it.")
        await ended(chat)
        assert [a.id for a in listed(chat)] == [a.id for a in chat.asks.waiting]
        told = await answer(d, chat, deny=[listed(chat)[0].id])
        assert told["type"] == "asks_waiting"
