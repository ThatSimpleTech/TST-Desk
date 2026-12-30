"""A job of one step ends once its check passed, without a review (TD-5594).

Whether the check speaks of the work as it is, is read from the files. The chats run the
real agent loop; the looks at pictures are played to the todo loop.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from tests.chat_turns import GOAL, Chat, call, listed, named, say, shell, write
from tests.shell_told import told
from tests.test_ending_table import TEST, project
from tests.test_shell_tools import _python
from tests.test_work_points import Job, Ran, _puts, _run, _write, data, posix, root
from tests.undo_chat import attach_undo
from tstd.goal_end import ANSWER_ASK
from tstd.mock import Script
from tstd.no_page import say_no_page
from tstd.protocol import AssistantDelta, AssistantReasoning, TaskListItem, TurnCard, UserTurn
from tstd.todo_loop import TurnTodoLoop
from tstd.todo_notes import NOTE_PREFIX, PUNCH_LIST_ASK
from tstd.turn_card import NO_REPLY
from tstd.undo_store import close_all

__all__ = ["data", "project", "root", "told"]
#: The goal gate and the questions about a step run, as they do for a person.
pytestmark = pytest.mark.goal_gate

STEP = "Fix the total"
MET = say("The total is right now.\n\nGoal: met")
DONE = listed((STEP, "done"))
BARE = say("Goal: met")


@pytest.fixture
async def chat(project: Path) -> AsyncIterator[Chat]:
    chat = Chat(project)
    attach_undo(chat.session, project.parent / "data")
    yield chat
    await chat.close()
    close_all(project.parent / "data")


def _begin(*steps: str) -> Script:
    first, *more = steps or (STEP,)
    return listed((first, "in_progress"), *((s, "pending") for s in more), goal=GOAL)


def _reviews(chat: Chat) -> int:
    return chat.kinds().count("review_started")


# ── No review ────────────────────────────────────────────────────────────


@posix
async def test_a_job_of_one_step_ends_after_its_check(chat: Chat) -> None:
    ended = await chat.send("Fix the total.", _begin(), write(), shell(TEST), DONE, MET)
    assert (ended.outcome, named(ended)) == ("checked", [])
    assert chat.kinds() == ["goal_set", "compared"]
    # The tick asks for the comparison with the goal, and not about the step.
    assert len(chat.mock.calls) == 5
    assert "You marked" not in chat.said()


@posix
@pytest.mark.parametrize("before", [[], [say("I will run the tests now.")]], ids=["", "promised"])
async def test_the_closing_words_are_the_report(chat: Chat, before: list[Script]) -> None:
    """No reply stands when the tick asks, so the person reads what comes with the goal line,
    also when it tells of the check, and the line itself is for the app (TD-5607)."""
    closing = say("The total is right now, and the tests pass.\n\nGoal: met")
    ended = await chat.send(
        "Fix the total.", _begin(), write(), *before, shell(TEST), DONE, closing
    )
    assert (ended.outcome, _reviews(chat)) == ("checked", 0)
    told = [e.delta for e in chat.session.event_log.all_events if isinstance(e, AssistantDelta)]
    shown = "".join(told).removeprefix("I will run the tests now.")
    assert shown.strip() == "The total is right now, and the tests pass."
    asks = [note for note in chat.said().split(NOTE_PREFIX) if "Before you end, compare" in note]
    assert ["The user has had no reply yet." in note for note in asks] == [not before]


REPORT = "The total is right now: 119 euros."
STEP_TALK = "Step 1 of 1 is done and the goal is reached, so nothing is missing."


@posix
@pytest.mark.parametrize("beside", [True, False], ids=["beside the tick", "in the last reply"])
async def test_no_talk_of_steps_and_goal_stands_in_the_chat(chat: Chat, beside: bool) -> None:
    """The person has read the report beside the tick, or reads it with the answer to the app's
    question. How far the work is, is for the app either way (TD-5612)."""
    said = [replace(DONE, narration=REPORT), say(f"{STEP_TALK}\n\nGoal: met")]
    if not beside:
        said = [DONE, say(f"{REPORT}\n\n{STEP_TALK}\n\nGoal: met")]
    ended = await chat.send("Fix the total.", _begin(), write(), shell(TEST), *said)
    assert (ended.outcome, chat.kinds()) == ("checked", ["goal_set", "compared"])
    log = chat.session.event_log.all_events
    assert "".join(e.delta for e in log if isinstance(e, AssistantDelta)).strip() == REPORT
    thought = "".join(e.delta for e in log if isinstance(e, AssistantReasoning) and e.for_app)
    assert STEP_TALK in thought


@posix
async def test_a_tick_without_a_check_is_asked_for_one_first(chat: Chat) -> None:
    looks = replace(shell(TEST), narration="Not sure: they have not run yet.")
    ended = await chat.send("Fix the total.", _begin(), write(), DONE, looks, DONE, MET)
    assert ended.outcome == "checked"
    assert _reviews(chat) == 0


@posix
async def test_a_job_that_only_runs_the_tests_is_one(chat: Chat) -> None:
    ended = await chat.send("Do the tests pass?", _begin(), shell(TEST), DONE, MET)
    assert ended.outcome == "checked"
    assert _reviews(chat) == 0


@posix
async def test_a_step_with_new_words_is_the_same_step(chat: Chat) -> None:
    last = listed(("Fix the total.", "done"))
    ended = await chat.send("Fix the total.", _begin(), write(), shell(TEST), last, MET)
    assert ended.outcome == "checked"
    assert _reviews(chat) == 0


@posix
@pytest.mark.parametrize("numbered", [False, True], ids=["a whole list", "by its number"])
async def test_the_same_step_for_a_new_message_is_a_job_of_its_own(
    chat: Chat, numbered: bool
) -> None:
    await chat.send("Fix the total.", _begin(), write(), shell(TEST), DONE, MET)
    begin, done = _begin(), DONE
    if numbered:
        begin = call("task_list", goal=GOAL, tasks=[{"n": 1, "status": "in_progress"}])
        done = call("task_list", tasks=[{"n": 1, "status": "done"}])
    ended = await chat.send("Fix it again.", begin, write("y"), shell(TEST), done, MET)
    assert ended.outcome == "checked"
    assert (_reviews(chat), chat.steps()) == (0, [(STEP, "done")])


@posix
async def test_a_restart_in_between_changes_nothing(chat: Chat) -> None:
    """Where the turn stands goes into the chat's row, the looks with it."""
    seen: list[dict[str, Any]] = []
    await chat.send("Fix the total.", _begin(), write(), shell(TEST), DONE, MET)
    loop = chat.session.todo_loop
    assert loop is not None
    seen.append(loop.place())
    again = TurnTodoLoop(chat.session, message="Fix the total.", place=seen[0])
    assert await again._is_small()
    old = {name: value for name, value in seen[0].items() if name not in ("looks", "had_steps")}
    before = TurnTodoLoop(chat.session, message="Fix the total.", place=old)
    assert not await before._is_small()  # an older version kept no look: a review comes


