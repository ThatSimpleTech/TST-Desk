"""An attach's replay in a few messages: the same events, the same text (TD-5578)."""

from __future__ import annotations

import asyncio
import json
import random
from collections.abc import AsyncIterator, Iterable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from websockets.asyncio.client import ClientConnection, connect

from tstd import replay_frames
from tstd.daemon import Daemon
from tstd.peer_policy import classify
from tstd.protocol import (
    PROTOCOL_VERSION,
    AssistantDelta,
    AssistantReasoning,
    AssistantRetract,
    DaemonEvent,
    ReplayEvents,
    ShellOutput,
    ToolCall,
    TurnComplete,
    UserTurn,
    parse_daemon_event,
)
from tstd.replay_frames import replay_parts
from tstd.session_persist import SessionPersist
from tstd.session_store import SessionStore

SID = "sid-long"
WINDOW = ["history", "replay_done", "replay_events"]
TEXT_OF = {"assistant_delta": "delta", "assistant_reasoning": "delta", "shell_output": "chunk"}


def _numbered(events: Iterable[DaemonEvent], first: int = 1) -> list[DaemonEvent]:
    return [
        event.model_copy(update={"seq": seq, "ts": 1000.0 + seq})
        for seq, event in enumerate(events, start=first)
    ]


def _some_chat(rng: random.Random, length: int) -> list[DaemonEvent]:
    """Events of every sort that is joined, with some between them that are not."""
    events: list[DaemonEvent] = []
    while len(events) < length:
        pieces = [rng.choice(["a", "\u2028", '"', "\n", " ñ", "\U0001f600", ""]) for _ in range(4)]
        answer = rng.choice(["r1", "r2", None])
        events += rng.choice(
            [
                [
                    AssistantDelta(session_id=SID, seq=1, delta=p, response_id=answer)
                    for p in pieces
                ],
                [
                    AssistantReasoning(session_id=SID, seq=1, delta=p, response_id=answer)
                    for p in pieces
                ],
                [
                    ShellOutput(
                        session_id=SID,
                        seq=1,
                        tool_call_id=rng.choice(["c1", "c2"]),
                        stream="stdout" if rng.random() < 0.7 else "stderr",
                        chunk=p,
                    )
                    for p in pieces
                ],
                [AssistantRetract(session_id=SID, seq=1, response_id="r1", reason="reply_guarded")],
                [UserTurn(session_id=SID, seq=1, turn_id="t", content="Go on")],
                [ToolCall(session_id=SID, seq=1, tool_call_id="c1", name="shell", arguments={})],
            ]
        )
    return _numbered(events[:length])


