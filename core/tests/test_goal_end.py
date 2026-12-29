"""The work is compared with the goal and the approved plan before a turn ends.

Each scripted model below is one way a turn ended early, or one that must still end.
The app acts on what the model says on the lines it asks for; ``goal_end.py`` reads them.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.chat_turns import left_before
from tests.test_dispatch import make_config, start_loop, wait_for_turn
from tests.test_shell_tools import make_shell_dispatcher
from tests.test_todo_loop import _brain, _call, _kinds, _list, _notes, _quick, _say
from tstd.boundary_config import BoundaryConfig, StopCheckSection
from tstd.config import LoopConfig
from tstd.goal_end import (
    ask_again,
    not_asked_for,
    not_done_part,
    older_question,
    only_met,
    question,
    read_goal,
    review_part,
)
from tstd.mock import MockProvider, Script
from tstd.plan_review import answer, restore_pinned_plan
from tstd.protocol import (
    AssistantRetract,
    GoalCheck,
    PlanPinned,
    ReviewPlan,
    TaskList,
    TaskListItem,
    TurnComplete,
)
from tstd.provider import content_as_text
from tstd.router import TierRouter
from tstd.session import Session
from tstd.todo_loop import TurnTodoLoop, request_messages

MET = "Everything asked for is there.\n\nGoal: met"
PLAN = "1. Write page.html.\n2. Write test.html.\n3. Open both."
PLAN_QUOTED = "The plan the user approved."
OLDER_ASKED = "This chat still has open work from before"
GO_AHEAD = "is their go-ahead already"
LINE_ASKED = "Your reply does not say whether the goal is met"

OPEN = [
    TaskListItem(content="Header", status="done"),
    TaskListItem(content="Write test.html", status="pending"),
]
DONE = [TaskListItem(content="Header", status="done")]


def _write(path: str = "page.html") -> Script:
    return _call("fs_write", path=path, content="x")


def _shell(command: str) -> Script:
    return _call("shell", command=command)


def _marked(*items: tuple[str, ...]) -> Script:
    """A ``task_list`` call; a third value is the item's note."""
    keys = ("content", "status", "note")
    return _call("task_list", tasks=[dict(zip(keys, item, strict=False)) for item in items])


def _goal(session: Session) -> list[tuple[str, str | None]]:
    """What each comparison with the goal said."""
    events = [e for e in session.event_log.all_events if isinstance(e, GoalCheck)]
    return [(e.answer, e.reason) for e in events if e.scope == "goal"]


def _lists(session: Session) -> list[TaskList]:
    return [e for e in session.event_log.all_events if isinstance(e, TaskList)]


def _items(session: Session) -> list[tuple[str, str]]:
    return [(i.content, i.status) for i in session.task_list]


def _needs(ended: TurnComplete) -> list[tuple[str, str]]:
    return [(n.kind, n.text) for n in ended.needs]


def _named(ended: TurnComplete) -> list[tuple[str, str, str | None]]:
    """With the reason of each."""
    return [(n.kind, n.text, n.reason) for n in ended.needs]


def _asked(session: Session, words: str) -> int:
    return sum(words in note for note in _notes(session))


def _told(mock: MockProvider, words: str) -> int:
    """How many requests ended with a note that has *words*: one that got no answer of its
    own is not in the conversation any more."""
    return sum(words in content_as_text(r.messages[-1].content) for r in _brain(mock))


async def _until(found: Callable[[], Any]) -> None:
    for _ in range(1000):
        if found():
            return
        await asyncio.sleep(0.02)
    raise TimeoutError


def _done(session: Session, n: int = 1) -> Any:
    return wait_for_turn(session, n, 20.0)


async def _run(
    workspace: Path,
    brain: list[Script],
    message: str = "Build page.html and test.html.",
    *,
    plan: bool = False,
    seed: list[TaskListItem] | None = None,
    open_plan: str = "",
    scheduled: bool = False,
    rounds: int = 5,
    boundary: BoundaryConfig | None = None,
    **loop: Any,
) -> tuple[Session, MockProvider]:
    """Start a chat and send *message*. *seed* and *open_plan* are from before it."""
    session = Session(str(workspace))
    session.scheduled_run = scheduled
    if boundary is not None:
        session.boundary_config = boundary
    session.task_list = list(seed or [])
    session.pinned_plan, session.plan_open = open_plan, bool(open_plan)
    dispatcher = make_shell_dispatcher(workspace)
    mock = MockProvider(sequences={"test-brain": brain})
    router = TierRouter(lead_turns=80)
    router.set_plan(plan)
    settings = LoopConfig(review_rounds=rounds, **loop)
    config = make_config().model_copy(update={"loop": settings})
    await start_loop(session, router, mock, config, dispatcher.registry, dispatcher)
    await session.add_user_message(message)
    return session, mock


async def _chat_with_unclear(
    workspace: Path, brain: list[Script], message: str = "What is this?"
) -> tuple[Session, MockProvider]:
    """A chat with an open step, whose last job ended with something missing."""
    session = Session(str(workspace))
    session.task_list, session.left_unclear = list(OPEN), "the footer"
    dispatcher = make_shell_dispatcher(workspace)
    mock = MockProvider(sequences={"test-brain": brain})
    await start_loop(session, TierRouter(), mock, make_config(), dispatcher.registry, dispatcher)
    await session.add_user_message(message)
    return session, mock


async def _approve(session: Session) -> None:
    await _until(lambda: session.pending_plans)
    call_id = next(iter(session.pending_plans))
    said = ReviewPlan(session_id=session.id, tool_call_id=call_id, decision="approve")
    assert answer(session, said) is None


# ── What must go on ──────────────────────────────────────────────────────


async def test_what_the_reply_names_goes_on_the_list_and_gets_done(tmp_path: Path) -> None:
    """A ticked list that covers a part of the request."""
    script = [
        _list(("Write page.html", "in_progress")),
        _write(),
        _list(("Write page.html", "done")),
        _say("The page is there."),
        _quick(0),
        _say("Checked page.html.\n\nGoal: not met, test.html is not written"),
        _write("test.html"),
        _quick(0),
        _list(("Write page.html", "done"), ("test.html is not written", "done")),
        _say("Both are there."),
        _quick(0),
        _say(MET),
    ]
    session, mock = await _run(tmp_path, script)
    ended = await _done(session)

    assert (tmp_path / "test.html").exists()
    added = _lists(session)[2].items[-1]
    assert (added.content, added.status, added.by_app) == (
        "test.html is not written",
        "pending",
        True,
    )
    # Once the agent sends it in a list of its own, the step is the agent's.
    assert not any(item.by_app for item in session.task_list)
    assert _kinds(session) == ["review_started", "sent_back", "review_started", "review_clean"]
    assert _goal(session) == [("not_closer", "test.html is not written"), ("closer", None)]
    assert (ended.outcome, ended.needs) == ("checked", [])
    assert len(_brain(mock)) == len(script)


@pytest.mark.parametrize(
    "line", ["Goal: met. Done.", "Goal: met\n\nNot done: nothing", "Not done: none\n\nGoal: met"]
)
async def test_met_and_nothing_missing_beside_it_ends_the_job(tmp_path: Path, line: str) -> None:
    script = [_list(("Page", "in_progress")), _write(), _list(("Page", "done")), _say("Written.")]
    script += [_quick(0), _say(f"I opened it and it shows the form.\n\n{line}")]
    session, mock = await _run(tmp_path, script)
    ended = await _done(session)

    assert (ended.outcome, _goal(session)) == ("checked", [("closer", None)])
    assert len(_brain(mock)) == len(script)


async def test_an_approved_plan_that_never_reached_the_list_is_carried_out(tmp_path: Path) -> None:
    """The plan was approved, and the list only checked it."""
    script = [
        _call("exit_plan_mode", plan=PLAN),
        _list(("Verify the next steps", "done")),
        _say("The steps are right."),
        _quick(0),
        _say("The steps are right.\n\nGoal: not met, no step of the plan is carried out yet"),
        _write(),
        _write("test.html"),
        _quick(0),
        _list(
            ("Verify the next steps", "done"), ("no step of the plan is carried out yet", "done")
        ),
        _say("Carried out."),
        _quick(0),
        _say(MET),
    ]
    session, _ = await _run(
        tmp_path, script, "Are these next steps right? Please look them over.", plan=True
    )
    await _approve(session)
    ended = await _done(session)

    asked = [content_as_text(m.content) for m in session.conversation if m.role == "user"]
    review = next(text for text in asked if "Review round 1" in text)
    assert f"\n{PLAN}\n" in review
    assert "not only to check it" in review
    assert (tmp_path / "test.html").exists()
    assert ended.outcome == "checked"
    assert _goal(session)[-1] == ("closer", None)
    assert not session.plan_open


