"""A message typed into a chat the app paused goes on with it.

The app pauses a turn for two kinds of reason. One is that the turn is stuck:
TST Desk crashed twice in the same step (TD-5587; ``stuck_after`` stands in for
it here). What the person writes then is the answer to that, so it resumes the
turn and is the next thing the agent reads. The other is a cap the person set:
that pause stays until they press Resume.

A turn whose agent only talks, with todo items open, does not pause (TD-5580):
it ends and names them, and the next message may go on with them. Neither does
one whose agent repeats the same call (TD-5593): it is told, and what the person
wrote meanwhile goes in with the second time.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from tests.machine_helpers import Fleet, recv_until, window
from tests.test_cap_enforcement import wait_for_state
from tests.test_dispatch import make_config, start_loop, wait_for_turn
from tests.test_queued_restart import _same_read, paused_session, stuck_after
from tests.test_shell_tools import make_shell_dispatcher
from tests.test_todo_loop import _call, _kinds, _list, _say, _tail
from tstd.config import LoopConfig
from tstd.mock import MockProvider, Script
from tstd.progress_guard import IDENTICAL_ROUNDS, REPEATS_AFTER_WARNING
from tstd.protocol import RunPermissions, RunRule, TurnComplete, UserTurn
from tstd.protocol import SessionState as SessionStateEvent
from tstd.provider import content_as_text
from tstd.router import TierRouter
from tstd.session import QueuedUserMessage, Session, SessionRunner

TYPED = "Go on with the footer."

#: The same call again and again: told of it twice.
SAME = [_call("fs_list", path=".")] * (IDENTICAL_ROUNDS + REPEATS_AFTER_WARNING)


@pytest.fixture
def stuck(monkeypatch: pytest.MonkeyPatch) -> None:
    """The turn stands still where ``SAME`` is over."""
    stuck_after(monkeypatch, len(SAME))


#: The list is open and the agent stops twice: the turn ends.
IDLE = [
    _list(("Footer", "pending")),
    _say("I'll start soon."),
    _say("Still thinking."),
]
#: What it does once it has read the message.
WORKS = [
    _list(("Footer", "done")),
    _call("fs_list", path="."),
    _say("Done and checked."),
]


async def _run(tmp_path: Path, brain: list[Script]) -> tuple[Session, MockProvider, SessionRunner]:
    session = Session(str(tmp_path))
    dispatcher = make_shell_dispatcher(tmp_path)
    mock = MockProvider(sequences={"test-brain": brain})
    loop = LoopConfig(review="basic")
    config = make_config().model_copy(update={"loop": loop})
    runner = await start_loop(
        session, TierRouter(lead_turns=80), mock, config, dispatcher.registry, dispatcher
    )
    return session, mock, runner


def _states(session: Session) -> list[str]:
    return [e.state for e in session.event_log.all_events if isinstance(e, SessionStateEvent)]


async def wait_for_paused(session: Session, times: int) -> None:
    for _ in range(800):
        if _states(session).count("paused") >= times:
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"not paused {times} times: {_states(session)}")


def _user_turns(session: Session) -> list[UserTurn]:
    return [e for e in session.event_log.all_events if isinstance(e, UserTurn)]


def _endings(session: Session) -> list[TurnComplete]:
    return [e for e in session.event_log.all_events if isinstance(e, TurnComplete)]


async def test_a_turn_that_got_stuck_ends_and_waits_for_nobody(tmp_path: Path) -> None:
    """Paused, a chat nobody looks at stood still, and what waited behind it did too."""
    session, _, runner = await _run(tmp_path, [*IDLE, *WORKS])
    try:
        await session.add_user_message("Write the footer.")
        ended = await wait_for_turn(session, 1, 8.0)

        assert "paused" not in _states(session) and _kinds(session) == ["sent_back"]
        assert (ended.failed, ended.outcome) == (False, "needs_you")
        assert [(need.kind, need.text) for need in ended.needs] == [("open", "Footer")]
        assert [item.status for item in session.task_list] == ["pending"]

        await session.add_user_message("Go on.")
        ended = await wait_for_turn(session, 2, 8.0)
        assert [item.status for item in session.task_list] == ["done"]
        assert (ended.outcome, ended.needs) == ("unchecked", [])
        # It is a turn of its own.
        assert [turn.steer for turn in _user_turns(session)] == [None, None]
    finally:
        await runner.cancel()


async def test_two_stops_count_again_from_the_message(tmp_path: Path) -> None:
    """Told to go on, an answer in words is one stop: the agent is sent back before the
    turn ends."""
    session, mock, runner = await _run(tmp_path, [*IDLE, _say("The footer is left."), *WORKS])
    ask = mock.chat_completion_stream

    async def write_meanwhile(*args: Any, **kwargs: Any) -> Any:
        async for chunk in ask(*args, **kwargs):
            if len(mock.calls) == 3 and not session.message_waits:
                await session.add_user_message("Go on.")
            yield chunk

    mock.chat_completion_stream = write_meanwhile  # type: ignore[method-assign,assignment]
    try:
        await session.add_user_message("Write the footer.")
        await wait_for_turn(session, 1, 8.0)

        assert _kinds(session)[:3] == ["sent_back", "sent_back", "review_started"]
        assert len(_endings(session)) == 1
    finally:
        await runner.cancel()


@pytest.mark.parametrize("steer", [False, True], ids=["typed", "sent-now"])
async def test_it_resumes_a_stuck_turn(tmp_path: Path, stuck: None, steer: bool) -> None:
    session, mock, runner = await _run(tmp_path, [*SAME, _say("The folder is empty.")])
    try:
        await session.add_user_message("What is in the folder?")
        await wait_for_state(session, "paused", 8.0)
        called = len(mock.calls)

        await session.add_user_message("Stop listing and tell me.", steer=steer)
        turn = await wait_for_turn(session, 1, 8.0)

        assert not turn.failed
        # The next request ends with the person's words, with no note of the app's in between.
        assert _tail(mock.calls[called]) == "Stop listing and tell me."
        # It joined the turn that was paused.
        first, typed = _user_turns(session)
        assert typed.steer is not None
        assert typed.steer.turn_id == first.turn_id
        assert len(_endings(session)) == 1
        assert not session.turn_in_flight
        assert _states(session)[-1] == "running"
    finally:
        await runner.cancel()


async def test_one_that_was_on_its_way_when_the_turn_got_stuck_is_read_without_a_pause(
    tmp_path: Path,
) -> None:
    session, mock, runner = await _run(tmp_path, [*IDLE, *WORKS])
    ask = mock.chat_completion_stream

    async def write_meanwhile(*args: Any, **kwargs: Any) -> Any:
        """The person writes while the second reply that does nothing is on its way."""
        async for chunk in ask(*args, **kwargs):
            if len(mock.calls) == 3 and not session.message_waits:
                await session.add_user_message(TYPED, steer=True)
            yield chunk

    mock.chat_completion_stream = write_meanwhile  # type: ignore[method-assign,assignment]
    try:
        await session.add_user_message("Write the footer.")
        await wait_for_turn(session, 1, 8.0)

        assert "paused" not in _states(session)
        assert _tail(mock.calls[3]).startswith(TYPED)
        assert len(_endings(session)) == 1
    finally:
        await runner.cancel()


@pytest.mark.parametrize("where", ["todo loop", "same call"])
async def test_one_that_waits_for_its_own_turn_goes_in_where_the_work_does_not_get_on(
    tmp_path: Path, where: str
) -> None:
    """Sent while the turn worked, without Send now: it would have waited for a turn of its
    own that knows no more than this one."""
    before = [*IDLE] if where == "todo loop" else SAME
    session, mock, runner = await _run(tmp_path, [*before, *WORKS])
    ask = mock.chat_completion_stream

    async def write_meanwhile(*args: Any, **kwargs: Any) -> Any:
        async for chunk in ask(*args, **kwargs):
            if len(mock.calls) == 2 and session.pending_user_messages == 0:
                await session.add_user_message("ONE make it red.")
                await session.add_user_message("TWO no, make it green.")
            yield chunk

    mock.chat_completion_stream = write_meanwhile  # type: ignore[method-assign,assignment]
    try:
        await session.add_user_message("Write the footer.")
        await wait_for_turn(session, 1, 8.0)

        assert "paused" not in _states(session) and "paused" not in _kinds(session)
        asked = [content_as_text(m.content) for m in mock.calls[len(before)].messages]
        assert [a[:3] for a in asked if a[:3] in ("ONE", "TWO")] == ["ONE", "TWO"]
        assert [t.steer is not None for t in _user_turns(session)] == [False, True, True]
        assert len(_endings(session)) == 1 and not session.turn_in_flight
    finally:
        await runner.cancel()


async def test_messages_are_read_in_the_order_they_were_typed(tmp_path: Path, stuck: None) -> None:
    """The second one comes when the first has ended the pause, so it waits; no later one passes."""
    # Each time it does the same again.
    session, _, runner = await _run(tmp_path, [*SAME, *SAME, *SAME, *WORKS])
    typed = ["ONE the footer says Hi.", "TWO make it red.", "THREE no, make it green."]
    try:
        await session.add_user_message("Write the footer.")
        await wait_for_state(session, "paused", 8.0)
        for message in typed[:2]:
            await session.add_user_message(message)
        await wait_for_paused(session, 2)
        await session.add_user_message(typed[2])
        await wait_for_turn(session, 1, 8.0)

        assert [t.content for t in _user_turns(session)[1:]] == typed
    finally:
        await runner.cancel()


async def test_the_pause_says_whether_a_message_ends_it(tmp_path: Path, stuck: None) -> None:
    """The window sends what waits in its own queue into such a pause, and into no other."""
    session, _, runner = await _run(tmp_path, [_call("fs_list", path="."), *SAME])
    session.boundary_config.caps.max_iterations = 1
    try:
        await session.add_user_message("Write the footer.")
        await wait_for_paused(session, 1)
        session.boundary_config.caps.max_iterations = 100
        await session.resume()
        await wait_for_paused(session, 2)
        said = [e for e in session.event_log.all_events if isinstance(e, SessionStateEvent)]
        assert [e.stuck for e in said if e.state == "paused"] == [False, True]
        assert not any(e.stuck for e in said if e.state != "paused")
    finally:
        await runner.cancel()


async def test_a_held_message_sent_into_the_pause_goes_on_with_it(
    tmp_path: Path, stuck: None
) -> None:
    session, mock, runner = await _run(tmp_path, [*SAME, *WORKS])
    try:
        await session.add_user_message("Write the footer.")
        await wait_for_state(session, "paused", 8.0)
        called = len(mock.calls)
        held = QueuedUserMessage.plain(TYPED)
        await session.restore_queue([held])

        assert await session.send_held(held.id)
        await wait_for_turn(session, 1, 8.0)

        assert _tail(mock.calls[called]).startswith(TYPED)
    finally:
        await runner.cancel()


async def test_a_pause_at_a_cap_waits_for_resume(tmp_path: Path) -> None:
    session, mock, runner = await _run(tmp_path, [_call("fs_list", path="."), _say("Nothing.")])
    session.boundary_config.caps.max_iterations = 1
    try:
        await session.add_user_message("What is in the folder?")
        await wait_for_state(session, "paused", 8.0)
        called = len(mock.calls)

        await session.add_user_message("Go on.")
        await asyncio.sleep(0.2)
        assert session.state == "paused"
        assert len(mock.calls) == called
        assert session.pending_user_messages == 1
    finally:
        await runner.cancel()


async def test_a_message_with_its_own_rules_leaves_the_pause(tmp_path: Path, stuck: None) -> None:
    """It may not join a turn that has other rules, so it waits for its own."""
    session, mock, runner = await _run(tmp_path, [*SAME, *WORKS])
    try:
        await session.add_user_message("Write the footer.")
        await wait_for_state(session, "paused", 8.0)
        called = len(mock.calls)
        rules = RunPermissions(deny=[RunRule(tool="shell", args="**")])
        await session.add_user_message(
            QueuedUserMessage(display=TYPED, provider=TYPED, run_permissions=rules)
        )
        await asyncio.sleep(0.2)
        assert session.state == "paused"
        assert len(mock.calls) == called
    finally:
        await runner.cancel()


async def test_the_daemon_takes_a_typed_message_the_same_way(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Over the socket, as the window and a phone send it: no ``steer`` in the frame."""
    work = tmp_path / "ws"
    work.mkdir()
    stuck_after(monkeypatch, 4)  # the first calls of a chat go to another model
    fleet = Fleet(monkeypatch)
    try:
        mock = _same_read(work)
        daemon = await fleet.start(tmp_path / "d", provider=mock)
        async with window(daemon) as ws:
            sid = await paused_session(ws, work)
            mock.script(mock.calls[-1].model, Script(kind="stream", content="It says a."))
            frame = {"type": "user_message", "session_id": sid, "content": "What does it say?"}
            await ws.send(json.dumps(frame))
            going = await recv_until(ws, lambda f: f.get("type") == "session_state")
            assert going["state"] == "running"
            turn = await recv_until(ws, lambda f: f.get("type") == "user_turn")
            assert turn["content"] == "What does it say?"
            assert turn["steer"] is not None
            done = await recv_until(ws, lambda f: f.get("type") == "turn_complete")
            assert done.get("error_code") is None
    finally:
        await fleet.close()
