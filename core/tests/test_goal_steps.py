"""The goal comes first, and each changing step is compared with it (TD-5466).

Loop tests run the real agent loop against the scripted mock provider in a
git workspace, so the checkpoints an undo restores from are real.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

from tests.test_checkpoint import _git, make_repo
from tests.test_dispatch import make_config, start_loop, wait_for_turn
from tests.test_shell_tools import _python, make_shell_dispatcher
from tests.undo_chat import attach_undo
from tstd.config import GoalCheckMode, LoopConfig, LoopEnforcement, LoopReview
from tstd.goal_steps import (
    CHECK_FIRST,
    GATE_CODE,
    LIST_ONLY,
    MAX_ASKS,
    NO_CHECK_YET,
    NO_GOAL,
    PUNCH_NO_GOAL,
    UNDONE,
    TurnGoalSteps,
    read_answer,
    step_question,
)
from tstd.mock import MockProvider, Script
from tstd.protocol import GoalCheck, TaskList, TaskListItem, TodoLoop, TurnComplete, WorkGoal
from tstd.protocol import ToolResult as ToolResultEvent
from tstd.provider import FunctionDefinition, ToolDefinition, content_as_text
from tstd.router import TierRouter
from tstd.session import Session
from tstd.shell_jobs import ShellJob
from tstd.step_checks import SHOWED_NOTHING
from tstd.task_list import carry_text, pinned_text
from tstd.todo_loop import is_check
from tstd.todo_notes import NOT_TWICE
from tstd.tools.dispatch import ToolDispatcher
from tstd.tools.results import ToolResult
from tstd.worker_jobs import STOPPED_CODE

pytestmark = pytest.mark.goal_gate

GOAL = {
    "request": "A notes file that says hello",
    "quality": "Exactly one line, no trailing spaces",
    "check": "Read the file back",
}

# ── Helpers ──────────────────────────────────────────────────────────────


def _list(*items: tuple[str, str], goal: dict[str, str] | None = GOAL, text: str = "") -> Script:
    arguments: dict[str, Any] = {
        "tasks": [{"content": c, "status": s, "check": "read it back"} for c, s in items]
    }
    if goal is not None:
        arguments["goal"] = goal
    return Script(
        kind="tool_call",
        tool_name="task_list",
        tool_arguments=json.dumps(arguments),
        narration=text,
    )


def _call(name: str, text: str = "", **arguments: Any) -> Script:
    return Script(
        kind="tool_call", tool_name=name, tool_arguments=json.dumps(arguments), narration=text
    )


def _say(text: str) -> Script:
    return Script(kind="text", content=text)


def _met(text: str, times: int) -> list[Script]:
    """Replies that say the goal is met, none of them a repeat of the one before."""
    return [_say(f"{text} Look {n}.\n\nGoal: met") for n in range(1, times + 1)]


def _write(content: str, text: str = "", path: str = "notes.txt") -> Script:
    return _call("fs_write", text, path=path, content=content)


#: A command that checks the notes file: it runs, so it is more than a read.
RUN_IT = _python("print(open('notes.txt').read())")


def _checks(session: Session) -> list[GoalCheck]:
    return [e for e in session.event_log.all_events if isinstance(e, GoalCheck)]


def _results(session: Session) -> list[ToolResultEvent]:
    return [e for e in session.event_log.all_events if isinstance(e, ToolResultEvent)]


def _notes(session: Session) -> list[str]:
    """Every note the loop gave the model: on a tool result, or as a user message."""
    found: list[str] = []
    for m in session.conversation:
        if m.role == "tool" or (m.role == "user" and m.check):
            found += [
                part
                for part in content_as_text(m.content).split("\n\n")
                if part.startswith("[TST Desk]")
            ]
    return found


async def _run(
    workspace: Path,
    brain: list[Script],
    message: str = "Write notes.txt saying hello.",
    mode: LoopEnforcement = "enforce",
    goal_check: GoalCheckMode = "per_change",
    review: LoopReview = "basic",
    dispatcher: ToolDispatcher | None = None,
    scheduled: bool = False,
) -> tuple[Session, MockProvider]:
    session = Session(str(workspace))
    session.scheduled_run = scheduled
    attach_undo(session, workspace.parent / "undo-data")  # a step goes back from there (TD-5585)
    dispatcher = dispatcher or make_shell_dispatcher(workspace)
    mock = MockProvider(sequences={"test-brain": brain})
    loop = LoopConfig(enforcement=mode, goal_check=goal_check, review=review)
    config = make_config().model_copy(update={"loop": loop})
    await start_loop(
        session, TierRouter(lead_turns=80), mock, config, dispatcher.registry, dispatcher
    )
    await session.add_user_message(message)
    return session, mock


def _outcome(session: Session) -> str | None:
    return [e for e in session.event_log.all_events if isinstance(e, TurnComplete)][-1].outcome


#: The end of a turn whose one item is done: the item question is answered,
#: the review round reads the file, and the round adds nothing.
FINISH = [
    _list(("Write the notes", "done")),
    _say("Yes: I read it back and it is one line."),
    _call("fs_read", path="notes.txt"),
    _say("Checked: notes.txt is one line saying hello."),
]


# ── The goal comes first ─────────────────────────────────────────────────


async def test_a_change_with_no_goal_comes_back_unrun(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    session, _ = await _run(
        repo,
        [
            _write("hello\n"),
            _list(("Write the notes", "in_progress")),
            _write("hello\n"),
            _say("Closer: I read it back and it says hello."),
            *FINISH,
        ],
    )
    await wait_for_turn(session, 1, 6.0)

    first = _results(session)[0]
    assert first.status == "error" and first.error_code == GATE_CODE
    assert first.output == NO_GOAL
    assert "goal" in NO_GOAL and "request" in NO_GOAL and "quality" in NO_GOAL
    # It ran once the goal was written.
    assert (repo / "notes.txt").read_text() == "hello\n"
    assert session.work_goal == WorkGoal(**GOAL)


def _goalless_end(session: Session) -> TurnComplete:
    ended = [e for e in session.event_log.all_events if isinstance(e, TurnComplete)]
    assert [(e.outcome, e.failed) for e in ended] == [("needs_you", False)]
    assert [need.kind for need in ended[0].needs] == ["goal"]
    return ended[0]


@pytest.mark.parametrize("tool", ["file", "shell"])
@pytest.mark.parametrize("scheduled", [False, True], ids=["chat", "scheduled"])
async def test_a_model_that_never_writes_a_goal_ends_as_needs_you(
    tmp_path: Path, tool: str, scheduled: bool
) -> None:
    """TD-5524: "continue" is all anyone said, so not even the app has a goal to write."""
    edits = [
        _write(f"v{n}\n") if tool == "file" else _call("shell", command=f"echo v{n} > notes.txt")
        for n in range(60)
    ]
    script = [*edits, _say("Written.")]
    session, mock = await _run(tmp_path, script, "continue", scheduled=scheduled)
    await wait_for_turn(session, 1, 6.0)
    # Told twice; the reply that could only write the goal ends the turn.
    assert len(mock.calls) == 3
    need = _goalless_end(session).needs[0]
    kind, left = ("changes", "were not made") if tool == "file" else ("commands", "did not run")
    why = "The agent wrote no goal, and no message says what to do"
    assert need.text == f"{why}, so its {kind} {left}"
    assert need.reason == f"3 {kind} were sent back"
    assert not (tmp_path / "notes.txt").exists()


@pytest.mark.parametrize("refusals", [1, 3])
async def test_an_answer_after_a_few_refusals_ends_as_any_other(
    tmp_path: Path, refusals: int
) -> None:
    """A question is still no job, with the goal the app wrote for it (TD-5524)."""
    tries = [_call("shell", command="curl -s localhost/health")] * refusals
    session, _ = await _run(tmp_path, [*tries, *[_say("The server is up.")] * 3])
    await wait_for_turn(session, 1, 6.0)
    ended = [e for e in session.event_log.all_events if isinstance(e, TurnComplete)]
    assert [(e.outcome, e.needs) for e in ended] == [(None, [])]


async def test_a_question_answered_by_looking_needs_no_goal(tmp_path: Path) -> None:
    """``df`` and ``uname`` change nothing, so they run and the person gets the answer."""
    looks = [_call("shell", command=c) for c in ("df -h .", "uname -a", "which sh", "id", "date")]
    session, _ = await _run(tmp_path, [*looks, *[_say("Your disk is 40% full.")] * 3])
    await wait_for_turn(session, 1, 6.0)
    assert [r.status for r in _results(session)] == ["success"] * 5
    ended = [e for e in session.event_log.all_events if isinstance(e, TurnComplete)]
    assert [(e.outcome, e.needs) for e in ended] == [(None, [])]


async def test_a_goal_after_two_refusals_goes_on_as_usual(tmp_path: Path) -> None:
    script = [
        *[_write(f"v{n}\n") for n in range(2)],
        _list(("Write the notes", "in_progress")),
        _write("hello\n"),
        _say("Closer: I read it back and it says hello."),
        *FINISH,
    ]
    session, _ = await _run(tmp_path, script)
    await wait_for_turn(session, 1, 6.0)
    assert (tmp_path / "notes.txt").read_text() == "hello\n"
    ended = [e for e in session.event_log.all_events if isinstance(e, TurnComplete)]
    assert all(need.kind != "goal" for e in ended for need in e.needs)


async def test_several_changes_in_one_reply_are_one_refusal(tmp_path: Path) -> None:
    """A model that sends five edits at once is told once, not cut off."""
    edits = [("fs_write", {"path": f"{n}.txt", "content": "x"}) for n in range(5)]
    steps = TurnGoalSteps(Session(str(tmp_path)), "turn", review="basic")
    tools = [
        ToolDefinition(function=FunctionDefinition(name=name)) for name in ("fs_write", "task_list")
    ]
    for told, offered in ((NO_GOAL, tools), (f"{NO_GOAL} {LIST_ONLY}", tools[1:])):
        for name, arguments in edits:
            assert steps.refusal(name, arguments, goal_in_batch=False) == told
        steps.before_batch()
        assert steps.offered(tools) == offered
    assert steps.sent_back.calls == 10


async def test_a_goal_written_in_the_same_batch_lets_the_change_run(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    batch = Script(
        kind="tool_call",
        tool_batch=(
            (
                "task_list",
                json.dumps(
                    {"goal": GOAL, "tasks": [{"content": "Write the notes", "status": "done"}]}
                ),
            ),
            ("fs_write", json.dumps({"path": "notes.txt", "content": "hello\n"})),
        ),
    )
    session, _ = await _run(
        repo,
        [
            batch,
            _say("Closer: it says hello."),
            _call("fs_read", path="notes.txt"),
            _say("Checked it."),
        ],
    )
    await wait_for_turn(session, 1, 6.0)

    assert all(r.error_code != GATE_CODE for r in _results(session))
    assert (repo / "notes.txt").read_text() == "hello\n"


async def test_a_goal_change_is_shown_to_the_user(tmp_path: Path) -> None:
    changed = {**GOAL, "quality": "Two lines"}
    session, _ = await _run(
        make_repo(tmp_path),
        [
            _list(("Write the notes", "pending")),
            _list(("Write the notes", "pending"), goal=None),  # left out: kept
            _list(("Write the notes", "pending"), goal=changed),
            Script(
                kind="tool_call",
                tool_name="task_list",
                tool_arguments=json.dumps(
                    {
                        "tasks": [
                            {
                                "content": "Write the notes",
                                "status": "blocked",
                                "note": "Planning only",
                            }
                        ]
                    }
                ),
            ),
            _say("Blocked."),
            _call("fs_list", path="."),
            _say("Checked."),
        ],
        message="Plan the notes file.",
    )
    await wait_for_turn(session, 1, 6.0)

    goals = [
        (e.kind, e.goal)
        for e in session.event_log.all_events
        if isinstance(e, TodoLoop) and e.kind.startswith("goal")
    ]
    assert goals == [("goal_set", WorkGoal(**GOAL)), ("goal_changed", WorkGoal(**changed))]


def test_the_goal_heads_the_pin_and_rides_through_compaction() -> None:
    goal = WorkGoal(**GOAL)
    items = [TaskListItem(content="Write the notes", status="pending")]
    pin = pinned_text(items, 0, goal)
    assert pin.splitlines()[1:4] == [
        "Goal: A notes file that says hello",
        "Top quality means: Exactly one line, no trailing spaces",
        "Checked by: Read the file back",
    ]
    assert "Goal: A notes file that says hello" in carry_text(items, goal)


# ── Each changing step is asked ──────────────────────────────────────────


async def test_reads_are_not_asked(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    session, _ = await _run(
        repo,
        [
            _list(("Read a.txt", "in_progress")),
            _call("fs_read", path="a.txt"),
            _call("shell", command="ls"),
            _list(("Read a.txt", "done"), ("Write the notes", "done")),
            *FINISH[1:],
        ],
        message="What is in a.txt?",
    )
    await wait_for_turn(session, 1, 6.0)

    assert not any("Does the work you just did" in note for note in _notes(session))
    assert [c.scope for c in _checks(session)] == ["item"]


async def test_a_step_with_no_answer_is_asked_again(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    session, _ = await _run(
        repo,
        [
            _list(("Write the notes", "in_progress")),
            _write("hello\n"),
            _write("hello again\n", "Let me change it."),  # a change, no answer: not run
            _call("fs_read", "Closer: it says hello.", path="notes.txt"),
            *FINISH,
        ],
    )
    await wait_for_turn(session, 1, 6.0)

    held = [r for r in _results(session) if r.output.startswith("Not run: answer the question")]
    assert len(held) == 1
    assert "Does the work you just did bring the project closer" in held[0].output
    assert (repo / "notes.txt").read_text() == "hello\n"
    assert (_checks(session)[0].scope, _checks(session)[0].answer) == ("step", "closer")


async def test_a_reply_that_never_answers_goes_through_as_unanswered(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    unanswered = [_write("hello\n", "Writing again.") for _ in range(MAX_ASKS + 1)]
    session, _ = await _run(
        repo,
        [
            _list(("Write the notes", "in_progress")),
            _write("hello\n"),
            *unanswered,
            _call("fs_read", "Closer: it says hello.", path="notes.txt"),
            *FINISH,
        ],
    )
    await wait_for_turn(session, 1, 6.0)

    assert _checks(session)[0].answer == "unanswered"
    refused = [r for r in _results(session) if r.error_code == GATE_CODE]
    assert len(refused) == MAX_ASKS


async def test_reads_before_an_answer_run_and_are_not_counted(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    session, mock = await _run(
        repo,
        [
            _list(("Write the notes", "in_progress")),
            _write("hello\n"),
            _call("fs_read", "Let me check it first.", path="notes.txt"),
            _call("shell", "Still checking.", command="cat notes.txt"),
            _call("fs_list", "One more look.", path="."),
            _call("fs_read", "Closer: it reads hello, one line.", path="notes.txt"),
            *FINISH,
        ],
    )
    await wait_for_turn(session, 1, 6.0)

    assert all(r.error_code != GATE_CODE for r in _results(session))
    assert _checks(session)[0].answer == "closer"
    # The open question rides at the end of each request until it is answered.
    tails = [content_as_text(call.messages[-1].content) for call in mock.calls]
    # More read-only replies than the asks allow: none of them counted.
    assert sum("Did your last change bring the project closer" in tail for tail in tails) == 4


async def test_not_closer_undoes_the_step_and_notes_what_failed(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    (repo / "notes.txt").write_text("hello\n")
    session, _ = await _run(
        repo,
        [
            _list(("Write the notes", "in_progress")),
            _write("HELLO!!\n"),
            _write("again\n", "Not closer: shouting is not the style asked for."),
            _say("Closer: it is back to hello and reads as asked."),
            *FINISH,
        ],
    )
    await wait_for_turn(session, 1, 6.0)

    check = _checks(session)[0]
    assert (check.scope, check.answer, check.kept) == ("step", "not_closer", False)
    assert check.reason == "shouting is not the style asked for."
    assert check.undone == ["notes.txt"]
    assert (repo / "notes.txt").read_text() == "hello\n"
    # The write in the same reply came back unrun: it was planned on the undone file.
    assert any(r.output == UNDONE for r in _results(session))
    assert any(note.startswith("[TST Desk] Undone: notes.txt is back") for note in _notes(session))
    # The open item's note records it; the scripted model's later list
    # replaces the list, so read the one saved at the undo.
    noted = [
        e.items[0].note
        for e in session.event_log.all_events
        if type(e).__name__ == "TaskList" and e.items and e.items[0].note
    ]
    assert noted and "Did not work: shouting is not the style asked for." in noted[0]


async def test_not_closer_keep_leaves_the_step(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    session, _ = await _run(
        repo,
        [
            _list(("Write the notes", "in_progress")),
            _write("step one\n"),
            _say("Not closer, keep: the next step builds on this file."),
            *FINISH,
        ],
    )
    await wait_for_turn(session, 1, 6.0)

    check = _checks(session)[0]
    assert (check.answer, check.kept, check.undone) == ("not_closer", True, [])
    assert (repo / "notes.txt").read_text() == "step one\n"


#: What the agent does between its edit and the next: nothing, or a look at another file.
BETWEEN = pytest.mark.parametrize(
    "between", [[], [_call("fs_read", path="guide.md")]], ids=["nothing", "another file"]
)


@BETWEEN
async def test_not_sure_runs_the_check_before_more_edits(
    tmp_path: Path, between: list[Script]
) -> None:
    repo = make_repo(tmp_path)
    (repo / "guide.md").write_text("guide\n")
    session, _ = await _run(
        repo,
        [
            _list(("Write the notes", "in_progress")),
            _write("hello\n", path="notes.py"),
            _write("hello again\n", "Not sure: I have not read it back yet.", path="notes.py"),
            *between,
            _write("hello again\n", path="notes.py"),  # not run either
            _call("shell", command=RUN_IT),
            _write("hello, world\n", "Closer: the script prints hello.", path="notes.py"),
            _say("Closer: read back, one line."),
            *FINISH,
        ],
    )
    await wait_for_turn(session, 1, 6.0)

    assert _checks(session)[0].answer == "not_sure"
    # The write that came with the answer ran (TD-5588), the one after it did not.
    held = [r.output for r in _results(session) if r.error_code == GATE_CODE]
    assert held == [CHECK_FIRST.format(check=f" ({NOT_TWICE})")]
    # After the script ran, the next write ran.
    assert (repo / "notes.py").read_text() == "hello, world\n"


async def test_an_edit_that_came_with_not_sure_belongs_to_that_step(tmp_path: Path) -> None:
    """TD-5588: it is asked about once, after the check, and not closer undoes both."""
    repo = make_repo(tmp_path)
    (repo / "notes.txt").write_text("hello\n")
    session, _ = await _run(
        repo,
        [
            _list(("Write the notes", "in_progress")),
            _write("HELLO!!\n"),
            _write("more\n", "Not sure: I have not run it yet.", path="other.txt"),
            _call("shell", command=RUN_IT),
            _say("Not closer: the script shows it shouts."),
            *FINISH,
        ],
    )
    await wait_for_turn(session, 1, 6.0)

    assert not [r for r in _results(session) if r.error_code == GATE_CODE]
    assert [c.answer for c in _checks(session)[:2]] == ["not_sure", "not_closer"]
    assert _checks(session)[1].undone == ["notes.txt", "other.txt"]
    assert (repo / "notes.txt").read_text() == "hello\n"
    assert not (repo / "other.txt").exists()
    # After the first edit, and after the check.
    assert _step_questions(session) == 2


# ── A not sure step stays open until its check ───────────────────────────

#: A check that also makes a file, as a test run can.
MAKES_A_FILE = _python("open('made.txt', 'w').write('x')")

_UNDONE_NOTES = (
    "[TST Desk] Undone: notes.txt is back as before that step. The open item's note records "
    "what did not work, so try something else."
)


def _step_questions(session: Session) -> int:
    return sum("Does the work you just did" in note for note in _notes(session))


async def test_not_closer_after_not_sure_and_its_check_undoes_the_edit(tmp_path: Path) -> None:
    """The check joins the not sure step, so not closer after it undoes the edit too."""
    repo = make_repo(tmp_path)
    (repo / "notes.txt").write_text("hello\n")
    session, _ = await _run(
        repo,
        [
            _list(("Write the notes", "in_progress")),
            _write("HELLO!!\n"),
            _call("shell", "Not sure: I have not run it yet.", command=RUN_IT),
            _say("Not closer: the script shows it shouts."),
            *FINISH,
        ],
    )
    await wait_for_turn(session, 1, 6.0)

    not_sure, not_closer = _checks(session)[:2]
    assert (not_sure.answer, not_closer.answer) == ("not_sure", "not_closer")
    assert (not_closer.undone, not_closer.undo_note) == (["notes.txt"], None)
    assert (repo / "notes.txt").read_text() == "hello\n"
    assert _UNDONE_NOTES in _notes(session)


async def test_closer_after_not_sure_keeps_both_and_closes_the_step(tmp_path: Path) -> None:
    """Closer keeps the edit and what the check made; the next change is a step of its own."""
    repo = make_repo(tmp_path)
    (repo / "notes.txt").write_text("hello\n")
    session, _ = await _run(
        repo,
        [
            _list(("Write the notes", "in_progress")),
            _write("HELLO!!\n"),
            _call("shell", "Not sure: I have not run it yet.", command=MAKES_A_FILE),
            _write("extra\n", "Closer: the script ran and made its file.", path="other.txt"),
            _say("Not closer: other.txt is not needed."),
            *FINISH,
        ],
    )
    await wait_for_turn(session, 1, 6.0)

    answers = [(c.answer, c.undone) for c in _checks(session)[:3]]
    assert answers == [("not_sure", []), ("closer", []), ("not_closer", ["other.txt"])]
    assert (repo / "notes.txt").read_text() == "HELLO!!\n"
    assert (repo / "made.txt").exists()
    assert not (repo / "other.txt").exists()


async def test_not_sure_twice_keeps_the_step_open_for_the_next_check(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    (repo / "notes.txt").write_text("hello\n")
    session, _ = await _run(
        repo,
        [
            _list(("Write the notes", "in_progress")),
            _write("HELLO!!\n"),
            _call("shell", "Not sure: I have not run it yet.", command=RUN_IT),
            _call("shell", "Not sure: the output is cut off.", command=MAKES_A_FILE),
            _say("Not closer: the script shows it shouts."),
            *FINISH,
        ],
    )
    await wait_for_turn(session, 1, 6.0)

    answers = [c.answer for c in _checks(session)[:3]]
    assert answers == ["not_sure", "not_sure", "not_closer"]
    # What the shell made goes back with it (TD-5585).
    assert _checks(session)[2].undone == ["notes.txt", "made.txt"]
    assert (repo / "notes.txt").read_text() == "hello\n"
    assert not (repo / "made.txt").exists()


def _with_screenshot(workspace: Path) -> ToolDispatcher:
    """The shell dispatcher, with a desktop screenshot: a check that changes nothing."""
    dispatcher = make_shell_dispatcher(workspace)

    async def screenshot(**_arguments: Any) -> str:
        return "The screen shows HELLO!!"

    dispatcher.register_handler("desktop_screenshot", screenshot)
    return dispatcher


async def test_a_check_that_changes_nothing_still_brings_the_question_back(
    tmp_path: Path,
) -> None:
    repo = make_repo(tmp_path)
    (repo / "notes.txt").write_text("hello\n")
    session, _ = await _run(
        repo,
        [
            _list(("Write the notes", "in_progress")),
            _write("HELLO!!\n"),
            _call("desktop_screenshot", "Not sure: I have not looked yet."),
            _say("Not closer: the screen shows it shouts."),
            *FINISH,
        ],
        dispatcher=_with_screenshot(repo),
    )
    await wait_for_turn(session, 1, 6.0)

    assert [c.answer for c in _checks(session)[:2]] == ["not_sure", "not_closer"]
    # Asked after the edit, then again after the check.
    assert _step_questions(session) == 2
    assert _checks(session)[1].undone == ["notes.txt"]
    assert (repo / "notes.txt").read_text() == "hello\n"


async def test_marking_an_item_done_is_asked_and_no_reopens_it(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    session, _ = await _run(
        repo,
        [
            _list(("Write the notes", "done")),
            _say("No: I never wrote the file."),
            _write("hello\n"),
            _say("Closer: it says hello."),
            *FINISH,
        ],
    )
    await wait_for_turn(session, 1, 6.0)

    first = _checks(session)[0]
    assert (first.scope, first.answer, first.item) == ("item", "not_closer", "Write the notes")
    reopened = next(
        e.items[0]
        for e in session.event_log.all_events
        if type(e).__name__ == "TaskList" and e.items and e.items[0].status == "in_progress"
    )
    assert reopened.note is not None and "Fell short: I never wrote the file." in reopened.note
    assert any('You marked "Write the notes" done' in note for note in _notes(session))


async def test_the_answers_are_the_turn_record(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    session, _ = await _run(
        repo,
        [
            _list(("Write the notes", "in_progress")),
            _write("hello\n"),
            _say("Closer: done."),
            *FINISH,
        ],
    )
    await wait_for_turn(session, 1, 6.0)

    assert [(c.scope, c.answer) for c in _checks(session)] == [
        ("step", "closer"),
        ("item", "closer"),
    ]
    assert _checks(session)[0].item == "Write the notes"


# ── Reading the answer ───────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("text", "scope", "expected"),
    [
        ("Closer: the tests pass now.", "step", ("closer", "the tests pass now.", False)),
        ("**Closer** — screenshot shows it", "step", ("closer", "screenshot shows it", False)),
        (
            "Answer: not closer, keep: the next step needs it",
            "step",
            ("not_closer", "the next step needs it", True),
        ),
        (
            "not closer - broke the build\nmore text",
            "step",
            ("not_closer", "broke the build", False),
        ),
        ("Not sure.", "step", ("not_sure", "", False)),
        ("\n\n- not sure: haven't run it", "step", ("not_sure", "haven't run it", False)),
        ("Yes: the check ran and passed.", "item", ("closer", "the check ran and passed.", False)),
        ("No — still misaligned", "item", ("not_closer", "still misaligned", False)),
        ("I think it is closer.", "step", None),
        ("closely watched", "step", None),
        ("Yes, it worked", "step", None),
        ("", "step", None),
        # TD-5502: the word is the answer only when a comma, colon, dash,
        # full stop or the line's end follows it.
        ("No problem, all the tests pass", "item", None),
        ("No issues: 12 passed", "item", None),
        ("**No** problem at all", "item", None),
        ("No-op for the page, the tests pass", "item", None),
        ("Yes the tests pass", "item", None),
        ("Yes and no: half of it works", "item", None),
        ("Not sure this counts as done", "item", None),
        ("Closer to done than before", "step", None),
        ("Not closer than I hoped, but it builds", "step", None),
        ("Not sure what the build says", "step", None),
        ("No, the build fails", "item", ("not_closer", "the build fails", False)),
        ("No. The build fails", "item", ("not_closer", "The build fails", False)),
        ("**Yes.** 12 passed", "item", ("closer", "12 passed", False)),
        ("**Yes:** 12 passed", "item", ("closer", "12 passed", False)),
        ("Yes - 12 passed", "item", ("closer", "12 passed", False)),
        ("yes\n12 passed", "item", ("closer", "", False)),
        (
            "**Not closer**, keep: it is half of the move",
            "step",
            ("not_closer", "it is half of the move", True),
        ),
        ("Not sure, no check yet", "step", ("not_sure", "no check yet", False)),
    ],
)
def test_reading_the_answer(text: str, scope: str, expected: tuple[str, str, bool] | None) -> None:
    assert read_answer(text, scope) == expected  # type: ignore[arg-type]


def test_the_question_names_the_goal_and_asks_for_evidence() -> None:
    question = step_question(WorkGoal(**GOAL))
    assert "Goal: A notes file that says hello" in question
    assert "If you have not checked yet, it is not sure" in question
    assert question.endswith(
        "\nCloser, <why>\nNot closer, <why>\nNot closer, keep: <why>\nNot sure, <why>"
    )


# ── loop.enforcement ─────────────────────────────────────────────────────


async def test_end_check_gates_on_the_goal_but_asks_no_step(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    session, _ = await _run(
        repo,
        [
            _write("hello\n"),
            _list(("Write the notes", "in_progress")),
            _write("hello\n"),
            _list(("Write the notes", "done")),
            _say("Done."),
            _call("fs_read", path="notes.txt"),
            _say("Checked: one line."),
        ],
        mode="end_check",
    )
    await wait_for_turn(session, 1, 6.0)

    assert _results(session)[0].output == NO_GOAL
    assert (repo / "notes.txt").read_text() == "hello\n"
    assert _checks(session) == []
    assert not any("Does the work you just did" in note for note in _notes(session))


@pytest.mark.parametrize("mode", ["remind", "off"])
async def test_remind_and_off_have_no_goal_gate(tmp_path: Path, mode: LoopEnforcement) -> None:
    repo = make_repo(tmp_path)
    session, _ = await _run(repo, [_write("hello\n"), _say("Written.")], mode=mode)
    await wait_for_turn(session, 1, 6.0)

    assert all(r.error_code != GATE_CODE for r in _results(session))
    assert (repo / "notes.txt").read_text() == "hello\n"
    assert _checks(session) == []


# ── loop.goal_check: per_item (TD-5481) ──────────────────────────────────


def _item_questions(session: Session) -> list[str]:
    return [n for n in _notes(session) if n.startswith('[TST Desk] You marked "Write the notes"')]


def _saved_items(session: Session) -> list[TaskListItem]:
    return [i for e in session.event_log.all_events if isinstance(e, TaskList) for i in e.items]


async def test_per_item_asks_once_and_takes_yes_after_a_check(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    session, _ = await _run(
        repo,
        [
            _list(("Write the notes", "in_progress")),
            _write("hello\n"),
            _write("hello there\n"),
            _call("shell", command=RUN_IT),
            _list(("Write the notes", "done")),
            _say("Yes: the script printed hello there, one line."),
            _call("fs_read", path="notes.txt"),
            _say("Checked: one line."),
        ],
        goal_check="per_item",
    )
    await wait_for_turn(session, 1, 6.0)

    # No question after the changes; one when the item was marked done.
    assert not any("Does the work you just did" in note for note in _notes(session))
    questions = _item_questions(session)
    assert len(questions) == 1
    assert "\nYes, <the check that passed>\nNo, <what falls short>\n" in questions[0]
    assert "A yes needs a check that passed after your last edit" in questions[0]
    assert [(c.scope, c.answer) for c in _checks(session)] == [("item", "closer")]
    assert session.task_list[0].status == "done"
    assert all(r.error_code != GATE_CODE for r in _results(session))


@BETWEEN
async def test_per_item_yes_with_no_check_after_the_edit_keeps_the_item_open(
    tmp_path: Path, between: list[Script]
) -> None:
    repo = make_repo(tmp_path)
    (repo / "guide.md").write_text("guide\n")
    session, _ = await _run(
        repo,
        [
            _list(("Write the notes", "in_progress")),
            _write("hello\n", path="notes.py"),
            *between,
            _list(("Write the notes", "done")),
            _say("Yes: I wrote it."),
            *between,
            _write("HELLO\n", path="notes.py"),  # nothing has looked at it: not run
            _call("shell", command=_python("print(open('notes.py').read())")),
            _list(("Write the notes", "done")),
            _say("Yes: the script printed hello."),
            _call("fs_read", path="notes.txt"),
            _say("Checked: one line."),
        ],
        goal_check="per_item",
    )
    await wait_for_turn(session, 1, 6.0)

    first, second = _checks(session)
    assert (first.scope, first.answer) == ("item", "not_sure")
    assert first.reason == "Yes, with no check after the last edit: I wrote it."
    assert (second.scope, second.answer) == ("item", "closer")
    reopened = next(i for i in _saved_items(session) if i.status == "in_progress" and i.note)
    assert reopened.note == "No check ran after the last edit"
    assert any(
        note.startswith(
            "[TST Desk] Reopened: Write the notes. Yes needs a check after your last edit "
            "(notes.py), and none ran. Check the result now with something that changes nothing ("
        )
        and note.endswith(f"; {NOT_TWICE}.")
        for note in _notes(session)
    )
    held = [r.output for r in _results(session) if r.error_code == GATE_CODE]
    assert held == [NO_CHECK_YET.format(check=f" ({NOT_TWICE})")]
    assert (repo / "notes.py").read_text() == "hello\n"


@pytest.mark.parametrize("answer", ["Yes: I wrote it.", "Not sure: I have not run it."])
async def test_an_edit_that_came_with_the_answer_runs(tmp_path: Path, answer: str) -> None:
    """TD-5588: it was written before anybody asked for a check. The next one waits."""
    repo, run = make_repo(tmp_path), _python("print(open('other.py').read())")
    session, _ = await _run(
        repo,
        [
            _list(("Write the notes", "in_progress")),
            _write("hello\n", path="notes.py"),
            _list(("Write the notes", "done")),
            _write("more\n", answer, path="other.py"),
            _write("again\n", path="other.py"),  # still no check: not run
            _call("shell", command=run),
            _write("and again\n", path="other.py"),
            _call("shell", command=run),
            _list(("Write the notes", "done")),
            _say("Yes: the script printed hello."),
            _say("Checked: one line."),
        ],
        goal_check="per_item",
    )
    await wait_for_turn(session, 1, 6.0)

    writes = [r for r in _results(session) if "other.py" in r.output or r.error_code == GATE_CODE]
    assert [r.error_code == GATE_CODE for r in writes] == [False, True, False]
    assert (repo / "other.py").read_text() == "and again\n"
    # The step went back all the same, and was asked about again.
    assert [c.answer for c in _checks(session)[:2]] == ["not_sure", "closer"]
    assert any(note.startswith("[TST Desk] Reopened: Write the notes.") for note in _notes(session))


async def test_only_the_reply_that_begins_the_wait_may_still_edit(tmp_path: Path) -> None:
    """TD-5588: marked done again and answered again with no check in between, an edit waits,
    or a yes with each reply would let it write for as long as it likes."""
    repo = make_repo(tmp_path)
    done = _list(("Write the notes", "done"))
    session, _ = await _run(
        repo,
        [
            _list(("Write the notes", "in_progress")),
            _write("one\n"),
            done,
            _write("two\n", "Yes: I wrote it."),
            done,
            _write("three\n", "Yes: I wrote it."),
            _call("shell", command=RUN_IT),
            done,
            _say("Yes: the script printed it."),
            _say("Checked: one line."),
        ],
        goal_check="per_item",
    )
    await wait_for_turn(session, 1, 6.0)

    assert (repo / "notes.txt").read_text() == "two\n"
    held = [r.output for r in _results(session) if r.error_code == GATE_CODE]
    assert held == [NO_CHECK_YET.format(check=f" ({NOT_TWICE})")]


async def test_an_answer_in_a_reply_of_its_own_begins_the_wait(tmp_path: Path) -> None:
    """TD-5588: nothing came with it, so the first edit after it waits."""
    repo = make_repo(tmp_path)
    session, _ = await _run(
        repo,
        [
            _list(("Write the notes", "in_progress")),
            _write("one\n"),
            _list(("Write the notes", "done")),
            _say("Yes: I wrote it."),
            _write("two\n"),
            _call("shell", command=RUN_IT),
            _list(("Write the notes", "done")),
            _say("Yes: the script printed it."),
            _say("Checked: one line."),
        ],
        goal_check="per_item",
    )
    await wait_for_turn(session, 1, 6.0)

    assert (repo / "notes.txt").read_text() == "one\n"
    assert len([r for r in _results(session) if r.error_code == GATE_CODE]) == 1


async def test_per_item_no_reopens_and_undoes_nothing(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    session, _ = await _run(
        repo,
        [
            _list(("Write the notes", "in_progress")),
            _write("HELLO!!\n"),
            _call("shell", command=RUN_IT),
            _list(("Write the notes", "done")),
            _say("No: the script shows it shouts."),
            _write("hello\n"),
            _call("shell", command=RUN_IT),
            _list(("Write the notes", "done")),
            _say("Yes: the script printed hello."),
            _call("fs_read", path="notes.txt"),
            _say("Checked: one line."),
        ],
        goal_check="per_item",
    )
    await wait_for_turn(session, 1, 6.0)

    first = _checks(session)[0]
    assert (first.answer, first.undone) == ("not_closer", [])
    assert any(i.note == "Fell short: the script shows it shouts." for i in _saved_items(session))
    # The next write ran: a "no" holds nothing back and puts nothing back.
    assert (repo / "notes.txt").read_text() == "hello\n"
    assert all(r.error_code != GATE_CODE for r in _results(session))


#: Ways to look at the work, and what each needs.
LOOKS: dict[str, dict[str, Any]] = {
    "fs_read": {"path": "page.html"},
    "fs_list": {"path": "."},
    "fs_grep": {"path": ".", "pattern": "hello"},
    "ls -la": {},
    "cat page.html | head -5": {},
    "find . -name '*.html'": {},
}


def _look(look: str, text: str = "") -> Script:
    if look.startswith("fs_"):
        return _call(look, text, **LOOKS[look])
    return _call("shell", text, command=look)


@pytest.mark.parametrize("look", LOOKS)
async def test_a_look_after_the_edit_checks_a_step(tmp_path: Path, look: str) -> None:
    """How the job ends is another matter: nothing has run."""
    script = [
        _list(("Write the notes", "in_progress")),
        _write("hello\n", path="page.html"),
        _look(look),
        _list(("Write the notes", "done")),
        _say("Yes: it shows what I wrote."),
        *_met("It is done.", 3),
    ]
    session, _ = await _run(make_repo(tmp_path), script, goal_check="per_item")
    await wait_for_turn(session, 1, 6.0)
    assert [c.answer for c in _checks(session)] == ["closer"]
    assert _outcome(session) == "unchecked"


@pytest.mark.parametrize(
    ("change", "check"),
    [
        ("tar czf notes.tar.gz notes", "ls -lh notes.tar.gz"),
        ("cp -r notes backup", "ls -R backup"),
        ("mv notes/a.md notes/monday.md", "ls notes"),
        ("sed -i.old s/0134/0199/ notes/a.md", "grep -n 0199 notes/a.md"),
        # In one line.
        ("cp -r notes backup && ls backup", None),
    ],
)
async def test_a_step_done_by_a_command_and_checked_by_a_look(
    tmp_path: Path, change: str, check: str | None
) -> None:
    """There is nothing to run here, so asking for more never came to an end."""
    repo = make_repo(tmp_path)
    (repo / "notes").mkdir()
    (repo / "notes" / "a.md").write_text("Call 555 0134\n")
    script = [
        _list(("Write the notes", "in_progress")),
        *[_call("shell", command=command) for command in (change, check) if command],
        _list(("Write the notes", "done")),
        _say("Yes: it is there."),
        *_met("It is done.", 3),
    ]
    session, _ = await _run(repo, script, goal_check="per_item")
    await wait_for_turn(session, 1, 6.0)
    assert [c.answer for c in _checks(session)] == ["closer"]
    assert _outcome(session) == "unchecked"


@pytest.mark.parametrize("look", LOOKS)
async def test_a_look_ends_the_wait_a_not_sure_began(tmp_path: Path, look: str) -> None:
    repo = make_repo(tmp_path)
    (repo / "page.html").write_text("hello\n")
    script = [
        _list(("Write the notes", "done")),
        _look(look, "Not sure: I have not looked at the folder."),
        _write("hello\n", path="index.html"),
        _call("shell", command="cat index.html"),
        _list(("Write the notes", "done")),
        _say("Yes: it says hello."),
        *_met("It is done.", 3),
    ]
    session, _ = await _run(repo, script, goal_check="per_item")
    await wait_for_turn(session, 1, 6.0)
    assert [c.answer for c in _checks(session)] == ["not_sure", "closer"]
    assert all(r.error_code != GATE_CODE for r in _results(session))
    assert (repo / "index.html").exists()


@pytest.mark.parametrize(
    "command",
    [
        "tar czf notes.tar.gz notes && /bin/echo done",
        "cp -r notes backup; cd backup && pwd",
        # The look came first.
        "ls notes; tar czf notes.tar.gz notes",
        "cat a.md > b.md",
    ],
)
async def test_what_shows_nothing_of_the_change_is_no_look(tmp_path: Path, command: str) -> None:
    steps = TurnGoalSteps(Session(str(tmp_path)), "turn")
    steps.needs_check = True
    await _step(steps, "shell", "exit code: 0\n── stdout ──\n", command=command)
    assert (steps.unchecked, steps.needs_check) == (True, True)


async def test_a_look_does_not_answer_a_check_that_failed(tmp_path: Path) -> None:
    steps = TurnGoalSteps(Session(str(tmp_path)), "turn")
    await _step(steps, "fs_edit", path="a.py")
    await _step(steps, "shell", "exit code: 1\n── stdout ──\n", command="npm test")
    await _step(steps, "fs_read", path="a.py")
    assert (steps.unchecked, steps.shortfall) == (True, "exited with code 1")
    await _step(steps, "fs_edit", path="a.py")
    assert steps.unchecked
    await _step(steps, "fs_read", path="a.py")
    assert not steps.unchecked


async def test_a_file_that_is_not_there_has_been_looked_for(tmp_path: Path) -> None:
    """The model can go on and write it, but no step is done with that."""
    repo = make_repo(tmp_path)
    script = [
        _list(("Write the notes", "done")),
        _call("fs_read", "Not sure: I have not opened it.", path="index.html"),
        _write("hello\n", path="index.html"),
        _call("fs_read", path="page.html"),
        _list(("Write the notes", "done")),
        _say("Yes: it is there."),
        _call("fs_read", path="index.html"),
        _list(("Write the notes", "done")),
        _say("Yes: it says hello."),
        *_met("It is done.", 3),
    ]
    session, _ = await _run(repo, script, goal_check="per_item")
    await wait_for_turn(session, 1, 6.0)
    assert [c.answer for c in _checks(session)] == ["not_sure", "not_sure", "closer"]
    assert (repo / "index.html").exists()


#: Page files as the tests below find them, and an edit of one of them.
def _pages(root: Path) -> None:
    for page in ("index.html", "kontakt.html", "docs/faq.html"):
        (root / page).parent.mkdir(exist_ok=True)
        (root / page).write_text("Call 555 0199\n")
    (root / "README.md").write_text("The pages of the club\n")
    (root / "test.js").write_text("includes('555 0199')\n")


CHANGE = {"command": "sed -i 's/555 0134/555 0199/' index.html docs/faq.html"}


async def _looked(root: Path, name: str, code: int = 0, **arguments: Any) -> TurnGoalSteps:
    """The state after :data:`CHANGE` and one look, which really runs in *root*."""
    _pages(root)
    steps = TurnGoalSteps(Session(str(root)), "turn")
    await _step(steps, "shell", "exit code: 0\n── stdout ──\n(empty)", **CHANGE)
    assert steps.unchecked
    steps.needs_check = True
    dispatcher = make_shell_dispatcher(root)
    result = await dispatcher.dispatch("c", name, arguments, Session(str(root)))
    if name == "shell":
        assert f"exit code: {code}\n" in result.output
    steps.before_batch()
    await steps.after_batch([], [(name, arguments)], [result])
    return steps


@pytest.mark.parametrize(
    "command",
    [
        "grep -n '555 0199' index.html",
        "grep -n '555 0199' index.html kontakt.html | head -3",
        "grep -rn '555 0199' .",
        "grep -rn '555 0199' docs",
        "cd docs && cat faq.html",
        "cat docs/*.html",
        "ls",
        "ls -R",
        "find . -name '*.html'",
        "head -n 1 README.md index.html",
        "ls -la",
        "du -sh .",
        # Its exit code says it, or is hidden: the place decides.
        "grep -q '555 0199' index.html",
        "! grep -q '555 0134' index.html",
        "test -f docs/faq.html",
        "cat index.html; true",
        "ls -la missing docs || true",
        'for f in index.html; do grep -n 0199 "$f"; done',
    ],
)
async def test_a_look_at_a_changed_file_or_its_folder_counts(tmp_path: Path, command: str) -> None:
    steps = await _looked(tmp_path, "shell", command=command)
    assert (steps.unchecked, steps.needs_check) == (False, False)


@pytest.mark.parametrize(
    ("name", "arguments", "code"),
    [
        ("shell", {"command": "ls -lh backups/index.html"}, 2),
        ("shell", {"command": "ls -lh backups/index.html | head -3"}, 0),
        ("shell", {"command": "ls -lh backups/index.html 2>&1 | head -3"}, 0),
        ("shell", {"command": "ls -lh $PWD/backups/index.html || true"}, 0),
        ("shell", {"command": "grep -n '555-0199' index.html"}, 1),
        ("shell", {"command": "grep -n '555-0199' index.html | head"}, 0),
        ("shell", {"command": "find docs -name '*.pdf'"}, 0),
        ("shell", {"command": "grep -rln includes ."}, 0),
        ("shell", {"command": "grep -q '555-0199' index.html || true"}, 0),
        ("shell", {"command": "grep -q '555-0199' index.html; pwd >/dev/null"}, 0),
        ("fs_read", {"path": "backups/index.html"}, 0),
        ("fs_grep", {"path": ".", "pattern": "555-0199"}, 0),
        # It has a match, in another file.
        ("fs_grep", {"path": ".", "pattern": "includes"}, 0),
        ("fs_read", {"path": "index.html", "offset": 40}, 0),
        # It names other files alone.
        ("shell", {"command": "ls -l | grep js"}, 0),
        # Cut off before it names the page.
        ("fs_grep", {"path": ".", "pattern": "[a-z] ", "max_results": 1}, 0),
    ],
)
async def test_a_look_that_shows_nothing_of_the_change_is_no_check(
    tmp_path: Path, name: str, arguments: dict[str, Any], code: int
) -> None:
    """The model has looked, so it may mend it; a yes on this alone is not taken."""
    steps = await _looked(tmp_path, name, code, **arguments)
    assert (steps.unchecked, steps.shortfall) == (True, SHOWED_NOTHING)
    assert not steps.needs_check


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("shell", {"command": "cat README.md"}),
        ("shell", {"command": "grep -n '555 0199' kontakt.html"}),
        ("shell", {"command": "ls README.md test.js | head"}),
        ("shell", {"command": "date; pwd; echo index.html"}),
        ("fs_read", {"path": "README.md"}),
    ],
)
async def test_a_look_at_another_file_is_none(
    tmp_path: Path, name: str, arguments: dict[str, Any]
) -> None:
    steps = await _looked(tmp_path, name, **arguments)
    assert (steps.unchecked, steps.shortfall, steps.needs_check) == (True, None, True)


@pytest.mark.parametrize("command", ["git status", "git status -s", "git diff", "git diff --stat"])
@pytest.mark.parametrize("others", [True, False])
@pytest.mark.parametrize("took", [True, False])
async def test_git_shows_the_change_only_when_there_is_one(
    tmp_path: Path, command: str, others: bool, took: bool
) -> None:
    """A pattern that matched nothing left the page as it was; other files changed."""
    repo = make_repo(tmp_path)
    for file in ("index.html", "Makefile"):
        (repo / file).write_text("Call 555 0134\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "pages")
    for file, changed in (("index.html", took), ("Makefile", others)):
        if changed:
            (repo / file).write_text("Call 555 0199\n")
    steps = TurnGoalSteps(Session(str(repo)), "turn")
    await _step(steps, "fs_edit", path="index.html")
    session = Session(str(repo))
    result = await make_shell_dispatcher(repo).dispatch("c", "shell", {"command": command}, session)
    steps.before_batch()
    await steps.after_batch([], [("shell", {"command": command})], [result])
    assert steps.unchecked is not took


async def test_the_same_edit_again_does_not_take_a_failure_back(tmp_path: Path) -> None:
    """Nothing changed since the check failed, so a look still will not do."""
    _pages(tmp_path)
    steps = TurnGoalSteps(Session(str(tmp_path)), "turn")
    await _step(steps, "fs_write", path="index.html")
    await _step(steps, "shell", "exit code: 1\n", command="npm test")
    await _step(steps, "fs_write", path="index.html")
    await _step(steps, "fs_read", path="index.html")
    assert (steps.unchecked, steps.shortfall) == (True, "exited with code 1")
    # An edit that changes the page is answered by a look.
    (tmp_path / "index.html").write_text("Call 555 0200\n")
    await _step(steps, "fs_write", path="index.html")
    await _step(steps, "fs_read", path="index.html")
    assert not steps.unchecked


#: A command that worked and printed something.
SHOWN = "exit code: 0\n── stdout ──\nx"


async def test_any_look_will_do_where_nobody_knows_the_files(tmp_path: Path) -> None:
    _pages(tmp_path)
    for change in (("delegate", {"task": "x"}), ("shell", {"command": "sed -i s/a/b/ $PAGES"})):
        steps = TurnGoalSteps(Session(str(tmp_path)), "turn")
        await _step(steps, change[0], "exit code: 0\n", **change[1])
        assert steps.unchecked
        await _step(steps, "fs_read", path="README.md")
        assert not steps.unchecked


@pytest.mark.parametrize(
    ("change", "look"),
    [
        ("git pull", "git log --oneline -3"),
        ("git merge dev", "git branch --show-current"),
        ("git switch dev", "git branch --show-current"),
        ("git revert --no-edit HEAD", "git log -1"),
        ("cd docs && git pull", "git log -1"),
        ("git -C docs pull", "git log -1"),
        ("patch -p1 < fix.patch", "git log -1"),
        ("tar -xf pages.tar", "ls -la /srv"),
        ("git pull", "cat /etc/hostname"),
        ("git log -1; git pull && git log -1", None),
    ],
)
async def test_any_look_will_do_after_git_changed_files(
    tmp_path: Path, change: str, look: str | None
) -> None:
    """The step's check names no file: ``git log``. It was asked for, and then not taken."""
    _pages(tmp_path)
    steps = TurnGoalSteps(Session(str(tmp_path)), "turn")
    await _step(steps, "shell", SHOWN, command=change)
    if look is not None:
        assert steps.unchecked
        await _step(steps, "shell", SHOWN, command=look)
    assert not steps.unchecked