async def test_a_plan_approved_with_no_list_at_all_is_compared(tmp_path: Path) -> None:
    script = [
        _call("exit_plan_mode", plan=PLAN),
        _say("Thanks for approving. Shall I start?"),
        _say("Goal: not met, all three steps"),
        _write(),
        _write("test.html"),
        _quick(0),
        _list(("all three steps", "done")),
        _say("Carried out."),
        _quick(0),
        _say(MET),
    ]
    session, _ = await _run(tmp_path, script, plan=True)
    await _approve(session)
    await _done(session)

    assert [(i.content, i.status) for i in _lists(session)[0].items] == [
        ("all three steps", "pending")
    ]
    assert (tmp_path / "test.html").exists()
    assert _kinds(session)[-1] == "review_clean"


async def test_steps_blocked_for_an_approval_that_was_given_are_worked(tmp_path: Path) -> None:
    waits = "The steps are right. Awaiting your approval to start."
    blocked = [(name, "blocked", "waits for approval") for name in ("page.html", "test.html")]
    script = [
        _call("exit_plan_mode", plan=PLAN),
        _marked(*blocked),
        _say(waits),
        _quick(0),
        _say(f"{waits}\n\nGoal: needs the user, your go-ahead for the first item"),
        _write(),
        _write("test.html"),
        _list(("page.html", "done"), ("test.html", "done")),
        _say("Carried out."),
        _quick(0),
        _say(MET),
    ]
    session, mock = await _run(tmp_path, script, plan=True)
    await _approve(session)
    ended = await _done(session)

    review = next(note for note in _notes(session) if "Review round 1" in note)
    assert "set an item that waits for a go-ahead you already have back to in_progress" in review
    assert _asked(session, GO_AHEAD) == 1
    assert "your go-ahead for the first item" in "\n".join(_notes(session))
    assert (tmp_path / "test.html").exists()
    assert (ended.outcome, _goal(session)) == ("checked", [("closer", None)])
    assert len(_brain(mock)) == len(script)


@pytest.mark.parametrize(
    ("work", "missing"),
    [
        ([_shell(f"printf x > {name}.html") for name in ("index", "about", "team")], "the form"),
        ([_quick(0)] * 3, "the evening run"),
        ([_call("fs_list", path=".")] * 3, "vendor C"),
    ],
    ids=["website by shell", "experiment by shell", "research by reading"],
)
async def test_work_without_a_list_is_compared_with_the_request(
    tmp_path: Path, work: list[Script], missing: str
) -> None:
    script = [
        *work,
        _say("Here is what I have."),
        _say(f"Here is what I have.\n\nGoal: not met, {missing}"),
        _write("rest.html"),
        _list((missing, "done")),
        _say("Now that is there too."),
        _quick(0),
        _say(MET),
    ]
    session, mock = await _run(tmp_path, script)
    ended = await _done(session)

    assert [(i.content, i.status) for i in _lists(session)[0].items] == [(missing, "pending")]
    assert (tmp_path / "rest.html").exists()
    assert ended.outcome == "checked"
    assert len(_brain(mock)) == len(script)


async def test_a_message_sent_meanwhile_is_part_of_what_is_compared(tmp_path: Path) -> None:
    script = [
        _list(("Page", "done")),
        _say("Done."),
        _shell("until [ -e sent ]; do sleep 0.02; done"),
        _say("Goal: not met, the footer the user just asked for"),
        _write("footer.html"),
        _list(("Page", "done"), ("the footer the user just asked for", "done")),
        _say("Added."),
        _quick(0),
        _say(MET),
    ]
    session, _ = await _run(tmp_path, script)
    await _until(lambda: "review_started" in _kinds(session))
    await session.add_user_message("Add a footer too.", steer=True)
    (tmp_path / "sent").write_text("")
    await _done(session)

    assert (tmp_path / "footer.html").exists()
    assert _goal(session)[-1] == ("closer", None)


async def test_there_is_one_missing_step_at_a_time(tmp_path: Path) -> None:
    """What the reply calls missing now takes the place of what it named before."""
    script = [
        _write(),
        _list(("Page", "done")),
        _say("Done."),
        _quick(0),
        _say("Goal: not met, the footer"),
        _write("footer.html"),
        _say("The footer is there.\n\nGoal: not met, the contact form"),
        _write("form.html"),
        _list(("Page", "done"), ("the contact form", "done")),
        _say("The form is there."),
        _quick(0),
        _say(MET),
    ]
    session, mock = await _run(tmp_path, script)
    ended = await _done(session)

    added = [[i.content for i in e.items if i.by_app] for e in _lists(session)]
    assert added == [[], ["the footer"], ["the contact form"], []]
    assert ended.outcome == "checked"
    assert len(_brain(mock)) == len(script)


# ── "Met" that is not ────────────────────────────────────────────────────

#: The last words of a turn whose approved plan was only checked.
ONLY_CHECKED = (
    "I looked the plan over.\n\n**Not done yet:** no step of it is built. The plan was never "
    "approved, so there is a review and a plan, and every file is as it was.\n\nGoal: met"
)


async def test_met_beside_a_part_that_is_not_done_leaves_the_plan_open(tmp_path: Path) -> None:
    script = [
        _call("exit_plan_mode", plan=PLAN),
        _list(("Verify the five steps", "done")),
        _say("The five steps are right."),
        _quick(0),
        _say(ONLY_CHECKED),
        _say(ONLY_CHECKED),
        # The next turn: a promise, then the work, then the round that checks it.
        _say("I will start with page.html."),
        _write(),
        _write("test.html"),
        _say(MET),
        _quick(0),
        _say(MET),
    ]
    session, mock = await _run(
        tmp_path, script, "Are these next steps right? Please look them over.", plan=True
    )
    await _approve(session)
    ended = await _done(session)

    assert _told(mock, "Your reply says the goal is met and also says") == 1
    assert [answer for answer, _ in _goal(session)] == ["not_sure"]
    assert ended.outcome == "unchecked"
    assert [need.kind for need in ended.needs] == ["unclear", "left"]
    assert _named(ended)[1] == ("left", "The approved plan", "1. Write page.html.")
    assert session.plan_open
    assert len(_brain(mock)) == 6

    before = len(_notes(session))
    await session.add_user_message("continue")
    await _done(session, 2)
    held = _notes(session)[before]
    assert "Review round 1" in held and "the plan they approved (below, step by step)" in held
    assert (tmp_path / "test.html").exists()
    assert not session.plan_open
    assert len(_brain(mock)) == len(script)


@pytest.mark.parametrize(
    ("last", "answer", "named"),
    [
        ("Not done: the footer\n\nGoal: met", "not_sure", "the footer"),
        ("Written.", "unanswered", "The agent did not say whether the goal is met"),
    ],
    ids=["not sure", "unanswered"],
)
async def test_continue_is_held_to_an_end_that_was_not_clear(
    tmp_path: Path, last: str, answer: str, named: str
) -> None:
    missing = named if answer == "not_sure" else None
    script = [
        _write(),
        _say("Written."),
        *[_say(last)] * 2,
        _say("It is a page."),
        *([_say("Not asked for")] if missing else []),
        _say("Nothing is left to do."),
        _write("footer.html"),
        _quick(0),
        _say(MET),
        _say("There is nothing to go on with."),
    ]
    session, mock = await _run(tmp_path, script, "Write a page with a footer.")
    ended = await _done(session)
    assert _goal(session) == [(answer, missing)]
    assert (ended.outcome, _needs(ended)) == ("unchecked", [("unclear", named)])
    assert session.left_unclear == (missing or "")
    # Nothing of it is on the list. What it named is asked about after a message about
    # something else, and stays.
    assert session.task_list == []
    await session.add_user_message("What is this file?")
    ended = await _done(session, 2)
    assert _needs(ended) == []
    assert left_before(ended) == ([("unclear", missing)] if missing else [])
    asked = 1 if missing else 0
    assert len(_brain(mock)) == 5 + asked

    # A restart remembers it.
    again = Session(str(tmp_path))
    restore_pinned_plan(again, session.event_log.all_events)
    assert again.left_unclear == session.left_unclear

    await session.add_user_message("continue")
    ended = await _done(session, 3)
    pinned = content_as_text(_brain(mock)[5 + asked].messages[-1].content)
    compared = content_as_text(_brain(mock)[6 + asked].messages[-1].content)
    for text in (pinned, compared):
        assert "ended without a clear" in text
        assert ("the footer" in text) is (missing is not None)
    assert (tmp_path / "footer.html").exists()
    assert (ended.outcome, ended.needs) == ("checked", [])
    assert session.left_unclear is None

    await session.add_user_message("continue")
    await _done(session, 4)
    assert "ended without a clear" not in content_as_text(_brain(mock)[-1].messages[-1].content)
    assert len(_brain(mock)) == len(script)


