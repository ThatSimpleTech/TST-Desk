"""What a finished step fell short in is known after a restart of TST Desk.

A step that was left done though it fell short is this chat's, not this run of
the app's: the next message on the same list is still compared with it. A turn
that waits for its model server is played in test_server_wait_steps.py.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from tests.machine_helpers import loopback_serve
from tests.test_dispatch import make_config
from tests.test_server_wait import DOWN, _ended, _until
from tests.test_server_wait_restart import _daemon
from tests.test_step_circles import (
    ENDING,
    MET,
    NEXT,
    NO,
    NO_WORD,
    STEP,
    YES,
    _call,
    _fates,
    _file,
    _finish,
    _left,
    _marks,
    _quick,
    _say,
)
from tests.test_todo_loop import _python
from tstd.goal_steps import restore_goal_steps
from tstd.mock import Script
from tstd.protocol import ToolCall
from tstd.session import Session

pytestmark = pytest.mark.goal_gate


@pytest.fixture(autouse=True)
def _on_this_computer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("tstd.ws.serve", loopback_serve())


class _Chat:
    """One chat over several starts of TST Desk on the same data folder."""

    def __init__(self, tmp_path: Path) -> None:
        self.data, self.work = tmp_path / "d", tmp_path / "ws"
        self.work.mkdir()
        self.id = ""

    @asynccontextmanager
    async def runs(self, *replies: Script) -> AsyncIterator[Session]:
        config = make_config()
        one = config.presets["test"]
        config.presets["test"] = one.model_copy(update={"worker": one.brain})
        async with _daemon(self.data, *replies, config=config) as (daemon, _):
            if not self.id:
                raw = await daemon._start_session(str(self.work))
                assert raw is not None
                self.id = str(json.loads(raw)["session_id"])
            await daemon._ensure_restored(self.id)
            session = daemon.session_registry.get(self.id)
            assert session is not None
            yield session

    def row(self) -> Any:
        """What is on disk about the finished steps."""
        rows = json.loads((self.data / "sessions.json").read_text(encoding="utf-8"))
        return next(row for row in rows if row["session_id"] == self.id).get("goal_steps")

    def forget_place(self) -> None:
        """Take away what the open turn would go on from."""
        (self.data / "sessions" / self.id / "turn.json").unlink()


async def _turn(session: Session, message: str, turn: int) -> Any:
    await session.add_user_message(message)
    return await _ended(session, turn)


def _short(session: Session) -> list[str]:
    assert session.goal_steps is not None
    return list(session.goal_steps.short)


OPEN = (NEXT, "pending")
#: The step is put back once and then left as done, and the next one needs the person.
LEAVES = [
    *[_marks((STEP, "in_progress"), OPEN, goal=True), _file(), _quick(0)],
    *[_marks((STEP, "done"), OPEN), _say(NO)] * 2,
    _marks((STEP, "done"), (NEXT, "blocked", "needs a key")),
    *[_say("I need the key.\n\nGoal: needs the user, the key")] * 2,
]
#: The next message's work on the same list, which passes its own check.
GOES_ON = [
    *[_marks((STEP, "done"), (NEXT, "in_progress")), _quick(0)],
    *[_marks((STEP, "done"), (NEXT, "done")), _say("yes, it is sent"), _quick(0)],
]


@pytest.mark.parametrize("settled", [False, True], ids=["no-word", "met"])
async def test_the_next_message_after_a_restart_still_knows_the_step(
    tmp_path: Path, settled: bool
) -> None:
    chat = _Chat(tmp_path)
    async with chat.runs(*LEAVES) as session:
        await _turn(session, "Write the page and send it.", 1)
        assert _fates(session) == ["back", "left"]
    end = [_say(MET)] if settled else [_say("It is sent.")] * 3
    async with chat.runs(*GOES_ON, *end) as session:
        ended = await _turn(session, "Here is the key.", 2)
        assert _fates(session) == ["back", "left", "meets"]
        assert _short(session) == ([] if settled else [STEP])
        assert _left(ended) == ([] if settled else [ENDING, NO_WORD])
        assert ended.outcome == ("checked" if settled else "unchecked")
    assert (chat.row() is None) == settled


async def test_the_same_work_is_left_and_not_put_back_after_a_restart(tmp_path: Path) -> None:
    chat = _Chat(tmp_path)
    async with chat.runs(*LEAVES) as session:
        await _turn(session, "Write the page and send it.", 1)
    again = [_marks((STEP, "in_progress"), OPEN), _quick(0), _marks((STEP, "done"), OPEN)]
    over = _marks((STEP, "done"), (NEXT, "blocked", "needs a key"))
    async with chat.runs(*again, _say(NO), over, *[_say("I need the key.")] * 6) as session:
        await _turn(session, "Look at it again.", 2)
        assert _fates(session) == ["back", "left", "left"]


async def test_another_job_after_a_restart_is_not_held_to_the_step(tmp_path: Path) -> None:
    chat = _Chat(tmp_path)
    async with chat.runs(*LEAVES) as session:
        await _turn(session, "Write the page and send it.", 1)
    other = "Write the style sheet"
    style = [
        *[_marks((other, "in_progress"), goal=True), _file("style.css"), _quick(0)],
        *[*_finish(YES, other), _quick(0), _say(MET)],
    ]
    async with chat.runs(*style) as session:
        ended = await _turn(session, "Now a style sheet.", 2)
        assert (_short(session), ended.outcome) == ([], "checked")
    assert chat.row() is None


@pytest.mark.parametrize("restart", [False, True], ids=["same-run", "restart"])
async def test_a_failed_turn_tried_again_after_a_restart_knows_what_was_put_back(
    tmp_path: Path, restart: bool
) -> None:
    chat = _Chat(tmp_path)
    before = [_marks((STEP, "in_progress"), OPEN, goal=True), _file(), _quick(0)]
    before += [_marks((STEP, "done"), OPEN), _say(NO), DOWN]
    after = [_marks((STEP, "done"), OPEN), _say(NO)]
    after += [_marks((STEP, "done"), (NEXT, "blocked", "needs a key"))]
    after += [_say("I need the key.")] * 6
    async with chat.runs(*before, *([] if restart else after)) as session:
        assert (await _turn(session, "Write the page and send it.", 1)).failed
        assert _fates(session) == ["back"]
        if not restart:
            await _tried_again(session)
    if restart:
        async with chat.runs(*after) as session:
            await _tried_again(session)


async def _tried_again(session: Session) -> None:
    assert session.retry_turn() is None
    await _ended(session, 2)
    assert _fates(session) == ["back", "left"]


def _last_call(session: Session) -> Any:
    calls = [e.arguments for e in session.event_log.all_events if isinstance(e, ToolCall)]
    return calls[-1] if calls else None


#: A command that runs until the stop.
_LONG = _call("shell", command=_python("import time; time.sleep(60)"))


async def test_a_turn_that_is_cut_off_keeps_what_its_steps_fell_short_in(tmp_path: Path) -> None:
    """What ran after the last mark is not known: it counts as one change, so the step
    is put back once more at the most."""
    chat = _Chat(tmp_path)
    calls = [*LEAVES[:7], _LONG]
    async with chat.runs(*calls) as session:
        await session.add_user_message("Write the page and send it.")
        await _until(lambda: "sleep" in str(_last_call(session)), 20.0)
        assert _fates(session) == ["back", "left"]
    # As an older version leaves the turn, or a disk that was full (TD-5587).
    chat.forget_place()
    again = [_marks((STEP, "in_progress"), OPEN), _marks((STEP, "done"), OPEN), _say(NO)]
    over = _marks((STEP, "done"), (NEXT, "blocked", "needs a key"))
    async with chat.runs(*again, *again, over, *[_say("I need the key.")] * 6) as session:
        assert (await _ended(session, 1)).failed
        assert _short(session) == [STEP]
        ended = await _turn(session, "Go on.", 2)
        assert _fates(session) == ["back", "left", "back", "left"]
        assert ("short", STEP) in [(kind, text) for kind, text, _ in _left(ended)]


@pytest.mark.parametrize("row", [{"short": {STEP: 3}}, {"checks": 1}, {"short": {STEP: []}}, []])
def test_a_row_that_cannot_be_read_is_left_out(tmp_path: Path, row: Any) -> None:
    session = Session(str(tmp_path))
    restore_goal_steps(session, row, cut=False)
    assert session.goal_steps is None