@pytest.mark.parametrize(
    ("change", "look", "output"),
    [
        # The look came first, or it is none.
        ("git log -1; git pull", None, ""),
        ("git pull", "date", "exit code: 0\n── stdout ──\nx"),
        # It did not work, or showed nothing.
        ("git pull", "git log -1", "exit code: 128\n── stderr ──\nx"),
        ("git pull", "git diff", "exit code: 0\n── stdout ──\n(empty)"),
        # The words name what changed, so it has to be a look at that.
        ("cp index.html docs/faq.html", "git log -1", "exit code: 0\n── stdout ──\nx"),
        ("tar -xf pages.tar -C docs", "git log -1", "exit code: 0\n── stdout ──\nx"),
        ("sed -i s/a/b/ index.html", "cat /etc/hostname", "exit code: 0\n── stdout ──\nx"),
    ],
)
async def test_what_is_no_look_after_a_command_that_changed_files(
    tmp_path: Path, change: str, look: str | None, output: str
) -> None:
    _pages(tmp_path)
    steps = TurnGoalSteps(Session(str(tmp_path)), "turn")
    await _step(steps, "shell", SHOWN, command=change)
    if look is not None:
        await _step(steps, "shell", output, command=look)
    assert steps.unchecked


@pytest.mark.parametrize("first", ["Yes: it is merged.", "Not sure: I have not looked."])
async def test_a_step_that_git_did_ends_with_its_own_check(tmp_path: Path, first: str) -> None:
    repo = make_repo(tmp_path)
    for line in ("switch -c dev", "commit --allow-empty -m Opening-hours", "switch -"):
        _git(repo, *line.split())
    merge, write = "Merge the branch", "Write the notes"
    begun = _list((merge, "done"), (write, "in_progress"))
    look = _call("shell", command="git log --oneline -1")
    session, _ = await _run(
        repo,
        [
            _list((merge, "in_progress"), (write, "pending")),
            _call("shell", command="git merge dev"),
            *([look] if first.startswith("Yes") else []),
            begun,
            _call("shell", first, command="git log --oneline -1"),
            *([begun, _say("Yes: it is merged.")] if first.startswith("Not") else []),
            _write("hello\n"),
            _call("fs_read", path="notes.txt"),
            _list((merge, "done"), (write, "done")),
            _say("Yes: it says hello."),
            *_met("It is done.", 4),
        ],
        goal_check="per_item",
    )
    await wait_for_turn(session, 1, 9.0)
    assert (repo / "notes.txt").exists()
    assert all(r.error_code != GATE_CODE for r in _results(session))
    said = [c.answer for c in _checks(session)]
    assert said == (["closer"] * 2 if first.startswith("Yes") else ["not_sure", *["closer"] * 2])
    # Looks alone end no job as checked.
    assert _outcome(session) == "unchecked"