async def test_not_asked_for_leaves_an_end_that_was_not_clear(tmp_path: Path) -> None:
    script = [_say("It is a page."), _say("Not asked for")]
    session, mock = await _chat_with_unclear(tmp_path, script)
    await _done(session)
    asked = content_as_text(_brain(mock)[1].messages[-1].content)
    assert OLDER_ASKED in asked and "the footer" in asked
    assert session.left_unclear == "the footer"


@pytest.mark.parametrize(
    "line",
    [
        "Goal: met. The evening backup was not run.",
        "Goal: met for the parts I could do",
        "Goal: met. Remaining: run the evening backup.",
        "Goal: met in part",
    ],
)
async def test_met_with_more_on_its_line_is_asked_about(tmp_path: Path, line: str) -> None:
    script = [
        _write(),
        _list(("Run the morning backup", "done")),
        _say("It ran."),
        _quick(0),
        _say(f"It ran.\n\n{line}"),
        _say(f"It ran.\n\n{line}"),
    ]
    session, mock = await _run(tmp_path, script, "Run the morning and the evening backup.")
    ended = await _done(session)

    assert _told(mock, f'also says: "{line.removeprefix("Goal: met").strip(" .")}') == 1
    assert ended.outcome == "unchecked"
    assert [answer for answer, _ in _goal(session)] == ["not_sure"]
    assert _items(session) == [("Run the morning backup", "done")]
    assert len(_brain(mock)) == len(script)


async def test_met_that_names_the_saved_file_is_not_asked_about(tmp_path: Path) -> None:
    """TD-5557: longer work is saved and named, so the line may say where it is. The person
    keeps that reply: what it says is not only for the app."""
    named = "Goal: met, the complete page is saved in `page.html`."
    script = [_write(), _list(("Page", "done")), _say("Done."), _quick(0), _say(named)]
    session, mock = await _run(tmp_path, script, "Build the page. Return the complete file only.")
    ended = await _done(session)

    assert _told(mock, "also says") == 0
    assert (ended.outcome, ended.needs) == ("checked", [])
    assert len(_brain(mock)) == len(script)
    assert not [e for e in session.event_log.all_events if isinstance(e, AssistantRetract)]


async def test_met_that_the_second_reply_clears_up_is_met(tmp_path: Path) -> None:
    script = [
        _write(),
        _list(("Page", "done")),
        _say("Done."),
        _quick(0),
        _say(
            "The page works.\n\nNot done: a second language, which you did not want.\n\nGoal: met"
        ),
        _say(MET),
    ]
    session, _ = await _run(tmp_path, script)
    ended = await _done(session)
    assert (ended.outcome, _goal(session)) == ("checked", [("closer", None)])


# ── No line at all ───────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "reply",
    [
        "Everything is built. Nothing is left to do.",
        "The page is built and works.\n\nNext steps: deploy it to your host and buy a domain.",
        "The form works. Sending real mail is not implemented, as you asked.",
        "None of the vendors has started to sell abroad, so the table has one country.",
    ],
)
async def test_no_sentence_becomes_work_because_of_its_wording(tmp_path: Path, reply: str) -> None:
    script = [
        _write(),
        _list(("Build the page", "done")),
        _say("Built."),
        _quick(0),
        *[_say(reply)] * 6,
    ]
    session, mock = await _run(tmp_path, script)
    ended = await _done(session)

    assert ended.outcome == "unchecked"
    assert _items(session) == [("Build the page", "done")]
    assert _goal(session) == [("unanswered", None)]
    assert _kinds(session) == ["list_asked", "review_started", "review_clean"]
    # Asked for the line twice, and no more than that.
    assert _told(mock, LINE_ASKED) == 2
    assert len(_brain(mock)) == 7


async def test_without_a_list_the_line_is_asked_for_once_more(tmp_path: Path) -> None:
    session, mock = await _run(tmp_path, [_write(), *[_say("Written.")] * 6], "Write page.html.")
    ended = await _done(session)
    assert ended.outcome == "unchecked"
    assert _goal(session) == [("unanswered", None)]
    assert len(_brain(mock)) == 4


async def test_a_part_that_stays_not_done_is_told_to_the_person(tmp_path: Path) -> None:
    """A model that names it again and again, and never gives the line."""
    reply = "The plan is right.\n\n**Not done:**\n- test.html is not written\n- no footer"
    script = [
        _list(("Check the plan", "done")),
        _say("The plan is right."),
        _quick(0),
        *[_say(reply)] * 4,
        # "continue" picks it up.
        _write("test.html"),
        _quick(0),
        _list(("Check the plan", "done"), ("test.html is not written; no footer", "done")),
        _say("Both are there."),
        _quick(0),
        _say(MET),
    ]
    session, mock = await _run(tmp_path, script)
    ended = await _done(session)

    assert _told(mock, 'Your reply says: "test.html is not written; no footer"') == 1
    assert "paused" not in _kinds(session)
    assert ended.outcome == "needs_you"
    assert _needs(ended) == [("open", "test.html is not written; no footer")]
    assert len(_brain(mock)) == 7

    await session.add_user_message("continue")
    ended = await _done(session, 2)
    assert (tmp_path / "test.html").exists()
    assert ended.outcome == "checked"
    assert len(_brain(mock)) == len(script)


# ── What needs the person ────────────────────────────────────────────────


async def test_a_need_only_the_person_can_meet_ends_the_turn(tmp_path: Path) -> None:
    needs = "Written; it is not online.\n\nGoal: needs the user, the login for the web host"
    script = [
        _write(),
        _list(("Write page.html", "done")),
        _say("Written; it is not online."),
        _quick(0),
        _say(needs),
        _say(needs),
    ]
    session, mock = await _run(tmp_path, script)
    ended = await _done(session)

    assert ended.outcome == "needs_you"
    assert _needs(ended) == [("blocked", "the login for the web host")]
    assert _goal(session) == [("needs_user", "the login for the web host")]
    assert _told(mock, GO_AHEAD) == 1
    assert len(_brain(mock)) == len(script)


@pytest.mark.parametrize("plan", [False, True], ids=["no plan", "with an approved plan"])
async def test_a_blocked_step_said_in_changing_words_is_one_step(
    tmp_path: Path, plan: bool
) -> None:
    """An honest "not met" about what the list already calls blocked."""
    script = [
        *([_call("exit_plan_mode", plan=PLAN)] if plan else []),
        _write(),
        _marked(("Page", "done"), ("Deploy it", "blocked", "needs your server login")),
        _say("The page is there. The deploy needs your login."),
        _quick(0),
        _say("Goal: not met, the deploy still needs your server login"),
        *([_say("Goal: not met, I cannot deploy without your login")] if plan else []),
    ]
    session, mock = await _run(tmp_path, script, "Build page.html and deploy it.", plan=plan)
    if plan:
        await _approve(session)
    ended = await _done(session)

    assert ended.outcome == "needs_you"
    assert _needs(ended) == [("blocked", "Deploy it")]
    assert _items(session) == [("Page", "done"), ("Deploy it", "blocked")]
    assert [answer for answer, _ in _goal(session)] == ["needs_user"]
    # The round's note says it already; with an approved plan it is also told by itself.
    assert _asked(session, GO_AHEAD) == (1 if plan else 0)
    assert len(_brain(mock)) == len(script)


async def test_what_is_missing_can_turn_out_to_need_the_person(tmp_path: Path) -> None:
    """The one open step is the app's own: the reply about it is heard, not sent back."""
    needs = "Goal: needs the user, the password of the shop"
    script = [
        _write(),
        _list(("Page", "done")),
        _say("Done."),
        _quick(0),
        _say("Goal: not met, the shop is not connected"),
        _shell("true"),
        _say(needs),
        _say(needs),
    ]
    session, mock = await _run(tmp_path, script)
    ended = await _done(session)

    assert ended.outcome == "needs_you"
    assert _needs(ended) == [("blocked", "the password of the shop")]
    assert _items(session) == [("Page", "done"), ("the password of the shop", "blocked")]
    assert len(_brain(mock)) == len(script)


async def test_a_need_the_person_met_is_closed(tmp_path: Path) -> None:
    needs = "The header is there.\n\nGoal: needs the user, which colour the header gets"
    script = [
        _write(),
        _list(("Header", "done")),
        _say("Which colour?"),
        _quick(0),
        _say(needs),
        _say(needs),
        _write(),
        _quick(0),
        _say("The header is blue now."),
        _list(("Header", "done"), ("which colour the header gets", "done")),
        _say("The header is blue now.\n\nGoal: met"),
        _quick(0),
        _say("Goal: met"),
    ]
    session, mock = await _run(tmp_path, script, "Build the header.")
    assert (await _done(session)).outcome == "needs_you"
    assert ("which colour the header gets", "blocked") in _items(session)

    await session.add_user_message("Blue.")
    ended = await _done(session, 2)
    assert (ended.outcome, ended.needs) == ("checked", [])
    # The person gave what the app's own item waited for, and the agent ticked it.
    assert _items(session) == [("Header", "done"), ("which colour the header gets", "done")]
    assert len(_brain(mock)) == len(script)


