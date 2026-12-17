"""The goal comes first, and each changing step is compared with it (TD-5466).

Loop tests run the real agent loop against the scripted mock provider in a
git workspace, so the checkpoints an undo restores from are real.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.test_checkpoint import make_repo
from tests.test_dispatch import make_config, start_loop, wait_for_turn
from tests.test_shell_tools import make_shell_dispatcher
from tstd.config import LoopConfig, LoopEnforcement
from tstd.goal_steps import (
    CHECK_FIRST,
    GATE_CODE,
    MAX_ASKS,
    NO_GOAL,
    UNDONE,
    read_answer,
    step_question,
)
from tstd.mock import MockProvider, Script
from tstd.protocol import GoalCheck, TaskListItem, TodoLoop, WorkGoal
from tstd.protocol import ToolResult as ToolResultEvent
from tstd.provider import content_as_text
from tstd.router import TierRouter
from tstd.session import Session
from tstd.task_list import carry_text, pinned_text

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


def _write(content: str, text: str = "", path: str = "notes.txt") -> Script:
    return _call("fs_write", text, path=path, content=content)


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
) -> tuple[Session, MockProvider]:
    session = Session(str(workspace))
    dispatcher = make_shell_dispatcher(workspace)
    mock = MockProvider(sequences={"test-brain": brain})
    config = make_config().model_copy(update={"loop": LoopConfig(enforcement=mode)})
    await start_loop(
        session, TierRouter(lead_turns=80), mock, config, dispatcher.registry, dispatcher
    )
    await session.add_user_message(message)
    return session, mock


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
            *FINISH,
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
    assert sum("did your last change bring the project closer" in tail for tail in tails) == 4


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


async def test_not_sure_runs_the_check_before_more_edits(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    session, _ = await _run(
        repo,
        [
            _list(("Write the notes", "in_progress")),
            _write("hello\n"),
            _write("hello again\n", "Not sure: I have not read it back yet."),
            _call("fs_read", path="notes.txt"),
            _write("hello\n"),
            _say("Closer: read back, one line."),
            *FINISH,
        ],
    )
    await wait_for_turn(session, 1, 6.0)

    assert _checks(session)[0].answer == "not_sure"
    held = [r for r in _results(session) if r.error_code == GATE_CODE]
    assert len(held) == 1
    assert held[0].output == CHECK_FIRST.format(check=" (read it back)")
    # After the read, the next write ran.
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
    ],
)
def test_reading_the_answer(text: str, scope: str, expected: tuple[str, str, bool] | None) -> None:
    assert read_answer(text, scope) == expected  # type: ignore[arg-type]


def test_the_question_names_the_goal_and_asks_for_evidence() -> None:
    question = step_question(WorkGoal(**GOAL))
    assert "Goal: A notes file that says hello" in question
    assert "closer, not closer, or not sure" in question
    assert "If you have not checked yet, the answer is not sure" in question
    assert "not closer, keep: <why>" in question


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