def _with_checks(*items: tuple[str, str, str], goal: str = GOAL["check"]) -> tuple[str, str]:
    """A list whose items have a check each, or none, as one call of a reply."""
    tasks = [{"content": c, "status": s} | ({"check": k} if k else {}) for c, s, k in items]
    return "task_list", json.dumps({"tasks": tasks, "goal": GOAL | {"check": goal}})


def _reply(*calls: tuple[str, str], text: str = "") -> Script:
    return Script(kind="tool_call", tool_batch=calls, narration=text)


def _shell(command: str) -> tuple[str, str]:
    return "shell", json.dumps({"command": command})


def _changed(path: str) -> tuple[str, str]:
    return "fs_write", json.dumps({"path": path, "content": "hello\n"})


async def _told_to_run(root: Path, check: str, *then: Script, goal: str = "x") -> Session:
    """A page is written and marked done with nothing run, so it goes back. *then* follows,
    and the notes, with a check that passes."""
    repo = make_repo(root)
    (repo / "docs").mkdir()
    (repo / "docs" / "faq.txt").write_text("a\n")
    page, more = "Write the page", "Write the notes"
    session, _ = await _run(
        repo,
        [
            _reply(_with_checks((page, "in_progress", check), (more, "pending", ""), goal=goal)),
            _reply(_changed("page.py")),
            _reply(_with_checks((page, "done", check), (more, "in_progress", ""), goal=goal)),
            _say("Yes: it is written."),
            *then,
            _reply(_changed("notes.txt")),
            _reply(_shell(RUN_IT)),
            _reply(_with_checks((page, "done", check), (more, "done", ""), goal=goal)),
            *_met("Yes: the script printed hello.", 6),
        ],
        goal_check="per_item",
    )
    await wait_for_turn(session, 1, 9.0)
    return session


