"""TD-5574: a window is told what is in the chat once it is saved.

The windows were woken as soon as an event had its number, and the write came after: a kill
between the two lost a message the person had already seen in the chat.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, ClassVar

from websockets.asyncio.client import connect

from tests.test_attach_history import _recv
from tstd.daemon import Daemon
from tstd.protocol import PROTOCOL_VERSION, AssistantDelta, DaemonEvent, TurnComplete, UserTurn
from tstd.session import Session


@asynccontextmanager
async def _window(
    tmp_path: Path, features: list[str]
) -> AsyncIterator[tuple[Daemon, Any, Session]]:
    """An engine, a window attached to a new chat, and that chat."""
    data_dir, workspace = tmp_path / "data", tmp_path / "ws"
    data_dir.mkdir()
    workspace.mkdir()
    daemon = Daemon(data_dir=data_dir)
    task = asyncio.create_task(daemon.run())
    try:
        for _ in range(100):
            if daemon.ws_server.port:
                break
            await asyncio.sleep(0.05)
        async with connect(f"ws://127.0.0.1:{daemon.ws_server.port}") as ws:
            hello = {"type": "hello", "token": daemon.ws_server.token, "version": PROTOCOL_VERSION}
            await ws.send(json.dumps({**hello, "features": ["replay_done", *features]}))
            assert (await _recv(ws))["type"] == "hello_ack"
            await ws.send(json.dumps({"type": "open_workspace", "path": str(workspace)}))
            while (opened := await _recv(ws))["type"] != "session_state":
                pass
            session = daemon.session_registry.get(opened["session_id"])
            assert session is not None
            await ws.send(json.dumps({"type": "attach", "session_id": session.id, "from_seq": 1}))
            while (await _recv(ws))["type"] != "replay_done":
                pass
            yield daemon, ws, session
    finally:
        for disk in _SlowDisk.made:
            disk.go.set()
        _SlowDisk.made.clear()
        daemon._shutdown_event.set()
        await asyncio.gather(task, return_exceptions=True)


class _SlowDisk:
    """The engine's write of an event, held until the test lets it go."""

    made: ClassVar[list[_SlowDisk]] = []

    def __init__(self, daemon: Daemon) -> None:
        self.made.append(self)
        self.go = asyncio.Event()
        self.asked: list[str] = []
        self._write = daemon._persist_event
        daemon._persist_event = self.persist  # type: ignore[method-assign]

    async def persist(self, session_id: str, event: DaemonEvent) -> Any:
        self.asked.append(event.type)
        await self.go.wait()
        return await self._write(session_id, event)


async def _next(ws: Any, wanted: tuple[str, ...]) -> dict[str, Any]:
    while (frame := await _recv(ws))["type"] not in wanted:
        pass
    return frame


def _user(session: Session, text: str) -> UserTurn:
    return UserTurn(session_id=session.id, turn_id=text, content=text, seq=1)


def _piece(session: Session, text: str) -> AssistantDelta:
    return AssistantDelta(session_id=session.id, delta=text, response_id="r", seq=1)


def _end(session: Session) -> TurnComplete:
    return TurnComplete(
        session_id=session.id, tokens=1, cost=0.0, tier="brain", duration=1.0, seq=1
    )


SHOWN = ("user_turn", "assistant_delta", "turn_complete")


async def test_a_message_and_an_ending_are_saved_before_a_window_has_them(tmp_path: Path) -> None:
    async with _window(tmp_path, []) as (daemon, ws, session):
        for event in (_user(session, "hello"), _end(session)):
            disk = _SlowDisk(daemon)
            adding = asyncio.create_task(session.event_log.add(event))
            await asyncio.sleep(0.2)
            assert disk.asked == [event.type]
            # The log has it, another window that opens the chat now does not get it either.
            assert session.event_log.last_seq == event.seq == session.event_log.shown_seq + 1
            waiting = asyncio.create_task(_next(ws, SHOWN))
            await asyncio.sleep(0.2)
            assert not waiting.done()
            disk.go.set()
            assert (await waiting)["seq"] == event.seq
            await adding
            daemon._persist_event = disk._write  # type: ignore[method-assign]
        saved = (daemon.data_dir / "sessions" / session.id / "events.jsonl").read_text()
        assert '"hello"' in saved


async def test_a_piece_of_an_answer_is_saved_before_a_window_has_it_and_in_its_place(
    tmp_path: Path,
) -> None:
    """TD-5587: shown and not saved, it stayed in the window after a crash, beside the whole
    answer that came then, and the engine gave its number to another event."""
    async with _window(tmp_path, []) as (daemon, ws, session):
        disk = _SlowDisk(daemon)
        piece = asyncio.create_task(session.event_log.add(_piece(session, "so ")))
        waiting = asyncio.create_task(_next(ws, SHOWN))
        user = asyncio.create_task(session.event_log.add(_user(session, "wait")))
        await asyncio.sleep(0)
        more = asyncio.create_task(session.event_log.add(_piece(session, "then ")))
        await asyncio.sleep(0.2)
        assert not waiting.done()
        disk.go.set()
        assert (await waiting)["delta"] == "so "
        assert (await _next(ws, SHOWN))["type"] == "user_turn"
        assert (await _next(ws, SHOWN))["delta"] == "then "
        await asyncio.gather(piece, user, more)


async def test_a_write_that_fails_or_is_given_up_holds_no_window_up(tmp_path: Path) -> None:
    async with _window(tmp_path, []) as (daemon, ws, session):

        async def no_disk(_session_id: str, _event: DaemonEvent) -> Any:
            raise OSError("no space left on device")

        write = daemon._persist_event
        daemon._persist_event = no_disk  # type: ignore[method-assign]
        await session.event_log.add(_user(session, "one"))
        assert (await _next(ws, SHOWN))["content"] == "one"
        daemon._persist_event = write  # type: ignore[method-assign]
        disk = _SlowDisk(daemon)
        adding = asyncio.create_task(session.event_log.add(_user(session, "two")))
        await asyncio.sleep(0.1)
        adding.cancel()
        disk.go.set()
        await asyncio.gather(adding, return_exceptions=True)
        assert (await _next(ws, SHOWN))["content"] == "two"


async def test_a_window_too_far_behind_is_told_that_the_log_goes_on_later(tmp_path: Path) -> None:
    """EN-50: what the log let go of before a slow window had it was left out silently."""
    async with _window(tmp_path, ["history"]) as (daemon, ws, session):
        push, held = daemon.ws_server.push, asyncio.Event()
        stuck = asyncio.Event()

        async def slow(connection: Any, payload: str) -> Any:
            if '"piece 0"' in payload:
                stuck.set()
                await held.wait()
            return await push(connection, payload)

        daemon.ws_server.push = slow  # type: ignore[method-assign]
        await session.event_log.add(_piece(session, "piece 0"))
        await asyncio.wait_for(stuck.wait(), 5)
        first = session.event_log.last_seq
        for n in range(1, 5):
            await session.event_log.add(_piece(session, f"piece {n}"))
        await session.event_log.drop_before(first + 3)
        held.set()
        assert (await _next(ws, SHOWN))["seq"] == first
        told = await _recv(ws)
        assert (told["type"], told["requested_from_seq"], told["earliest_seq"]) == (
            *("log_trimmed", first + 1),
            first + 3,
        )
        assert (await _recv(ws))["type"] == "conversation_history"
        assert [(await _next(ws, SHOWN))["seq"] for _ in range(2)] == [first + 3, first + 4]
