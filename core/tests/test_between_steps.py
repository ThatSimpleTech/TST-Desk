"""An update waits between two steps and cuts nothing (TD-5603, engine half).

``drain`` with ``between_steps`` takes messages. No turn begins another step, a restart goes
on with each from there, and without a restart they go on when the hold ends. The loop, the
socket and the files are the real ones; the model is a stand-in.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from websockets.asyncio.client import ClientConnection

from tests.machine_helpers import ask, eventually, loopback_serve, window
from tests.test_goes_on import (
    Moments,
    _asked,
    _chat,
    _daemon,
    _ended,
    _moved,
    _of,
    _place,
    moments,  # noqa: F401  (a fixture)
)
from tests.test_server_wait import _call, _say, _turns, _until
from tstd.daemon import Daemon
from tstd.drain_hold import DrainHold
from tstd.local_time import SentAt
from tstd.mock import Script
from tstd.protocol import ToolCall, ToolResult, TurnResumed, UserTurn
from tstd.provider import ChatMessage, content_as_text
from tstd.queued_messages import messages_from_rows, queue_rows
from tstd.session import QueuedUserMessage, Session
from tstd.worker_jobs import WorkerJobs


@pytest.fixture(autouse=True)
def _loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("tstd.ws.serve", loopback_serve())


@pytest.fixture
def work(tmp_path: Path) -> Path:
    folder = tmp_path / "ws"
    folder.mkdir()
    return folder


#: The command of the running step goes on until the test says so.
_WAITS = "echo begun >> log.txt; until [ -e go ]; do sleep 0.05; done; echo done >> log.txt"


def _hold(seconds: int = 60, *, wait: int = 20) -> dict[str, Any]:
    return {"type": "drain", "between_steps": True, "timeout_s": wait, "hold_s": seconds}


_RELEASE = {"type": "drain", "timeout_s": 0, "hold_s": 0}


def _write(sid: str, text: str, **more: Any) -> dict[str, Any]:
    fields = {"session_id": sid, "content": text, "message_id": str(uuid.uuid4()), **more}
    return {"type": "user_message", **fields}


async def _send(ws: ClientConnection, sid: str, text: str, **more: Any) -> None:
    """The person writes, and the engine says that it has the message."""
    frame = _write(sid, text, **more)
    said = await ask(ws, frame, "user_message_accepted")
    assert said["message_id"] == frame["message_id"]


def _model(messages: list[ChatMessage]) -> Script:
    """One command, then an answer that repeats what the person wrote."""
    asked = [content_as_text(m.content).split("\n")[0] for m in messages if m.role == "user"]
    if asked[:1] == ["work"] and not any(m.role == "tool" for m in messages):
        return _call("shell", command=_WAITS)
    return _say("Heard: " + ", ".join(asked))


async def _in_a_step(daemon: Daemon, work: Path) -> Session:
    session = await _asked(daemon, work, "work")
    await _until(lambda: (work / "log.txt").exists(), 20.0)
    return session


async def _idle(daemon: Daemon, work: Path) -> Session:
    raw = await daemon._start_session(str(work))
    assert raw is not None
    return _chat(daemon, str(json.loads(raw)["session_id"]))


async def test_the_turn_waits_at_its_next_step_and_goes_on_without_a_restart(
    tmp_path: Path, work: Path
) -> None:
    async with _daemon(tmp_path / "d", _model) as (daemon, mock), window(daemon) as ws:
        chat = await _in_a_step(daemon, work)
        await ws.send(json.dumps(_hold()))
        await eventually(lambda: daemon._drain.between_steps)
        assert chat.in_a_step  # its command runs: nothing is cut, the drain waits
        (work / "go").touch()
        answer = await ask(ws, {"type": "list_sessions"}, "drain_result")
        assert (answer["running"], answer["paused"]) == ([], [chat.id])
        assert answer["drained"] is False and answer["hold_until"] is not None
        assert [e.error_code for e in _of(chat, ToolResult)] == [None]
        calls = len(mock.calls)
        await asyncio.sleep(0.3)
        assert len(mock.calls) == calls and chat.at_work and not _turns(chat)
        await ask(ws, _RELEASE, "drain_result")
        assert not (await _ended(chat, 1)).failed
        assert len(mock.calls) == calls + 1
    assert (work / "log.txt").read_text() == "begun\ndone\n"


async def test_a_message_is_taken_and_its_turn_begins_after_the_restart(
    tmp_path: Path, work: Path
) -> None:
    async with _daemon(tmp_path / "d", _model) as (daemon, mock), window(daemon) as ws:
        chat = await _idle(daemon, work)
        assert (await ask(ws, _hold(), "drain_result"))["drained"] is True
        await _send(ws, chat.id, "hello")
        await _until(lambda: chat.held_between_steps)
        assert [e.content for e in _of(chat, UserTurn)] == ["hello"]
        assert mock.calls == [] and chat.at_work and not chat.in_a_step
        assert (await ask(ws, _hold(), "drain_result"))["paused"] == [chat.id]
    async with _daemon(tmp_path / "d", _model) as (daemon, mock):
        again = _chat(daemon, chat.id)
        assert not (await _ended(again, 1)).failed
        assert len(mock.calls) == 1 and again.held_messages == []
        assert [m.role for m in again.conversation] == ["system", "user", "assistant"]
        assert content_as_text(again.conversation[-1].content) == "Heard: hello"


async def test_what_the_person_writes_for_a_waiting_turn_joins_it(
    tmp_path: Path, work: Path
) -> None:
    async with _daemon(tmp_path / "d", _model) as (daemon, mock), window(daemon) as ws:
        chat = await _idle(daemon, work)
        await ask(ws, _hold(), "drain_result")
        await _send(ws, chat.id, "first")
        await _until(lambda: chat.held_between_steps)
        await _send(ws, chat.id, "second", steer=True)
        await _until(lambda: "second" in str(chat.conversation[-1].content))
        await _until(lambda: chat.held_between_steps)
        assert mock.calls == []
        await ask(ws, _RELEASE, "drain_result")
        await _ended(chat, 1)
        assert content_as_text(chat.conversation[-1].content) == "Heard: first, second"
        assert len(mock.calls) == 1


async def test_a_waiting_turn_can_be_stopped(tmp_path: Path, work: Path) -> None:
    async with _daemon(tmp_path / "d", _model) as (daemon, mock), window(daemon) as ws:
        chat = await _idle(daemon, work)
        await ask(ws, _hold(), "drain_result")
        await _send(ws, chat.id, "hello")
        await _until(lambda: chat.held_between_steps)
        await chat.stop_turn()
        assert (await _ended(chat, 1)).error_code == "stopped"
        assert mock.calls == [] and _place(tmp_path / "d", chat.id) is None


async def test_the_hold_ends_by_itself(tmp_path: Path, work: Path) -> None:
    async with _daemon(tmp_path / "d", _model) as (daemon, _), window(daemon) as ws:
        chat = await _idle(daemon, work)
        await ask(ws, _hold(1), "drain_result")
        await _send(ws, chat.id, "hello")
        assert not (await _ended(chat, 1)).failed


async def test_a_plain_quit_begins_no_step_either(tmp_path: Path, work: Path) -> None:
    """The answer that would begin in the last second and a half was cut and paid for twice."""
    async with _daemon(tmp_path / "d", _model) as (daemon, mock):
        chat = await _in_a_step(daemon, work)
        calls = len(mock.calls)
        daemon._drain.close()
        (work / "go").touch()
        await _until(lambda: chat.held_between_steps)
        assert len(mock.calls) == calls
    async with _daemon(tmp_path / "d", _model) as (daemon, mock):
        again = _chat(daemon, chat.id)
        assert not (await _ended(again, 1)).failed
        assert len(mock.calls) == 1 and len(_of(again, TurnResumed)) == 1
        assert [e.error_code for e in _of(again, ToolResult)] == [None]


async def test_what_a_restart_would_lose_is_refused_as_before(tmp_path: Path, work: Path) -> None:
    async with _daemon(tmp_path / "d", _model) as (daemon, _), window(daemon) as ws:
        chat = await _idle(daemon, work)
        await ask(ws, _hold(), "drain_result")
        for frame in (
            _write(chat.id, "of a command", wait_for_server=False),
            {"type": "start_autonomy", "workspace_path": str(work)},
            {"type": "run_job", "job_id": "inbox"},
            {"type": "run_grok_command", "session_id": chat.id, "name": "compact"},
        ):
            assert (await ask(ws, frame, "error"))["code"] == "daemon_draining", frame
        assert not chat.at_work


async def test_a_turn_whose_place_is_not_on_the_disk_goes_on(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A restart could not take it up, so the update waits until it has ended."""
    async with _daemon(tmp_path / "d", _model) as (daemon, _), window(daemon) as ws:
        chat = await _idle(daemon, work)

        async def full(_row: object) -> None:
            raise OSError("no space left on the device")

        chat._turn_hook = full
        await ask(ws, _hold(), "drain_result")
        await _send(ws, chat.id, "hello")
        assert not (await _ended(chat, 1)).failed