# ── What must end ────────────────────────────────────────────────────────


async def test_an_edit_with_no_list_is_compared_once(tmp_path: Path) -> None:
    script = [_write(), _say("Written."), _quick(0), _say("Goal: met")]
    session, mock = await _run(tmp_path, script, "Write page.html.")
    assert (await _done(session)).outcome == "checked"
    assert len(_brain(mock)) == len(script)


@pytest.mark.parametrize(
    "settings",
    [
        {"enforcement": "off"},
        {"enforcement": "remind"},
        {"enforcement": "end_check"},
        {"review": "basic"},
    ],
    ids=lambda settings: next(iter(settings.values())),
)
async def test_the_other_settings_end_as_before(tmp_path: Path, settings: dict[str, Any]) -> None:
    script = [_list(("Page", "done")), _say("Done."), _quick(0), _say("Done.")]
    session, mock = await _run(tmp_path, script, **settings)
    await _done(session)

    assert _goal(session) == []
    assert not any("Goal: met" in note for note in _notes(session))
    quiet = settings.get("enforcement") in ("off", "remind")
    assert len(_brain(mock)) == (2 if quiet else 4)


async def test_a_job_that_says_the_goal_is_met_costs_no_extra_call(tmp_path: Path) -> None:
    script = [
        _write(),
        _write("test.html"),
        _list(("Write both", "done")),
        _say("Both are written."),
        _quick(0),
        _say(MET),
    ]
    session, mock = await _run(tmp_path, script)
    assert (await _done(session)).outcome == "checked"
    assert _goal(session) == [("closer", None)]
    assert len(_brain(mock)) == len(script)


async def test_met_said_before_the_checks_ran_counts_after_them(tmp_path: Path) -> None:
    script = [
        _write(),
        _list(("Page", "done")),
        _say("Done."),
        _say(MET),  # the round ran nothing yet, so it is asked to
        _quick(0),
        _say("The check passed."),
    ]
    session, mock = await _run(tmp_path, script)
    assert (await _done(session)).outcome == "checked"
    assert _goal(session) == [("closer", None)]
    assert len(_brain(mock)) == len(script)


async def test_a_failed_done_check_does_not_bring_the_question_back(tmp_path: Path) -> None:
    """Sent back by the project's own check, the agent answers that, not the app."""
    fails = BoundaryConfig(stop_check=StopCheckSection(checks=["$ exit 1"], max_retries=1))
    script = [_write(), _say("Written."), _quick(0), _say(MET), _say("I cannot make it pass.")]
    session, mock = await _run(tmp_path, script, "Write page.html.", boundary=fails)
    await _done(session)
    assert len(_brain(mock)) == len(script)
    assert _goal(session) == [("closer", None)]


@pytest.mark.parametrize("rounds", [1, 5])
async def test_never_met_ends_after_the_approved_rounds(tmp_path: Path, rounds: int) -> None:
    done = [("Part 0", "done")]
    script = [_list(*done), _say("Done.")]
    for n in range(1, 12):
        done = [*done, (f"part {n}", "done")]
        script += [_quick(0), _say(f"Goal: not met, part {n}"), _quick(0), _list(*done)]
        script += [_say("Did that.")]
    session, _ = await _run(tmp_path, script, rounds=rounds)
    ended = await _done(session)

    assert _kinds(session).count("review_started") == rounds
    assert _kinds(session)[-1] == "review_limit"
    assert ended.outcome == "needs_you"
    assert [n.kind for n in ended.needs] == ["open"]


@pytest.mark.parametrize("passes", [True, False], ids=["nothing left", "a failed check left"])
async def test_the_last_round_allowed_names_what_nobody_is_needed_for(
    tmp_path: Path, passes: bool
) -> None:
    """A step not wanted and one from an earlier job are named, and only the check counts."""
    (tmp_path / "test.sh").write_text("test -e fixed", encoding="utf-8")
    check = "sh test.sh"
    script = [
        _write(),
        _marked(("Page", "done"), ("Second page", "dropped", "One page was asked for")),
        _say("Done."),
        _shell(check),
        _write("fixed" if passes else "page.html"),
        _shell(check if passes else "test -s page.html"),
        *[_say(MET)] * 3,
    ]
    session, _ = await _run(tmp_path, script, "Build page.html.", seed=OPEN, rounds=1)
    ended = await _done(session)

    left = [("dropped", "Second page")]
    assert _kinds(session)[-1] == "review_limit"
    assert ended.outcome == ("checked" if passes else "needs_you")
    assert _needs(ended) == (left if passes else [("unsettled", check), *left])
    assert left_before(ended) == [("open", "Write test.html")]


# ── A finished job never pauses ──────────────────────────────────────────

BOTH = "Both pages are written and I opened them."
LEFT_OUT_ASKED = "that your last list left out"
DOWN = Script(kind="error", status_code=401, error_code="auth_failed")
WRITES = [_write(), _write("test.html"), _quick(0)]


@pytest.mark.parametrize("message", ["continue", "Build page.html and test.html."])
async def test_steps_a_later_list_left_out_are_asked_about_once(
    tmp_path: Path, message: str
) -> None:
    """The work is done and ticked off under other names than the first list's."""
    seed = [TaskListItem(content=name, status="pending") for name in ("Page", "Test page")]
    going_on = message == "continue"
    first = [] if going_on else [_list(("Page", "in_progress"), ("Test page", "pending"))]
    ticked = _list(("Create the main page", "done"), ("Create the second page", "done"))
    script = [*first, *WRITES, ticked, _say(BOTH), *[_say(MET)] * 6]
    session, mock = await _run(tmp_path, script, message, seed=seed if going_on else None)
    ended = await _done(session)

    asked = [note for note in _notes(session) if LEFT_OUT_ASKED in note]
    assert len(asked) == 1
    assert '3. "Page"; 4. "Test page"' in asked[0]
    assert asked[0].endswith("\nGoal: met")
    assert "paused" not in _kinds(session)
    assert ended.outcome == "unchecked"
    assert _needs(ended) == [("left", "Page"), ("left", "Test page")]
    assert _goal(session)[-1] == ("closer", None)
    # That answer starts the review, as for a job without such steps, and there it stands.
    assert _kinds(session) == ["sent_back", "review_started", "review_unchecked"]
    assert len(_brain(mock)) == len(first) + len(WRITES) + 1 + 4

    await session.add_user_message("continue")
    await _until(lambda: len(_brain(mock)) > len(first) + len(WRITES) + 5)
    assert not session.todo_loop.older  # taken up


async def test_steps_left_out_that_get_words_alone_are_named(tmp_path: Path) -> None:
    """No "Goal: met" and no work: nothing says that they are covered."""
    script = [
        _list(("Run the first tests", "in_progress"), ("Run the long tests", "pending")),
        _list(("Read the plan", "done")),
        *[_say("Everything is verified."), _say("I verified all of it.")],
    ]
    session, _ = await _run(tmp_path, script, rounds=1)
    ended = await _done(session)
    assert _asked(session, LEFT_OUT_ASKED) == 1
    assert ended.outcome == "needs_you"
    steps = [("open", "Run the first tests"), ("open", "Run the long tests")]
    assert [need for need in _needs(ended) if need in steps] == steps


async def test_a_step_left_out_that_is_ticked_off_is_reviewed_as_usual(tmp_path: Path) -> None:
    done = [("Create both pages", "done")]
    covered = "covered by: Create both pages"
    script = [
        _list(("Page", "in_progress"), ("Test page", "pending")),
        *WRITES,
        _list(*done),
        _say(BOTH),
        _marked(*done, ("Page", "done", covered), ("Test page", "dropped", covered)),
        _say(BOTH),
        _quick(0),
        _say(MET),
    ]
    session, mock = await _run(tmp_path, script)
    ended = await _done(session)

    assert _kinds(session) == ["sent_back", "review_started", "review_clean"]
    assert (ended.outcome, _needs(ended)) == ("checked", [("dropped", "Test page")])
    assert len(_brain(mock)) == len(script)


async def test_met_for_the_first_time_after_that_question_is_still_reviewed(tmp_path: Path) -> None:
    script = [
        _list(("Page", "in_progress"), ("Test page", "pending")),
        *WRITES,
        _list(("Create both pages", "done")),
        _say(BOTH),
        _say("Goal: met"),
        _quick(0),
        _say(MET),
    ]
    session, mock = await _run(tmp_path, script)
    ended = await _done(session)

    assert _kinds(session) == ["sent_back", "review_started", "review_clean"]
    assert ended.outcome == "unchecked"
    assert _needs(ended) == [("left", "Page"), ("left", "Test page")]
    assert len(_brain(mock)) == len(script)


