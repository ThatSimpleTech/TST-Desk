"""Whose request a turn works on, and what holds it to that (TD-5604)."""

from __future__ import annotations

import ast
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import tstd
from tests.test_delegate import _bind_runtime, _parent_dispatcher, _workspace
from tests.test_todo_loop import _call, _say
from tstd.config import LoopConfig
from tstd.goal_steps import GATE_CODE
from tstd.mock import MockProvider, Script
from tstd.protocol import TaskList, TaskListItem, TodoLoop, ToolCall, ToolResult
from tstd.provider import ChatMessage, content_as_text
from tstd.session import Session
from tstd.task_list import pins_list
from tstd.todo_loop import TurnTodoLoop, request_messages
from tstd.tools.delegate import run_worker_child
from tstd.turn_owner import OWNS_REQUEST, TurnOwner, follows_its_chat, owns_request, turn_owner
from tstd.turn_rules import TurnRules, rules_of_helper

pytestmark = pytest.mark.goal_gate


def _session(kind: TurnOwner) -> Session:
    session = Session("/tmp/ws")
    session.autonomy = kind == "charter_run"
    if kind == "helper_changes":
        session.delegate_depth, session.helper_kind = 1, "changes"
    elif kind == "helper_reads":
        session.delegate_depth, session.helper_kind = 1, "reads"
    elif kind == "helper_check":
        session.delegate_depth, session.helper_kind = 1, "check"
    session.engine = "grok" if kind == "grok" else "native"
    return session


@pytest.mark.parametrize(
    ("kind", "own", "follows"),
    [
        ("chat", True, False),
        ("grok", True, False),
        ("charter_run", True, False),
        ("helper_changes", True, False),
        ("helper_reads", True, True),
        ("helper_check", False, True),
    ],
)
def test_whose_request_each_kind_works_on(kind: TurnOwner, own: bool, follows: bool) -> None:
    session = _session(kind)

    assert turn_owner(session) == kind
    assert owns_request(session) is own
    assert follows_its_chat(session) is follows


def test_a_scheduled_job_is_a_chat_and_a_runs_helper_is_a_helper() -> None:
    job = _session("chat")
    job.scheduled_run = True
    assert turn_owner(job) == "chat"

    for kind in ("helper_changes", "helper_reads", "helper_check"):
        helper = _session(kind)
        helper.autonomy = True
        assert turn_owner(helper) == kind


@pytest.mark.parametrize(
    ("kind", "shown"),
    [
        ("chat", True),
        ("charter_run", True),
        ("helper_changes", True),
        ("helper_reads", False),
        ("helper_check", False),
    ],
)
def test_only_a_helper_without_a_list_is_not_shown_one(kind: TurnOwner, shown: bool) -> None:
    """An unattended run and a writing helper are shown their list; read-only helpers are not."""
    session = _session(kind)
    session.task_list = [TaskListItem(content="Header", status="pending")]
    session.todo_loop = TurnTodoLoop(session, message="Build it.")
    last = request_messages(session, [ChatMessage(role="user", content="Go.")])[-1]

    assert pins_list(session) is shown
    assert ("Header" in content_as_text(last.content)) is shown


#: Who else asks for an unattended run and for a helper, and what they want to know. A question
#: about the goal, the list, the review rounds or the outcome is ``owns_request``.
_OTHER_QUESTIONS = {
    "loop.agent_loop": "what an unattended run may use, and who gets the workflow note",
    "loop._watches_repeats": "whether the progress guard watches and warns on repeated calls",
    "scheduler.proposals._refuse_unattended": "whether somebody is there to answer a proposal",
    "session.__init__": "sets both",
    "todo_loop._waiting_for_person": "whether a person is asked at the end of this turn",
    "tools.ask_user.ask_user": "whether somebody is there to answer",
    "tools.delegate._child_loop": "sets both",
    "tools.exit_plan.exit_plan_mode": "whether somebody is there to read a plan",
    "tools.shell_background._ends_with": "with what a command in the background ends",
    "turn_owner.turn_owner": "the one place",
    "turn_wait._may_wake": "whether the app may begin a turn by itself",
}


