"""The ways a chat stopped early, or was sent on for nothing, with the goal gate on.

``test_goal_end.py`` and ``test_early_stops.py`` play such chats without the gate, so
that a script is what the model says and no more. Here the gate runs as it does in the
app: a change waits for a goal, and a step that is marked done is asked about.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.chat_turns import left_before
from tests.obedient_model import (
    CHECK,
    GOAL,
    STEP_ASKED,
    _since_last_reply,
    batch,
    say,
    shell,
    write,
)
from tests.test_dispatch import make_config, start_loop
from tests.test_goal_end import (
    LINE_ASKED,
    OLDER_ASKED,
    ONLY_CHECKED,
    _approve,
    _asked,
    _done,
    _goal,
    _items,
    _lists,
    _needs,
    _told,
)
from tests.test_shell_tools import make_shell_dispatcher
from tests.test_todo_loop import _call, _kinds, _notes
from tstd.compaction_text import FOLD_HEADER
from tstd.config import CompactionConfig
from tstd.mock import MockProvider, Script
from tstd.plan_review import restore_pinned_plan
from tstd.protocol import PlanPinned, TaskListItem
from tstd.provider import content_as_text
from tstd.router import TierRouter
from tstd.session import Session

pytestmark = pytest.mark.goal_gate

MET = "\n\nGoal: met"
MET_BUT = "Your reply says the goal is met and also says"
PLAN = "1. Write one.html.\n2. Write two.html."
PLAN_SHOWN = "the plan they approved (below, step by step)"
PASSES = batch(CHECK)


class Player(MockProvider):
    """Plays *script*, and then says *last* whatever it is asked.

    The gate's question about a finished step gets its yes on top of the script.
    """

    def __init__(self, script: list[Script], last: str) -> None:
        super().__init__()
        self.left, self.last = list(script), last

    def _script_for(self, model: str) -> Script:
        if model != "test-brain":
            return say("ok")
        note = _since_last_reply(self.calls[-1])
        assert "Not run: write the goal first" not in note, "the script opens with a list"
        reply = self.left.pop(0) if self.left else say(self.last)
        if STEP_ASKED in note:
            assert reply.kind == "text", "the question comes before anything else"
            return say(f"Yes, I ran the check and it passed.\n\n{reply.content}")
        return reply


def _list(*items: tuple[str, ...]) -> Script:
    """A list with its goal; a third value is the step's note."""
    keys = ("content", "status", "note")
    tasks = [{**dict(zip(keys, item, strict=False)), "check": "Open it"} for item in items]
    return _call("task_list", tasks=tasks, goal=GOAL)


def _job(step: str, *work: Script, before: tuple[tuple[str, str], ...] = ()) -> list[Script]:
    """One step written down, worked, checked and marked done."""
    return [_list(*before, (step, "in_progress")), *work, PASSES, _list(*before, (step, "done"))]


def _open(content: str, status: Any = "pending") -> TaskListItem:
    return TaskListItem(content=content, status=status)


async def _start(
    workspace: Path,
    script: list[Script],
    last: str,
    *,
    seed: list[TaskListItem] | None = None,
    plan: bool = False,
    old_plan: str = "",
    folds: CompactionConfig | None = None,
) -> tuple[Session, Player]:
    session, mock = Session(str(workspace)), Player(script, last)
    if old_plan:
        # As a chat that an older version saved: nothing says whether it was carried out.
        restore_pinned_plan(session, [PlanPinned(session_id=session.id, plan=old_plan, seq=1)])
    session.task_list = list(seed or [])
    router = TierRouter(lead_turns=80)
    router.set_plan(plan)
    config = make_config()
    if folds is not None:
        config = config.model_copy(update={"compaction": folds})
    dispatcher = make_shell_dispatcher(workspace)
    await start_loop(session, router, mock, config, dispatcher.registry, dispatcher)
    return session, mock


async def _tell(session: Session, message: str, turn: int = 1) -> Any:
    await session.add_user_message(message)
    return await _done(session, turn)


async def _tell_and_approve(session: Session) -> Any:
    await session.add_user_message("Audit the site and write a plan.")
    await _approve(session)
    return await _done(session)


# ── What must not end as done ────────────────────────────────────────────