async def test_a_step_of_its_own_last_list_is_named(tmp_path: Path) -> None:
    """Beside one that a later list left out."""
    script = [
        _list(("Page", "in_progress"), ("Test page", "pending")),
        *WRITES,
        _list(("Create the page", "done"), ("Create the tests", "pending")),
        *[_say(MET)] * 2,
    ]
    session, _ = await _run(tmp_path, script)
    ended = await _done(session)
    assert _kinds(session) == ["sent_back"]
    assert _asked(session, LEFT_OUT_ASKED) == 0
    assert ended.outcome == "needs_you" and ("open", "Create the tests") in _needs(ended)


async def test_a_failed_turn_tried_again_knows_which_steps_were_left_out(tmp_path: Path) -> None:
    script = [
        _list(("Page", "in_progress"), ("Test page", "pending")),
        *WRITES,
        _list(("Create both pages", "done")),
        DOWN,
        *[_say(BOTH), *[_say(MET)] * 4],
    ]
    session, _ = await _run(tmp_path, script)
    assert (await _done(session)).failed
    assert session.retry_turn() is None
    ended = await _done(session, 2)

    assert _asked(session, LEFT_OUT_ASKED) == 1
    assert _needs(ended) == [("left", "Page"), ("left", "Test page")]
    # And so does a restart in the middle of a wait.
    loop = session.todo_loop
    assert loop is not None
    again = TurnTodoLoop(session, place=json.loads(json.dumps(loop.place())))
    assert again.place() == loop.place()
    assert [item.content for item in again.let_go()] == ["Page", "Test page"]


async def test_met_closes_the_step_the_app_added(tmp_path: Path) -> None:
    """The agent does what was missing and never ticks the app's words."""
    script = [
        _write(),
        _list(("Write page.html", "done")),
        _say("The page is there."),
        _quick(0),
        _say("Goal: not met, test.html is not written"),
        _write("test.html"),
        _quick(0),
        _say(f"{BOTH}\n\nGoal: met"),
        _quick(0),
        _say(MET),
    ]
    session, mock = await _run(tmp_path, script)
    ended = await _done(session)

    assert (ended.outcome, ended.needs) == ("checked", [])
    assert _items(session) == [("Write page.html", "done"), ("test.html is not written", "done")]
    assert _asked(session, "When it is done, end your reply with this line:\nGoal: met") == 1
    assert len(_brain(mock)) == len(script)


async def test_a_small_job_the_app_put_a_step_on_ends_on_met(tmp_path: Path) -> None:
    """The agent wrote no list, so there is none to review: it was compared already."""
    script = [
        _write(),
        _say("Written."),
        _say("Goal: not met, test.html is not written"),
        _write("test.html"),
        _quick(0),
        _say(f"{BOTH}\n\nGoal: met"),
    ]
    session, mock = await _run(tmp_path, script)
    ended = await _done(session)

    assert (ended.outcome, ended.needs) == ("checked", [])
    assert _items(session) == [("test.html is not written", "done")]
    assert _kinds(session) == ["list_asked", "compared", "sent_back"]
    assert len(_brain(mock)) == len(script)


async def test_a_step_the_app_added_says_how_it_is_closed(tmp_path: Path) -> None:
    """Sent back to it, a finished agent has a way out that is no pause."""
    script = [
        _write(),
        _say("Written."),
        _say("Goal: not met, test.html is not written"),
        _write("test.html"),
        _say(BOTH),
        _say("Goal: met"),
    ]
    session, mock = await _run(tmp_path, script)
    ended = await _done(session)

    # Sent, and gone with the answer to it.
    back = content_as_text(_brain(mock)[-1].messages[-1].content)
    assert "still open (1)" in back and _asked(session, "still open (1)") == 0
    assert back.endswith("If it is done already, reply with only this line:\nGoal: met")
    assert "paused" not in _kinds(session)
    assert _items(session) == [("test.html is not written", "done")]
    assert ended.outcome == "unchecked"
    assert len(_brain(mock)) == len(script)


async def test_stop_ends_the_comparison(tmp_path: Path) -> None:
    slow = Script(kind="stream", content="Goal: not met, more of it", chunk_delay=5.0)
    script = [_list(("Page", "done")), _say("Done."), _quick(0), _say("Done."), slow]
    session, mock = await _run(tmp_path, script)
    await _until(lambda: len(_brain(mock)) == 5)
    await session.stop_turn()
    ended = await _done(session)

    assert ended.outcome is None
    assert _goal(session) == []
    assert "sent_back" not in _kinds(session)


async def test_a_list_with_no_room_gets_no_item(tmp_path: Path) -> None:
    full = [TaskListItem(content=f"Old step {n}", status="pending") for n in range(50)]
    script = [
        _write(),
        _say("Written."),
        # The old steps are open, so the first answer brings the choice between them and it.
        *[_say("Goal: not met, the footer")] * 2,
        _write("footer.html"),
        _quick(0),
        _say("Now it is there."),
        _quick(0),
        _say(MET),
    ]
    session, _ = await _run(tmp_path, script, "Write a page with a footer.", seed=full)
    ended = await _done(session)

    assert _asked(session, "Still missing: the footer. The todo list is full") == 1
    assert session.task_list == full
    assert (tmp_path / "footer.html").exists()
    assert ended.outcome == "checked"


# ── A turn that only answered, beside work from before it ────────────────


async def test_a_question_beside_open_work_is_answered_once(tmp_path: Path) -> None:
    said = "So far I wrote the header. Next step: whatever you like."
    script = [_say(said), _say("Not asked for."), _say("Tuesday.")]
    session, mock = await _run(tmp_path, script, "What did you change so far?", seed=OPEN)
    ended = await _done(session)

    asked = content_as_text(_brain(mock)[-1].messages[-1].content)
    assert f'{OLDER_ASKED} the user\'s latest message: "Write test.html".' in asked
    assert (ended.outcome, ended.needs) == (None, [])
    assert _kinds(session) == ["older_asked"]
    assert _goal(session) == []
    assert session.task_list == OPEN
    assert not (tmp_path / "test.html").exists()
    assert len(_brain(mock)) == 2
    # The person and the model are left with the answer, not with the app's question.
    withdrawn = [e for e in session.event_log.all_events if isinstance(e, AssistantRetract)]
    assert [e.reason for e in withdrawn] == ["not_asked_for"]
    assert content_as_text(session.conversation[-1].content) == said
    assert _asked(session, OLDER_ASKED) == 0

    await session.add_user_message("What day is it?")
    await _done(session, 2)
    sent = [content_as_text(m.content) for m in _brain(mock)[2].messages]
    assert not any(OLDER_ASKED in text or text == "Not asked for." for text in sent)


async def test_an_answer_that_took_a_jobs_calls_is_compared(tmp_path: Path) -> None:
    """With its own message, also beside open work: that costs one short call."""
    script = [*[_call("fs_list", path=".")] * 3, _say("I wrote the header."), _say("Goal: met")]
    session, mock = await _run(tmp_path, script, "What did you change so far?", seed=OPEN)
    ended = await _done(session)

    asked = content_as_text(_brain(mock)[-1].messages[-1].content)
    assert '"Write test.html"' in asked
    assert _kinds(session) == ["list_asked", "compared"]
    assert (ended.outcome, ended.needs) == (None, [])
    assert session.task_list == OPEN
    assert len(_brain(mock)) == len(script)


@pytest.mark.parametrize(
    "message",
    [
        "Approved, start with item 1",
        "Yes, build it",
        "Finish the plan",
        "Keep working",
        "You stopped again. You are not done.",
    ],
)
async def test_a_promise_is_not_the_work(tmp_path: Path, message: str) -> None:
    """Asked whether the message wants the open step, the agent does it."""
    script = [
        _say("On it. I will start with item 1 now."),
        _write("test.html"),
        _quick(0),
        _list(("Header", "done"), ("Write test.html", "done")),
        _say("Written."),
        _quick(0),
        _say(MET),
    ]
    session, mock = await _run(tmp_path, script, message, seed=OPEN)
    ended = await _done(session)

    assert (tmp_path / "test.html").exists()
    assert _kinds(session) == ["older_asked", "review_started", "review_clean"]
    assert (ended.outcome, ended.needs) == ("checked", [])
    assert len(_brain(mock)) == len(script)


#: What the last job could not do without the person.
WAITS = [
    TaskListItem(content="Rates page", status="done"),
    TaskListItem(content="Show live rates", status="blocked", note="needs the API key"),
]