# ── A review as before ───────────────────────────────────────────────────


REVIEWED: dict[str, list[Script]] = {
    "two steps": [
        _begin(STEP, "Test it"),
        write(),
        shell(TEST),
        listed((STEP, "done"), ("Test it", "done")),
    ],
    "two steps that became one": [
        _begin(STEP, "Test it"),
        write(),
        shell(TEST),
        listed((STEP, "done"), ("Test it", "dropped", "One step does it")),
        listed((STEP, "done")),
    ],
    "the script that made the change is its only check": [
        _begin(),
        shell(_python("import fix")),
        DONE,
    ],
    "what it did is nowhere to be seen": [_begin(), shell(_python("print('sent')")), DONE],
}


@posix
@pytest.mark.parametrize("script", REVIEWED.values(), ids=REVIEWED)
async def test_other_jobs_are_reviewed_as_before(
    chat: Chat, project: Path, script: list[Script]
) -> None:
    (project / "fix.py").write_text("open('notes.py', 'w').write('z')", encoding="utf-8")
    round_ = [say("Yes: the tests.\n\nIt is done."), shell(TEST), MET]
    ended = await chat.send("Fix the total.", *script, *round_)
    assert _reviews(chat) == 1
    assert ended.outcome == "checked"


@posix
async def test_a_failed_check_is_worked_on_as_before(chat: Chat, project: Path) -> None:
    (project / "test.code").write_text("1", encoding="utf-8")
    ended = await chat.send("Fix the total.", _begin(), write(), shell(TEST), DONE, MET)
    assert ended.outcome != "checked"
    assert ("check", TEST) in named(ended)


@posix
async def test_not_met_goes_on_the_list_and_the_review_follows(chat: Chat) -> None:
    ended = await chat.send(
        "Fix the total.",
        *(_begin(), write(), shell(TEST), DONE),
        say("Goal: not met: the tax"),
        *(write("tax"), shell(TEST)),
        say("The tax is in.\n\nGoal: met"),
        *(shell(TEST), MET),
    )
    assert "the tax" in [name for name, _ in chat.steps()]
    assert _reviews(chat) == 1
    assert ended.outcome == "checked"


@posix
async def test_going_on_with_old_work_is_reviewed(chat: Chat) -> None:
    chat.session.task_list = [TaskListItem(content=STEP, status="pending")]
    script = [listed((STEP, "in_progress"), goal=GOAL), write(), shell(TEST), DONE]
    await chat.send("Continue.", *script, say("Done."), shell(TEST), MET)
    assert _reviews(chat) == 1