def _held(session: Session) -> list[str]:
    return [r.output for r in _results(session) if r.error_code == GATE_CODE]


@pytest.mark.parametrize(
    ("check", "command"),
    [
        ("git log --oneline -1", "git log --oneline -1"),
        # Nothing of it is cut off, and only blanks may differ.
        ("ls docs/.", "ls docs/."),
        ("(git log --oneline -1)", "(git log --oneline -1)"),
        ("git log -1 `echo --oneline`", "git log -1 `echo --oneline`"),
        ("git  log --oneline  -1 ", "git log --oneline -1"),
        # Whatever it shows.
        ("cat docs/faq.txt | grep nothing", "cat docs/faq.txt | grep nothing"),
        ("wc -l < docs/faq.txt", "wc -l < docs/faq.txt"),
        ("cat docs/gone.txt", "cat docs/gone.txt"),
    ],
)
async def test_the_check_that_was_asked_for_ends_the_wait(
    tmp_path: Path, check: str, command: str
) -> None:
    session = await _told_to_run(tmp_path, check, _reply(_shell(command)))
    named = " ".join(check.split())
    assert any(f"Run its check ({named}) now." in note for note in _notes(session))
    assert _held(session) == []


@pytest.mark.parametrize("together", [False, True], ids=["then the tick", "with the tick"])
async def test_the_check_that_was_asked_for_checks_no_step(tmp_path: Path, together: bool) -> None:
    """Unless it shows the change. A yes that rests on it falls short, once for each change."""
    page, more, check = "Write the page", "Write the notes", "git log --oneline -1"
    ran, tick = _shell(check), _with_checks((page, "done", check), (more, "in_progress", ""))
    then = [_reply(tick, ran)] if together else [_reply(ran), _reply(tick)]
    session = await _told_to_run(tmp_path, check, *then, _say("Yes: I ran its check."))
    assert _held(session) == []
    # Only the script at the end is a check.
    said = [(c.answer, c.kept) for c in _checks(session)]
    assert said[:3] == [("not_sure", False), ("not_sure", True), ("closer", False)]