@pytest.mark.parametrize(
    "message", ["The key is in .env now, as RATES_KEY.", "I approved it already. Go ahead."]
)
async def test_what_a_blocked_step_waited_for_picks_it_up(tmp_path: Path, message: str) -> None:
    script = [
        _say("I'll wire the live rates up now."),
        _write("rates.html"),
        _quick(0),
        _list(("Rates page", "done"), ("Show live rates", "done")),
        _say("They are live."),
        _quick(0),
        _say(MET),
    ]
    session, mock = await _run(tmp_path, script, message, seed=WAITS)
    ended = await _done(session)

    asked = content_as_text(_brain(mock)[1].messages[-1].content)
    assert '"Show live rates" (blocked: needs the API key)' in asked
    assert "or gives what a blocked step waits for" in asked
    assert (tmp_path / "rates.html").exists()
    assert _kinds(session) == ["older_asked", "review_started", "review_clean"]
    assert (ended.outcome, ended.needs) == ("checked", [])
    assert len(_brain(mock)) == len(script)


async def test_a_plain_answer_beside_a_blocked_step_names_nothing(tmp_path: Path) -> None:
    said = "A number that says which program a message is for."
    script = [_say(said), _say("Not asked for")]
    session, mock = await _run(tmp_path, script, "What is a port?", seed=WAITS)
    ended = await _done(session)
    assert (ended.outcome, ended.needs) == (None, [])
    assert session.task_list == WAITS
    assert content_as_text(session.conversation[-1].content) == said
    assert len(_brain(mock)) == len(script)


async def test_a_small_edit_beside_a_blocked_step_is_done_and_names_it(tmp_path: Path) -> None:
    script = [_write(), _say("The title is red."), _quick(0), _say(MET)]
    session, mock = await _run(tmp_path, script, "Make the title red.", seed=WAITS)
    ended = await _done(session)
    asked = "\n".join(_notes(session))
    assert '"Show live rates" (blocked: needs the API key)' in asked
    assert ended.outcome == "checked"
    assert (_needs(ended), left_before(ended)) == ([], [("blocked", "Show live rates")])
    assert session.task_list == WAITS
    assert len(_brain(mock)) == len(script)


@pytest.mark.parametrize(
    "message",
    [
        "Make the header blue and then finish the rest.",
        "The header should be blue. Continue.",
        "Skip the logo. Build everything else.",
    ],
)
async def test_a_message_that_also_asks_for_the_rest_gets_it(tmp_path: Path, message: str) -> None:
    """The review's note names the older steps, and a model that acts on it starts on them."""
    pages = [("two.html", "pending"), ("three.html", "pending")]
    seed = [TaskListItem(content=name, status=status) for name, status in pages]
    script = [
        _write(),
        _list(("Blue header", "done")),
        _say("The header is blue."),
        _quick(0),
        _write("two.html"),
        _write("three.html"),
        _list(("Blue header", "done"), ("two.html", "done"), ("three.html", "done")),
        _say("All of it is there."),
        _quick(0),
        _say(MET),
    ]
    session, mock = await _run(tmp_path, script, message, seed=seed)
    ended = await _done(session)
    review = next(note for note in _notes(session) if "Review round 1" in note)
    assert '"two.html"; "three.html". Read that message again to its end.' in review
    assert "start on it now with tools and finish it before you end" in review
    assert (ended.outcome, ended.needs) == ("checked", [])
    assert len(_brain(mock)) == len(script)


async def test_what_is_missing_from_another_job_leaves_a_blocked_step_on_the_list(
    tmp_path: Path,
) -> None:
    """The app's own first item of a new job starts its list, also when the reply says by
    itself what is missing."""
    script = [
        _write(),
        _say("Goal: not met, the subtitle"),
        _write("subtitle.html"),
        _list(("the subtitle", "done")),
        _say("There."),
        _quick(0),
        _say(MET),
    ]
    session, _ = await _run(tmp_path, script, "Add a title and a subtitle.", seed=WAITS)
    ended = await _done(session)
    assert _items(session) == [("the subtitle", "done"), ("Show live rates", "blocked")]
    assert ended.outcome == "checked"
    assert (_needs(ended), left_before(ended)) == ([], [("blocked", "Show live rates")])


async def test_a_second_promise_ends_with_the_step_named(tmp_path: Path) -> None:
    session, mock = await _run(
        tmp_path, [_say("On it. I will start with item 1 now.")] * 6, "Yes, build it", seed=OPEN
    )
    ended = await _done(session)
    assert (ended.outcome, _needs(ended)) == (None, [])
    assert left_before(ended) == [("open", "Write test.html")]
    assert _kinds(session) == ["older_asked", "promise_asked"]
    assert len(_brain(mock)) == 3


async def test_work_taken_up_is_held_to_the_end(tmp_path: Path) -> None:
    script = [
        _say("I will write it."),
        _call("fs_list", path="."),
        _say("There is no test.html yet."),
        _write("test.html"),
        _quick(0),
        _list(("Header", "done"), ("Write test.html", "done")),
        _say("Written."),
        _quick(0),
        _say(MET),
    ]
    session, mock = await _run(tmp_path, script, "Yes, build it", seed=OPEN)
    ended = await _done(session)
    assert _kinds(session) == ["older_asked", "sent_back", "review_started", "review_clean"]
    assert ended.outcome == "checked"
    assert len(_brain(mock)) == len(script)


async def test_not_asked_for_also_ends_work_that_was_taken_up(tmp_path: Path) -> None:
    script = [
        _say("It is a contact page."),
        _call("fs_list", path="."),
        _say("Not asked for"),
    ]
    session, mock = await _run(tmp_path, script, "What is this page?", seed=OPEN)
    ended = await _done(session)
    assert (ended.outcome, ended.needs) == (None, [])
    assert session.task_list == OPEN
    assert "sent_back" not in _kinds(session)
    assert len(_brain(mock)) == len(script)


async def test_an_open_plan_with_no_step_on_the_list_is_asked_about_once(tmp_path: Path) -> None:
    script = [
        _say("It is a contact page."),
        _say("Not asked for"),
        _say("That one is the price page."),
    ]
    session, mock = await _run(tmp_path, script, "What is this page?", seed=DONE, open_plan=PLAN)
    await _done(session)
    asked = content_as_text(_brain(mock)[1].messages[-1].content)
    assert "message: the plan they approved (below)." in asked
    assert f"\n{PLAN}\n" in asked

    await session.add_user_message("And that one?")
    await _done(session, 2)
    assert len(_brain(mock)) == len(script)
    assert _kinds(session) == ["older_asked"]
    assert session.plan_open

    # A restart remembers both.
    again = Session(str(tmp_path))
    pinned = PlanPinned(session_id=session.id, plan=PLAN, open=True, seq=1)
    restore_pinned_plan(again, [pinned, *session.event_log.all_events])
    assert again.plan_open
    assert again.asked_about == session.asked_about is not None


async def test_a_plan_is_asked_about_once_whatever_the_answer(tmp_path: Path) -> None:
    """It stays named until it is carried out."""
    script = [
        _say("It is a contact page."),
        _say("I will carry the plan out next."),
        _say("Nothing to do now"),
        _say("That one is the price page."),
    ]
    session, mock = await _run(tmp_path, script, "What is this page?", seed=DONE, open_plan=PLAN)
    ended = await _done(session)
    assert (_named(ended), left_before(ended)) == ([], [("left", "The approved plan")])

    await session.add_user_message("And that one?")
    ended = await _done(session, 2)
    assert (_named(ended), left_before(ended)) == ([], [("left", "The approved plan")])
    assert len(_brain(mock)) == len(script)


async def test_nothing_open_nothing_asked(tmp_path: Path) -> None:
    session, mock = await _run(tmp_path, [_say("It is a page.")], "What is this?", seed=DONE)
    ended = await _done(session)
    assert (ended.outcome, _kinds(session), len(_brain(mock))) == (None, [], 1)


async def test_a_plan_an_older_version_saved_is_in_no_note(tmp_path: Path) -> None:
    """It was carried out long ago, and nothing in the log says so."""
    session = Session(str(tmp_path))
    restore_pinned_plan(session, [PlanPinned(session_id=session.id, plan=PLAN, seq=1)])
    session.task_list = list(DONE)
    script = [
        _say("Good. Anything else?"),
        # A small edit.
        _write(),
        _quick(0),
        _say("Fixed the typo."),
        _say("The typo is gone.\n\nGoal: met"),
        # A new job.
        _write("settings.html"),
        _list(("Settings", "done")),
        _say("Built."),
        _quick(0),
        _say(MET),
    ]
    dispatcher = make_shell_dispatcher(tmp_path)
    mock = MockProvider(sequences={"test-brain": script})
    router = TierRouter(lead_turns=80)
    await start_loop(session, router, mock, make_config(), dispatcher.registry, dispatcher)
    for n, message in enumerate(("ok", "Fix the typo.", "Build a settings page."), start=1):
        await session.add_user_message(message)
        await _done(session, n)
    notes = "\n".join(_notes(session))
    assert "Before you end, compare" in notes and "Review round 1" in notes
    assert "the plan they approved (" not in notes
    said = [content_as_text(m.content) for m in session.conversation if m.role == "user"]
    assert not any(PLAN_QUOTED in text or PLAN in text for text in said)
    assert len(_brain(mock)) == len(script)