async def test_a_helper_at_work_is_waited_for(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No restart goes on with a helper, also when its chat stands between two steps."""
    async with _daemon(tmp_path / "d", _model) as (daemon, _), window(daemon) as ws:
        chat = await _idle(daemon, work)
        await ask(ws, _hold(), "drain_result")
        await _send(ws, chat.id, "hello")
        await _until(lambda: chat.held_between_steps)
        assert (await daemon._open_local_turns()) == ([], [chat.id], [])
        with monkeypatch.context() as busy:
            busy.setattr(WorkerJobs, "at_work", property(lambda _self: True))
            assert (await daemon._open_local_turns()) == ([chat.id], [], [])


# ── Chats whose turns no restart goes on with ────────────────────────────


async def test_there_the_message_waits_in_the_queue_and_begins_by_itself() -> None:
    chat = Session("/w")
    chat.engine, chat.hold = "grok", DrainHold()
    chat.hold.hold_for(60, between_steps=True)
    kept: list[list[dict[str, Any]]] = []

    async def queue(messages: list[QueuedUserMessage]) -> None:
        kept.append(json.loads(json.dumps(queue_rows(messages))))

    chat._queue_hook = queue
    await chat.set_state("running")
    await chat.add_user_message(QueuedUserMessage("hi", "hi", sent=SentAt(datetime.now(UTC), None)))
    taking = asyncio.create_task(chat.wait_for_user_message())
    await _until(lambda: chat.held_between_steps)
    assert chat.at_work and not chat.in_a_step and not taking.done()

    # A restart comes: the next engine finds the row, and nobody has to press Send.
    (found,) = messages_from_rows(kept[-1])
    assert found.came_in_hold
    # None comes.
    chat.hold.hold_for(0)
    taken = await asyncio.wait_for(taking, 5)
    assert taken is not None and taken.display == "hi" and not chat.held_between_steps


async def test_a_message_that_waited_before_the_hold_is_taken_as_ever() -> None:
    chat = Session("/w")
    chat.engine, chat.hold = "grok", DrainHold()
    await chat.set_state("running")
    await chat.add_user_message(QueuedUserMessage("hi", "hi", sent=SentAt(datetime.now(UTC), None)))
    chat.hold.hold_for(60, between_steps=True)
    taken = await asyncio.wait_for(chat.wait_for_user_message(), 5)
    assert taken is not None and not taken.came_in_hold


# ── Killed at every moment of it ─────────────────────────────────────────


async def test_killed_at_every_write_of_the_drain_nothing_is_lost(
    tmp_path: Path,
    work: Path,
    moments: Moments,  # noqa: F811
) -> None:
    """A step ends, two messages come, and the engine quits. What it had taken when it was
    killed is done once after the next start, and nobody sends anything again."""
    async with _daemon(tmp_path / "d", _model) as (daemon, _), window(daemon) as ws:
        works, idle = await _in_a_step(daemon, work), await _idle(daemon, work)
        moments.begin()
        await ws.send(json.dumps(_hold()))
        await eventually(lambda: daemon._drain.between_steps)
        (work / "go").touch()
        await _until(lambda: works.held_between_steps, 20.0)
        await _send(ws, works.id, "more", steer=True)
        joined = len(moments.taken)
        moments.take("joined")
        await _send(ws, idle.id, "hello")
        both = len(moments.taken)
        moments.take("both")
        await _until(lambda: idle.held_between_steps)
    moments.open = False
    assert joined < both < len(moments.taken)
    names = {what for what, _ in moments.taken}
    assert names >= {"turn.json", "conversation.json", "queued.json", "user_turn"}, names
    wrong: list[str] = []
    for number, (what, copy) in enumerate(moments.taken):
        _moved(copy, work)
        # A message that joined the turn, or was still on its way to it: then it has its own.
        taken = {works.id: number >= joined, idle.id: number >= both}
        async with _daemon(copy / "d", _model) as (daemon, _):
            for sid, text in ((works.id, "more"), (idle.id, "hello")):
                await daemon._ensure_restored(sid)
                now = _chat(daemon, sid)
                await _until(lambda now=now: not now.at_work, 30.0)  # type: ignore[misc]
                asked = [str(m.content) for m in now.conversation if m.role == "user"]
                heard = [str(m.content) for m in now.conversation if m.role == "assistant"]
                calls = [e.tool_call_id for e in _of(now, ToolCall)]
                ended = [e.tool_call_id for e in _of(now, ToolResult)]
                bad = {
                    "failed": any(turn.failed for turn in _turns(now)),
                    "lost": taken[sid] and not any(text in words for words in heard),
                    "twice": sum(text in words for words in asked) > 1,
                    "held": bool(now.held_messages),
                    "calls": sorted(calls) != sorted(ended),
                    "work": sid == works.id and not _turns(now),
                }
                if any(bad.values()):
                    faults = [name for name, is_bad in bad.items() if is_bad]
                    wrong.append(f"{number} before {what}: {text}: {faults} {asked} {heard}")
        log = (work / "log.txt").read_text()
        if log != "begun\ndone\n":
            wrong.append(f"{number} before {what}: {log!r}")
    assert not wrong, "\n".join(wrong)