@posix
async def test_without_a_look_at_the_files_it_is_reviewed(project: Path) -> None:
    chat = Chat(project)
    script = [_begin(), write(), shell(TEST), DONE, say("Yes: the tests."), shell(TEST), MET]
    ended = await chat.send("Fix the total.", *script)
    await chat.close()
    assert _reviews(chat) == 1
    assert ended.outcome == "checked"


@posix
@pytest.mark.parametrize("mode", ["end_check", "remind", "off"])
async def test_the_other_settings_stay_as_they_were(project: Path, mode: Any) -> None:
    chat = Chat(project, mode=mode)
    attach_undo(chat.session, project.parent / "data")
    await chat.send("Fix the total.", _begin(), write(), shell(TEST), DONE, MET)
    await chat.close()
    close_all(project.parent / "data")
    assert "compared" not in chat.kinds()


# ── What the check saw, and the look ───────────────────────────────────────────────


def _picture(name: str = "browser_screenshot", **arguments: Any) -> Ran:
    return Ran(name, arguments, picture=b"\x89PNG")


async def _small(job: Job, *replies: Ran) -> bool:
    """Whether a job of one step ends without a review after these replies."""
    job.loop.listed = True
    job.loop._had_steps = {STEP}
    job.session.task_list = [TaskListItem(content=STEP, status="done")]
    for one in replies:
        await job.reply(one)
    return await job.loop._is_small()


@pytest.fixture
async def job(root: Path, data: Path) -> AsyncIterator[Job]:
    yield Job(root, data)
    close_all(data)


PAGE = _write("index.html", "<h1>Tower</h1>")
TESTS = _run("npm test")


@pytest.mark.parametrize(
    ("replies", "small"),
    [
        ([_write("scene.js", "roof(2)"), TESTS], True),
        ([TESTS, _write("scene.js", "roof(2)")], False),
        ([_write("scene.js", "roof(2)"), TESTS, _write("scene.js", "roof(3)")], False),
        ([_write("scene.js", "x"), TESTS, _run("python fix.py", _puts("scene.js", "y"))], False),
        # What the check wrote itself is not checked, until one finds nothing new.
        ([_run("python fix.py && npm test", _puts("scene.js", "y"))], False),
        ([_run("python fix.py && npm test", _puts("scene.js", "y")), TESTS], True),
        ([PAGE, TESTS], False),
        ([PAGE, TESTS, _picture()], True),
        ([PAGE, _picture(), TESTS], True),
        ([_picture(), PAGE, TESTS], False),
        ([PAGE, _picture(), _write("style.css", "h1 {}"), TESTS], False),
        # The picture is of the page before a script drew it anew.
        ([PAGE, _picture(), _run("python draw.py", _puts("index.html", "x")), TESTS], False),
        # A script made the page, and no call says so.
        ([_run("python draw.py", _puts("index.html", "x")), TESTS], False),
        ([_run("python draw.py", _puts("index.html", "x")), TESTS, _picture()], True),
        ([_run("python calc.py", _puts("sums.csv", "1,2")), TESTS], True),
    ],
)
async def test_the_work_is_as_its_check_and_the_last_look_saw_it(
    job: Job, replies: list[Ran], small: bool
) -> None:
    assert await _small(job, *replies) is small


@pytest.mark.parametrize(
    ("reply", "small"),
    [
        ([_write("scene.js", "x"), TESTS], True),
        ([TESTS, _write("scene.js", "x")], False),
        ([_run("sed -i s/roof/x/ scene.js && npm test", _puts("scene.js", "x"))], True),
        # The script beside the edit counts as a check, and it wrote a file of its own.
        ([_write("scene.js", "x"), _run("python fix.py", _puts("other.js", "y"))], False),
        ([_write("scene.js", "x"), _run("python look.py")], False),
        ([PAGE, TESTS, _picture()], True),
        ([PAGE, _run("python draw.py", _puts("index.html", "x")), _picture()], False),
    ],
)
async def test_the_same_for_the_calls_of_one_reply(job: Job, reply: list[Ran], small: bool) -> None:
    job.loop.listed = True
    job.loop._had_steps = {STEP}
    job.session.task_list = [TaskListItem(content=STEP, status="done")]
    await job.reply(*reply)
    assert await job.loop._is_small() is small


async def test_a_picture_of_an_error_page_is_no_look(job: Job) -> None:
    shown = say_no_page("The server answered 404.", '{"url": "http://127.0.0.1:8000/"}')
    assert not await _small(job, PAGE, TESTS, _picture()._replace(output=shown))
    assert await _small(job, _picture())


def _aged(root: Path, name: str, seconds: float) -> None:
    then = (root / name).stat().st_mtime + seconds
    os.utime(root / name, (then, then))