async def test_the_list_may_be_written_anew_with_the_check_that_was_asked_for(
    tmp_path: Path,
) -> None:
    """Which check was meant is read from the list as the reply found it."""
    page, more, check = "Write the page", "Write the notes", "git log --oneline -1"
    anew = _with_checks((page, "in_progress", "look at the page"), (more, "pending", ""))
    session = await _told_to_run(tmp_path, check, _reply(anew, _shell(check)))
    assert _held(session) == []


@pytest.mark.parametrize(
    "command", ["git log --oneline -2", "git log --oneline", "cat docs/faq.txt", "ls docs"]
)
async def test_another_look_elsewhere_does_not_end_the_wait(tmp_path: Path, command: str) -> None:
    check = "git log --oneline -1"
    edit, named = _reply(_changed("notes.txt")), _reply(_shell(check))
    session = await _told_to_run(tmp_path, check, _reply(_shell(command)), edit, named)
    assert _held(session) == [NO_CHECK_YET.format(check=f" ({check})")]


IN_WORDS = "the commit is in git log"
LOG, NOTES = _shell("git log --oneline -1"), _changed("notes.txt")


@pytest.mark.parametrize(
    "look", [LOG, _shell("cat docs/faq.txt"), ("fs_read", json.dumps({"path": "docs/faq.txt"}))]
)
async def test_a_check_in_words_is_taken_as_run_when_it_looked_again(
    tmp_path: Path, look: tuple[str, str]
) -> None:
    """Nothing says which command was meant: such an edit came back for as long as it was
    tried."""
    session = await _told_to_run(tmp_path, IN_WORDS, _reply(look), _reply(NOTES), _reply(look))
    assert _held(session) == [NO_CHECK_YET.format(check=f" ({NOT_TWICE})")]