async def test_an_approved_plan_that_was_only_checked(tmp_path: Path) -> None:
    script = [
        _call("exit_plan_mode", plan=PLAN),
        _list(("Verify the five steps", "done")),
        say("The five steps are right."),
        PASSES,
    ]
    session, mock = await _start(tmp_path, script, ONLY_CHECKED, plan=True)
    ended = await _tell_and_approve(session)

    assert _told(mock, MET_BUT) == 1
    assert ended.outcome == "unchecked"
    assert [kind for kind, _ in _needs(ended)] == ["unclear", "left"]
    assert session.plan_open

    before = _told(mock, PLAN_SHOWN)
    mock.left = [say("I looked at the plan again.")]
    ended = await _tell(session, "continue", 2)
    assert _told(mock, PLAN_SHOWN) == before + 1
    assert ended.outcome == "unchecked" and session.plan_open
    assert "paused" not in _kinds(session)


async def test_a_plan_sent_again_after_a_fold_is_told_that_it_is_approved(tmp_path: Path) -> None:
    for n in range(14):
        (tmp_path / f"part{n}.txt").write_text(f"part {n} " * 3000)
    script = [
        _call("exit_plan_mode", plan=PLAN),
        *[_call("fs_read", path=f"part{n}.txt") for n in range(14)],
        _call("exit_plan_mode", plan=PLAN),
        *_job("Both pages", batch(write("one.html")), batch(write("two.html"))),
        say("Both are there."),
        PASSES,
    ]
    folds = CompactionConfig(fold_at_tokens=20_000)
    session, mock = await _start(tmp_path, script, "Both are there." + MET, plan=True, folds=folds)
    ended = await _tell_and_approve(session)

    sent = ["\n".join(content_as_text(m.content) for m in c.messages) for c in mock.calls]
    assert not any("Plan mode is on" in text for text in sent[1:])
    after = sent[16]
    assert FOLD_HEADER in after and "Plan mode is off." in after
    assert "The user has approved the plan already" in after
    assert (tmp_path / "two.html").exists()
    assert ended.outcome == "checked" and not session.plan_open


@pytest.mark.parametrize(
    ("step", "other"),
    [
        ("Build the settings page, the export button and the tests", "Settings page"),
        (
            "Run the evening backup",
            "Check that the plan says how to run the evening backup",
        ),
    ],
)
async def test_a_done_step_that_only_shares_words_closes_no_other(
    tmp_path: Path, step: str, other: str
) -> None:
    script = [
        _list((step, "in_progress")),
        batch(write()),
        PASSES,
        _list((other, "done")),
        say("It is there."),
        say("Goal: met"),
        PASSES,
    ]
    session, _ = await _start(tmp_path, script, "It is there." + MET)
    ended = await _tell(session, f"Do this: {step}")

    assert _items(session) == [(other, "done"), (step, "in_progress")]
    assert _asked(session, "that your last list left out") == 1
    assert (ended.outcome, _needs(ended)) == ("unchecked", [("left", step)])
    assert "paused" not in _kinds(session)


@pytest.mark.parametrize(
    ("line", "missing"),
    [
        ("Goal: met, except the contact form", "except the contact form"),
        (
            "Goal: met for the header; the footer is still open",
            "for the header; the footer is still open",
        ),
        ("Not done: the contact form\n\nGoal: met.", "the contact form"),
        ("**Not done**\n- the contact form\n\nGoal: met", "the contact form"),
    ],
)
async def test_met_with_something_missing(tmp_path: Path, line: str, missing: str) -> None:
    script = [*_job("Build the page", batch(write())), say("Built."), PASSES]
    session, mock = await _start(tmp_path, script, f"Built.\n\n{line}")
    ended = await _tell(session, "Build the page with a header, a footer and a contact form.")

    assert _told(mock, MET_BUT) == 1
    assert (ended.outcome, _needs(ended)) == ("unchecked", [("unclear", missing)])
    assert _items(session) == [("Build the page", "done")]
    assert "paused" not in _kinds(session)


async def test_steps_that_wait_for_an_approval_that_was_given(tmp_path: Path) -> None:
    waits = [(f"Write {n}.html", "blocked", "waits for approval") for n in ("one", "two")]
    script = [
        _call("exit_plan_mode", plan=PLAN),
        _list(*waits),
        say("Waiting for your approval."),
        batch(write("one.html")),
        batch(write("two.html")),
        PASSES,
        _list(*[(name, "done") for name, *_ in waits]),
        say("Both are there."),
        PASSES,
    ]
    session, _ = await _start(tmp_path, script, "Both are there." + MET, plan=True)
    ended = await _tell_and_approve(session)

    told = "set an item that waits for a go-ahead you already have back to in_progress"
    first, *later = [note for note in _notes(session) if told in note]
    assert first == _notes(session)[0]
    assert all("Review round 2" in note for note in later)
    assert (tmp_path / "two.html").exists()
    assert (ended.outcome, ended.needs) == ("checked", [])


