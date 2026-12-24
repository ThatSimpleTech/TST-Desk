"""TD-5522: every tool call of a chat has an id of its own."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.test_dispatch import make_config, start_loop, wait_for_turn
from tests.test_shell_tools import make_shell_dispatcher
from tstd.call_ids import own_ids
from tstd.mock import MockProvider, Script
from tstd.protocol import ToolCall, ToolResult
from tstd.router import TierRouter
from tstd.session import Session


def _call(index: int, call_id: str) -> dict[str, str | int]:
    return {"index": index, "id": call_id, "name": "fs_read", "arguments": "{}"}


def test_a_new_id_is_kept_and_a_used_or_missing_one_is_replaced() -> None:
    used: set[str] = set()
    first = {0: _call(0, "a"), 1: _call(1, "a"), 2: _call(2, "")}
    assert own_ids([first], used) == 2
    ids = [str(call["id"]) for call in first.values()]
    assert ids[0] == "a"
    assert len(set(ids)) == 3
    assert all(ids)
    again = {0: _call(0, "a"), 1: _call(1, "b")}
    assert own_ids([again], used) == 1
    assert again[1]["id"] == "b"
    assert used == {*ids, str(again[0]["id"]), "b"}


def _read(path: str) -> Script:
    # The scripted provider sends the id ``call_mock_1`` for every one of these.
    return Script(kind="tool_call", tool_name="fs_read", tool_arguments=json.dumps({"path": path}))


async def _two_reads(tmp_path: Path) -> tuple[Session, MockProvider]:
    for name in ("a.txt", "b.txt"):
        (tmp_path / name).write_text(f"inside {name}\n")
    script = [_read("a.txt"), _read("b.txt"), Script(kind="stream", content="Read both.")]
    mock = MockProvider(sequences={"test-brain": script})
    session = Session(str(tmp_path))
    dispatcher = make_shell_dispatcher(tmp_path)
    await start_loop(
        session, TierRouter(lead_turns=2000), mock, make_config(), dispatcher.registry, dispatcher
    )
    await session.add_user_message("Read a.txt and b.txt")
    await wait_for_turn(session, 1, 10.0)
    return session, mock


@pytest.mark.asyncio
async def test_two_steps_under_one_id_are_two_calls(tmp_path: Path) -> None:
    session, mock = await _two_reads(tmp_path)
    try:
        events = session.event_log.all_events
        calls = [e for e in events if isinstance(e, ToolCall)]
        results = {e.tool_call_id: e.output for e in events if isinstance(e, ToolResult)}
        assert [c.arguments["path"] for c in calls] == ["a.txt", "b.txt"]
        assert calls[0].tool_call_id == "call_mock_1"
        assert calls[1].tool_call_id != "call_mock_1"
        assert "inside a.txt" in results[calls[0].tool_call_id]
        assert "inside b.txt" in results[calls[1].tool_call_id]
        # The model reads the same pairs: each result under its own call's id.
        sent = mock.calls[-1].messages
        asked = [c.id for m in sent for c in (m.tool_calls or [])]
        answered = [m.tool_call_id for m in sent if m.role == "tool"]
        assert asked == answered == [c.tool_call_id for c in calls]
    finally:
        await session.cancel()


@pytest.mark.asyncio
async def test_an_opened_chat_knows_the_ids_in_its_log(tmp_path: Path) -> None:
    session, _ = await _two_reads(tmp_path)
    try:
        session._used_call_ids = None  # as after a restart
        assert "call_mock_1" in session.used_call_ids
        assert len(session.used_call_ids) == 2
    finally:
        await session.cancel()
