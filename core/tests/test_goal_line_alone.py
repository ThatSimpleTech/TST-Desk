"""An answer that is only "Goal: met" is for the app: it goes, and the reply before it stands.

The questions at a turn's end ask for nothing more than that line when nothing is
missing, so nobody gets the same report twice.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.test_goal_end import PLAN, _asked, _done, _run, _shell, _write
from tests.test_todo_loop import _brain, _kinds, _list, _notes, _say
from tstd.autonomy.dod import last_assistant_text
from tstd.goal_end import (
    ASK_USER_ONCE,
    MET_BUT_NOT_DONE,
    MET_BUT_NOT_FOUND,
    MET_BUT_SHORT,
    NAMED_NOT_DONE,
    NOT_MET,
    WHEN_DONE,
    ask_again,
    ask_user_once,
    left_out_question,
    not_met_beside,
    older_question,
    only_met,
    promise_question,
    question,
    review_part,
)
from tstd.goal_steps import item_check_question, item_question, step_question
from tstd.mock import Script
from tstd.protocol import (
    AssistantDelta,
    AssistantReasoning,
    AssistantRetract,
    DaemonEvent,
    GoalCheck,
    TaskListItem,
    TodoLoop,
)
from tstd.provider import ChatMessage, content_as_text
from tstd.session import Session
from tstd.todo_loop import TurnTodoLoop, sent_back_text
from tstd.todo_notes import PUNCH_REVIEW, PUNCH_RUN_CHECKS

REPORT = "The page has a red title and a footer. I opened it in a browser."
COMPARED = "Before you end, compare the work"
CHECK = _shell("test -f page.html")


def _written(event: DaemonEvent, *, shown: bool = False) -> str:
    """The agent's words in *event*: for the person, and unless *shown* those for the app too."""
    if isinstance(event, AssistantReasoning) and event.for_app and not shown:
        return event.delta
    return event.delta if isinstance(event, AssistantDelta) else ""


def _withdrawn(session: Session, reason: str = "goal_met") -> list[str]:
    """The text of each reply that the app took back for *reason*. The chat never showed the
    line for the app once that had asked for it (TD-5607)."""
    log = session.event_log.all_events
    ids = [e.response_id for e in log if isinstance(e, AssistantRetract) and e.reason == reason]
    asked = next((n for n, e in enumerate(log) if isinstance(e, TodoLoop) and e.asks_goal), 0)
    chat = "".join(_written(e, shown=True) for e in log[asked:])
    assert not asked or "goal:" not in chat.lower()
    return ["".join(_written(e) for e in log if _of(e) == one) for one in ids]


def _of(event: DaemonEvent) -> str | None:
    return getattr(event, "response_id", None)


def _said(session: Session) -> str:
    return content_as_text(session.conversation[-1].content)


# ── The answer goes, with the question ───────────────────────────────────


@pytest.mark.parametrize("answer", ["Goal: met", "**Goal: met.**\n", "goal: met"])
async def test_the_answer_and_the_question_leave_the_chat(tmp_path: Path, answer: str) -> None:
    script = [_write(), _say(REPORT), _say(answer), _say("Tuesday.")]
    session, mock = await _run(tmp_path, script, "Make the title red.")
    ended = await _done(session)
    assert ended.outcome == "unchecked" and ended.needs == []
    assert _withdrawn(session) == [answer]
    assert _said(session) == REPORT
    assert _asked(session, COMPARED) == 0

    await session.add_user_message("What day is it?")
    await _done(session, 2)
    sent = [content_as_text(m.content) for m in _brain(mock)[3].messages]
    assert REPORT in sent
    assert not any("Goal: met" in text for text in sent)