def _texts(events: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The events as a window shows them: a text is one, whatever pieces it came in."""
    told: list[dict[str, Any]] = []
    for event in events:
        kept = {name: value for name, value in event.items() if name not in ("seq", "ts")}
        text = TEXT_OF.get(event["type"])
        before = told[-1] if told else {}
        if text and {**before, text: ""} == {**kept, text: ""}:
            before[text] += event[text]
        else:
            told.append(kept)
    return told


def _opened(parts: Sequence[str], after: int) -> list[dict[str, Any]]:
    """The events in *parts*, which stand for each number after *after* once and in order."""
    found = []
    for part in parts:
        message = json.loads(part)
        assert message["first_seq"] == after + 1
        for event in message["events"]:
            assert event["seq"] > after
            after = event["seq"]
            found.append(event)
        assert message["seq"] == after
    return found


@pytest.mark.parametrize("seed", range(40))
def test_the_texts_are_the_same_letter_for_letter(
    seed: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    rng = random.Random(seed)
    monkeypatch.setattr(replay_frames, "PART_CHARS", rng.choice([1, 300, 2000, 10**9]))
    chat = _some_chat(rng, 300)
    begin = rng.randrange(len(chat))
    known = rng.choice([None, rng.randrange(len(chat))])
    parts = [part for part, _ in replay_parts(SID, chat[begin:], known)]
    events = _opened(parts, begin)
    alone = [json.loads(event.model_dump_json()) for event in chat[begin:]]
    assert _texts(events) == _texts(alone)
    assert events[-1]["seq"] == chat[-1].seq
    # Whoever was sent up to *known* finds an event that ends just there.
    if known and known > begin:
        assert known in {event["seq"] for event in events}
    # A joined text has the time at which it began.
    begins = [begin + 1, *(event["seq"] + 1 for event in events[:-1])]
    assert [event["ts"] for event in events] == [1000.0 + first for first in begins]


def test_the_message_is_what_its_model_says() -> None:
    chat = _some_chat(random.Random(1), 50)
    for part, last in replay_parts(SID, chat):
        message = parse_daemon_event(part)
        assert isinstance(message, ReplayEvents)
        assert message.seq == last
        assert message.model_dump_json() == part
        for event in message.events:
            parse_daemon_event(json.dumps(event))


def test_a_hole_in_the_log_is_not_covered_up() -> None:
    pieces = _numbered(AssistantDelta(session_id=SID, seq=1, delta=str(n)) for n in range(6))
    parts = [json.loads(part) for part, _ in replay_parts(SID, [*pieces[:2], *pieces[4:]])]
    assert [(p["first_seq"], p["seq"]) for p in parts] == [(1, 2), (5, 6)]
    assert [p["events"][0]["delta"] for p in parts] == ["01", "45"]


def test_a_command_that_wrote_much_does_not_make_one_huge_message() -> None:
    lines = ["x" * 4000] * 200
    chat = _numbered(
        ShellOutput(session_id=SID, seq=1, tool_call_id="c", stream="stdout", chunk=line)
        for line in lines
    )
    parts = [part for part, _ in replay_parts(SID, chat)]
    assert max(map(len, parts)) < 2 * replay_frames.PART_CHARS
    assert "".join(event["chunk"] for event in _opened(parts, 0)) == "".join(lines)


def test_only_a_viewer_gets_them() -> None:
    # What another computer's hub is sent has lines left out one by one.
    assert classify(False, "", ["machines", "replay_events"]).replay_events
    assert not classify(False, "", ["machines"]).replay_events
    assert not classify(True, "machine", ["bridge", "replay_events"]).replay_events


# -- over the socket ---------------------------------------------------------------


@asynccontextmanager
async def _engine(tmp_path: Path, events: Sequence[DaemonEvent]) -> AsyncIterator[Daemon]:
    """An engine with a chat of *events* on its disk."""
    data_dir, workspace = tmp_path / "data", tmp_path / "ws"
    data_dir.mkdir()
    workspace.mkdir()
    await SessionStore(data_dir).upsert(SID, str(workspace), "idle")
    persist = SessionPersist(data_dir)
    persist.prepare(SID)
    for event in events:
        persist.append_event(SID, event)
    daemon = Daemon(data_dir=data_dir)
    task = asyncio.create_task(daemon.run())
    try:
        for _ in range(500):
            if daemon.ws_server.port:
                break
            await asyncio.sleep(0.02)
        yield daemon
    finally:
        daemon._shutdown_event.set()
        await asyncio.gather(task, return_exceptions=True)


@asynccontextmanager
async def _window(daemon: Daemon, features: list[str]) -> AsyncIterator[ClientConnection]:
    async with connect(f"ws://127.0.0.1:{daemon.ws_server.port}", max_size=None) as ws:
        hello = {"type": "hello", "token": daemon.ws_server.token, "version": PROTOCOL_VERSION}
        await ws.send(json.dumps({**hello, "features": features}))
        yield ws


async def _until(ws: ClientConnection, kind: str) -> list[dict[str, Any]]:
    """Every message up to one of this *kind*."""
    found = []
    while not found or found[-1]["type"] != kind:
        found.append(json.loads(await asyncio.wait_for(ws.recv(), 20)))
    return found


async def _attach(ws: ClientConnection, from_seq: int) -> list[dict[str, Any]]:
    """What the window is sent of the chat's log from *from_seq* on."""
    await ws.send(json.dumps({"type": "attach", "session_id": SID, "from_seq": from_seq}))
    answer = await _until(ws, "replay_done")
    return [m for m in answer if m.get("session_id") == SID and m["type"] != "replay_done"]


def _long_chat() -> list[DaemonEvent]:
    def answer(name: str) -> list[DaemonEvent]:
        thought = [AssistantReasoning(session_id=SID, seq=1, delta=f"t{n} ", response_id=name)
                   for n in range(150)]  # fmt: skip
        said = [AssistantDelta(session_id=SID, seq=1, delta=f"w{n} ", response_id=name)
                for n in range(350)]  # fmt: skip
        return [*thought, *said]

    ask = UserTurn(session_id=SID, seq=1, turn_id="t1", content="Tell me")
    end = TurnComplete(session_id=SID, seq=1, tokens=1, cost=0.0, tier="brain", duration=1.0)
    return _numbered([ask, *answer("r1"), end, ask, *answer("r2"), end])


@pytest.mark.asyncio
async def test_a_long_chat_opens_in_a_few_messages(tmp_path: Path) -> None:
    async with (
        _engine(tmp_path, _long_chat()) as daemon,
        _window(daemon, WINDOW) as new,
        _window(daemon, WINDOW[:-1]) as older,
    ):
        parts = await _attach(new, 1)
        assert {part["type"] for part in parts} == {"replay_events"}
        assert len(parts) == 1
        alone = await _attach(older, 1)
        # An older window or phone is sent each event by itself, as before.
        assert [event["seq"] for event in alone] == list(range(1, len(alone) + 1))
        assert "replay_events" not in {event["type"] for event in alone}
        events = _opened([json.dumps(part) for part in parts], 0)
        assert _texts(events) == _texts(alone)
        assert len(events) < 30 < 1000 < len(alone)


@pytest.mark.asyncio
@pytest.mark.parametrize("last", [0, 1, 100, 151, 152, 500, 502, 1003])
async def test_a_window_that_comes_back_gets_the_rest_once(tmp_path: Path, last: int) -> None:
    async with (
        _engine(tmp_path, _long_chat()) as daemon,
        _window(daemon, WINDOW) as new,
        _window(daemon, WINDOW[:-1]) as older,
    ):
        alone = await _attach(older, last + 1)
        parts = [json.dumps(part) for part in await _attach(new, last + 1)]
        assert _texts(_opened(parts, last)) == _texts(alone)


@pytest.mark.asyncio
async def test_opened_twice_nothing_is_joined_across_what_the_window_has(tmp_path: Path) -> None:
    """A window that reads the first replay takes only what the second adds."""
    async with _engine(tmp_path, _long_chat()[:300]) as daemon, _window(daemon, WINDOW) as ws:
        await _attach(ws, 1)
        session = daemon.session_registry.get(SID)
        assert session is not None

        async def says(words: str) -> None:
            """The answer goes on with the text the window has."""
            piece = AssistantDelta(session_id=SID, seq=1, delta=words, response_id="r1")
            await session.event_log.add(piece)
            await session.event_log.end_reply("r1")

        await says("One more. ")
        live = (await _until(ws, "assistant_delta"))[-1]
        await ws.send(json.dumps({"type": "detach", "session_id": SID}))
        await ws.send(json.dumps({"type": "parse_job", "text": ""}))
        await _until(ws, "job_draft")
        await says("And another.")
        again = _opened([json.dumps(p) for p in await _attach(ws, 1)], 0)
        last = next(event for event in again if event["seq"] == live["seq"])
        assert last["delta"].endswith("One more. ")
        after = next(event for event in again if event["seq"] > live["seq"])
        assert after["delta"] == "And another."


@pytest.mark.asyncio
@pytest.mark.parametrize("features", [WINDOW, WINDOW[:-1]], ids=["joined", "one by one"])
async def test_the_other_chats_have_their_turn_while_a_long_one_goes_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, features: list[str]
) -> None:
    """The replay kept every other chat waiting until its end."""
    monkeypatch.setattr(replay_frames, "PART_CHARS", 20_000)
    chat = _numbered(
        AssistantDelta(session_id=SID, seq=1, delta="word ", response_id=f"r{n}")
        for n in range(4000)
    )
    async with _engine(tmp_path, chat) as daemon, _window(daemon, features) as ws:
        await _attach(ws, 1)  # wakes the chat, so what follows is the sending alone
        in_a_row = most = 0
        push = daemon.ws_server.push

        async def counted(websocket: Any, frame: str) -> None:
            nonlocal in_a_row, most
            in_a_row += len(frame)
            most = max(most, in_a_row)
            await push(websocket, frame)

        async def another_chat() -> None:
            nonlocal in_a_row
            while True:
                in_a_row = 0
                await asyncio.sleep(0)

        monkeypatch.setattr(daemon.ws_server, "push", counted)
        other = asyncio.create_task(another_chat())
        try:
            sent = sum(len(json.dumps(m)) for m in await _attach(ws, 1))
        finally:
            other.cancel()
        assert most < 45_000 < 400_000 < sent