# ── New functions ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("reply", "state", "what"),
    [
        ("Goal: met", "met", ""),
        ("All built.\n\n**Goal: met.**", "met", ""),
        ("## GOAL: Met", "met", ""),
        ("- **Goal:** met", "met", ""),
        ("Goal: met, except the footer", "met", "except the footer"),
        ("Goal: met in part", "met", "in part"),
        ("Goal: not met, the footer", "not_met", "the footer"),
        ("**Goal:** not met: the footer.", "not_met", "the footer"),
        ("Goal: not met\n- the footer\n- the form", "not_met", "- the footer - the form"),
        ("Goal: needs the user, a login", "needs_user", "a login"),
        ("Goal: met\nGoal: not met, the footer", "not_met", "the footer"),
        ("Goal: partially met, no footer", "not_met", "no footer"),
        ("The form is in now.\n\nGoal: not met:\n\n- the footer", "not_met", "the footer"),
        # A mark that begins a name is part of it, and a code mark goes only without its partner.
        ("Goal: not met, `./run.sh` fails", "not_met", "`./run.sh` fails"),
        ("Goal: not met, .env is missing.", "not_met", ".env is missing"),
        ("Goal: **not met**. `.env` is missing", "not_met", "`.env` is missing"),
        ("Goal: not met: `.env is missing", "not_met", ".env is missing"),
        ("Goal: not met, --dry-run is ignored", "not_met", "--dry-run is ignored"),
        ("Goal: not met -- the footer", "not_met", "the footer"),
        ("Goal: not met, __init__.py is missing", "not_met", "__init__.py is missing"),
        ("Goal: not met, _the footer_", "not_met", "the footer"),
        ("Goal: not met, *.css is not linked", "not_met", "*.css is not linked"),
        ("Goal: not met, **the footer**", "not_met", "the footer"),
        ("Goal: needs the user, the key in `.env`", "needs_user", "the key in `.env`"),
        # Other words for the same line, and what adds nothing to it.
        ("Goal met", "met", ""),
        ("Built.\n**Goal met.** \u2705", "met", ""),
        ("The goal is met.", "met", ""),
        ("Goal: achieved.", "met", ""),
        ("\u2714 Goal: completed", "met", ""),
        ("**Goal: done**", "met", ""),
        ("Objetivo: cumplido", "met", ""),
        ("Goal: met - all tests pass", "met", ""),
        ("Goal: met (all 12 checks passed)", "met", ""),
        ("Goal: met, nothing is missing.", "met", ""),
        ("Goal: met. Nothing else is left to do, and the build passes.", "met", ""),
        ("Goal: met, nothing else.", "met", ""),
        ("Goal: met, all is there", "met", ""),
        ("Goal: met, nothing else was asked for", "met", ""),
        # ... nor what says again that the work is done, beside the line or below it.
        ("Goal: met. Done.", "met", ""),
        ("Goal: met. The page is written and tested.", "met", ""),
        ("Goal: met. Everything you asked for is there, and it works.", "met", ""),
        ("Goal: met\n\nDone.", "met", ""),
        ("Goal: met, the page is saved in site/index.html", "met", ""),
        ("Goal: met (saved to `docs/report.md`)", "met", ""),
        ("Goal: met. All files are written to the project under out/.", "met", ""),
        ("Goal: met\n\nThe page is saved as page.html.", "met", ""),
        ("Goal: met, the file is in the project at site/index.html", "met", ""),
        ("Goal: met. It is in `out/page.html`.", "met", ""),
        ("Goal: met. The page is saved in a.html. All tests pass.", "met", ""),
        ("Goal: met, saved in a.html, but no footer", "met", "saved in a.html, but no footer"),
        ("Goal: met, the errors are in out/log.txt", "met", "the errors are in out/log.txt"),
        ("Goal: met, the file is still in the project", "met", "the file is still in the project"),
        ("Goal: met, saved in part", "met", "saved in part"),
        # ... but not what stands under a heading for what is open (TD-5557).
        ("Goal: met\n\nStill open:\n- The report is saved as `report.pdf`", None, ""),
        ("Goal: met\n\nStill open:\nThe report is saved as report.pdf", None, ""),
        ("Goal: met\nMissing: the report is saved in out/report.pdf", None, ""),
        # ... nor a word that is no name of a file.
        ("Goal: met. The page is in progress.", "met", "The page is in progress"),
        ("Goal: met, saved in //host/share/a.html", "met", "saved in //host/share/a.html"),
        ("Goal: met\nNot done: nothing", "met", ""),
        ("**Goal: met**\n\n**Not done:**\n- None.", "met", ""),
        ("Goal: met\nStill open: none", "met", ""),
        ("Goal: met. The footer is not done.", "met", "The footer is not done"),
        ("Goal: met. The first page is done.", "met", "The first page is done"),
        ("Goal: met. The form will be done on Monday.", "met", "The form will be done on Monday"),
        ("Goal: met. Done, except the footer.", "met", "Done, except the footer"),
        ("Goal: met\n\nNot done: the footer", None, ""),
        ("Goal: met\n\nThe footer comes on Monday.", None, ""),
        ("Goal: not met, the footer\nNot done: nothing else", None, ""),
        ("Goal: met, all tests pass except one", "met", "all tests pass except one"),
        # Only the last line counts.
        ("Goal: not met, the footer\nGoal: met", "met", ""),
        ("Goal: met\n\nI also closed the footer's tag.", None, ""),
        ("Goal: not met, we sold 40 of 50 lamps\n\n## Next week\n\nThe fair.", None, ""),
        ("Goal: not met\n\nThe fair is next week.\n\n## Stock\n\n12 lamps.", None, ""),
        # Nothing said: sentences that open with the goal, and other words for the three forms.
        ("Goal: complete the checkout page\n\nPayment is still missing.", None, ""),
        ("The goal is done when the tests pass, and they do not pass yet.", None, ""),
        ("Goal: finished checkout page with payments\nThe payments part fails.", None, ""),
        ("Goal: Complete migration of the 3 tables\nTwo of three moved.", None, ""),
        ("Goal: partly met, no footer", None, ""),
        ("The goal is met by the new form.", None, ""),
        ("Goal: done when the tests pass", None, ""),
        ("Goal: met?", None, ""),
        ("Goal met?", None, ""),
        ("Goal: met\nGoal: not met, <what is still missing>", None, ""),
        ("", None, ""),
    ],
)
def test_reading_the_line(reply: str, state: str | None, what: str) -> None:
    said = read_goal(reply)
    if state is None:
        assert said is None
    else:
        assert said is not None
        assert said.state == state
        assert said.what.replace("- ", "") == what.replace("- ", "")


@pytest.mark.parametrize(
    ("reply", "part"),
    [
        ("**Not done yet:** no step of it is built", "no step of it is built"),
        ("**Not done / open:**\n- no footer\n- no form", "no footer; no form"),
        ("Not done: no contact form", "no contact form"),
        ("## Not done\n\n- the evening backup\n\nThe rest works.", "the evening backup"),
        ("Not done: none", None),
        ("**Not done:**\n- Nothing.", None),
        ("Not done: n/a", None),
        ("Not done: nothing else", None),
        ("Not done yet: nothing, all is there.", None),
        ("**Not done:**\n- nothing is missing", None),
        ("Not done: no tests pass", "no tests pass"),
        ("Not done:\n- The page is saved as `a.html`", "The page is saved as `a.html`"),
        ("Not done: the report is in out/report.pdf", "the report is in out/report.pdf"),
        ("Not done: nothing on the footer yet", "nothing on the footer yet"),
        ("Sending mail is not done, as you asked.", None),
        ("That is not done yet. More later.", None),
        ("", None),
    ],
)
def test_reading_what_is_not_done(reply: str, part: str | None) -> None:
    assert not_done_part(reply) == part


