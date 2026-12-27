"""The todo loop and the wait for the model server in one turn.

The server goes down where the loop has just asked for something: in a review
round, or in the question about older work. Each case is played twice: the
server comes back while TST Desk runs, and after a restart in between. Both must
end the same way, with nothing asked again that was answered or asked before.
"""

from __future__ import annotations

import json
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.chat_turns import left_before
from tests.machine_helpers import loopback_serve
from tests.test_dispatch import make_config
from tests.test_goal_end import (
    LINE_ASKED,
    MET,
    OLDER_ASKED,
    OPEN,
    PLAN,
    PLAN_QUOTED,
    _asked,
    _marked,
    _needs,
    _shell,
    _write,
)
from tests.test_server_wait import DOWN, _ended, _until, _waits
from tests.test_server_wait_restart import _again, _daemon
from tests.test_todo_loop import _call, _kinds, _quick, _say
from tstd.config import LoopConfig
from tstd.goal_end import NO_ANSWER
from tstd.mock import Script
from tstd.plan_review import pin_plan
from tstd.protocol import AssistantRetract, TaskListItem, TodoLoop, TurnComplete
from tstd.provider import content_as_text
from tstd.session import Session
from tstd.task_list import set_task_list

pytestmark = [
    pytest.mark.server_wait,
    pytest.mark.parametrize("restart", [False, True], ids=["same-run", "restart"]),
]