@pytest.mark.parametrize(
    "then",
    [
        [],
        # In the same reply it had not read yet that the edit came back.
        [LOG],
        # Neither the list nor a change is a look.
        [_with_checks(("Write the page", "in_progress", IN_WORDS))],
        [_shell("echo more >> page.py")],
    ],
    ids=["nothing", "same reply", "the list", "a change"],
)
async def test_an_edit_that_came_back_waits_until_it_looked(
    tmp_path: Path, then: list[tuple[str, str]]
) -> None:
    first = [_reply(NOTES, *then)] if then == [LOG] else [_reply(NOTES), *map(_reply, then)]
    session = await _told_to_run(tmp_path, IN_WORDS, *first, _reply(NOTES), _reply(LOG))
    assert len(_held(session)) == 2


async def test_a_look_after_an_edit_that_came_back_checks_no_step(tmp_path: Path) -> None:
    """A yes that rests on it alone falls short, as ever."""
    tick = _with_checks(("Write the page", "done", IN_WORDS), ("Write the notes", "pending", ""))
    then = [_reply(NOTES), _reply(LOG), _reply(tick), _say("Yes: git log shows it.")]
    session = await _told_to_run(tmp_path, IN_WORDS, *then)
    said = [(c.answer, c.kept) for c in _checks(session)]
    assert said[:2] == [("not_sure", False), ("not_sure", True)]


async def test_an_item_with_no_check_waits_for_that_of_the_goal(tmp_path: Path) -> None:
    goal, edit = "git log --oneline -1", _reply(_changed("notes.txt"))
    session = await _told_to_run(tmp_path, "", edit, _reply(_shell(goal)), goal=goal)
    assert _held(session) == [NO_CHECK_YET.format(check=f" ({goal})")]


@pytest.mark.parametrize("ran", ["the old", "the new"])
async def test_a_goal_written_anew_does_not_change_which_check_was_asked_for(
    tmp_path: Path, ran: str
) -> None:
    """The one that comes in the same reply was not asked for yet, so it is once more."""
    page, more = "Write the page", "Write the notes"
    old, new = "git log --oneline -1", "git log --oneline -2"
    anew = _with_checks((page, "in_progress", ""), (more, "pending", ""), goal=new)
    then = [_reply(anew, _shell(old if ran == "the old" else new))]
    if ran == "the new":
        then += [_reply(_changed("notes.txt")), _reply(_shell(new))]
    session = await _told_to_run(tmp_path, "", *then, goal=old)
    held = [] if ran == "the old" else [NO_CHECK_YET.format(check=f" ({new})")]
    assert _held(session) == held


async def test_the_check_of_the_item_put_back_ends_the_wait_too(tmp_path: Path) -> None:
    """Another item, begun before it, is the first that is open."""
    repo, check = make_repo(tmp_path), "git log --oneline -1"
    first, page = ("Write the notes", "in_progress", RUN_IT), "Write the page"
    session, _ = await _run(
        repo,
        [
            _reply(_with_checks(first, (page, "in_progress", check))),
            _reply(_changed("page.py")),
            _reply(_with_checks(first, (page, "done", check))),
            _say("Yes: it is written."),
            _reply(_shell(check)),
            _reply(_changed("notes.txt")),
            _reply(_shell(RUN_IT)),
            _reply(_with_checks((first[0], "done", RUN_IT), (page, "done", check))),
            *_met("Yes: the script printed hello.", 6),
        ],
        goal_check="per_item",
    )
    await wait_for_turn(session, 1, 9.0)
    assert any(f"Run its check ({check}) now." in note for note in _notes(session))
    assert _held(session) == []


async def test_not_sure_of_a_change_waits_for_the_check_it_named(tmp_path: Path) -> None:
    """Asked after each change, too; the step stays open until something shows it."""
    repo, check = make_repo(tmp_path), "git log --oneline -1"
    session, _ = await _run(
        repo,
        [
            _reply(_with_checks(("Write the page", "in_progress", check))),
            _reply(_changed("page.py")),
            _say("Not sure: I have not looked."),
            _reply(_shell(check)),
            _reply(_changed("notes.txt")),
            _say("Not sure: I have not looked at this one."),
            _reply(_shell(RUN_IT)),
            _say("Yes: the script printed hello."),
            _reply(_with_checks(("Write the page", "done", check))),
            *_met("Yes: the script printed hello.", 6),
        ],
    )
    await wait_for_turn(session, 1, 9.0)
    assert any(f"Check the result now ({check}), before" in note for note in _notes(session))
    assert _held(session) == []
    assert (repo / "notes.txt").exists()


async def _seen(root: Path, change: str, look: str) -> TurnGoalSteps:
    """The state after two commands that really run in *root*."""
    session = Session(str(root))
    steps, dispatcher = TurnGoalSteps(session, "turn"), make_shell_dispatcher(root)
    for command in (change, look):
        call = ("shell", {"command": command})
        steps.before_batch()
        await steps._checks.files.before([call], root)  # the todo loop has them read
        result = await dispatcher.dispatch("c", *call, session)
        assert "exit code: 0\n" in result.output
        await steps._checks.files.after([call])
        await steps.after_batch([], [call], [result])
    return steps


@pytest.mark.parametrize("look", ["ls -la", "ls", "readlink photos", "ls photos", "ls -la photos/"])
async def test_a_link_is_seen_where_it_was_made(
    tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, look: str
) -> None:
    """Also when what it points to lies outside the project."""
    disk = tmp_path_factory.mktemp("disk")
    (disk / "a.txt").write_text("a\n")
    (tmp_path / "README.md").write_text("The pages of the club\n")
    steps = await _seen(tmp_path, f"ln -s {disk} photos", look)
    assert not steps.unchecked