async def test_the_answer_after_a_round_of_checks_goes_too(tmp_path: Path) -> None:
    """The round's calls stay, so the question does; the report is still the last word."""
    steps = [_list(("Red title", "in_progress")), _write(), CHECK, _list(("Red title", "done"))]
    script = [*steps, _say(REPORT), CHECK, _say("Goal: met")]
    session, _ = await _run(tmp_path, script)
    ended = await _done(session)
    assert ended.outcome == "checked"
    assert _kinds(session) == ["review_started", "review_clean"]
    assert _withdrawn(session) == ["Goal: met"]
    assert _asked(session, "Review round 1") == 1
    assert last_assistant_text(session.conversation) == REPORT


async def test_the_answer_goes_also_when_the_turn_goes_on(tmp_path: Path) -> None:
    """Said before the round ran a check: the app asks for one, the person sees no line."""
    steps = [_list(("Red title", "in_progress")), _write(), CHECK, _list(("Red title", "done"))]
    script = [*steps, _say(REPORT), _say("Goal: met"), CHECK, _say("Goal: met")]
    session, _ = await _run(tmp_path, script)
    assert (await _done(session)).outcome == "checked"
    assert _withdrawn(session) == ["Goal: met"] * 2
    assert _asked(session, "This review round ran no checks") == 1


async def test_it_goes_before_anything_else_is_said_of_the_end(tmp_path: Path) -> None:
    """A window that holds the line back shows it as soon as another event follows it."""
    session, _ = await _run(tmp_path, [_write(), _say(REPORT), _say("Goal: met")])
    await _done(session)
    log = session.event_log.all_events
    gone = next(n for n, e in enumerate(log) if isinstance(e, AssistantRetract))
    line = max(n for n, e in enumerate(log[:gone]) if _written(e))
    between = {e.type for e in log[line + 1 : gone]}
    assert not between & {"goal_check", "todo_loop", "task_list", "turn_complete"}


# ── The line counts only when it was asked for ───────────────────────────

SALES = "## Week 51\n\nGoal: not met, we sold 40 of 50 lamps\n\n- Monday: 6\n- Tuesday: 9"
STEPS_TODAY = "Steps today: 6,200\n\nGoal: not met (10,000 steps)"


@pytest.mark.parametrize("report", [STEPS_TODAY, SALES], ids=["the last line", "in the middle"])
@pytest.mark.parametrize("work", [False, True], ids=["an answer", "a job"])
async def test_a_reports_own_goal_line_is_its_own(tmp_path: Path, report: str, work: bool) -> None:
    """Nobody had asked for the line, so it says nothing to the app and stays whole."""
    script = [*([_write()] if work else []), _say(report), _say("Goal: met")]
    session, mock = await _run(tmp_path, script, "How did it go?")
    ended = await _done(session)
    assert ended.outcome == ("unchecked" if work else None) and ended.needs == []
    assert session.task_list == []
    assert len(_brain(mock)) == (3 if work else 1)
    assert _said(session) == report
    assert last_assistant_text(session.conversation) == report


# ── A reply that says nothing new ────────────────────────────────────────


@pytest.mark.parametrize("again", [REPORT, f"**{REPORT}**\n"])
async def test_a_reply_that_repeats_the_one_before_it_is_no_answer(
    tmp_path: Path, again: str
) -> None:
    script = [_write(), *[_say(REPORT)], *[_say(again)] * 4]
    session, mock = await _run(tmp_path, script, "Make the title red.")
    ended = await _done(session)
    # Asked, asked again, and named as an end that is not clear.
    assert len(_brain(mock)) == 4
    assert [need.kind for need in ended.needs] == ["unclear"]
    assert _withdrawn(session, "nothing_new") == [again] * 2
    assert _said(session) == REPORT


async def test_a_repeat_with_the_line_below_it_is_that_line(tmp_path: Path) -> None:
    script = [_write(), _say(REPORT), _say(f"{REPORT}\n\nGoal: met")]
    session, mock = await _run(tmp_path, script, "Make the title red.")
    ended = await _done(session)
    assert (ended.outcome, ended.needs, len(_brain(mock))) == ("unchecked", [], 3)
    assert _withdrawn(session, "nothing_new") == [f"{REPORT}\n\nGoal: met"]
    assert _said(session) == REPORT