def _ask_both() -> Iterator[str]:
    """The functions that look at both marks themselves, each without those inside it."""
    root = Path(tstd.__file__).parent
    for path in root.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "delegate_depth" not in text:
            continue
        module = ".".join(path.relative_to(root).with_suffix("").parts)
        for found in ast.walk(ast.parse(text)):
            if not isinstance(found, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            if {"autonomy", "delegate_depth"} <= set(_names(found)):
                yield f"{module}.{found.name}"


def _names(node: ast.AST) -> Iterator[str]:
    """The attributes in *node*, also those that ``getattr`` names."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        if isinstance(child, ast.Attribute):
            yield child.attr
        elif isinstance(child, ast.Constant) and isinstance(child.value, str):
            yield child.value
        yield from _names(child)


def test_one_place_says_whose_request_it_is() -> None:
    assert set(_ask_both()) == set(_OTHER_QUESTIONS)


def test_repeat_guard_keeps_its_own_predicate_when_charter_runs_flip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tstd.loop import _watches_repeats

    monkeypatch.setattr("tstd.turn_owner.OWNS_REQUEST", {**OWNS_REQUEST, "charter_run": True})
    assert _watches_repeats(_session("chat")) is True
    assert _watches_repeats(_session("charter_run")) is False
    assert _watches_repeats(_session("helper_changes")) is False


# ── A helper's loop ──────────────────────────────────────────────────────

GOAL = {"request": "Two pages.", "quality": "Both greet.", "check": "Read both."}
PAGE = {"path": "page.html", "content": "<h1>Hi</h1>"}
TEST = {"path": "test.html", "content": "<p>test</p>"}


def _list(status: str, **extra: Any) -> Script:
    return _call("task_list", tasks=[{"content": "Write both", "status": status}], **extra)


def _batch(*calls: tuple[str, dict[str, Any]]) -> Script:
    return Script(kind="tool_call", tool_batch=tuple((n, json.dumps(a)) for n, a in calls))


async def _help(tmp_path: Path, *replies: Script) -> tuple[str, MockProvider, Session]:
    parent = Session(str(_workspace(tmp_path)))
    mock = MockProvider(sequences={"test-worker": list(replies)})
    runtime = _bind_runtime(parent, _parent_dispatcher(Path(parent.workspace_path)), mock)
    runtime.config.loop = LoopConfig()
    report = await run_worker_child(parent=parent, task="Write page.html and test.html.")
    return report, mock, parent


def _last(mock: MockProvider, n: int) -> str:
    return content_as_text(mock.calls[n].messages[-1].content)


async def test_a_helper_that_follows_its_chat_is_held_to_nothing(tmp_path: Path) -> None:
    child = _session("helper_check")
    assert await rules_of_helper(child, LoopConfig(), "run-1", "Check it.") is None
    assert child.todo_loop is None and child.goal_steps is None

    parent = Session(str(_workspace(tmp_path)))
    mock = MockProvider(
        sequences={
            "test-worker": [
                _call("fs_read", path="notes.md"),
                _say("VERDICT: confirmed\nLooks right."),
            ]
        }
    )
    runtime = _bind_runtime(parent, _parent_dispatcher(Path(parent.workspace_path)), mock)
    runtime.config.loop = LoopConfig()
    from tstd.tools.delegate import ChildTask, run_child_task

    done = await run_child_task(
        parent, ChildTask(task="Check notes.md.", kind="research", source="check")
    )
    assert done.summary == "VERDICT: confirmed\nLooks right."
    assert [m.role for m in mock.calls[-1].messages] == ["system", "user", "assistant", "tool"]
    assert not any("[TST Desk]" in _last(mock, n) for n in range(len(mock.calls)))


async def test_a_helper_with_its_own_request_takes_every_step(tmp_path: Path) -> None:
    report, mock, parent = await _help(
        tmp_path,
        # No goal yet: the write comes back unrun, the read beside it runs.
        _batch(("fs_write", PAGE), ("fs_read", {"path": "notes.md"})),
        _list("in_progress", goal=GOAL),
        _batch(("fs_write", PAGE), ("fs_write", TEST)),
        _call("shell", command="cat page.html test.html"),
        _list("done"),
        _say("Yes: both say what they should."),
        _call("shell", command="test -s page.html && test -s test.html"),
        _say("Both are there.\n\nGoal: met"),
    )

    held, read = mock.calls[1].messages[-2:]
    assert "Not run: write the goal first" in content_as_text(held.content)
    assert content_as_text(read.content) == "1: hello from notes"
    assert "[in progress] Write both" in _last(mock, 2)
    assert "Does it do its own part of the goal" in content_as_text(
        mock.calls[5].messages[-2].content
    )
    assert "Review round 1" in _last(mock, 6)
    assert len(mock.calls) == 8
    assert report == "Both are there.\n\nOutcome: checked."
    # The chat has the answer to each workspace call, and nothing of the helper's
    # internal list, goal-gate refusals, or review rounds (TD-5604).
    events = parent.event_log.all_events
    tool_calls = [e for e in events if isinstance(e, ToolCall)]
    results = [e for e in events if isinstance(e, ToolResult)]
    assert not any(c.name == "task_list" for c in tool_calls)
    assert not any(r.error_code == GATE_CODE for r in results)
    assert [c.tool_call_id for c in tool_calls] == [r.tool_call_id for r in results]
    assert [c.name for c in tool_calls] == ["fs_read", "fs_write", "fs_write", "shell", "shell"]
    assert not any(isinstance(e, TaskList | TodoLoop) for e in events)
    assert parent.task_list == [] and parent.todo_loop is None


async def test_the_rules_say_how_a_helpers_job_came_out(tmp_path: Path) -> None:
    child = _session("helper_changes")
    child.workspace_path = str(tmp_path)
    rules = await rules_of_helper(child, LoopConfig(), "run-1", "Write it.")

    assert isinstance(rules, TurnRules)
    assert child.todo_loop is rules.todo and child.goal_steps is rules.steps
    assert rules.ending() is None
    rules.todo.touched = True
    ending = rules.ending()
    assert ending is not None and ending.outcome == "unchecked"