@pytest.fixture(autouse=True)
def _waits_until_told(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("tstd.ws.serve", loopback_serve())
    monkeypatch.setattr("tstd.server_wait.FIRST_WAIT", 60.0)
    monkeypatch.setattr("tstd.server_wait.LONGEST_WAIT", 60.0)


@dataclass
class _Played:
    session: Session
    ended: TurnComplete
    #: The requests sent, the one the server failed included.
    calls: int


@asynccontextmanager
async def _outage(
    tmp_path: Path,
    before: list[Script],
    after: list[Script],
    message: str,
    *,
    restart: bool,
    seed: list[TaskListItem] | None = None,
    plan: str = "",
    loop: LoopConfig | None = None,
    earlier: tuple[str, list[Script]] | None = None,
) -> AsyncIterator[_Played]:
    """Play one turn whose server goes down after *before* and is back for *after*.
    *earlier*: a message, and what it leads to, before that turn."""
    work, data = tmp_path / "ws", tmp_path / "d"
    work.mkdir()
    config = make_config().model_copy(update={"loop": loop or LoopConfig()})
    one = config.presets["test"]
    config.presets["test"] = one.model_copy(update={"worker": one.brain})  # one script for all
    first = earlier[1] if earlier else []
    here = [*first, *before, DOWN, *([] if restart else after)]
    async with _daemon(data, *here, config=config) as (daemon, mock):
        raw = await daemon._start_session(str(work))
        assert raw is not None
        session = _again(daemon, str(json.loads(raw)["session_id"]))
        if seed:
            await set_task_list(session, seed)
        if plan:
            await pin_plan(session, plan)
        if earlier:
            await session.add_user_message(earlier[0])
            await _ended(session, 1)
        await session.add_user_message(message)
        await _until(lambda: bool(_waits(session)), 30.0)
        calls = len(mock.calls) - len(first)
        turn = 2 if earlier else 1
        if not restart:
            assert session.retry_turn() is None
            yield _Played(session, await _ended(session, turn), len(mock.calls) - len(first))
            return
    async with _daemon(data, *after, config=config) as (daemon, mock):
        session = _again(daemon, session.id)
        assert session.retry_turn() is None
        ended = await _ended(session, turn)
        yield _Played(session, ended, calls + len(mock.calls))


def _rounds(session: Session) -> list[tuple[str, int]]:
    return [
        (e.kind, e.round)
        for e in session.event_log.all_events
        if isinstance(e, TodoLoop) and e.kind != "older_asked"
    ]


# ── While steps are open ─────────────────────────────────────────────────


async def test_open_steps_still_drive_the_turn(tmp_path: Path, restart: bool) -> None:
    before = [_marked(("Header", "in_progress"), ("Footer", "pending"))]
    after = [
        _say("The header is next."),
        _write("page.html"),
        _marked(("Header", "done"), ("Footer", "done")),
        _say("Both are written."),
        _quick(0),
        _say(MET),
    ]
    async with _outage(tmp_path, before, after, "Build the page.", restart=restart) as played:
        assert _kinds(played.session) == ["sent_back", "review_started", "review_clean"]
        assert (played.ended.outcome, _needs(played.ended)) == ("checked", [])
        assert played.calls == len(before) + 1 + len(after)


# ── Inside a review round ────────────────────────────────────────────────


async def test_a_review_round_goes_on(tmp_path: Path, restart: bool) -> None:
    """Its check had passed: "met" ends the job, and no round starts again."""
    before = [_write(), _marked(("Write page.html", "done")), _say("Written."), _quick(0)]
    async with _outage(tmp_path, before, [_say(MET)], "Write the page.", restart=restart) as played:
        assert _rounds(played.session)[-2:] == [("review_started", 1), ("review_clean", 1)]
        assert _kinds(played.session).count("review_started") == 1
        assert (played.ended.outcome, _needs(played.ended)) == ("checked", [])
        assert played.calls == len(before) + 2


async def test_a_check_that_failed_before_the_outage_still_counts(
    tmp_path: Path, restart: bool
) -> None:
    before = [_write(), _marked(("Write page.html", "done")), _say("Written."), _quick(3)]
    after = [_say(MET), _say(MET)]
    async with _outage(tmp_path, before, after, "Write the page.", restart=restart) as played:
        assert _kinds(played.session)[-1] == "review_failed"
        assert played.ended.outcome == "needs_you"
        assert [need.kind for need in played.ended.needs] == ["check"]


async def test_the_goal_line_is_asked_for_as_often_as_without_an_outage(
    tmp_path: Path, restart: bool
) -> None:
    first, *later = [_say(f"The page is there, look {n}.") for n in range(6)]
    before = [_write(), _marked(("Write page.html", "done")), first, _quick(0), later.pop(0)]
    async with _outage(tmp_path, before, later, "Write the page.", restart=restart) as played:
        assert _asked(played.session, LINE_ASKED) == 2
        assert played.ended.outcome == "unchecked"
        assert played.calls == len(before) + 1 + 2


async def test_a_check_of_the_step_that_it_took_up_still_counts(
    tmp_path: Path, restart: bool
) -> None:
    """The job before left the step and the failed check: they are this turn's again."""
    prices, failed = "Add the prices", f'"{sys.executable}" -m unittest test_prices'
    test = _call("fs_write", path="test_prices.py", content="assert 0")
    left = [_marked((prices, "in_progress")), test, _marked((prices, "blocked", "No list"))]
    left += [_say("It is written."), _shell(failed), _say("Goal: needs the user, the prices")]
    before = [_marked((prices, "in_progress")), _write()]
    before += [_marked((prices, "done")), _say("They are on the page."), _quick(0)]
    message = "Here is the price list for it: cake 10 and bread 3."
    async with _outage(
        *(tmp_path, before, [_say(MET)] * 3, message),
        restart=restart,
        earlier=("Build the shop page.", left),
        loop=LoopConfig(review_rounds=1),
    ) as played:
        assert (played.ended.outcome, _needs(played.ended)) == (
            "needs_you",
            [("unsettled", failed)],
        )


# ── During the question about older work ─────────────────────────────────


async def test_not_asked_for_is_understood_after_the_outage(tmp_path: Path, restart: bool) -> None:
    before = [_say("So far the header.")]
    after = [_say("Not asked for")]
    async with _outage(
        tmp_path, before, after, "What did you change so far?", restart=restart, seed=OPEN
    ) as played:
        session = played.session
        assert _kinds(session) == ["older_asked"]
        assert (played.ended.outcome, played.ended.needs) == (None, [])
        # The question and its answer are gone, for the person and for the model.
        assert content_as_text(session.conversation[-1].content) == "So far the header."
        assert not _asked(session, OLDER_ASKED)
        gone = [e for e in session.event_log.all_events if isinstance(e, AssistantRetract)]
        assert [e.reason for e in gone] == ["not_asked_for"]
        assert played.calls == 3


async def test_a_question_without_an_answer_after_the_outage(tmp_path: Path, restart: bool) -> None:
    """The turn still ends, and says that nobody compared the finished list."""
    before = [_marked(("Write page.html", "in_progress")), _write()]
    before += [_marked(("Write page.html", "done")), _say("The page is written.")]
    after = [_say("")] * 9
    async with _outage(tmp_path, before, after, "Write the page.", restart=restart) as played:
        assert not played.ended.failed
        assert (played.ended.outcome, _needs(played.ended)) == (
            "unchecked",
            [("unclear", NO_ANSWER)],
        )
        assert played.calls == len(before) + 1 + 2


async def test_older_work_taken_up_is_held_after_the_outage(tmp_path: Path, restart: bool) -> None:
    before = [_say("I will write it."), _call("fs_list", path=".")]
    after = [
        _say("There is no test.html yet."),
        _write("test.html"),
        _quick(0),
        _marked(("Header", "done"), ("Write test.html", "done")),
        _say("Written."),
        _quick(0),
        _say(MET),
    ]
    async with _outage(
        tmp_path, before, after, "Yes, build it", restart=restart, seed=OPEN
    ) as played:
        kinds = ["older_asked", "sent_back", "review_started", "review_clean"]
        assert _kinds(played.session) == kinds
        assert (played.ended.outcome, _needs(played.ended)) == ("checked", [])


async def test_a_step_worded_anew_keeps_its_reason_after_the_outage(
    tmp_path: Path, restart: bool
) -> None:
    """The log has the reason under the old words only."""
    old, new, why = "The login of the shop", "The shop login", "only you have it"
    before = [_write(), _marked(("Write page.html", "done"), (new, "blocked", why))]
    needs = _say(f"The page is there.\n\nGoal: needs the user, {new} \u2014 {why}")
    after = [_say("The page is there."), _quick(0), needs, needs]
    seed = [TaskListItem(content=old, status="blocked", note=why)]
    async with _outage(
        tmp_path, before, after, "Write a page that says hello.", restart=restart, seed=seed
    ) as played:
        assert (played.ended.outcome, _needs(played.ended)) == ("checked", [])


async def test_what_the_agent_still_needs_is_named_after_the_outage(
    tmp_path: Path, restart: bool
) -> None:
    """An ending has named the step already: only the loop knows that it was said again."""
    photo = TaskListItem(content="Photo of the shop", status="blocked", note="you send it")
    job = [_write(), _say("The page is there."), _quick(0), _say(MET)]
    needs = _say("It is there.\n\nGoal: needs the user, photo of the shop")
    before = [_write("jobs.html"), _marked(("Write jobs.html", "done")), _say("Written."), needs]
    async with _outage(
        *(tmp_path, before, [_quick(0), _say(MET), _say(MET)], "Now the page with our jobs."),
        restart=restart,
        seed=[photo],
        earlier=("Write a page that says hello.", job),
    ) as played:
        assert (played.ended.outcome, _needs(played.ended)) == ("checked", [])
        assert left_before(played.ended) == [("blocked", photo.content)]


async def test_an_open_plan_taken_up_is_held_after_the_outage(
    tmp_path: Path, restart: bool
) -> None:
    """No step of it is on the list: only the loop knows that the turn carries it out."""
    before = [_say("I will start with step 1."), _write()]
    after = [
        _say("page.html is there."),
        _say("Two steps are left.\n\nGoal: not met, write test.html"),
        _write("test.html"),
        _marked(("write test.html", "done")),
        _say("Written."),
        _quick(0),
        _say(MET),
    ]
    async with _outage(
        tmp_path, before, after, "Yes, build it", restart=restart, plan=PLAN
    ) as played:
        session = played.session
        assert _kinds(session).count("older_asked") == 1
        told = [content_as_text(m.content) for m in session.conversation if m.role != "assistant"]
        assert any(PLAN_QUOTED in text and PLAN in text for text in told)
        assert (played.ended.outcome, _needs(played.ended)) == ("checked", [])
        assert not session.plan_open