@pytest.mark.parametrize(
    ("line", "outcome", "needs"),
    [
        ("Goal: met", "unchecked", []),
        ("Goal: met. Done.", "unchecked", []),
        ("Goal: needs the user, the login", "needs_you", ["blocked"]),
    ],
)
async def test_a_repeat_is_read_when_the_app_had_asked_for_its_line(
    tmp_path: Path, line: str, outcome: str, needs: list[str]
) -> None:
    """The first reply had the line before anybody asked for it, so it did not count. Asked,
    the agent says the same again: that is its answer."""
    reply = f"{REPORT}\n\n{line}"
    session, _ = await _run(tmp_path, [_write(), *[_say(reply)] * 4], "Make the title red.")
    ended = await _done(session)
    assert (ended.outcome, [need.kind for need in ended.needs]) == (outcome, needs)
    assert reply in _withdrawn(session, "nothing_new")
    assert _said(session) == reply


ECHO = "Your reply before this note stands, and the user has it already."


@pytest.mark.parametrize(
    ("echo", "met"),
    [
        (ECHO, False),
        (ECHO.lower(), False),
        (ECHO.removesuffix("."), False),
        (f"{ECHO}\n\nGoal: met", True),
    ],
    ids=["alone", "lower case", "no full stop", "with the line"],
)
async def test_the_apps_own_words_are_no_reply(tmp_path: Path, echo: str, met: bool) -> None:
    """The person never reads a sentence of the note, and the line below it is read."""
    script = [_write(), _say(REPORT), _say(echo), *[_say("Goal: met")] * 2]
    session, mock = await _run(tmp_path, script, "Make the title red.")
    ended = await _done(session)
    assert (ended.outcome, ended.needs) == ("unchecked", [])
    assert len(_brain(mock)) == (3 if met else 4)
    assert _withdrawn(session, "nothing_new") == [echo]
    assert last_assistant_text(session.conversation) == REPORT


# ── What stays ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "answer",
    [
        "I also corrected the link in the footer.\n\nGoal: met",
        "Goal: met, but the photo is a placeholder",
        "Goal: needs the user, the login",
    ],
)
async def test_an_answer_with_more_to_say_stays(tmp_path: Path, answer: str) -> None:
    script = [_write(), _say(REPORT), *[_say(answer)] * 3]
    session, _ = await _run(tmp_path, script)
    await _done(session)
    assert _withdrawn(session) == []
    assert _said(session) == answer


# ── "Goal: needs the user" once ──────────────────────────────────────────

NEEDS = "Goal: needs the user, the login"


def _read(session: Session) -> list[str]:
    """The replies that still stand, one after another, with what they say to the app."""
    log = session.event_log.all_events
    gone = {e.response_id for e in log if isinstance(e, AssistantRetract)}
    said: dict[str | None, dict[str, str]] = {}
    for e in log:
        if (text := _written(e)) and _of(e) not in gone:
            sides = said.setdefault(_of(e), {})
            sides[e.type] = sides.get(e.type, "") + text
    return ["\n\n".join(sides.values()) for sides in said.values()]


