"""TD-5574: a chat goes on when one of its two files is damaged or gone, and says so.

With a damaged ``conversation.json`` a chat could be read and never continued, though its log
still had the messages; with an empty log it opened as if nothing had been said in it.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from tests.test_attach_history import SID, _client, _daemon, _recv
from tstd.protocol import (
    AssistantDelta,
    DaemonEvent,
    TurnComplete,
    UserTurn,
)
from tstd.provider import ChatMessage
from tstd.session_persist import SessionPersist
from tstd.session_store import SessionStore


def _user(text: str, **fields: Any) -> UserTurn:
    return UserTurn(session_id=SID, turn_id=text, content=text, seq=1, **fields)


def _says(text: str, response: str = "r") -> AssistantDelta:
    return AssistantDelta(session_id=SID, delta=text, response_id=response, seq=1)


def _end() -> TurnComplete:
    return TurnComplete(session_id=SID, tokens=1, cost=0.0, tier="brain", duration=1.0, seq=1)


def _numbered(*events: DaemonEvent, first: int = 1) -> list[DaemonEvent]:
    for seq, event in enumerate(events, start=first):
        event.seq = seq
    return list(events)


def _brief(messages: list[ChatMessage]) -> list[Any]:
    return [
        (m.role, m.content, [c.id for c in m.tool_calls]) if m.tool_calls else (m.role, m.content)
        for m in messages
    ]


async def _seed(tmp_path: Path) -> Path:
    data_dir, workspace = tmp_path / "data", tmp_path / "ws"
    data_dir.mkdir()
    workspace.mkdir()
    await SessionStore(data_dir).upsert(SID, str(workspace), "idle")
    persist = SessionPersist(data_dir)
    persist.prepare(SID)
    for event in _numbered(_user("plan the beds"), _says("Three beds."), _end()):
        persist.append_event(SID, event)
    talk = [
        ChatMessage(role="user", content="plan the beds"),
        ChatMessage(role="assistant", content="Three beds."),
    ]
    persist.save_conversation(SID, talk)
    return data_dir


async def _open(data_dir: Path) -> tuple[list[dict[str, Any]], str, list[Any]]:
    """What a window gets that opens the chat, the chat's state, and the model's messages."""
    async with _daemon(data_dir) as daemon, _client(daemon, ["history", "replay_done"]) as ws:
        await ws.send(json.dumps({"type": "attach", "session_id": SID, "from_seq": 1}))
        frames = []
        while (frame := await _recv(ws))["type"] != "replay_done":
            frames.append(frame)
        session = daemon.session_registry.get(SID)
        assert session is not None
        return frames, session.state, _brief(session.conversation)


@pytest.mark.parametrize("damage", ["cut", "gone"])
async def test_a_chat_whose_memory_is_lost_goes_on_from_its_log(
    tmp_path: Path, damage: str
) -> None:
    data_dir = await _seed(tmp_path)
    file = data_dir / "sessions" / SID / "conversation.json"
    cut = file.read_text()[:-20]
    if damage == "cut":
        file.write_text(cut)
    else:
        file.unlink()

    frames, state, messages = await _open(data_dir)
    assert state == "running"  # its loop waits for the next message
    assert messages[-2:] == [("user", "plan the beds"), ("assistant", "Three beds.")]
    [told] = [f for f in frames if f["type"] == "chat_recovered"]
    kept = await asyncio.to_thread(lambda: list(file.parent.glob("conversation.json.damaged-*")))
    assert told["lost"] == "conversation"
    if damage == "cut":
        assert [k.name for k in kept] == [told["kept_as"]] and kept[0].read_text() == cut
    else:
        assert told["kept_as"] == "" and kept == []

    # The next start finds a good file, and says it once.
    frames, _, again = await _open(data_dir)
    assert again == messages
    assert len([f for f in frames if f["type"] == "chat_recovered"]) == 1


async def test_a_damaged_file_that_cannot_be_kept_is_not_written_over(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = await _seed(tmp_path)
    file = data_dir / "sessions" / SID / "conversation.json"
    file.write_text("{")
    monkeypatch.setattr("tstd.session_persist.set_aside", lambda _path: None)
    persist = SessionPersist(data_dir)
    loaded = persist.load(SID)
    assert loaded is not None and loaded.conversation is None
    assert persist.rebuild_conversation(SID, loaded.events) is None
    assert file.read_text() == "{"


@pytest.mark.parametrize("damage", ["empty", "gone"])
async def test_a_chat_whose_log_is_lost_shows_what_the_model_still_knows(
    tmp_path: Path, damage: str
) -> None:
    data_dir = await _seed(tmp_path)
    file = data_dir / "sessions" / SID / "events.jsonl"
    if damage == "empty":
        file.write_text("")
    else:
        file.unlink()
    for _ in range(2):  # and again after another start
        frames, _, _ = await _open(data_dir)
        assert frames[0]["type"] == "log_trimmed"
        [history] = [f for f in frames if f["type"] == "conversation_history"]
        assert [m["text"] for m in history["messages"]] == ["plan the beds", "Three beds."]
        assert history["user_turns"] == 1
        assert [f["lost"] for f in frames if f["type"] == "chat_recovered"] == ["log"]


def test_a_line_that_cannot_be_read_has_a_time(tmp_path: Path) -> None:
    """EN-70: its own when the line still names one, else that of the event before it."""
    persist = SessionPersist(tmp_path)
    persist.prepare(SID)
    events = _numbered(_user("a"), _says("b"), _says("c"), _says("d"))
    for event in events:
        event.ts = 1000.0 + event.seq
        persist.append_event(SID, event)
    path = tmp_path / "sessions" / SID / "events.jsonl"
    lines = path.read_text().splitlines()
    lines[1] = lines[1].replace('"assistant_delta"', '"from_a_newer_build"')
    lines[2] = lines[2][:30]
    path.write_text("\n".join(lines) + "\n")
    loaded = SessionPersist(tmp_path).load(SID)
    assert loaded is not None
    assert [(e.type, e.ts) for e in loaded.events][1:3] == [
        ("event_unreadable", 1002.0),
        ("event_unreadable", 1001.0),
    ]
