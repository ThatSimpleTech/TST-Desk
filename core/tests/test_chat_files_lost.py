"""TD-5574: a chat goes on when one of its two files is damaged or gone, and says so.
TD-5605: a file that only cannot be read for a moment is left as it is.

With a damaged ``conversation.json`` a chat could be read and never continued, though its log
still had the messages; with an empty log it opened as if nothing had been said in it.
"""

from __future__ import annotations

import asyncio
import errno
import json
import os
import uuid
from pathlib import Path
from typing import Any

import pytest

from tests.test_attach_history import SID, _client, _daemon, _recv
from tstd.protocol import (
    AssistantDelta,
    DaemonEvent,
    TurnComplete,
    UserTurn,
    WorkerJobInfo,
    WorkerJobs,
    WorkerResult,
)
from tstd.provider import ChatCompletionRequest, ChatMessage, FunctionCall, ToolCall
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


def _unreadable(monkeypatch: pytest.MonkeyPatch, name: str, number: int) -> None:
    """Every attempt to read a file called *name* fails with *number*."""
    real = Path.open

    def fails(self: Path, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        if self.name == name and "r" in mode:
            raise OSError(number, os.strerror(number))
        return real(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fails)


@pytest.mark.parametrize("number", [errno.EMFILE, errno.EIO, errno.EACCES])
async def test_a_good_memory_that_cannot_be_read_now_is_not_made_anew(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, number: int
) -> None:
    data_dir = await _seed(tmp_path)
    file = data_dir / "sessions" / SID / "conversation.json"
    before = file.read_bytes()
    with monkeypatch.context() as patch:
        _unreadable(patch, "conversation.json", number)
        frames, state, _ = await _open(data_dir)
        assert state == "interrupted"  # it can be read, as before TD-5574
        assert [f["type"] for f in frames if f["type"] == "assistant_delta"]
    assert file.read_bytes() == before
    assert not list(file.parent.glob("*.damaged-*"))
    frames, state, messages = await _open(data_dir)
    assert state == "running" and messages[-1] == ("assistant", "Three beds.")
    assert not [f for f in frames if f["type"] == "chat_recovered"]


def test_a_memory_is_not_made_anew_without_the_earlier_messages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """They are there and only cannot be read now: without them it would lack them for good."""
    persist = SessionPersist(tmp_path)
    persist.prepare(SID)
    folder = tmp_path / "sessions" / SID
    (folder / "conversation.json").write_text("{")
    (folder / "earlier.json").write_text("{}")
    events = _numbered(_user("later"), _says("yes"), _end(), first=9)

    def fails(self: Path) -> bytes:
        raise OSError(errno.EMFILE, os.strerror(errno.EMFILE))

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_bytes", fails)
        assert persist.rebuild_conversation(SID, events) is None
    assert (folder / "conversation.json").read_text() == "{"
    assert persist.rebuild_conversation(SID, events) is not None


async def test_a_good_log_that_cannot_be_read_now_gets_no_second_beginning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = await _seed(tmp_path)
    file = data_dir / "sessions" / SID / "events.jsonl"
    before = file.read_bytes()
    async with _daemon(data_dir) as daemon, _client(daemon, ["history", "replay_done"]) as ws:
        with monkeypatch.context() as patch:
            _unreadable(patch, "events.jsonl", errno.EMFILE)
            await ws.send(json.dumps({"type": "attach", "session_id": SID, "from_seq": 1}))
            while (refused := await _recv(ws))["type"] != "error":
                pass
            assert (refused["type"], refused["code"]) == ("error", "chat_not_read")
            note = {"type": "user_message", "session_id": SID, "content": "hi"}
            note["message_id"] = sent = str(uuid.uuid4())
            await ws.send(json.dumps(note))
            while (refused := await _recv(ws))["type"] != "error":
                pass
            assert (refused["code"], refused["message_id"]) == ("chat_not_read", sent)
        assert file.read_bytes() == before
        # The next look finds it as it was, in the same run.
        await ws.send(json.dumps({"type": "attach", "session_id": SID, "from_seq": 1}))
        frames = []
        while (frame := await _recv(ws))["type"] != "replay_done":
            frames.append(frame)
    assert [f["seq"] for f in frames if "seq" in f][:3] == [1, 2, 3]
    assert not [f for f in frames if f["type"] == "chat_recovered"]


async def test_a_chat_whose_log_cannot_be_read_can_be_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = await _seed(tmp_path)
    async with _daemon(data_dir) as daemon, _client(daemon, []) as ws:
        _unreadable(monkeypatch, "events.jsonl", errno.EIO)
        await ws.send(json.dumps({"type": "delete_session", "session_id": SID}))
        while (listed := await _recv(ws))["type"] != "session_list":
            assert listed["type"] != "error"
        assert listed["sessions"] == []
        assert SID not in daemon._restore_pending
    assert not (data_dir / "sessions" / SID).exists()


async def test_a_window_that_stayed_open_hears_the_chat_whose_log_is_lost(tmp_path: Path) -> None:
    """It throws away every number up to the last it saw, and the search passes over them."""
    data_dir = await _seed(tmp_path)
    (data_dir / "sessions" / SID / "events.jsonl").unlink()
    async with _daemon(data_dir) as daemon, _client(daemon, ["history", "replay_done"]) as ws:
        await ws.send(json.dumps({"type": "attach", "session_id": SID, "from_seq": 90_001}))
        frames = []
        while (frame := await _recv(ws))["type"] != "replay_done":
            frames.append(frame)
        [told] = [f for f in frames if f["type"] == "chat_recovered"]
        assert frames[0]["type"] == "log_trimmed"
        assert told["seq"] >= frames[0]["earliest_seq"] > 90_000
        session = daemon.session_registry.get(SID)
        assert session is not None
        await session.event_log.add(_user("are the herbs in"))
        await asyncio.to_thread(daemon._session_index.flush)
        hits = await asyncio.to_thread(daemon._session_index.search, "herbs")
    assert hits


def test_what_a_newer_version_saved_with_a_message_is_kept(tmp_path: Path) -> None:
    persist = SessionPersist(tmp_path)
    persist.prepare(SID)
    call = {"id": "c", "type": "function", "function": {"name": "fs_read", "arguments": "{}"}}
    rows = [
        {"role": "user", "content": "hi", "mood": "curious"},
        {"role": "assistant", "content": "yes", "tool_calls": [{**call, "signature": {"a": 1}}]},
    ]
    file = tmp_path / "sessions" / SID / "conversation.json"
    file.write_text(json.dumps(rows))
    loaded = persist.load(SID)
    assert loaded is not None and loaded.conversation is not None
    persist.save_conversation(SID, [*loaded.conversation, ChatMessage(role="user", content="go")])
    assert json.loads(file.read_text()) == [*rows, {"role": "user", "content": "go"}]
    # No model server ever sees it.
    sent = [ChatCompletionRequest._message_to_dict(m) for m in loaded.conversation]
    assert "mood" not in sent[0] and "signature" not in sent[1]["tool_calls"][0]


async def test_a_helpers_result_is_told_before_the_next_message(tmp_path: Path) -> None:
    """TD-5605: the app was quit before the turn had read it."""
    data_dir = await _seed(tmp_path)
    worker = WorkerJobInfo(
        worker_id="w-1", label="look", kind="research", task="t", state="running", started_at=1.0
    )
    ended = worker.model_copy(update={"state": "done"})
    result = {"worker_id": "w-1", "state": "done", "summary": "under the mat"}
    late = [
        _user("where is it"),
        WorkerJobs(session_id=SID, workers=[worker], seq=1),
        WorkerResult(session_id=SID, seq=1, **result),
        WorkerJobs(session_id=SID, workers=[ended], seq=1),
    ]
    persist = SessionPersist(data_dir)
    for event in _numbered(*late, first=4):
        persist.append_event(SID, event)
    for _ in range(2):
        _, _, messages = await _open(data_dir)
        told = [text for _, text in messages if "under the mat" in str(text)]
        assert told == ["[Worker w-1 (look) finished. Summary:\nunder the mat]"]


async def test_a_call_that_a_broken_loop_left_open_gets_a_reply(tmp_path: Path) -> None:
    """Without one every later request is refused. The turn has ended, so it was no cut one."""
    data_dir = await _seed(tmp_path)
    call = ToolCall(id="c1", function=FunctionCall(name="fs_read", arguments="{}"))
    talk = [
        ChatMessage(role="user", content="plan the beds"),
        ChatMessage(role="assistant", tool_calls=[call]),
        ChatMessage(role="user", content="[Worker w-1 (look) finished.]", steer=True),
    ]
    SessionPersist(data_dir).save_conversation(SID, talk)
    _, _, messages = await _open(data_dir)
    at = next(i for i, m in enumerate(messages) if m == ("assistant", None, ["c1"]))
    assert messages[at + 1][0] == "tool" and "Not finished" in messages[at + 1][1]
    assert messages[at + 2][0] == "user"