@pytest.mark.parametrize(
    ("again", "need"),
    [
        (NEEDS, "the login"),
        (f"**{NEEDS}**", "the login"),
        (f"{NEEDS} \u2014 only you have it", "the login \u2014 only you have it"),
        ("Goal: needs the user, a password for the shop", "a password for the shop"),
    ],
    ids=["the same", "in bold", "with the reason", "in other words"],
)
@pytest.mark.parametrize("report", [False, True], ids=["alone", "below a report"])
async def test_the_need_said_again_goes(
    tmp_path: Path, again: str, need: str, report: bool
) -> None:
    """The app had asked whether the request is not its go-ahead: the line answers that. What
    it says now stands under the comparison and in the ending, and the model keeps it."""
    first = f"I need the password for it.\n\n{NEEDS}" if report else NEEDS
    script = [_write(), _say(REPORT), _say(first), *[_say(again)] * 2]
    session, mock = await _run(tmp_path, script, "Make the title red and put it online.")
    ended = await _done(session)
    assert len(_brain(mock)) == 4
    assert _withdrawn(session, "nothing_new") == [again]
    assert _read(session) == [REPORT, first]
    assert [(n.kind, n.text) for n in ended.needs] == [("blocked", need)]
    told = [e for e in session.event_log.all_events if isinstance(e, GoalCheck)]
    assert [(e.answer, e.reason) for e in told] == [("needs_user", need)]
    assert _said(session) == again


async def test_the_need_with_more_to_say_stays(tmp_path: Path) -> None:
    more = f"I tried it again: the site asks for a password.\n\n{NEEDS}"
    script = [_write(), _say(REPORT), _say(NEEDS), _say(more)]
    session, _ = await _run(tmp_path, script, "Make the title red and put it online.")
    ended = await _done(session)
    assert _read(session) == [REPORT, NEEDS, more]
    assert ended.outcome == "needs_you"


async def test_the_need_after_more_work_goes_when_it_is_the_same(tmp_path: Path) -> None:
    """It looked again and is where it was."""
    script = [_write(), _say(REPORT), _say(NEEDS), CHECK, *[_say(NEEDS)] * 2]
    session, _ = await _run(tmp_path, script, "Make the title red and put it online.")
    ended = await _done(session)
    assert _read(session) == [REPORT, NEEDS]
    assert ended.outcome == "needs_you"


@pytest.mark.parametrize("report", ["", None], ids=["an empty reply", "no reply"])
async def test_the_only_reply_of_a_turn_stays(tmp_path: Path, report: str | None) -> None:
    before = [] if report is None else [_say(report)]
    script = [_write(), *before, *[_say("Goal: met")] * 3]
    session, _ = await _run(tmp_path, script)
    await _done(session)
    assert not [e for e in session.event_log.all_events if isinstance(e, AssistantRetract)][1:]
    assert _said(session) == "Goal: met"


def test_a_restart_knows_that_a_reply_stands_before_it(tmp_path: Path) -> None:
    session = Session(str(tmp_path))
    loop = TurnTodoLoop(session, message="Make the title red.")
    loop.reply_before = REPORT
    assert TurnTodoLoop(session, place=loop.place()).reply_before == REPORT


def test_the_last_words_are_not_the_line_for_the_app() -> None:
    """What a stop hook and the done-check read as the agent's last reply."""
    said = [ChatMessage(role="assistant", content=text) for text in (REPORT, "Goal: met")]
    assert last_assistant_text(said) == REPORT
    assert last_assistant_text(said[1:]) == "Goal: met"


@pytest.mark.parametrize(
    ("reply", "alone"),
    [
        ("Goal: met", True),
        ("> **Goal:** met.", True),
        ("Goal: met, nothing is missing", True),
        ("The goal is met.", True),
        ("Goal: met?", False),
        ("Goal: met, except the footer", False),
        ("Done.\nGoal: met", False),
        ("", False),
    ],
)
def test_only_the_line_itself_is_that_answer(reply: str, alone: bool) -> None:
    assert only_met(reply) is alone


# ── What the questions ask for ───────────────────────────────────────────