# ── Work the message asks to go on with ──────────────────────────────────


@pytest.mark.parametrize(
    "message",
    [
        "Approved, start with item 1",
        "Yes, build it",
        "Finish the plan",
        "Keep working",
        "You stopped again.",
    ],
)
async def test_a_promise_is_asked_about_once_and_then_done(tmp_path: Path, message: str) -> None:
    seed = [_open("Check the plan", "done"), _open("Write page.html")]
    script = [
        say("On it. I will start with item 1 now."),
        *_job("Write page.html", batch(write()), before=(("Check the plan", "done"),)),
        say("Written."),
        PASSES,
    ]
    session, mock = await _start(tmp_path, script, "Written." + MET, seed=seed)
    ended = await _tell(session, message)

    assert _kinds(session) == ["older_asked", "goal_set", "review_started", "review_clean"]
    assert (tmp_path / "page.html").exists()
    assert (ended.outcome, ended.needs) == ("checked", [])
    assert len(mock.calls) == len(script) + 1


@pytest.mark.parametrize(
    ("work", "missing", "asked"),
    [
        (
            _job("Build the site", *[batch(shell(f"printf x > {n}.html")) for n in ("a", "b")]),
            "the contact form",
            "review_started",
        ),
        ([batch(shell(f"ls {arg}")) for arg in (".", "-a", "-l")], "the evening run", "compared"),
        ([_call("fs_list", path=".")] * 3, "vendor C", "compared"),
    ],
    ids=["website by shell", "experiment by shell", "research by reading"],
)
@pytest.mark.parametrize("acts", [True, False], ids=["then done", "words alone"])
async def test_what_is_missing_goes_on_the_list(
    tmp_path: Path, work: list[Script], missing: str, asked: str, acts: bool
) -> None:
    part = f"Part one is there. Not done: {missing}."
    not_met = f"{part}\n\nGoal: not met, {missing}"
    script = [*work, say(part)]
    if acts:
        script += [say(not_met), *_job(missing, batch(write("rest.html"))), say("All."), PASSES]
    session, _ = await _start(tmp_path, script, "All." + MET if acts else not_met)
    await session.add_user_message("Do both parts.")
    if acts:
        ended = await _done(session)
        assert (ended.outcome, ended.needs) == ("checked", [])
        assert _goal(session) == [("not_closer", missing), ("closer", None)]
    else:
        # The step is open and nothing is done about it, twice: the rule for any open step.
        ended = await _done(session)
        assert ended.outcome == "needs_you" and ("open", missing) in _needs(ended)
        assert session.task_list[-1].status == "pending"
    assert _kinds(session).count(asked) == (2 if acts and asked == "review_started" else 1)
    added = [i.content for e in _lists(session) for i in e.items if i.by_app]
    assert set(added) == {missing}


# ── What must end ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "reply",
    [
        # They open with the goal, and are no line about it.
        "Goal: complete the checkout page\n\nPayment is still missing.",
        "The goal is done when the tests pass, and they do not pass yet.",
        "Goal: finished checkout page with payments\nThe payments part fails.",
        "Goal: Complete migration of the 3 tables\nTwo of three moved.",
        # Ordinary last words.
        "Nothing is left to do.",
        "Next steps: deploy it to your host and buy a domain.",
        "The dark theme is not implemented, as you asked.",
        "None of the vendors has started shipping yet.",
    ],
)
async def test_no_sentence_is_read_as_the_line_or_as_work(tmp_path: Path, reply: str) -> None:
    script = [*_job("Write the report", batch(write("report.html"))), say(reply), PASSES]
    session, mock = await _start(tmp_path, script, reply)
    ended = await _tell(session, "Write the report.")

    assert _goal(session) == [("unanswered", None)]
    assert _told(mock, LINE_ASKED) == 2
    assert _items(session) == [("Write the report", "done")]
    assert ended.outcome == "unchecked" and [kind for kind, _ in _needs(ended)] == ["unclear"]
    assert "paused" not in _kinds(session) and "sent_back" not in _kinds(session)


