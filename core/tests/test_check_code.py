"""A tool that knows how its check ended says so (``check_code``, TD-5590)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from tests.chat_turns import GOAL, Chat, call, listed, met, named, say, write
from tests.test_shell_tools import make_shell_dispatcher
from tstd.job_checks import JobChecks
from tstd.last_ending import runs_of
from tstd.no_page import say_no_page
from tstd.protocol import ToolCall, ToolResult, TurnComplete
from tstd.session import Session
from tstd.step_checks import StepChecks
from tstd.tools import ToolDispatcher
from tstd.tools.delegate_relay import CallRelay, worker_tag
from tstd.tools.results import HandlerOutput
from tstd.tools.results import ToolResult as Ran
from tstd.turn_place import _logged

LOOK = "browser_screenshot"
#: Stands for a look at a page that isn't the one that was asked for.
NO_PAGE = -1


def _looks(dispatcher: ToolDispatcher, codes: list[int | None]) -> ToolDispatcher:
    """A look at the page that ends with each of *codes* in turn, and then with the last."""

    async def look(**_: Any) -> HandlerOutput:
        code = codes.pop(0) if len(codes) > 1 else codes[0]
        if code == NO_PAGE:
            why = "The server answered 500 Internal Server Error."
            return HandlerOutput(say_no_page(why, '{"width": 1280}'))
        return HandlerOutput("The heading is there.", check_code=code)

    dispatcher.register_handler(LOOK, look)
    return dispatcher


@pytest.fixture
async def chat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Chat]:
    chat = Chat(tmp_path)
    codes: list[int | None] = []
    monkeypatch.setattr(
        "tests.chat_turns.make_shell_dispatcher",
        lambda root: _looks(make_shell_dispatcher(root), codes),
    )
    chat.codes = codes  # type: ignore[attr-defined]
    yield chat
    await chat.close()


async def _job(chat: Chat, *codes: int | None) -> TurnComplete:
    chat.codes[:] = codes  # type: ignore[attr-defined]
    done = [listed(("Fix the page", state), goal=GOAL) for state in ("in_progress", "done")]
    return await chat.send(
        "Fix the page.",
        *[done[0], write(path="page.html"), call(LOOK), done[1], say("Fixed."), call(LOOK)],
        *met("It looks right.", 9),
    )


@pytest.mark.parametrize("code", [0, None])
async def test_a_look_that_worked_checks_the_job(chat: Chat, code: int | None) -> None:
    ended = await _job(chat, code)
    assert ended.outcome == "checked"
    told = [e.check_code for e in chat.session.event_log.all_events if isinstance(e, ToolResult)]
    assert [c for c in told if c is not None] == ([] if code is None else [0, 0])


async def test_a_look_at_no_page_checks_nothing(chat: Chat) -> None:
    """The server answered with an error, or a broken page stayed blank (TD-5591)."""
    ended = await _job(chat, NO_PAGE)
    assert ended.outcome == "unchecked"
    assert not named(ended)  # nor is it a check that failed
    # It is in the log, so the app knows it after a restart too.
    await chat.restart()
    chat.codes[:] = [None]  # type: ignore[attr-defined]
    edit = write(path="page.html")
    again = await chat.send("continue", edit, call(LOOK), say("Now."), call(LOOK), *met("Yes.", 9))
    assert again.outcome == "checked"


async def test_a_look_whose_check_failed_leaves_the_job_open(chat: Chat) -> None:
    ended = await _job(chat, 1)
    assert ended.outcome == "needs_you"
    assert named(ended) == [("check", LOOK)]
    # It is in the log, so the app knows it after a restart too.
    logged = chat.session.event_log.all_events
    assert {e.check_code for e in logged if isinstance(e, ToolResult) and e.check_code} == {1}
    assert {run[2].check_code for run in runs_of(logged)} == {None, 1}
    await chat.restart()
    chat.codes[:] = [0]  # type: ignore[attr-defined]
    again = await chat.send(
        "continue", write(path="page.html"), call(LOOK), say("Now."), call(LOOK), *met("Yes.", 9)
    )
    assert again.outcome == "checked"
    assert [e.name for e in logged if isinstance(e, ToolCall)].count(LOOK) >= 1


async def test_the_look_of_a_helper_says_it_too(tmp_path: Path) -> None:
    session = Session(str(tmp_path))
    relay = CallRelay(session, _looks(make_shell_dispatcher(tmp_path), [1]), worker_tag("d", ""))
    await relay.announce([("d/1", LOOK, {})])
    await relay.report(Ran("d/1", LOOK, "success", "ok", check_code=1))
    results = [e for e in session.event_log.all_events if isinstance(e, ToolResult)]
    assert [e.check_code for e in results] == [1]


def test_a_turn_that_goes_on_has_it_from_the_log() -> None:
    """The call ended before a restart cut the turn (TD-5587)."""
    event = ToolResult(
        session_id="s", tool_call_id="1", status="success", output="ok", check_code=1, seq=1
    )
    assert _logged(LOOK, event).check_code == 1


def _ran(checks: JobChecks | StepChecks, root: Path, name: str, code: int | None = None) -> None:
    result = Ran("1", name, "success", "ok", check_code=code)
    arguments = {"path": "page.html", "content": "x"} if name == "fs_write" else {}
    checks.track([(name, arguments, result)], root)


def test_what_a_job_and_a_step_take_from_it(tmp_path: Path) -> None:
    session = Session(str(tmp_path))
    job, step = JobChecks(session), StepChecks(session)
    for checks in (job, step):
        _ran(checks, tmp_path, "fs_write")
        _ran(checks, tmp_path, LOOK, 1)
    assert [check.reason for check in job.failing] == ["exited with code 1"]
    assert step.unchecked and step.shortfall == "exited with code 1"
    for checks in (job, step):
        _ran(checks, tmp_path, LOOK, 0)
    assert not job.left
    assert not step.unchecked