PLANNED = "1. Write the page.\n2. Test it."
BLOCKED = TaskListItem(content="Deploy", status="blocked", note="needs a login")
FOR_THEM = (
    "\nGoal: needs the user, <one sentence to the user, in their language: the question they "
    "answer, or what they do>\n"
    "Goal: waiting, <one sentence to the user: for what that comes without them, and until when>"
)
FORMS = (
    "\nGoal: met\nGoal: not met, <what the user does not have yet, in one plain sentence>"
    f"{FOR_THEM}"
)
#: Every note that asks for a line, with what stands at its end: that line, and only that.
ASKING = {
    "compare": (question(PLANNED, [BLOCKED]), FORMS),
    "round": (review_part(PLANNED, [BLOCKED], blocked=True), FORMS),
    "again": (ask_again(PLANNED), FORMS),
    "met, not done": (MET_BUT_NOT_DONE.format(what="the footer"), "\nGoal: met"),
    "met, no file": (MET_BUT_NOT_FOUND.format(what="saved in a.md", gone="a.md"), "\nGoal: met"),
    "not done": (NAMED_NOT_DONE.format(what="the footer"), "\nGoal: met"),
    "short": (MET_BUT_SHORT.format(short='- "Page": no check'), "\nGoal: met"),
    "not met": (NOT_MET.format(n=2, item="the footer") + WHEN_DONE, "\nGoal: met"),
    "not met beside an older step": (not_met_beside("the footer", [BLOCKED]), "\nGoal: met"),
    "needs the user": (
        ASK_USER_ONCE.format(what="a login"),
        FOR_THEM,
    ),
    "beside an older step": (
        ask_user_once("a login", [BLOCKED]),
        f"\nGoal: met{FOR_THEM}",
    ),
    "the app's step": (
        sent_back_text([TaskListItem(content="the footer", status="pending", by_app=True)]),
        "\nGoal: met",
    ),
    "left out": (left_out_question([(1, BLOCKED)]), "\nGoal: met"),
    "older": (older_question([BLOCKED], PLANNED, unclear="the footer"), "\nNot asked for"),
    "promise": (promise_question(), "\nNothing to do now"),
}
for name, asked in (("a step", step_question(None)), ("an item", item_question(None, ["Page"]))):
    ASKING[name] = (asked, asked[asked.index(":\n") + 1 :])
ASKING["an item's check"] = (
    item_check_question(None, ["Page"]),
    "\nYes, <the check that passed>\nNo, <what falls short>\nNot sure, <what is still to check>",
)


@pytest.mark.parametrize("name", ASKING)
def test_a_note_ends_with_the_line_it_asks_for(name: str) -> None:
    """A model sends back what follows the colon, so nothing else may stand there."""
    note, line = ASKING[name]
    assert note.endswith(line)
    head = note.removesuffix(line)
    announced = r"(?:this line|these lines|these forms|goes below it\)):$"
    assert re.search(announced, head), head[-80:]
    # Above it no other colon announces a line. "New reply:" is the line itself, in quotes.
    head = head.replace('"New reply:"', "")
    assert not re.search(r"(?:line|lines|forms)[^.\n]*:.", head)


def test_every_question_asks_for_the_line_alone_when_nothing_is_missing() -> None:
    for text in (question(""), question(PLAN), review_part(""), review_part(PLAN), ask_again("")):
        assert "that line is your whole reply" in text
        assert "the user has it already" in text


def test_no_round_asks_for_the_report_again() -> None:
    for text in (PUNCH_REVIEW, PUNCH_RUN_CHECKS, question(""), ask_again(""), review_part("")):
        assert "final reply" not in text


async def test_a_round_that_changed_something_says_so_above_the_line(tmp_path: Path) -> None:
    steps: list[Script] = [_list(("Red title", "in_progress")), _write(), CHECK]
    fixed = "I also closed the footer's tag.\n\nGoal: met"
    script = [*steps, _list(("Red title", "done")), _say(REPORT), _write(), CHECK, _say(fixed)]
    session, _ = await _run(tmp_path, [*script, CHECK, _say("Goal: met")])
    await _done(session)
    assert "If you changed something since, or your last reply was wrong" in _notes(session)[0]
    assert _withdrawn(session) == ["Goal: met"]
    assert last_assistant_text(session.conversation) == fixed
