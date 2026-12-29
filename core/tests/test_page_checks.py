"""What a ``browser_check`` counts as among a job's checks, and where it is named (TD-5591)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.chat_turns import GOAL, Chat, call, listed, met, named, say, write
from tests.test_seen_checks import Log
from tests.test_shell_tools import make_shell_dispatcher
from tstd.job_checks import JobChecks
from tstd.no_page import say_no_page
from tstd.protocol import TodoLoop
from tstd.session import Session
from tstd.step_checks import StepChecks
from tstd.todo_notes import LIST_ASK, PUNCH_LIST_ASK, with_page_check
from tstd.tools import ToolDispatcher
from tstd.tools.results import HandlerOutput
from tstd.tools.results import ToolResult as Ran
from tstd.tools.typed_text import mask_typed_json, mask_typed_text
from tstd.work_checks import acts_on_screen

RED = {"expect": "document.querySelector('h1').style.color === 'red'"}


class Job:
    """The checks of a job and of a step, as calls come in."""

    def __init__(self, root: Path) -> None:
        session = Session(str(root))
        self.root, self.job, self.step = root, JobChecks(session), StepChecks(session)

    def ran(
        self, name: str, arguments: dict[str, Any], code: int | None = None, said: str = "ok"
    ) -> None:
        result = Ran("1", name, "success", said, check_code=code)
        for checks in (self.job, self.step):
            checks.track([(name, arguments, result)], self.root)

    def check(self, code: int, *steps: dict[str, Any], open: str | None = None) -> None:
        arguments: dict[str, Any] = {"steps": list(steps)} if steps else {}
        self.ran("browser_check", arguments | ({"open": open} if open else {}), code)

    @property
    def failing(self) -> list[str]:
        return [check.command for check in self.job.failing]


@pytest.fixture
def job(tmp_path: Path) -> Job:
    job = Job(tmp_path)
    job.ran("fs_write", {"path": "shop.html", "content": "x"})
    return job


def test_a_failed_check_is_answered_by_the_same_page_and_by_no_other(
    job: Job, tmp_path: Path
) -> None:
    job.check(1, RED, open="shop.html")
    assert job.failing == ["browser_check shop.html"]
    assert job.step.unchecked and job.step.shortfall == "exited with code 1"
    job.check(0, RED, open="about.html")
    assert [check.command for check in job.job.left] == ["browser_check shop.html"]
    # The same page, however it is written.
    job.check(0, RED, open=str(tmp_path / "shop.html"))
    assert not job.job.left and not job.step.unchecked


def test_a_check_that_names_no_page_is_one_of_the_page_that_is_open(job: Job) -> None:
    job.check(1, RED, open="shop.html")
    job.ran("browser_navigate", {"url": "about.html"})
    job.check(0, RED)
    assert [check.command for check in job.job.left] == ["browser_check shop.html"]
    # Also after a look that says nothing of the work. Another tool's page isn't open here.
    job.ran("browser_check", {"open": "shop.html"}, 0, say_no_page("Blank.", "Page: shop.html"))
    job.ran("web_fetch", {"url": "http://a.test/"})
    job.check(0, RED)
    assert not job.job.left


def test_a_mere_look_does_not_answer_what_was_not_true(job: Job) -> None:
    job.check(1, RED, open="shop.html")
    job.check(0)
    job.check(0, open="shop.html")
    assert [check.command for check in job.job.left] == ["browser_check shop.html"]
    # Left out, it is the page that is open.
    job.check(0, RED)
    assert not job.job.left


def test_a_page_that_did_not_open_is_answered_when_it_does(job: Job) -> None:
    job.check(1, open="http://localhost:3000/a?b=1&c=2")
    assert job.failing == ["browser_check 'http://localhost:3000/a?b=1&c=2'"]
    job.check(0, open="http://localhost:3000/a?b=1&c=2")
    assert not job.job.left


async def test_the_judge_reads_which_page_was_checked(tmp_path: Path) -> None:
    log = Log(tmp_path)
    asked = {"open": "shop.html", "steps": [RED]}
    await log.call("browser_check", asked, "NOT TRUE at 1280x720: 1 expect", check_code=1)
    assert log.seen.splitlines()[0] == "- `browser_check shop.html`: failed (exit code 1)"


async def test_a_job_whose_page_is_not_as_it_should_be_does_not_end_well(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    codes = [1]

    def with_check(root: Path) -> ToolDispatcher:
        async def check(**_: Any) -> HandlerOutput:
            return HandlerOutput("NOT TRUE", check_code=codes[0])

        dispatcher = make_shell_dispatcher(root)
        dispatcher.register_handler("browser_check", check)
        return dispatcher

    monkeypatch.setattr("tests.chat_turns.make_shell_dispatcher", with_check)
    chat = Chat(tmp_path)
    done = [listed(("Fix the page", state), goal=GOAL) for state in ("in_progress", "done")]
    look = call("browser_check", open="shop.html", steps=[RED])
    try:
        ended = await chat.send(
            "Fix the page.",
            *[done[0], write(path="shop.html"), look, done[1], say("Fixed."), look],
            *met("It looks right.", 9),
        )
        assert ended.outcome == "needs_you"
        assert named(ended) == [("check", "browser_check shop.html")]
        codes[0] = 0
        again = await chat.send(
            "continue", write(path="shop.html"), look, say("Now."), look, *met("Yes.", 9)
        )
        assert again.outcome == "checked"
    finally:
        await chat.close()


@pytest.mark.parametrize("ask", [LIST_ASK, PUNCH_LIST_ASK])
def test_the_guide_names_it_only_while_it_is_offered(ask: str) -> None:
    assert "browser_check" not in with_page_check(ask, False)
    assert "a page with browser_check rather than a script of your own" in with_page_check(
        ask, True
    )


async def test_a_turn_is_told_of_it_when_its_browser_is_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    there = frozenset({"browser_check"})

    def with_browser(root: Path) -> ToolDispatcher:
        async def offered() -> frozenset[str]:
            return there

        dispatcher = make_shell_dispatcher(root)
        dispatcher.browser_tools_there = offered
        return dispatcher

    monkeypatch.setattr("tests.chat_turns.make_shell_dispatcher", with_browser)

    async def notes() -> str:
        chat = Chat(tmp_path)
        try:
            await chat.send("Make a page.", write(path="a.html"), say("Done."), *met("Yes.", 9))
            asks = [e for e in chat.session.event_log.all_events if isinstance(e, TodoLoop)]
            assert asks
            return str([m.content for m in chat.session.conversation])
        finally:
            await chat.close()

    assert "browser_check rather than" in await notes()
    there = frozenset()
    assert "browser_check" not in await notes()


def test_clicks_and_code_act_and_a_look_does_not() -> None:
    def acts(*steps: dict[str, Any]) -> bool:
        return acts_on_screen("browser_check", {"steps": list(steps)})

    assert not acts() and not acts({"wait": "#ready"}, {"scroll": 300}, RED, {"picture": "page"})
    for kind in ("click", "type", "key", "run"):
        assert acts({"wait": 5}, {kind: "x"})
    assert acts_on_screen("browser_click", {}) and not acts_on_screen("browser_read", {})


def test_typed_text_is_kept_by_its_length_only() -> None:
    steps = [{"click": "Password"}, {"type": "correct horse"}, {"key": "Enter"}, "odd"]
    asked = {"open": "a.html", "steps": steps}
    kept = [{"click": "Password"}, {"type": "[13 characters typed]"}, {"key": "Enter"}, "odd"]
    assert mask_typed_text("browser_check", asked) == {"open": "a.html", "steps": kept}
    assert "correct horse" not in mask_typed_json("browser_check", json.dumps(asked))
    assert mask_typed_text("browser_check", {"open": "a.html"}) == {"open": "a.html"}
    assert asked["steps"] is steps and steps[1] == {"type": "correct horse"}