@pytest.mark.parametrize(
    ("look", "seen"),
    [
        ("ls -la", True),
        ("ls -la photos", True),
        ("ls -1 photos", True),
        ("git status", True),
        ("git status --short", True),
        ("git diff --stat HEAD", True),
        ("find . -name 'Our*'", True),
        # It names another file with a space.
        ("ls -la photos | grep 'Old house'", False),
        ("ls photos | grep 'Old house'", False),
    ],
)
async def test_a_name_with_spaces_is_seen(tmp_path: Path, look: str, seen: bool) -> None:
    repo = make_repo(tmp_path)
    (repo / "photos").mkdir()
    for name in ("IMG 1.jpg", "Old house.jpg", "notes.txt"):
        (repo / "photos" / name).write_text(f"{name}\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "photos")
    change = "mv 'photos/IMG 1.jpg' 'photos/Our new house.jpg'"
    if look.startswith("git"):
        change += " && git add -A"
    steps = await _seen(repo, change, look)
    assert (steps.unchecked, steps.shortfall) == (not seen, None if seen else SHOWED_NOTHING)


async def test_a_look_at_thousands_of_files_is_quick(tmp_path: Path) -> None:
    """Each looked-at file was compared with each edited one, and the app stood still."""
    for n in range(5000):
        (tmp_path / f"{n}.html").write_text(f"{n}\n")
    steps = TurnGoalSteps(Session(str(tmp_path)), "turn")
    await _step(steps, "shell", SHOWN, command="sed -i s/a/b/ *.html")
    began = time.process_time()
    await _step(steps, "shell", SHOWN, command="cat *.html")
    assert time.process_time() - began < 1.5
    assert not steps.unchecked


async def test_a_link_to_itself_ends_no_chat(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    script = [
        _list(("Link the folder", "in_progress")),
        _call("shell", command="ln -s shared shared"),
        _call("shell", command="ls -la"),
        _list(("Link the folder", "done")),
        _say("Yes: it is linked."),
        *_met("It is done.", 3),
    ]
    session, _ = await _run(repo, script, goal_check="per_item")
    await wait_for_turn(session, 1, 9.0)
    assert (repo / "shared").is_symlink()
    assert _outcome(session) == "unchecked"


async def test_an_edit_after_a_look_needs_a_new_one(tmp_path: Path) -> None:
    _pages(tmp_path)
    steps = TurnGoalSteps(Session(str(tmp_path)), "turn")
    for page in ("index.html", "kontakt.html"):
        await _step(steps, "fs_edit", path=page)
        assert steps.unchecked
        await _step(steps, "fs_read", path="docs/faq.html")
        assert steps.unchecked
        await _step(steps, "fs_read", path=page)
        assert not steps.unchecked


# ── An item goes back once for each change ───────────────────────────────


NUMBER = "Change the number"
OLD, NEW = "555 0134", "555 0199"


def _sed(old: str) -> Script:
    return _call("shell", command=f"sed -i 's/{old}/{NEW}/' page.html")


def _grep(text: str) -> Script:
    return _call("shell", command=f"grep -n '{text}' page.html")


def _done(answer: str) -> list[Script]:
    return [_list((NUMBER, "done")), _say(answer)]


def _page(session: Session) -> str:
    return Path(session.workspace_path, "page.html").read_text()


async def _number(
    root: Path, *script: Script, goal_check: GoalCheckMode = "per_item"
) -> tuple[list[tuple[str, bool]], str | None, Session]:
    """The answers with whether the item stayed done, how the job ended, and the chat."""
    repo = make_repo(root)
    (repo / "page.html").write_text(f"Call {OLD}\n")
    session, _ = await _run(
        repo,
        [_list((NUMBER, "in_progress")), *script, *_met("It is done.", 5)],
        goal_check=goal_check,
    )
    await wait_for_turn(session, 1, 9.0)
    return [(c.answer, c.kept) for c in _checks(session)], _outcome(session), session


async def test_the_same_answer_with_nothing_changed_leaves_the_item_done(tmp_path: Path) -> None:
    """To find nothing is the good result here, and it went round without end."""
    asked, outcome, session = await _number(
        tmp_path,
        _sed(OLD),
        _grep(OLD),
        *_done("Yes: the old number is gone."),
        _grep(OLD),
        *_done("Yes: the old number is gone."),
    )
    assert asked == [("not_sure", False), ("not_sure", True)]
    assert outcome == "unchecked"
    [item] = session.task_list
    assert item.status == "done"
    # Its note says once what fell short.
    assert item.note == "The last check showed nothing of the change"
    told = [note for note in _notes(session) if "Reopened" in note]
    assert len(told) == 1
    assert "the last one showed nothing of the change. Look at what you changed" in told[0]


@pytest.mark.parametrize("answer", ["No: the logo is missing.", "Not sure: is it the right one?"])
async def test_no_or_not_sure_twice_leaves_it_done_as_well(tmp_path: Path, answer: str) -> None:
    asked, outcome, session = await _number(
        tmp_path, _sed(OLD), _grep(NEW), *_done(answer), _grep(NEW), *_done(answer)
    )
    said = "not_closer" if answer.startswith("No:") else "not_sure"
    assert asked == [(said, False), (said, True)]
    assert (outcome, session.task_list[0].status) == ("unchecked", "done")
    assert session.goal_steps is not None


async def test_a_change_makes_a_new_put_back_possible(tmp_path: Path) -> None:
    """The pattern never matched; mended, the item is done."""
    asked, _, session = await _number(
        tmp_path,
        _sed("555-0134"),
        _grep(NEW),
        *_done("Yes: it shows the new number."),
        _sed("555 013"),
        _grep("555 0199$"),
        *_done("Yes: it shows the new number."),
        _sed("555 01994"),
        _grep("555 0199$"),
        *_done("Yes: it shows the new number."),
    )
    assert asked == [("not_sure", False), ("not_sure", False), ("closer", False)]
    assert _page(session) == f"Call {NEW}\n"


async def test_an_edit_that_changes_nothing_is_no_change(tmp_path: Path) -> None:
    """The same wrong pattern again and again: the file holds what it held."""
    wrong = [_sed("555-0134"), _grep(NEW), *_done("Yes: it shows the new number.")]
    asked, outcome, _ = await _number(tmp_path, *wrong, *wrong)
    assert asked == [("not_sure", False), ("not_sure", True)]
    assert outcome == "unchecked"


#: Fails while the page has the old number; what it shows is the same each time.
FAILS = _python("import sys; sys.exit('0134' in open('page.html').read())")
WORKS = _python("print(2)")


async def test_the_same_failing_check_again_is_no_change(tmp_path: Path) -> None:
    """Nor is one that works, between two runs of it."""
    check = [_call("shell", command=WORKS), _call("shell", command=FAILS)]
    round_ = [*check, *_done("Yes: it runs.")]
    asked, outcome, session = await _number(
        tmp_path, _write("x\n", path="a.py"), *round_, *round_, *round_
    )
    assert asked == [("not_sure", False), ("not_sure", True)]
    assert (outcome, session.task_list[0].status) == ("needs_you", "done")


async def test_a_check_that_ends_differently_is_a_change(tmp_path: Path) -> None:
    steps = TurnGoalSteps(Session(str(tmp_path)), "turn")
    counted = []
    for code in (1, 1, 0, 0, 1):
        await _step(steps, "shell", f"exit code: {code}\n── stdout ──\nx", command="npm test")
        counted.append(steps._checks.changes)
    assert counted == [1, 1, 2, 2, 3]


async def test_only_the_item_that_was_put_back_before_stays(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    first, second = "Look round", "Write the page"
    script = [
        _list((first, "in_progress"), (second, "pending")),
        _call("fs_list", path="."),
        _list((first, "done"), (second, "pending")),
        _call("fs_list", "Not sure: nothing is written yet.", path="."),
        _list((first, "done"), (second, "done")),
        _say("Not sure: nothing is written yet."),
        _write("hello\n", path="page.html"),
        _call("fs_read", path="page.html"),
        _list((first, "done"), (second, "done")),
        _say("Yes: it says hello."),
        *_met("It is done.", 4),
    ]
    session, _ = await _run(repo, script, goal_check="per_item")
    await wait_for_turn(session, 1, 9.0)
    assert [(c.item, c.answer, c.kept) for c in _checks(session)] == [
        (first, "not_sure", False),
        (second, "not_sure", False),
        (first, "not_sure", True),
        (second, "closer", False),
    ]
    reopened = [note for note in _notes(session) if "Reopened" in note]
    assert reopened[1].startswith(f"[TST Desk] Reopened: {second}.")


PASSES = "make check"
FIRST, SECOND, THIRD = "Look round", "Write the page", "Write the hours"


async def _left(
    root: Path, *script: Script, review: LoopReview = "punch_list"
) -> tuple[list[tuple[str, str, bool]], Session]:
    """The answers of a job whose first step was left done after two times no."""
    repo = make_repo(root)
    (repo / "Makefile").write_text("check:\n\t@grep -q hello page.html\n")
    session, _ = await _run(
        repo,
        [
            _list((FIRST, "in_progress"), (SECOND, "pending")),
            _call("fs_list", path="."),
            *[
                _list((FIRST, "done"), (SECOND, "pending")),
                _call("fs_list", "No: the page is not written yet.", path="."),
            ]
            * 2,
            *script,
            # The review round runs the check once more.
            _say("It is done."),
            _call("shell", command=PASSES),
            *_met("It is done.", 4),
        ],
        goal_check="per_item",
        review=review,
    )
    await wait_for_turn(session, 1, 9.0)
    asked = [(c.item or "", c.answer, c.kept) for c in _checks(session) if c.scope == "item"]
    assert asked[:2] == [(FIRST, "not_closer", False), (FIRST, "not_closer", True)]
    return asked[2:], session


BOTH = _list((FIRST, "done"), (SECOND, "done"))
PAGE_WRITTEN = [_write("hello\n", path="page.html"), _call("shell", command=PASSES)]


def _compared(session: Session) -> list[str]:
    """What each comparison with the goal says of steps that are done and fell short."""
    marked = "Marked done, though your last answer about it was not a yes that a check backs:\n"
    parts = [note.split(marked)[1] for note in _notes(session) if marked in note]
    return [part.split("\nTake each")[0] for part in parts]


LACKS = f'- "{FIRST}": Fell short: the page is not written yet.'


@pytest.mark.parametrize(
    ("work", "outcome"),
    # With no page the review round's check fails.
    [(PAGE_WRITTEN, "checked"), ([], "needs_you")],
    ids=["after a change", "nothing changed"],
)
async def test_an_item_left_after_a_no_is_left_to_the_comparison(
    tmp_path: Path, work: list[Script], outcome: str
) -> None:
    """The next one is asked about alone, and the comparison with the goal settles both."""
    asked, session = await _left(tmp_path, *work, BOTH, _say("Yes: it is done."))
    assert asked == [(SECOND, "closer", False)]
    assert _compared(session)[0] == LACKS
    assert _outcome(session) == outcome


async def test_with_no_comparison_the_ending_names_the_item_left_after_a_no(tmp_path: Path) -> None:
    yes = _say("Yes: it is done.")
    asked, session = await _left(tmp_path, *PAGE_WRITTEN, BOTH, yes, review="basic")
    assert asked == [(SECOND, "closer", False)]
    ended = [e for e in session.event_log.all_events if isinstance(e, TurnComplete)][-1]
    named = [(need.kind, need.text, need.reason) for need in ended.needs]
    assert (ended.outcome, named) == (
        "unchecked",
        [("short", FIRST, "Fell short: the page is not written yet.")],
    )


async def test_what_an_item_lacks_does_not_reopen_the_ones_after_it(tmp_path: Path) -> None:
    """One answer is for all that a question names: with the first in each of them, its "no"
    took every finished step back, and the ending named them all."""
    three = [(FIRST, "done"), (SECOND, "done"), (THIRD, "pending")]
    asked, session = await _left(
        tmp_path,
        *PAGE_WRITTEN,
        _list(*three),
        _say("Yes: the page is there."),
        _write("hello, 9 to 5\n", path="page.html"),
        _call("shell", command=PASSES),
        _list(*three[:2], (THIRD, "done")),
        _say("Yes: the hours are there."),
    )
    assert asked == [(SECOND, "closer", False), (THIRD, "closer", False)]
    assert _compared(session)[0] == LACKS
    notes = {item.content: item.note for item in session.task_list}
    assert (notes[SECOND], notes[THIRD]) == (None, None)
    assert _outcome(session) == "checked"


async def test_a_yes_to_a_later_item_does_not_settle_the_one_before(tmp_path: Path) -> None:
    """The comparison names it, and what only the person can give goes on the list."""
    needs = "The page is up.\n\nGoal: needs the user, the address of the server"
    asked, session = await _left(
        tmp_path,
        *PAGE_WRITTEN,
        BOTH,
        _say("Yes: the page is there."),
        _say("It is done."),
        _call("shell", command=PASSES),
        *[_say(needs)] * 2,
    )
    assert asked == [(SECOND, "closer", False)]
    assert _outcome(session) == "needs_you"


async def test_after_a_no_no_edit_waits_for_a_check(tmp_path: Path) -> None:
    """Also when a not sure before it had asked for one."""
    asked, _, session = await _number(
        tmp_path,
        _list((NUMBER, "done")),
        _say("Not sure: I have not begun."),
        _list((NUMBER, "done")),
        _write(f"Call {NEW}\n", "No: the number is still the old one.", path="page.html"),
    )
    assert [answer for answer, _ in asked] == ["not_sure", "not_closer"]
    assert all(r.error_code != GATE_CODE for r in _results(session))
    assert _page(session) == f"Call {NEW}\n"


# ── What such an item means for the job's end ────────────────────────────


def _with_check(root: Path) -> None:
    (root / "Makefile").write_text("check:\n\t@grep -q 0199 page.html\n")


@pytest.mark.parametrize(
    ("answer", "then", "outcome"),
    [
        # The agent says itself that it falls short: a check says nothing of that.
        ("No: the logo is missing.", [], "unchecked"),
        # It had nothing to show for it, and now it has.
        ("Yes: the old number is gone.", [], "checked"),
        # A yes after a change settles the no.
        ("No: the logo is missing.", ["fs_write", "again"], "checked"),
    ],
)
async def test_an_item_that_fell_short_keeps_the_job_from_checked(
    tmp_path: Path, answer: str, then: list[str], outcome: str
) -> None:
    repo = make_repo(tmp_path)
    _with_check(repo)
    (repo / "page.html").write_text(f"Call {OLD}\n")
    more = [_write(f"Call {NEW}, with a logo\n", path="page.html"), *_again()] if then else []
    script = [
        _list((NUMBER, "in_progress")),
        _sed(OLD),
        *[_grep(OLD), *_done(answer)] * 2,
        *more,
        _call("shell", command=PASSES),
        *_met("It is done.", 5),
    ]
    session, _ = await _run(repo, script, goal_check="per_item")
    await wait_for_turn(session, 1, 9.0)
    assert _outcome(session) == outcome


def _again() -> list[Script]:
    return [
        _list((NUMBER, "in_progress")),
        _call("shell", command=PASSES),
        *_done("Yes: the logo is there."),
    ]


@pytest.mark.parametrize(
    ("edits", "read", "accepted"),
    [
        (["README.md"], "README.md", True),
        (["app.py", "README.md"], "README.md", True),  # one of the files edited is enough
        (["README.md"], "GUIDE.md", False),  # a different file
        (["app.py"], "GUIDE.md", False),
        (["page.html"], "page.html", True),  # a page as well
    ],
)
async def test_per_item_a_re_read_checks_what_was_edited(
    tmp_path: Path, edits: list[str], read: str, accepted: bool
) -> None:
    repo = make_repo(tmp_path)
    (repo / "GUIDE.md").write_text("guide\n")
    brain = [
        _list(("Write the notes", "in_progress")),
        *[_write("hello\n", path=path) for path in edits],
        _call("fs_read", path=read),
        _list(("Write the notes", "done")),
        _say("Yes: I re-read it against the request."),
    ]
    if not accepted:
        brain += [
            _call("shell", command=_python(f"print(open('{edits[0]}').read())")),
            _list(("Write the notes", "done")),
            _say("Yes: the script ran."),
        ]
    brain += [_call("fs_read", path=read), _say("Checked.")]
    session, _ = await _run(repo, brain, goal_check="per_item")
    await wait_for_turn(session, 1, 6.0)

    answers = [c.answer for c in _checks(session)]
    assert answers == (["closer"] if accepted else ["not_sure", "closer"])


@pytest.mark.parametrize("check_first", [True, False])
async def test_a_check_counts_only_when_it_ran_after_the_edit(
    tmp_path: Path, check_first: bool
) -> None:
    """A batch runs in the model's order (TD-5500): a check ahead of the edit saw the old work."""
    calls = [("fs_edit", {"path": "a.txt"}), ("browser_screenshot", {})]
    if check_first:
        calls.reverse()
    steps = TurnGoalSteps(Session(str(tmp_path)), "turn")
    steps.before_batch()
    results = [
        ToolResult(tool_call_id=name, name=name, status="success", output="ok") for name, _ in calls
    ]
    await steps.after_batch([], calls, results)
    assert steps.unchecked is check_first


#: A check that fails while the notes shout, and passes once they do not.
LOUD_CHECK = _python("import sys; sys.exit(3 if '!' in open('notes.py').read() else 0)")


async def test_per_item_yes_after_a_failing_check_reopens_with_the_exit_code(
    tmp_path: Path,
) -> None:
    """TD-5502: a check that exits non-zero is no check behind a yes, but it frees the edits."""
    repo = make_repo(tmp_path)
    session, _ = await _run(
        repo,
        [
            _list(("Write the notes", "in_progress")),
            _write("HELLO!!\n", path="notes.py"),
            _call("shell", command=LOUD_CHECK),
            _list(("Write the notes", "done")),
            _say("Yes: I ran the check."),
            _write("hello\n", path="notes.py"),
            _call("shell", command=LOUD_CHECK),
            _list(("Write the notes", "done")),
            _say("Yes: the check exits 0 now."),
            _call("shell", command=LOUD_CHECK),
            _say("Checked: the notes no longer shout."),
        ],
        goal_check="per_item",
    )
    await wait_for_turn(session, 1, 6.0)

    first, second = _checks(session)
    assert (first.scope, first.answer) == ("item", "not_sure")
    assert first.reason == "Yes, but the last check exited with code 3: I ran the check."
    assert (second.scope, second.answer) == ("item", "closer")
    reopened = next(i for i in _saved_items(session) if i.status == "in_progress" and i.note)
    assert reopened.note == "The last check exited with code 3"
    held = next(n for n in _notes(session) if n.startswith("[TST Desk] Reopened: Write the notes."))
    assert "the last one exited with code 3" in held
    assert "none ran" not in held
    # The edit that fixes what the check found ran at once.
    assert all(r.error_code != GATE_CODE for r in _results(session))
    assert (repo / "notes.py").read_text() == "hello\n"
    assert session.task_list[0].status == "done"


def _ran(name: str, output: str = "ok") -> ToolResult:
    return ToolResult(tool_call_id="c", name=name, status="success", output=output)


async def _step(steps: TurnGoalSteps, name: str, output: str = "ok", **arguments: Any) -> None:
    steps.before_batch()
    await steps.after_batch([], [(name, arguments)], [_ran(name, output)])


async def test_the_last_check_after_the_edit_is_the_one_that_counts(tmp_path: Path) -> None:
    steps = TurnGoalSteps(Session(str(tmp_path)), "turn")
    await _step(steps, "fs_edit", path="a.py")
    await _step(steps, "shell", "exit code: 0\n── stdout ──\nbuilt", command="npm run build")
    assert not steps.unchecked
    # The build passed, then the tests failed; what the command printed is
    # not its exit code.
    await _step(steps, "shell", "exit code: 1\n── stdout ──\nexit code: 0", command="npm test")
    assert steps.unchecked
    await _step(steps, "shell", "exit code: 0\n── stdout ──\n", command="npm test")
    assert not steps.unchecked


async def test_a_failing_check_ends_the_wait_a_not_sure_began(tmp_path: Path) -> None:
    steps = TurnGoalSteps(Session(str(tmp_path)), "turn")
    steps.needs_check = True
    await _step(steps, "shell", "exit code: 1\n── stdout ──\n", command="npm test")
    assert not steps.needs_check


async def test_a_check_moved_to_the_background_counts_when_it_ends(tmp_path: Path) -> None:
    session = Session(str(tmp_path))
    steps = TurnGoalSteps(session, "turn")

    async def kill() -> None:
        return None

    async def start(command: str) -> ShellJob:
        job = session.shell_jobs.new_job(command, kill)
        await session.shell_jobs.add(job)
        text = f"started background job {job.job_id} (pid 7)."
        await _step(steps, "shell", text, command=command)
        return job

    await _step(steps, "fs_edit", path="a.py")
    old = await start("npm run build")
    await _step(steps, "fs_edit", path="a.py")
    tests = await start("npm test")
    # Still running: nothing seen yet.
    await _step(steps, "shell_job_output", f"{tests.job_id}: running", job_id=tests.job_id)
    assert steps.unchecked
    assert steps.shortfall == "has not finished"
    # The build began before the last edit, so its result says nothing of it.
    await session.shell_jobs.finished(old, 0)
    await _step(steps, "shell_job_output", "exited", job_id=old.job_id)
    assert steps.unchecked
    await session.shell_jobs.finished(tests, 0)
    await _step(steps, "shell_job_output", "exited", job_id=tests.job_id)
    assert not steps.unchecked

    # A server started after the check passed takes nothing back.
    server = await start("npm run dev")
    await _step(steps, "shell_job_output", f"{server.job_id}: running", job_id=server.job_id)
    assert not steps.unchecked

    again = await start("npm test")
    await session.shell_jobs.finished(again, 2)
    await _step(steps, "shell_job_output", "exited", job_id=again.job_id)
    assert steps.unchecked
    assert steps.shortfall == "exited with code 2"


@pytest.mark.parametrize(
    ("reply", "says"),
    [
        ("No: the page still sho", "Reopened: Write the notes."),  # what the answer led to
        ("The page looks", 'You marked "Write the notes" done.'),  # no answer: asked again
    ],
)
async def test_a_cut_reply_passes_on_what_its_first_line_led_to(
    tmp_path: Path, reply: str, says: str
) -> None:
    """TD-5502: the go-on and the gate's note reach the model as one message."""
    repo = make_repo(tmp_path)
    session, mock = await _run(
        repo,
        [
            _list(("Write the notes", "done")),
            Script(kind="text", content=reply, finish_reason="length"),
            _list(("Write the notes", "done")),
            _say("Yes: the script printed hello."),
            _call("fs_read", path="notes.txt"),
            _say("Checked: one line."),
        ],
        goal_check="per_item",
    )
    await wait_for_turn(session, 1, 6.0)

    sent = [m for m in mock.calls if m.model == "test-brain"][2].messages
    assert [m.role for m in sent[-2:]] == ["assistant", "user"]
    text = content_as_text(sent[-1].content)
    assert says in text
    assert "go on from where it stopped" in text


@pytest.mark.parametrize(
    ("name", "arguments", "expected"),
    [
        ("shell", {"command": "pytest -q"}, True),
        ("shell", {"command": "cat notes.txt"}, False),
        ("browser_screenshot", {}, True),
        ("desktop_screenshot", {}, True),
        ("browser_click", {"selector": "#go"}, True),
        ("fs_read", {"path": "notes.txt"}, False),
        ("fs_grep", {"pattern": "hello"}, False),
        ("fs_edit", {"path": "notes.txt"}, False),
        ("task_list", {}, False),
        ("web_fetch", {"url": "https://example.com"}, False),
        ("consult", {"question": "ok?", "images": ["shot.png"]}, False),
        ("delegate", {"task": "test it"}, False),
    ],
)
def test_what_counts_as_a_check(
    tmp_path: Path, name: str, arguments: dict[str, Any], expected: bool
) -> None:
    assert is_check(name, arguments, tmp_path) is expected


def test_per_item_is_the_default() -> None:
    assert LoopConfig().goal_check == "per_item"
    assert LoopConfig(goal_check="per_change").goal_check == "per_change"
    with pytest.raises(ValueError):
        LoopConfig.model_validate({"goal_check": "per_step"})


async def test_the_goal_note_asks_for_a_punch_list_by_default(tmp_path: Path) -> None:
    """Under ``loop.review: punch_list`` the first write's refusal asks for every
    concrete thing the request names, as the todo loop's own ask does (TD-5482)."""
    repo = make_repo(tmp_path)
    session, _ = await _run(
        repo,
        [
            _write("hello\n"),
            _list(("Write the notes", "in_progress")),
            _write("hello\n"),
            _say("Closer: I read it back and it says hello."),
            *FINISH,
        ],
        review="punch_list",
    )
    await wait_for_turn(session, 1, 6.0)

    assert _results(session)[0].output == PUNCH_NO_GOAL
    assert "every concrete thing" in PUNCH_NO_GOAL and "placement" in PUNCH_NO_GOAL
    assert PUNCH_NO_GOAL != NO_GOAL


async def test_the_edits_of_a_cut_off_helper_still_need_a_check(tmp_path: Path) -> None:
    """TD-5501: its result is an error, but what it wrote before it stopped is there."""
    steps = TurnGoalSteps(Session(str(tmp_path)), "turn", goal_check="per_change")
    steps.before_batch()
    stopped = ToolResult(
        tool_call_id="c",
        name="delegate",
        status="error",
        output="Stopped before finishing: a cap.",
        error_code=STOPPED_CODE,
    )
    await steps.after_batch([], [("delegate", {"task": "write it"})], [stopped])
    assert steps.unchecked
    assert steps.pending == "step"


async def test_a_helper_that_never_ran_changed_nothing(tmp_path: Path) -> None:
    steps = TurnGoalSteps(Session(str(tmp_path)), "turn", goal_check="per_change")
    steps.before_batch()
    refused = ToolResult(
        tool_call_id="c",
        name="delegate",
        status="error",
        output="Refused",
        error_code="delegate_nested",
    )
    await steps.after_batch([], [("delegate", {"task": "write it"})], [refused])
    assert not steps.unchecked and steps.pending is None
