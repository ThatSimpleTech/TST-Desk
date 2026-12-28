"""Attach to an older chat whose window was trimmed sends its history (TD-5201)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from websockets.asyncio.client import connect

from tstd.daemon import Daemon
from tstd.protocol import (
    PROTOCOL_VERSION,
    AssistantDelta,
    AssistantReasoning,
    DaemonEvent,
    ToolCall,
    ToolResult,
    TurnComplete,
    UserTurn,
)
from tstd.provider import ChatMessage, FunctionCall
from tstd.provider import ToolCall as WireCall
from tstd.session_persist import SessionPersist
from tstd.session_store import SessionStore

SECRET = "sk-PROJEXAMPLEKEYfakefake0000abcd"  # tst-secret-ok
SID = "sid-older"


async def _seed(data_dir: Path, workspace: Path) -> None:
    """A three-turn chat whose window kept only the end of its third turn."""
    store = SessionStore(data_dir)
    await store.upsert(SID, str(workspace), "idle")
    persist = SessionPersist(data_dir)
    persist.prepare(SID)
    window: list[DaemonEvent] = [
        AssistantReasoning(session_id=SID, delta="thinking", seq=1),
        ToolCall(session_id=SID, tool_call_id="c3", name="read_file", arguments={}, seq=1),
        ToolResult(session_id=SID, tool_call_id="c3", status="success", output="mon", seq=1),
        AssistantDelta(session_id=SID, delta="Water on Monday.", seq=1),
        TurnComplete(session_id=SID, tokens=1, cost=0.0, tier="brain", duration=1.0, seq=1),
    ]
    for offset, event in enumerate(window):
        event.seq = 500 + offset
        persist.append_event(SID, event)
    call = WireCall(id="c3", function=FunctionCall(name="read_file", arguments="{}"))
    persist.save_conversation(
        SID,
        [
            ChatMessage(role="user", content=f"My key is {SECRET}, plan the beds"),
            ChatMessage(role="assistant", content="Three raised beds."),
            ChatMessage(role="user", content="When should I water?"),
            ChatMessage(role="assistant", content=None, tool_calls=[call]),
            ChatMessage(role="tool", content="mon", tool_call_id="c3"),
            ChatMessage(role="assistant", content="Water on Monday."),
        ],
    )


async def _recv(ws: Any) -> dict[str, Any]:
    return dict(json.loads(await asyncio.wait_for(ws.recv(), timeout=5)))


@asynccontextmanager
async def _daemon(data_dir: Path) -> AsyncIterator[Daemon]:
    daemon = Daemon(data_dir=data_dir)
    task = asyncio.create_task(daemon.run())
    try:
        for _ in range(100):
            if daemon.ws_server.port:
                break
            await asyncio.sleep(0.05)
        yield daemon
    finally:
        daemon._shutdown_event.set()
        await asyncio.gather(task, return_exceptions=True)


@asynccontextmanager
async def _client(daemon: Daemon, features: list[str]) -> AsyncIterator[Any]:
    async with connect(f"ws://127.0.0.1:{daemon.ws_server.port}") as ws:
        hello = {"type": "hello", "token": daemon.ws_server.token, "version": PROTOCOL_VERSION}
        await ws.send(json.dumps({**hello, "features": features}))
        assert (await _recv(ws))["type"] == "hello_ack"
        yield ws


async def _attach(tmp_path: Path, from_seq: int, features: list[str], count: int) -> list[Any]:
    """Seed, start a daemon, attach from *from_seq*, and take *count* frames."""
    data_dir = tmp_path / "data"
    workspace = tmp_path / "ws"
    data_dir.mkdir()
    workspace.mkdir()
    await _seed(data_dir, workspace)
    async with _daemon(data_dir) as daemon, _client(daemon, features) as ws:
        await ws.send(json.dumps({"type": "attach", "session_id": SID, "from_seq": from_seq}))
        frames = [await _recv(ws) for _ in range(count)]
    return [f for f in frames if f["type"] != "ready"]


@pytest.mark.asyncio
async def test_attach_sends_the_conversation_the_window_lost(tmp_path: Path) -> None:
    frames = await _attach(tmp_path, 1, ["history"], 4)
    assert frames[0]["type"] == "log_trimmed"
    assert frames[0]["earliest_seq"] == 500
    history = frames[1]
    assert history["type"] == "conversation_history"
    assert history["session_id"] == SID
    assert history["user_turns"] == 2
    assert [(m["role"], m["text"]) for m in history["messages"]] == [
        ("user", "My key is [REDACTED], plan the beds"),
        ("assistant", "Three raised beds."),
        ("user", "When should I water?"),
    ]
    assert SECRET not in json.dumps(history)
    assert frames[2]["seq"] == 500


@pytest.mark.asyncio
async def test_attach_from_inside_the_window_sends_no_history(tmp_path: Path) -> None:
    frames = await _attach(tmp_path, 503, ["history"], 3)
    types = [f["type"] for f in frames]
    assert "log_trimmed" not in types
    assert "conversation_history" not in types


@pytest.mark.asyncio
async def test_a_client_that_did_not_ask_gets_only_the_replay(tmp_path: Path) -> None:
    # `tst attach` prints a text stream: a megabyte of history it never
    # reads could only push it past its frame limit.
    frames = await _attach(tmp_path, 1, [], 3)
    assert frames[0]["type"] == "log_trimmed"
    assert frames[1]["seq"] == 500
    assert all(f["type"] != "conversation_history" for f in frames)


@pytest.mark.asyncio
async def test_the_replay_ends_with_replay_done(tmp_path: Path) -> None:
    # TD-5411: the window says "Reply ready" only for a turn that ends after
    # this, so opening an old chat announces nothing.
    frames = await _attach(tmp_path, 503, ["replay_done"], 6)
    seen = [(f["type"], f.get("seq")) for f in frames]
    assert seen[:2] == [("assistant_delta", 503), ("turn_complete", 504)]
    done = [f for f in frames if f["type"] == "replay_done"]
    assert len(done) == 1 and done[0]["session_id"] == SID
    # It follows every event replayed, and names the last one.
    at = frames.index(done[0])
    assert all(f["seq"] <= done[0]["seq"] for f in frames[:at])
    assert done[0]["seq"] == frames[at - 1]["seq"]


@pytest.mark.asyncio
async def test_a_client_that_did_not_ask_gets_no_replay_done(tmp_path: Path) -> None:
    frames = await _attach(tmp_path, 503, [], 3)
    assert all(f["type"] != "replay_done" for f in frames)


@pytest.mark.asyncio
async def test_a_long_chats_first_messages_outlive_its_log_and_a_compaction(tmp_path: Path) -> None:
    """TD-5574: the log had let go of them and the conversation holds a summary, so the
    person's own messages were gone from the screen for good."""
    data_dir, workspace = tmp_path / "data", tmp_path / "ws"
    data_dir.mkdir()
    workspace.mkdir()
    await SessionStore(data_dir).upsert(SID, str(workspace), "idle")
    persist = SessionPersist(data_dir, log_max_events=20)
    persist.prepare(SID)
    seq = 0
    for n in range(12):
        call = ToolCall(session_id=SID, tool_call_id=f"c{n}", name="fs_read", arguments={}, seq=1)
        for event in (
            UserTurn(session_id=SID, turn_id=f"t{n}", content=f"question {n}", seq=1),
            AssistantDelta(session_id=SID, delta="I look.", response_id=f"a{n}", seq=1),
            call,
            AssistantDelta(session_id=SID, delta=f"answer {n}", response_id=f"b{n}", seq=1),
            TurnComplete(session_id=SID, tokens=1, cost=0.0, tier="brain", duration=1.0, seq=1),
        ):
            seq += 1
            event.seq = seq
            persist.append_event(SID, event)
    summary = "[Earlier conversation compacted] (11 user turns)\nWhat was done."
    persist.save_conversation(
        SID,
        [
            ChatMessage(role="system", content="You are an agent."),
            ChatMessage(role="system", content=summary),
            ChatMessage(role="user", content="question 11"),
            ChatMessage(role="assistant", content="answer 11"),
        ],
    )
    async with _daemon(data_dir) as daemon, _client(daemon, ["history"]) as ws:
        await ws.send(json.dumps({"type": "attach", "session_id": SID, "from_seq": 1}))
        while (frame := await _recv(ws))["type"] != "conversation_history":
            pass
    rows = [(m["role"], m["text"]) for m in frame["messages"]]
    assert rows[:4] == [
        *(("user", "question 0"), ("assistant", "answer 0")),
        *(("user", "question 1"), ("assistant", "answer 1")),
    ]
    # Up to the turn the log now begins in, whose question it no longer has.
    first = await _first_question(data_dir)
    mine = [text for role, text in rows if role == "user"]
    assert mine == [f"question {n}" for n in range(first)]


async def _first_question(data_dir: Path) -> int:
    """The number of the first question that is still in the log."""
    log = await asyncio.to_thread((data_dir / "sessions" / SID / "events.jsonl").read_text)
    return min(
        int(event["content"].split()[1])
        for event in map(json.loads, log.splitlines())
        if event["type"] == "user_turn"
    )