async def test_thanks_after_another_answer_takes_no_older_work_up(tmp_path: Path) -> None:
    seed = [_open("Write page.html")]
    session, mock = await _start(tmp_path, [say("It is 4 o'clock.")], "Not asked for", seed=seed)
    await _tell(session, "What time is it in Lima?")
    mock.left = [say("You're welcome.")]
    ended = await _tell(session, "ok", 2)

    assert (ended.outcome, ended.needs) == (None, [])
    assert _kinds(session) == ["older_asked"]
    assert session.task_list == seed and len(mock.calls) == 3


@pytest.mark.parametrize(
    "message", ["Shorten the title. Do it.", "Add a dark mode switch. Go ahead."]
)
async def test_a_small_job_leaves_the_older_step_alone(tmp_path: Path, message: str) -> None:
    script = [*_job(message, batch(write())), say("It is in."), PASSES]
    seed = [_open("Write test.html")]
    session, _ = await _start(tmp_path, script, "It is in." + MET, seed=seed)
    ended = await _tell(session, message)

    assert _asked(session, OLDER_ASKED) == 0
    assert not (tmp_path / "test.html").exists()
    assert ("Write test.html", "pending") in _items(session)
    assert (ended.outcome, _needs(ended)) == ("checked", [])
    assert left_before(ended) == [("open", "Write test.html")]


async def test_a_question_with_three_reads_is_answered_once(tmp_path: Path) -> None:
    script = [*[_call("fs_list", path=".")] * 3, say("So far I wrote the header.")]
    seed = [_open("Header", "done"), _open("Footer")]
    session, mock = await _start(tmp_path, script, "Goal: met", seed=seed)
    ended = await _tell(session, "What did you change so far?")

    assert ended.outcome is None and session.task_list == seed
    assert _kinds(session) == ["list_asked", "compared"]
    assert len(mock.calls) == 5


async def test_a_blocked_step_said_in_changing_words_is_one_step(tmp_path: Path) -> None:
    rates = ("Show live rates", "blocked", "the rate service was shut down")
    words = ("live rates, the service was shut down", "no live rates, there is no service")
    script = [
        _list(("Build the page", "in_progress"), ("Show live rates", "pending")),
        batch(write()),
        PASSES,
        _list(("Build the page", "done"), rates),
        say("The page is there. The rates are blocked."),
        PASSES,
        *[say(f"The page is there.\n\nGoal: not met, {what}") for what in words],
    ]
    session, mock = await _start(tmp_path, script, "It was asked once too often.")
    ended = await _tell(session, "Build a page with live rates.")

    assert (ended.outcome, _needs(ended)) == ("needs_you", [("blocked", "Show live rates")])
    assert _items(session) == [("Build the page", "done"), ("Show live rates", "blocked")]
    # Its own words end it, with no further call.
    assert len(mock.left) == 1


async def test_two_finished_jobs_beside_an_older_step(tmp_path: Path) -> None:
    letters = [batch(write(f"letter{n}.txt")) for n in range(4)]
    script = [
        *_job("Four letters", *letters),
        say("All four."),
        PASSES,
        say("All four." + MET),
        *_job("Icon", batch(write("icon.svg"))),
        say("Drawn."),
        PASSES,
    ]
    session, _ = await _start(tmp_path, script, "Drawn." + MET, seed=[_open("Write the footer")])
    older = [("open", "Write the footer")]
    ended = await _tell(session, "Write four letters.")
    assert (ended.outcome, _needs(ended), left_before(ended)) == ("checked", [], older)
    assert _items(session) == [("Four letters", "done"), ("Write the footer", "pending")]
    ended = await _tell(session, "Make an icon.", 2)
    # It was named once, and no "continue" came since.
    assert (ended.outcome, _needs(ended), left_before(ended)) == ("checked", [], [])
    assert _items(session) == [("Icon", "done"), ("Write the footer", "pending")]


async def test_a_plan_an_older_version_saved_is_in_no_note(tmp_path: Path) -> None:
    script = [
        say("Glad it works."),
        *_job("Title", batch(write())),
        say("Done."),
        PASSES,
        say("Done." + MET),
        *_job("Settings", batch(write("settings.html"))),
        say("Built."),
        PASSES,
    ]
    seed = [_open("Pages", "done")]
    session, mock = await _start(tmp_path, script, "Built." + MET, seed=seed, old_plan=PLAN)
    outcomes = [
        (await _tell(session, message, turn)).outcome
        for turn, message in enumerate(["ok", "Change the title.", "Build a settings page."], 1)
    ]
    assert outcomes == [None, "checked", "checked"]
    sent = [content_as_text(m.content) for call in mock.calls for m in call.messages]
    assert not any(PLAN in text or PLAN_SHOWN in text for text in sent)