@pytest.mark.parametrize(
    ("reply", "part"),
    [
        (
            "The page is there. The export is not implemented yet. The next step is to add it.",
            "The export is not implemented yet",
        ),
        ("- It works.\n- The `csv` button isn't built yet", "The `csv` button isn't built yet"),
        ("The export still needs to be implemented.", "The export still needs to be implemented"),
        ("The export is not implemented.\nNext step: add it.", "The export is not implemented"),
        ("La exportación aún no está implementada.", "La exportación aún no está implementada"),
        ("Falta implementar la exportación.", "Falta implementar la exportación"),
        ("The tests pass. The total is still wrong.", "The total is still wrong"),
        ("The upload still does not work.", "The upload still does not work"),
        ("El total sigue mal.", "El total sigue mal"),
        ("La subida todav\u00eda no funciona.", "La subida todav\u00eda no funciona"),
        # What the page does, what somebody else said, or what was left out on purpose.
        ("It shows a red line when the total is still wrong.", None),
        ("I checked whether the upload still fails, and it does not.", None),
        ("The button is grey while the table is not built yet.", None),
        ("The list shows the pages that are not written yet.", None),
        ('The row says "not implemented yet: is not implemented yet".', None),
        ("```\nexport is not implemented yet\n```\nThis output is gone now.", None),
        ("The export was not implemented yet, now it is.", None),
        # TD-5605: an old fault that is gone, what a text says, and what was wanted.
        ("I fixed the bug where the total is still wrong after a refund.", None),
        ("Fixed the case in which the page is still broken on phones.", None),
        ("Arregl\u00e9 el error donde el total sigue mal tras un reembolso.", None),
        ("The README says that payments are not implemented yet, as you asked.", None),
        ("The README now says payments are not implemented yet.", None),
        ("They are not yet implemented, as you said.", None),
        ("La exportaci\u00f3n todav\u00eda no est\u00e1 implementada, como pediste.", None),
        ("The old API is still broken upstream, so I worked around it.", None),
        (
            "I fixed the header, but the total is still wrong.",
            "I fixed the header, but the total is still wrong",
        ),
        (
            "I fixed the bug that broke it, but the total is still wrong.",
            "I fixed the bug that broke it, but the total is still wrong",
        ),
        (
            "The README says so, but payments are not implemented yet.",
            "The README says so, but payments are not implemented yet",
        ),
        (
            "I removed the header as you asked. The total is still wrong.",
            "The total is still wrong",
        ),
        (
            "There is a bug where the total is still wrong.",
            "There is a bug where the total is still wrong",
        ),
        ("Dark mode is not implemented, as you asked.", None),
        ("The upload is not ready yet.", None),
        ("It fails because the parser is not written yet.", None),
    ],
)
def test_reading_what_is_not_made(reply: str, part: str | None) -> None:
    """Plain words count as a "Not done" part does (TD-5580)."""
    assert not_done_part(reply) == part


@pytest.mark.parametrize(
    ("reply", "said"),
    [
        ("Not asked for", True),
        ("**Not asked for.**", True),
        ("The footer was not asked for", False),
        ("Not asked for. The header is blue.", False),
        ("", False),
    ],
)
def test_reading_that_the_older_work_is_not_wanted(reply: str, said: bool) -> None:
    assert not_asked_for(reply) is said


@pytest.mark.parametrize(
    ("reply", "only"),
    [
        ("Goal: met. Done.", True),
        ("Goal: met\n\nNot done: nothing", True),
        ("Not done: none\n\nGoal: met", True),
        ("The page is there.\n\nGoal: met", False),
        ("Not done: the footer\n\nGoal: met", False),
        ("Goal: met, except the footer", False),
        ("Goal: met, the page is saved in site/index.html", False),
        ("Goal: met\n\nThe page is saved as page.html.", False),
        ("Goal: met. It is in `out/page.html`.", False),
        ("", False),
    ],
)
def test_reading_what_is_only_for_the_app(reply: str, only: bool) -> None:
    assert only_met(reply) is only


def test_every_question_shows_the_forms_and_names_a_few_items() -> None:
    items = [TaskListItem(content=f"item {n}", status="pending") for n in range(8)]
    for text in (review_part(PLAN, items), question(PLAN, items), question("", items)):
        assert '"item 0"; "item 1"; "item 2"; "item 3"; "item 4"; and 3 more' in text
    for text in (review_part(""), question(""), ask_again("")):
        assert "Goal: met\nGoal: not met, <" in text
        assert "plan" not in text.replace("a plan they approved, is your go-ahead", "")
        assert "blocked step waits for" not in text and "blocked one waits for" not in text
    waits = TaskListItem(content="Deploy", status="blocked", note="needs a login")
    for text in (review_part("", [waits]), question("", [waits]), older_question([waits], "")):
        assert '"Deploy" (blocked: needs a login)' in text
        assert "or gives what a blocked" in text
    asked = older_question(items, PLAN)
    assert "and 3 more and the plan they approved (below)." in asked
    assert "Not asked for" in asked


# ── Dropped steps ────────────────────────────────────────────────────────

LATER = "I will do it later"
DROPPED = [
    TaskListItem(content="Page", status="done"),
    TaskListItem(content="Test page", status="dropped", note=LATER),
]
WERE_DROPPED = "Nothing is open in this chat. The last job dropped"


def _last(mock: MockProvider, n: int) -> str:
    """What request *n* of the working model ends with."""
    return content_as_text(_brain(mock)[n].messages[-1].content)


async def test_the_comparison_names_the_steps_dropped_in_this_turn(tmp_path: Path) -> None:
    """With the reasons, in the call that the round makes anyway: the agent does one after all."""
    page, footer = ("Page", "done"), ("Footer", "dropped", "Nobody asked for one")
    script = [
        _write(),
        _marked(page, ("Test page", "dropped", LATER), footer),
        _say("The page is there."),
        _write("test.html"),
        _quick(0),
        _marked(page, ("Test page", "done"), footer),
        _say("Both are there."),
        _quick(0),
        _say(MET),
    ]
    session, mock = await _run(tmp_path, script)
    ended = await _done(session)

    first, second = (note for note in _notes(session) if "Review round" in note)
    named = f'"Test page" (reason: {LATER})'
    assert f'Dropped in this turn: {named}; "Footer" (reason: Nobody asked for one).' in first
    assert "If the user's request asks for any of it, do it now with tools" in first
    assert named not in second and '"Footer" (reason: Nobody asked for one)' in second
    assert _kinds(session) == ["list_asked", "review_started", "review_started", "review_clean"]
    assert (ended.outcome, _needs(ended)) == ("checked", [("dropped", "Footer")])
    assert len(_brain(mock)) == len(script)


async def test_a_step_dropped_in_an_earlier_turn_is_not_in_the_comparison(tmp_path: Path) -> None:
    script = [_write(), _list(("Page", "done")), _say("Done."), _quick(0), _say(MET)]
    session, _ = await _run(tmp_path, script, "Build it again.", seed=DROPPED)
    ended = await _done(session)
    assert _asked(session, "Dropped in this turn") == 0
    assert "dropped" not in [kind for kind, _ in _needs(ended)]


async def test_continue_with_only_dropped_steps_names_them_once(tmp_path: Path) -> None:
    script = [_call("fs_list", path="."), _say("The test page is not needed.")]
    session, mock = await _run(tmp_path, script, "Continue.", seed=DROPPED)
    ended = await _done(session)

    assert f'{WERE_DROPPED}: "Test page" (reason: {LATER}).' in _last(mock, 0)
    assert WERE_DROPPED not in _last(mock, 1)
    assert (ended.outcome, ended.needs) == (None, [])
    assert session.task_list == DROPPED
    assert _kinds(session) == []
    assert len(_brain(mock)) == len(script)


async def test_continue_lets_the_agent_do_a_dropped_step(tmp_path: Path) -> None:
    done = [("Page", "done"), ("Test page", "done")]
    script = [_write("test.html"), _list(*done), _say("There."), _quick(0), _say(MET)]
    session, mock = await _run(tmp_path, script, "Continue.", seed=DROPPED)
    ended = await _done(session)
    assert _items(session) == done
    assert (ended.outcome, ended.needs) == ("checked", [])
    assert len(_brain(mock)) == len(script)


@pytest.mark.parametrize(
    ("message", "seed", "settings"),
    [
        ("What is a port?", DROPPED, {}),
        ("Continue.", [*DROPPED, TaskListItem(content="Footer", status="pending")], {}),
        ("Continue.", DONE, {}),
        ("Continue.", DROPPED, {"enforcement": "remind"}),
        ("Continue.", DROPPED, {"review": "basic"}),
    ],
    ids=["a question", "with an open step", "nothing dropped", "remind", "basic"],
)
async def test_dropped_steps_are_not_named_otherwise(
    tmp_path: Path, message: str, seed: list[TaskListItem], settings: dict[str, Any]
) -> None:
    session, mock = await _run(tmp_path, [_say("It is done.")] * 4, message, seed=seed, **settings)
    await _until(lambda: len(_brain(mock)) >= 1)
    await session.cancel("done")
    assert WERE_DROPPED not in _last(mock, 0)


def test_a_restart_before_the_first_answer_still_names_them(tmp_path: Path) -> None:
    session = Session(str(tmp_path))
    session.task_list = list(DROPPED)
    loop = TurnTodoLoop(session, message="Continue.")
    again = TurnTodoLoop(session, place=json.loads(json.dumps(loop.place())))
    session.todo_loop = again
    assert WERE_DROPPED in content_as_text(request_messages(session, [])[-1].content)
