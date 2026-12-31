"""TD-5574: what comes after Stop is not run, and a Stop is never lost.

A reply's calls run one after the other. Only the shell looked for a Stop
itself, so a file change behind a long command was still written. And a Stop
pressed right after sending found no turn yet, so the agent worked on.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.test_loop import make_config, start_loop, wait_for_turn
from tests.test_shell_tools import _python, make_shell_dispatcher
from tstd.daemon import _turn_ending
from tstd.mock import MockProvider, Script
from tstd.policy import ApprovalOutcome
from tstd.protocol import TurnComplete, UserTurn
from tstd.router import TierRouter
from tstd.session import QueuedUserMessage, Session


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    root = (tmp_path / "ws").resolve()
    root.mkdir()
    return root


async def _until(ready: Callable[[], bool]) -> None:
    for _ in range(2000):
        if ready():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("it never happened")


def _long(ws: Path) -> tuple[str, str, dict[str, Any]]:
    code = "import time; open('began', 'w').close(); time.sleep(60)"
    return ("c1", "shell", {"command": _python(code)})


def _write(ws: Path, call_id: str = "w1") -> tuple[str, str, dict[str, Any]]:
    return (call_id, "fs_write", {"path": str(ws / "late.txt"), "content": "late"})


async def _at_work(ws: Path) -> Session:
    session = Session(str(ws))
    await session.set_state("running")
    await session.add_user_message("go")
    return session


# ── The rest of a batch ─────────────────────────────────────────────────


@pytest.mark.parametrize("how", ["stop", "close"])
async def test_a_write_behind_a_stopped_command_is_not_written(ws: Path, how: str) -> None:
    session = await _at_work(ws)
    batch = asyncio.create_task(
        make_shell_dispatcher(ws).dispatch_many([_long(ws), _write(ws)], session)
    )
    await _until((ws / "began").exists)
    await (session.stop_turn() if how == "stop" else session.cancel())
    command, write = await asyncio.wait_for(batch, timeout=30)

    assert not (ws / "late.txt").exists()
    assert command.tool_call_id == "c1"
    # The model still gets one answer for each call, and it says why.
    assert (write.tool_call_id, write.status, write.error_code) == ("w1", "error", "turn_stopped")
    assert write.output == (
        "Not run: the person pressed Stop." if how == "stop" else "Not run: the chat was closed."
    )


async def test_calls_that_run_together_are_not_started_after_a_stop(ws: Path) -> None:
    (ws / "a.txt").write_text("text")
    session = await _at_work(ws)
    reads = [(f"r{n}", "fs_read", {"path": str(ws / "a.txt")}) for n in range(2)]
    batch = asyncio.create_task(
        make_shell_dispatcher(ws).dispatch_many([_long(ws), *reads], session)
    )
    await _until((ws / "began").exists)
    await session.stop_turn()
    _, *results = await asyncio.wait_for(batch, timeout=30)
    assert [r.error_code for r in results] == ["turn_stopped"] * 2


async def test_a_stop_while_a_call_is_being_judged_keeps_it_from_running(ws: Path) -> None:
    """A slow verdict, a hook or a card: the call is not at its handler yet."""
    session = await _at_work(ws)
    dispatcher = make_shell_dispatcher(ws)
    asked = asyncio.Event()

    async def slow_yes(*_: Any, **__: Any) -> ApprovalOutcome:
        asked.set()
        await session.wait_for_stop_turn()
        return ApprovalOutcome(approved=True, message="")

    dispatcher.approval_handler = slow_yes
    dispatcher.ask_everything_fn = lambda _name: True
    call = asyncio.create_task(dispatcher.dispatch(*_write(ws), session))
    await asyncio.wait_for(asked.wait(), timeout=10)
    await session.stop_turn()
    result = await asyncio.wait_for(call, timeout=10)
    assert result.error_code == "turn_stopped"
    assert not (ws / "late.txt").exists()


async def test_without_a_stop_the_whole_batch_runs(ws: Path) -> None:
    session = await _at_work(ws)
    quick = ("c1", "shell", {"command": _python("print(1)")})
    results = await make_shell_dispatcher(ws).dispatch_many([quick, _write(ws)], session)
    assert [r.status for r in results] == ["success", "success"]
    assert (ws / "late.txt").read_text() == "late"


# ── A Stop right after sending ──────────────────────────────────────────


def _model() -> MockProvider:
    return MockProvider(default=Script(kind="stream", content="an answer"))


def _said(session: Session) -> list[str]:
    return [e.content for e in session.event_log.all_events if isinstance(e, UserTurn)]


async def test_a_stop_before_the_loop_takes_the_message_up_stops_its_turn() -> None:
    session, mock = Session("/tmp/ws"), _model()
    runner = await start_loop(session, TierRouter(lead_turns=80), mock, make_config())
    await _until(lambda: session.state == "running")
    await session.add_user_message("not this one")
    await session.stop_turn()

    first = await wait_for_turn(session, 1)
    assert first.error_code == "stopped"
    assert _said(session) == ["not this one"]  # it stays in the chat
    assert mock.calls == []

    # The Stop is used up: the next message gets its answer.
    await session.add_user_message("this one")
    second = await wait_for_turn(session, 2)
    assert (second.failed, second.error_code) == (False, None)
    await runner.cancel()


async def test_a_stop_in_a_chat_whose_loop_is_only_starting_stops_the_turn() -> None:
    session, mock = Session("/tmp/ws"), _model()
    await session.add_user_message("sent while the chat opens")
    assert session.state == "idle"
    await session.stop_turn()
    runner = await start_loop(session, TierRouter(lead_turns=80), mock, make_config())
    assert (await wait_for_turn(session, 1)).error_code == "stopped"
    assert mock.calls == []
    await runner.cancel()


async def test_a_stop_that_lands_as_a_turn_ends_does_not_stop_the_message_behind_it() -> None:
    session = Session("/tmp/ws")
    await session.set_state("running")
    await session.add_user_message("one")
    await session.add_user_message("two")
    assert isinstance(await session.wait_for_user_message(), QueuedUserMessage)
    session.take_up_turn()
    await session.stop_turn()  # the first turn is past its last look
    await session.event_log.add(
        TurnComplete(session_id=session.id, tokens=0, cost=0, tier="brain", duration=0, seq=1)
    )
    session.take_up_turn()
    assert session.stop_turn_requested is False


async def test_two_messages_sent_and_one_stop_stops_the_first_only() -> None:
    session, mock = Session("/tmp/ws"), _model()
    runner = await start_loop(session, TierRouter(lead_turns=80), mock, make_config())
    await _until(lambda: session.state == "running")
    await session.add_user_message("one")
    await session.add_user_message("two")
    await session.stop_turn()
    assert (await wait_for_turn(session, 1)).error_code == "stopped"
    assert (await wait_for_turn(session, 2)).error_code is None
    await runner.cancel()


async def test_a_second_click_as_the_turn_ends_does_not_stop_the_message_behind_it() -> None:
    """TD-5605: it lands before the loop takes the next message up."""
    session = Session("/tmp/ws")
    await session.set_state("running")
    await session.add_user_message("one")
    await session.wait_for_user_message()
    session.take_up_turn()
    await session.add_user_message("two")
    await session.stop_turn()
    session.acknowledge_stop_turn()
    await session.event_log.add(
        TurnComplete(session_id=session.id, tokens=0, cost=0, tier="brain", duration=0, seq=1)
    )
    await session.stop_turn()
    await session.wait_for_user_message()
    session.take_up_turn()
    assert session.stop_turn_requested is False
    # A Stop of the second turn itself is one, and so is one of a later message.
    await session.stop_turn()
    assert session.stop_turn_requested is True


async def test_a_stop_of_a_message_that_could_not_be_saved_leaves_the_next_alone() -> None:
    session = Session("/tmp/ws")
    await session.set_state("running")
    writing, go = asyncio.Event(), asyncio.Event()

    async def full(_rows: object) -> None:
        writing.set()
        await go.wait()
        raise OSError(28, "No space left on device")

    session._queue_hook = full
    sent = asyncio.create_task(session.add_user_message("one", refuse_unsaved=True))
    await writing.wait()
    await session.stop_turn()
    go.set()
    with pytest.raises(OSError):
        await sent
    session._queue_hook = None
    await session.add_user_message("two")
    await session.wait_for_user_message()
    session.take_up_turn()
    assert session.stop_turn_requested is False


async def test_a_stop_in_an_idle_chat_is_still_nothing() -> None:
    session = Session("/tmp/ws")
    await session.stop_turn()
    assert session.stop_turn_requested is False


# ── The word in the list ────────────────────────────────────────────────


def _ended(**fields: Any) -> TurnComplete:
    return TurnComplete(session_id="s", tokens=0, cost=0, tier="brain", duration=0, seq=1, **fields)


def test_a_stopped_turn_is_kept_as_stopped() -> None:
    # As the loop sends it: stopping is no failure.
    assert _turn_ending(_ended(error_code="stopped", failed=False)) == "stopped"
    assert _turn_ending(_ended(error_code="provider_error", failed=True)) == "failed"
    assert _turn_ending(_ended()) is None