async def test_a_picture_file_from_before_the_change_is_no_look(job: Job, root: Path) -> None:
    (root / "shot.png").write_bytes(b"\x89PNG")
    _aged(root, "shot.png", -60)
    old = _picture("fs_read", path="shot.png")
    assert not await _small(job, PAGE, TESTS, old)

    def shoot(folder: Path) -> None:
        (folder / "shot.png").write_bytes(b"\x89PNG new")

    assert not await _small(job, _run("chrome --screenshot=shot.png index.html", shoot))
    assert await _small(job, TESTS, old)


async def test_a_document_is_looked_at_by_reading_it(job: Job) -> None:
    report = _run("python report.py", _puts("report.docx", "PK"))
    read: Callable[[str], Ran] = lambda path: Ran("fs_read", {"path": path})  # noqa: E731
    assert not await _small(job, report, TESTS, read("scene.js"))
    assert await _small(job, read("report.docx"))


async def test_a_file_the_person_changed_since_the_check_is_not_checked(
    job: Job, root: Path
) -> None:
    assert await _small(job, _write("scene.js", "roof(2)"), TESTS)
    (root / "scene.js").write_text("mine()", encoding="utf-8")
    assert not await _small(job)


# ── A list only for a change ─────────────────────────────────────────────


async def test_a_question_that_changes_nothing_gets_no_list(chat: Chat, project: Path) -> None:
    (project / "notes.py").write_text("total = 3\n" * 20, encoding="utf-8")
    reads = [call("fs_read", path="notes.py", offset=n) for n in range(1, 11)]
    ended = await chat.send("What is the total?", *reads, say("It is 3."), MET)
    assert "list_asked" not in chat.kinds()
    assert ended.needs == []


@posix
async def test_a_change_asks_for_the_list_once(chat: Chat) -> None:
    """The app wrote the goal, and there is no list yet."""
    replies = [write("a"), write("b"), write("c"), write("d")]
    await chat.send("Fix the total.", *replies, MET, MET, MET)
    asked = [e for e in chat.kinds() if e == "list_asked"]
    assert len(asked) <= 1


def test_what_one_check_proves_is_one_step() -> None:
    from tstd.goal_steps import PUNCH_NO_GOAL
    from tstd.tools.task_list import PUNCH_LIST_DESCRIPTIONS

    for text in (PUNCH_LIST_ASK, PUNCH_NO_GOAL, *PUNCH_LIST_DESCRIPTIONS.values()):
        assert "What one check proves is one step." in text


def test_the_list_tool_promises_a_job_of_one_step_no_rounds() -> None:
    from tstd.tools.task_list import task_list_description

    told = task_list_description("enforce", "punch_list")
    assert "a list of one item whose check passed only that once" in told
    assert "others in review rounds until one finds nothing" in told


@posix
@pytest.mark.parametrize("before", [[], ["I will look at the plan first."]], ids=["", "a start"])
@pytest.mark.parametrize("answers", [True, False], ids=["it answers", "it never does"])
async def test_a_job_does_not_end_without_an_answer(
    chat: Chat, before: list[str], answers: bool
) -> None:
    """The app asks for the answer alone, once. The card says it when none comes (TD-5612)."""
    begin = replace(_begin(), narration="".join(before))
    said = [say(REPORT)] if answers else []
    ended = await chat.send("Fix the total.", begin, write(), shell(TEST), DONE, BARE, *said)
    assert (ended.outcome, chat.said().count(ANSWER_ASK)) == ("checked", 1)
    assert ended.card == TurnCard(state="done", line=None if answers else NO_REPLY)
    log = chat.session.event_log.all_events
    shown = "".join(e.delta for e in log if isinstance(e, AssistantDelta))
    assert shown.replace("".join(before), "").strip() == (REPORT if answers else "")


@posix
@pytest.mark.parametrize("reply", ["", "Goal: met", "All steps are done.", "I will write it now."])
async def test_an_answer_that_never_comes_ends_the_job_all_the_same(chat: Chat, reply: str) -> None:
    script = [_begin(), write(), shell(TEST), DONE, BARE, *[say(reply) for _ in range(3)]]
    ended = await chat.send("Fix the total.", *script)
    assert (ended.outcome, ended.failed) == ("checked", False)
    assert ended.card == TurnCard(state="done", line=NO_REPLY)
    assert chat.said().count(ANSWER_ASK) <= 1


@posix
async def test_the_log_says_how_big_a_job_of_one_step_was(
    chat: Chat, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level("INFO"):
        await chat.send("Fix the total.", _begin(), write(), shell(TEST), DONE, MET)
    said = [r for r in caplog.records if "ends without a review" in r.message]
    assert [r.extra_fields["files"] for r in said] == [1]  # type: ignore[attr-defined]
    assert any(isinstance(e, UserTurn) for e in chat.session.event_log.all_events)
