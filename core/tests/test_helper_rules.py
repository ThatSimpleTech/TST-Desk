"""Helpers with their own request, research comparison, keep-warm and silence (TD-5604, TD-5596)."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from tests.test_delegate import _bind_runtime, _parent_dispatcher, _workspace
from tests.test_keep_warm import Clock, Remembering, _config, _settle
from tests.test_todo_loop import _call, _say
from tests.test_turn_checks import PYTHON
from tstd import keep_warm
from tstd.config import DelegateConfig, KeepPromptWarmRule, LoopConfig, ModelConfig
from tstd.cost import CostTracker
from tstd.last_request import FullReads
from tstd.mock import MockProvider, Script
from tstd.protocol import (
    AssistantDelta,
    AssistantModel,
    AssistantRetract,
    CostUpdate,
    GoalCheck,
    TaskList,
    TodoLoop,
    TurnComplete,
)
from tstd.provider import ChatCompletionRequest, ProviderError, StreamChunk, content_as_text
from tstd.session import Session
from tstd.tools import create_registry
from tstd.tools.delegate import (
    RESEARCH_CHILD_TOOLS,
    WORKER_CHILD_TOOLS,
    ChildTask,
    run_child_task,
    run_worker_child,
    worker_child_registry,
)
from tstd.tools.delegate_child import WorkerLimits
from tstd.tools.registry import Tool
from tstd.turn_owner import follows_its_chat, owns_request, turn_owner
from tstd.undo_calls import ChatUndo

pytestmark = pytest.mark.goal_gate

GOAL = {"request": "Write page.html and test.html.", "quality": "Both exist.", "check": "cat both"}
PAGE = {"path": "page.html", "content": "<h1>Hi</h1>\n"}
TEST = {"path": "test.html", "content": "<p>test</p>\n"}


def _list(
    status: str, content: str = "Write both", *, note: str | None = None, **extra: Any
) -> Script:
    item: dict[str, Any] = {"content": content, "status": status}
    if note is not None:
        item["note"] = note
    return _call("task_list", tasks=[item], **extra)


def _batch(*calls: tuple[str, dict[str, Any]]) -> Script:
    return Script(kind="tool_call", tool_batch=tuple((n, json.dumps(a)) for n, a in calls))


def _last_user(mock: MockProvider, index: int) -> str:
    return content_as_text(mock.calls[index].messages[-1].content)


def _offered_names(call: ChatCompletionRequest) -> set[str]:
    return {t.function.name for t in (call.tools or []) if t.function is not None}


def _worker_config(rule: KeepPromptWarmRule | None = None) -> ModelConfig:
    """Worker tier with cache-read pricing and optional keep_prompt_warm rule."""
    config = _config(None)
    prices = {"input_price": 0.3, "output_price": 1.2, "cache_read_price": 0.006}
    worker = config.tier("worker").model_copy(update=prices)
    preset = config.presets["test"].model_copy(update={"worker": worker})
    warm = [rule] if rule is not None else []
    return config.model_copy(update={"presets": {"test": preset}, "keep_prompt_warm": warm})


class _WorkerRemembering(Remembering):
    """Remembering provider keyed on test-worker instead of test-brain."""

    def __init__(self, clock: Clock, replies: list[Script]) -> None:
        super().__init__(clock, [])
        self._sequences["test-worker"] = list(replies)

    async def chat_completion_stream(
        self, request: ChatCompletionRequest
    ) -> AsyncIterator[StreamChunk | ProviderError]:
        usage = self._usage(request, 20)
        async for chunk in MockProvider.chat_completion_stream(self, request):
            if isinstance(chunk, StreamChunk) and chunk.usage is not None:
                chunk = replace(chunk, usage=usage)
            yield chunk


# ── 1. Helper kinds and tool lists ───────────────────────────────────────


def test_helper_kinds_split_between_changes_and_reads() -> None:
    assert "task_list" in WORKER_CHILD_TOOLS
    assert "task_list" not in RESEARCH_CHILD_TOOLS

    writer = Session("/tmp/ws")
    writer.delegate_depth = 1
    writer.helper_kind = "changes"
    assert turn_owner(writer) == "helper_changes"
    assert owns_request(writer) is True
    assert follows_its_chat(writer) is False

    reader = Session("/tmp/ws")
    reader.delegate_depth = 1
    reader.helper_kind = "reads"
    assert turn_owner(reader) == "helper_reads"
    assert owns_request(reader) is True
    assert follows_its_chat(reader) is True

    checker = Session("/tmp/ws")
    checker.delegate_depth = 1
    checker.helper_kind = "check"
    assert turn_owner(checker) == "helper_check"
    assert owns_request(checker) is False
    assert follows_its_chat(checker) is True


def test_worker_registry_offers_task_list_only_to_writing_helpers() -> None:
    parent = create_registry()
    assert worker_child_registry(parent, "worker").get("task_list") is not None
    assert worker_child_registry(parent, "research").get("task_list") is None


# ── 2. Coding helper: list, check, review, outcome report, zero chat leaks ──


async def test_coding_helper_gets_list_review_and_checked_report_silently(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    parent = Session(str(ws))
    parent.undo = ChatUndo(parent, tmp_path / "data")
    mock = MockProvider(
        sequences={
            "test-worker": [
                # First write without a goal comes back unrun; read beside it runs.
                _batch(("fs_write", PAGE), ("fs_read", {"path": "notes.md"})),
                _list("in_progress", goal=GOAL),
                _batch(("fs_write", PAGE), ("fs_write", TEST)),
                _call("shell", command="cat page.html test.html"),
                _list("done"),
                _say("Yes, both files exist and were read.\n\nWrote page.html and test.html."),
                # Review round 1 checks the work and confirms Goal: met without repeating prose.
                _call("shell", command="test -s page.html && test -s test.html"),
                _say("Goal: met"),
            ]
        }
    )
    runtime = _bind_runtime(parent, _parent_dispatcher(ws), mock)
    runtime.config.loop = LoopConfig()

    done = await run_child_task(
        parent, ChildTask(task="Write page.html and test.html.", call_id="c-code")
    )

    assert done.stopped is None
    # Keeps the helper's real summary, strips Goal: met, and reports checked.
    assert "Wrote page.html and test.html." in done.summary
    assert "checked" in done.summary.lower()
    assert "Goal: met" not in done.summary
    # Goal gate, pinned list, item question, and review round all ran on the child.
    held, read = mock.calls[1].messages[-2:]
    assert "Not run: write the goal first" in content_as_text(held.content)
    assert content_as_text(read.content) == "1: hello from notes"
    assert "[in progress] Write both" in _last_user(mock, 2)
    assert "Does it do its own part of" in content_as_text(mock.calls[5].messages[-2].content)
    assert "Review round 1" in _last_user(mock, 6)
    # task_list was offered and worded for enforce/punch_list.
    assert "task_list" in _offered_names(mock.calls[0])
    task_def = next(
        t.function
        for t in (mock.calls[0].tools or [])
        if t.function and t.function.name == "task_list"
    )
    assert "Without a goal, changes come back unrun" in task_def.description
    # Zero visibility of the helper's list, review rounds, or Goal: met to the user.
    events = parent.event_log.all_events
    assert not any(
        isinstance(
            e,
            TaskList
            | TodoLoop
            | GoalCheck
            | AssistantDelta
            | AssistantModel
            | AssistantRetract
            | TurnComplete,
        )
        for e in events
    )
    assert parent.task_list == [] and parent.work_goal is None and parent.todo_loop is None
    transcript_replies = [s.text for s in done.steps if s.kind == "reply"]
    assert all("Goal:" not in t for t in transcript_replies)
    assert all("Yes, both files exist" not in t for t in transcript_replies)
    assert any("Wrote page.html and test.html." in t for t in transcript_replies)


async def test_coding_helper_reports_what_is_missing_when_check_fails(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    (ws / "check.py").write_text(
        "import sys; print('FAIL: broken'); sys.exit(1)\n", encoding="utf-8"
    )
    parent = Session(str(ws))
    mock = MockProvider(
        sequences={
            "test-worker": [
                _list("in_progress", content="Fix module", goal=GOAL),
                _call("fs_write", path="mod.py", content="x = 1\n"),
                _call("shell", command=f"{PYTHON} check.py"),
                _list("blocked", content="Fix module", note="check.py still fails"),
                _say("Wrote mod.py, but check.py fails."),
                # Review round 1 re-runs failing check and reports what is missing.
                _call("shell", command=f"{PYTHON} check.py"),
                _say("Goal: needs the user, check.py still fails on mod.py"),
                # Asked once whether it can fix it itself; answers needs_user again.
                _say("Goal: needs the user, check.py still fails on mod.py"),
            ]
        }
    )
    runtime = _bind_runtime(parent, _parent_dispatcher(ws), mock)
    runtime.config.loop = LoopConfig(review_rounds=1)

    done = await run_child_task(parent, ChildTask(task="Fix mod.py and pass check.py."))

    assert done.stopped is None
    assert "Wrote mod.py, but check.py fails." in done.summary
    assert "Outcome: checked" not in done.summary
    assert "Outcome: not finished" in done.summary
    assert "check failed:" in done.summary and "check.py" in done.summary
    assert "Goal:" not in done.summary


async def test_coding_helper_no_answer_preserves_work_when_review_call_fails(
    tmp_path: Path,
) -> None:
    ws = _workspace(tmp_path)
    parent = Session(str(ws))
    mock = MockProvider(
        sequences={
            "test-worker": [
                _list("in_progress", content="Write page", goal=GOAL),
                _call("fs_write", **PAGE),
                _call("shell", command="cat page.html"),
                _list("done", content="Write page"),
                _say("Yes, page.html was printed."),
                _say("Wrote page.html."),
                # Review round 1 call fails at the provider: no_answer should preserve the work.
                Script(
                    kind="error",
                    content="provider hiccup",
                    error_code="server_error",
                    status_code=500,
                ),
            ]
        }
    )
    runtime = _bind_runtime(parent, _parent_dispatcher(ws), mock)
    runtime.config.loop = LoopConfig()

    done = await run_child_task(parent, ChildTask(task="Write page.html."))

    assert done.stopped is None
    assert "Wrote page.html." in done.summary
    assert "not checked" in done.summary.lower()


async def test_coding_helper_before_files_isolated_from_parent(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    parent = Session(str(ws))
    parent.undo = ChatUndo(parent, tmp_path / "data")
    # Seed a parent before/ folder to prove the helper never wipes it.
    parent_before = parent.scratch_path / "before"
    parent_before.mkdir(parents=True)
    (parent_before / "parent.txt").write_text("parent older\n", encoding="utf-8")

    (ws / "a.txt").write_text("v0\n", encoding="utf-8")
    mock = MockProvider(
        sequences={
            "test-worker": [
                _list("in_progress", content="Edit a.txt", goal=GOAL),
                _call("fs_write", path="a.txt", content="v1\n"),
                _call("shell", command="cat a.txt"),
                _list("done", content="Edit a.txt"),
                _say("Yes, a.txt has v1."),
                _say("Updated a.txt to v1."),
                # Review round 1 edits a.txt to v2, starting round 2 (which writes before-*).
                _call("fs_write", path="a.txt", content="v2\n"),
                _call("shell", command="cat a.txt"),
                _say("Updated a.txt to v2.\n\nGoal: met"),
                # Review round 2 changes nothing -> ends clean.
                _call("shell", command="cat a.txt"),
                _say("Goal: met"),
            ]
        }
    )
    runtime = _bind_runtime(parent, _parent_dispatcher(ws), mock)
    runtime.config.loop = LoopConfig()

    done = await run_child_task(parent, ChildTask(task="Update a.txt."))

    assert done.stopped is None
    assert "checked" in done.summary.lower()
    # Parent's before/ folder is untouched.
    assert (parent_before / "parent.txt").read_text(encoding="utf-8") == "parent older\n"
    # Helper's own before-<id> folder was cleaned up at exit.
    assert list(parent.scratch_path.glob("before-*")) == []


# ── 3. Research helper: ONE comparison, NO to-do list ────────────────────


async def test_research_helper_gets_one_comparison_and_no_list(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    parent = Session(str(ws))
    mock = MockProvider(
        sequences={
            "test-worker": [
                _call("fs_read", path="notes.md"),
                _say("notes.md says hello from notes."),
                _say("Goal: met"),
            ]
        }
    )
    runtime = _bind_runtime(parent, _parent_dispatcher(ws), mock)
    runtime.config.loop = LoopConfig()

    done = await run_child_task(
        parent, ChildTask(task="Read notes.md and report its contents.", kind="research")
    )

    assert done.stopped is None
    assert len(mock.calls) == 3
    assert "task_list" not in _offered_names(mock.calls[0])
    # Comparison was asked once on call 2, with no ask for a todo list.
    assert "compare" in _last_user(mock, 2).lower()
    assert "todo list" not in _last_user(mock, 2).lower()
    assert not any(
        "task_list" in content_as_text(m.content) for c in mock.calls for m in c.messages
    )
    # Clean summary preserved; Goal: met stripped from summary and transcript.
    assert done.summary == "notes.md says hello from notes."
    assert all("Goal:" not in s.text for s in done.steps)
    # Parent log has zero TodoLoop/TaskList/GoalCheck events.
    assert not any(
        isinstance(e, TaskList | TodoLoop | GoalCheck) for e in parent.event_log.all_events
    )


async def test_research_helper_reports_missing_without_creating_a_list(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    parent = Session(str(ws))
    mock = MockProvider(
        sequences={
            "test-worker": [
                _call("fs_read", path="notes.md"),
                _say("notes.md says hello from notes."),
                _say("Goal: not met, missing.md does not exist"),
            ]
        }
    )
    runtime = _bind_runtime(parent, _parent_dispatcher(ws), mock)
    runtime.config.loop = LoopConfig()

    done = await run_child_task(
        parent, ChildTask(task="Read notes.md and missing.md.", kind="research")
    )

    assert done.stopped is None
    # Strictly ONE comparison: does not loop or create a task list.
    assert len(mock.calls) == 3
    assert "notes.md says hello from notes." in done.summary
    assert "missing.md does not exist" in done.summary
    assert "Goal:" not in done.summary


async def test_research_helper_can_read_more_during_comparison_and_replace_reply(
    tmp_path: Path,
) -> None:
    ws = _workspace(tmp_path)
    (ws / "extra.md").write_text("second file\n", encoding="utf-8")
    parent = Session(str(ws))
    mock = MockProvider(
        sequences={
            "test-worker": [
                _call("fs_read", path="notes.md"),
                _say("notes.md says hello from notes."),
                # During comparison, helper notices it missed extra.md and reads it.
                _call("fs_read", path="extra.md"),
                _say("New reply:\nnotes.md says hello; extra.md says second file.\n\nGoal: met"),
            ]
        }
    )
    runtime = _bind_runtime(parent, _parent_dispatcher(ws), mock)
    runtime.config.loop = LoopConfig()

    done = await run_child_task(
        parent, ChildTask(task="Read notes.md and extra.md.", kind="research")
    )

    assert done.stopped is None
    assert len(mock.calls) == 4
    assert done.summary == "notes.md says hello; extra.md says second file."
    assert "Goal:" not in done.summary and "New reply" not in done.summary


# ── 4. Helper keep-warm during command waits (row 3.1) ───────────────────


async def test_helper_command_wait_keeps_prompt_warm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    monkeypatch.setattr(keep_warm, "_now", clock.time)
    monkeypatch.setattr(keep_warm, "_sleep", clock.sleep)
    keep_warm._OFF.clear()

    ws = _workspace(tmp_path)
    parent = Session(str(ws))
    dispatcher = _parent_dispatcher(ws)
    gate = asyncio.Event()
    started = asyncio.Event()

    dispatcher.registry.register(
        Tool(
            name="slow_cmd",
            description="Slow command.",
            parameters={"type": "object", "properties": {}},
        )
    )

    async def slow_cmd(**_kwargs: object) -> str:
        started.set()
        await gate.wait()
        return "done"

    dispatcher.register_handler("slow_cmd", slow_cmd)
    # Give worker access to slow_cmd on delegate's CHILD_TOOLS table.
    monkeypatch.setitem(
        __import__("tstd.tools.delegate_child", fromlist=["CHILD_TOOLS"]).CHILD_TOOLS,
        "worker",
        (*WORKER_CHILD_TOOLS, "slow_cmd"),
    )

    rule = KeepPromptWarmRule(host="mock.local", models=["test-worker"])
    config = _worker_config(rule)
    config.loop = LoopConfig(enforcement="off")
    provider = _WorkerRemembering(
        clock,
        [
            Script(kind="tool_call", tool_name="slow_cmd", tool_arguments="{}"),
            Script(kind="text", content="Command finished."),
        ],
    )
    parent.config = config
    runtime = _bind_runtime(parent, dispatcher, provider)
    runtime.config = config
    parent.cost_tracker = CostTracker(config)
    parent.cost_tracker.full_reads = FullReads()
    parent_reads_touched: list[tuple[str, str, float]] = []
    monkeypatch.setattr(
        parent.cost_tracker.full_reads,
        "answering",
        lambda server, model, now: parent_reads_touched.append((server, model, now)),
    )
    # Parent has its own KeepWarm; helper must not clobber it.
    parent_keeper = keep_warm.KeepWarm(parent, parent.cost_tracker, config)
    parent.cost_tracker.keep_warm = parent_keeper

    task = asyncio.create_task(run_worker_child(parent=parent, task="Run slow_cmd."))
    await asyncio.wait_for(started.wait(), 5.0)
    await _settle()
    # Twelve minutes pass while helper's slow_cmd runs -> 3 keep-warm calls (at 4, 8, 12 min).
    await clock.on(720)
    gate.set()
    report = await asyncio.wait_for(task, 5.0)

    assert report == "Command finished."
    small = provider.small_calls()
    assert len(small) == 3
    first = provider.calls[0]
    for call in small:
        assert (call.max_tokens, call.stream) == (1, False)
        assert call.one_try and call.aside
        assert call.model == "test-worker"
        assert call.messages == first.messages and call.tools == first.tools
    # Next helper call after the 12-minute wait was remembered by the provider.
    worker_calls = [c for c in parent.cost_tracker.calls if c.source == "worker"]
    assert len(worker_calls) == 2
    assert (worker_calls[-1].cached_prompt_tokens or 0) > 0.9 * worker_calls[-1].prompt_tokens
    # Keep-warm calls recorded with source="keep" and worker_id, in session_cost, not turn_cost.
    kept = [c for c in parent.cost_tracker.calls if c.source == keep_warm.SOURCE]
    assert len(kept) == 3
    assert all(c.worker_id is not None and c.cost > 0 for c in kept)
    assert parent.cost_tracker.turn_cost() == pytest.approx(
        sum(c.cost for c in worker_calls), abs=1e-6
    )
    assert parent.cost_tracker.session_cost() == pytest.approx(
        sum(c.cost for c in [*worker_calls, *kept]), abs=1e-6
    )
    # Parent's CostUpdate received the updates, and parent's own KeepWarm was untouched.
    assert parent.cost_tracker.keep_warm is parent_keeper
    assert parent_reads_touched == []
    assert any(isinstance(e, CostUpdate) for e in parent.event_log.all_events)
    assert not any(isinstance(e, AssistantDelta) for e in parent.event_log.all_events)
    keep_warm._OFF.clear()


# ── 5. Additional edge cases ─────────────────────────────────────────────


async def test_named_writing_worker_gets_task_list_and_checked_report(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    agents = ws / ".tst" / "agents"
    agents.mkdir(parents=True)
    (agents / "coder.md").write_text(
        "---\nname: coder\ndescription: Edits files\ntools: [fs_read, fs_write, shell]\n---\n"
        "Be brief.\n",
        encoding="utf-8",
    )
    parent = Session(str(ws))
    mock = MockProvider(
        sequences={
            "test-worker": [
                _list("in_progress", content="Write out.txt", goal=GOAL),
                _call("fs_write", path="out.txt", content="ok\n"),
                _call("shell", command="cat out.txt"),
                _list("done", content="Write out.txt"),
                _say("Yes, out.txt says ok.\n\nWrote out.txt."),
                _call("shell", command="test -s out.txt"),
                _say("Goal: met"),
            ]
        }
    )
    runtime = _bind_runtime(parent, _parent_dispatcher(ws), mock)
    runtime.config.loop = LoopConfig()

    done = await run_child_task(parent, ChildTask(task="Write out.txt.", agent="coder"))

    assert done.stopped is None
    assert "task_list" in _offered_names(mock.calls[0])
    assert "Wrote out.txt." in done.summary
    assert "Outcome: checked." in done.summary
    assert "Goal:" not in done.summary


async def test_coding_helper_without_check_reports_not_checked(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    parent = Session(str(ws))
    mock = MockProvider(
        sequences={
            "test-worker": [
                _list("in_progress", content="Write page", goal=GOAL),
                _call("fs_write", **PAGE),
                _call("fs_read", path="page.html"),
                _list("done", content="Write page"),
                _say("Yes, page.html was read.\n\nWrote page.html."),
                # Review round 1 runs no check (nudged once, still runs no check).
                _say("Goal: met"),
                _say("Goal: met"),
            ]
        }
    )
    runtime = _bind_runtime(parent, _parent_dispatcher(ws), mock)
    runtime.config.loop = LoopConfig()

    done = await run_child_task(parent, ChildTask(task="Write page.html."))

    assert done.stopped is None
    assert "Wrote page.html." in done.summary
    assert "Outcome: checked" not in done.summary
    assert "Outcome: not checked." in done.summary


async def test_small_one_step_coding_helper_skips_review_when_check_passed(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    (ws / "ok.py").write_text("assert 1 + 1 == 2\n", encoding="utf-8")
    parent = Session(str(ws))
    parent.undo = ChatUndo(parent, tmp_path / "data")
    mock = MockProvider(
        sequences={
            "test-worker": [
                _list("in_progress", content="Write mod.py", goal=GOAL),
                _call("fs_write", path="mod.py", content="x = 2\n"),
                _call("shell", command=f"{PYTHON} ok.py"),
                _list("done", content="Write mod.py"),
                # compare_with_tick asks the comparison directly without Review round 1.
                _say("Wrote mod.py and ok.py passed.\n\nGoal: met"),
            ]
        }
    )
    runtime = _bind_runtime(parent, _parent_dispatcher(ws), mock)
    runtime.config.loop = LoopConfig()

    done = await run_child_task(parent, ChildTask(task="Write mod.py and run ok.py."))

    assert done.stopped is None
    assert len(mock.calls) == 5
    assert "Review round 1" not in _last_user(mock, 4)
    assert "Wrote mod.py and ok.py passed." in done.summary
    assert "Outcome: checked." in done.summary


async def test_coding_helper_asks_once_for_summary_when_only_internal_replies_came(
    tmp_path: Path,
) -> None:
    ws = _workspace(tmp_path)
    parent = Session(str(ws))
    mock = MockProvider(
        sequences={
            "test-worker": [
                _list("in_progress", content="Write page", goal=GOAL),
                _call("fs_write", **PAGE),
                _call("shell", command="cat page.html"),
                _list("done", content="Write page"),
                _say("Yes, page.html exists."),
                _call("shell", command="test -s page.html"),
                _say("Goal: met"),
                # Asked once for a visible reply because none was shown yet.
                _say("Created page.html and verified it."),
            ]
        }
    )
    runtime = _bind_runtime(parent, _parent_dispatcher(ws), mock)
    runtime.config.loop = LoopConfig()

    done = await run_child_task(parent, ChildTask(task="Write page.html."))

    assert done.stopped is None
    assert "Created page.html and verified it." in done.summary
    assert "Outcome: checked." in done.summary
    assert "Yes, page.html exists." not in done.summary
    assert "Goal:" not in done.summary


async def test_coding_helper_page_checks_reflects_bound_browser(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    parent = Session(str(ws))
    dispatcher = _parent_dispatcher(ws)

    async def browser_there() -> frozenset[str]:
        return frozenset({"browser_check"})

    dispatcher.browser_tools_there = browser_there
    mock = MockProvider(
        sequences={
            "test-worker": [
                _call("fs_write", **PAGE),
                _list("in_progress", content="Write page", goal=GOAL),
                _call("fs_write", **PAGE),
                _call("shell", command="cat page.html"),
                _list("done", content="Write page"),
                _say("Yes, done.\n\nWrote page.html."),
                _call("shell", command="test -s page.html"),
                _say("Goal: met"),
            ]
        }
    )
    runtime = _bind_runtime(parent, dispatcher, mock)
    runtime.config.loop = LoopConfig()

    done = await run_child_task(parent, ChildTask(task="Write page.html."))

    assert done.stopped is None
    # Goal gate refusal and review notes name browser_check when the browser is really there.
    assert "browser_check" in content_as_text(mock.calls[1].messages[-1].content)


async def test_coding_helper_refused_for_list_falls_back_to_app_goal(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    parent = Session(str(ws))
    mock = MockProvider(
        sequences={
            "test-worker": [
                # Tries to write twice without a goal -> offered task_list alone.
                _call("fs_write", **PAGE),
                _call("fs_write", **PAGE),
                # Provider refuses the task_list-only request -> app writes goal from task.
                Script(
                    kind="error",
                    content="tool schema refused",
                    error_code="bad_request",
                    status_code=400,
                ),
                _call("fs_write", **PAGE),
                _call("shell", command="test -s page.html"),
                _say("Wrote page.html.\n\nGoal: met"),
                _say("Goal: met"),
            ]
        }
    )
    runtime = _bind_runtime(parent, _parent_dispatcher(ws), mock)
    runtime.config.loop = LoopConfig()

    done = await run_child_task(parent, ChildTask(task="Write page.html for the landing page."))

    assert done.stopped is None
    assert (ws / "page.html").exists()
    assert any(
        "app wrote it" in content_as_text(m.content).lower() for c in mock.calls for m in c.messages
    )


async def test_coding_helper_no_answer_on_empty_reply_and_iteration_cap(tmp_path: Path) -> None:
    # 1. Empty reply during Review round 1 preserves work via no_answer.
    ws = _workspace(tmp_path)
    parent = Session(str(ws))
    mock = MockProvider(
        sequences={
            "test-worker": [
                _list("in_progress", content="Write page", goal=GOAL),
                _call("fs_write", **PAGE),
                _call("shell", command="cat page.html"),
                _list("done", content="Write page"),
                _say("Yes, done.\n\nWrote page.html."),
                Script(kind="text", content=""),
            ]
        }
    )
    runtime = _bind_runtime(parent, _parent_dispatcher(ws), mock)
    runtime.config.loop = LoopConfig()

    done_empty = await run_child_task(parent, ChildTask(task="Write page.html."))
    assert done_empty.stopped is None
    assert "Wrote page.html." in done_empty.summary
    assert "Outcome: not checked." in done_empty.summary

    # 2. Hitting max_iterations right before Review round 1 also preserves work via no_answer.
    parent2 = Session(str(ws))
    mock2 = MockProvider(
        sequences={
            "test-worker": [
                _list("in_progress", content="Write page", goal=GOAL),
                _call("fs_write", **PAGE),
                _call("shell", command="cat page.html"),
                _list("done", content="Write page"),
                _say("Yes, done.\n\nWrote page.html."),
            ]
        }
    )
    runtime2 = _bind_runtime(parent2, _parent_dispatcher(ws), mock2)
    runtime2.config = runtime2.config.model_copy(
        update={"loop": LoopConfig(), "delegate": DelegateConfig(max_iterations=5)}
    )

    done_cap = await run_child_task(parent2, ChildTask(task="Write page.html."))
    assert done_cap.stopped is None
    assert "Wrote page.html." in done_cap.summary
    assert "Outcome: not checked." in done_cap.summary


async def test_research_helper_forgetting_goal_line_keeps_report_and_notes_unsettled(
    tmp_path: Path,
) -> None:
    ws = _workspace(tmp_path)
    parent = Session(str(ws))
    mock = MockProvider(
        sequences={
            "test-worker": [
                _call("fs_read", path="notes.md"),
                _say("notes.md says hello from notes."),
                # Forgot the Goal: line; must not overwrite the report or loop again.
                _say("Looks accurate to me."),
            ]
        }
    )
    runtime = _bind_runtime(parent, _parent_dispatcher(ws), mock)
    runtime.config.loop = LoopConfig()

    done = await run_child_task(parent, ChildTask(task="Read notes.md.", kind="research"))

    assert done.stopped is None
    assert len(mock.calls) == 3
    assert "notes.md says hello from notes." in done.summary
    assert "Looks accurate to me." not in done.summary
    assert "Outcome: not checked." in done.summary


async def test_research_helper_needs_user_ends_after_one_comparison(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    parent = Session(str(ws))
    mock = MockProvider(
        sequences={
            "test-worker": [
                _call("fs_read", path="notes.md"),
                _say("notes.md has no credentials."),
                _say("Goal: needs the user, staging URL is not in the repo"),
            ]
        }
    )
    runtime = _bind_runtime(parent, _parent_dispatcher(ws), mock)
    runtime.config.loop = LoopConfig()

    done = await run_child_task(parent, ChildTask(task="Check staging URL.", kind="research"))

    assert done.stopped is None
    assert len(mock.calls) == 3
    assert "notes.md has no credentials." in done.summary
    assert "Outcome: not finished." in done.summary
    assert "staging URL is not in the repo" in done.summary


async def test_helper_keep_warm_respects_background_spend_limit_and_unmatched_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    monkeypatch.setattr(keep_warm, "_now", clock.time)
    monkeypatch.setattr(keep_warm, "_sleep", clock.sleep)
    keep_warm._OFF.clear()

    ws = _workspace(tmp_path)
    dispatcher = _parent_dispatcher(ws)
    gate = asyncio.Event()
    started = asyncio.Event()
    dispatcher.registry.register(
        Tool(
            name="slow_cmd",
            description="Slow command.",
            parameters={"type": "object", "properties": {}},
        )
    )

    async def slow_cmd(**_kwargs: object) -> str:
        started.set()
        await gate.wait()
        return "done"

    dispatcher.register_handler("slow_cmd", slow_cmd)
    monkeypatch.setitem(
        __import__("tstd.tools.delegate_child", fromlist=["CHILD_TOOLS"]).CHILD_TOOLS,
        "worker",
        (*WORKER_CHILD_TOOLS, "slow_cmd"),
    )

    # 1. Without a matching keep_prompt_warm rule, zero keep-warm calls go out.
    parent = Session(str(ws))
    config_no_rule = _worker_config(None)
    config_no_rule.loop = LoopConfig(enforcement="off")
    provider_no_rule = _WorkerRemembering(
        clock,
        [
            Script(kind="tool_call", tool_name="slow_cmd", tool_arguments="{}"),
            Script(kind="text", content="Done without rule."),
        ],
    )
    parent.config = config_no_rule
    runtime = _bind_runtime(parent, dispatcher, provider_no_rule)
    runtime.config = config_no_rule
    parent.cost_tracker = CostTracker(config_no_rule)

    task = asyncio.create_task(run_worker_child(parent=parent, task="Run slow_cmd."))
    await asyncio.wait_for(started.wait(), 5.0)
    await _settle()
    await clock.on(720)
    gate.set()
    assert await asyncio.wait_for(task, 5.0) == "Done without rule."
    assert provider_no_rule.small_calls() == []

    # 2. With a tiny background spend ceiling, keep-warm stops before breaking limits.max_usd.
    started.clear()
    gate.clear()
    parent2 = Session(str(ws))
    rule = KeepPromptWarmRule(host="mock.local", models=["test-worker"])
    config_rule = _worker_config(rule)
    config_rule.loop = LoopConfig(enforcement="off")
    provider_lim = _WorkerRemembering(
        clock,
        [
            Script(kind="tool_call", tool_name="slow_cmd", tool_arguments="{}"),
            Script(kind="text", content="Done."),
        ],
    )
    parent2.config = config_rule
    runtime2 = _bind_runtime(parent2, dispatcher, provider_lim)
    runtime2.config = config_rule
    parent2.cost_tracker = CostTracker(config_rule)
    limits = WorkerLimits(max_calls=10, max_usd=0.0001, deadline=time.monotonic() + 3600)

    task2 = asyncio.create_task(
        run_child_task(parent2, ChildTask(task="Run slow_cmd.", limits=limits))
    )
    await asyncio.wait_for(started.wait(), 5.0)
    await _settle()
    await clock.on(720)
    gate.set()
    done = await asyncio.wait_for(task2, 5.0)
    assert provider_lim.small_calls() == []
    assert done.stopped is not None and "spend ceiling" in done.stopped
    keep_warm._OFF.clear()


# ── 8. Wave 5b check-b mends (W5B-3, W5B-6, W5B-8, W5B-10, W5B-11) ──────


async def test_research_helper_reports_unchecked_on_comparison_error_or_cap(
    tmp_path: Path,
) -> None:
    """W5B-3: ProviderError or max_iterations during research comparison reports not checked."""
    from tstd.config import DelegateConfig

    ws = _workspace(tmp_path)
    (ws / "data.txt").write_text("value=42\n", encoding="utf-8")

    # 1. ProviderError during comparison.
    parent = Session(str(ws))
    mock = MockProvider(
        sequences={
            "test-worker": [
                _call("fs_read", path="data.txt"),
                _say("Found value=42 in data.txt."),
                Script(
                    kind="error",
                    content="bad request 400",
                    error_code="bad_request",
                    status_code=400,
                ),
            ]
        }
    )
    rt = _bind_runtime(parent, _parent_dispatcher(ws), mock)
    rt.config.loop = LoopConfig()
    done = await run_child_task(parent, ChildTask(task="Read data.txt.", kind="research"))
    assert "Found value=42 in data.txt." in done.summary
    assert "Outcome: not checked." in done.summary

    # 2. max_iterations hit during comparison.
    parent2 = Session(str(ws))
    mock2 = MockProvider(
        sequences={
            "test-worker": [
                _call("fs_read", path="data.txt"),
                _say("Found value=42 in data.txt."),
            ]
        }
    )
    rt2 = _bind_runtime(parent2, _parent_dispatcher(ws), mock2)
    rt2.config.loop = LoopConfig()
    rt2.config.delegate = DelegateConfig(max_iterations=2)
    done2 = await run_child_task(parent2, ChildTask(task="Read data.txt.", kind="research"))
    assert "Found value=42 in data.txt." in done2.summary
    assert "Outcome: not checked." in done2.summary


async def test_coding_helper_hides_task_list_and_goal_required_from_parent_and_steps(
    tmp_path: Path,
) -> None:
    """W5B-6: helper internal task_list calls and goal_required refusals never leak into
    parent.event_log or done.steps."""
    from tstd.goal_steps import GATE_CODE
    from tstd.protocol import ToolCall, ToolResult

    ws = _workspace(tmp_path)
    parent = Session(str(ws))
    mock = MockProvider(
        sequences={
            "test-worker": [
                _call("fs_write", **PAGE),  # refused by goal gate
                _list("in_progress", goal=GOAL),
                _call("fs_write", **PAGE),
                _call("shell", command="cat page.html"),
                _list("done"),
                _say("Yes, wrote page.html.\n\nCreated page.html."),
                _call("shell", command="test -s page.html"),
                _say("Goal: met"),
            ]
        }
    )
    rt = _bind_runtime(parent, _parent_dispatcher(ws), mock)
    rt.config.loop = LoopConfig()
    done = await run_child_task(parent, ChildTask(task="Write page.html.", parent_call_id="p1"))
    events = parent.event_log.all_events
    assert not any(isinstance(e, ToolCall) and e.name == "task_list" for e in events)
    assert not any(isinstance(e, ToolResult) and e.error_code == GATE_CODE for e in events)
    assert not any(s.tool == "task_list" for s in done.steps)
    assert not any(
        s.kind == "tool_result" and s.status == "error" and "write the goal first" in s.text
        for s in done.steps
    )
    assert "Created page.html." in done.summary and "Outcome: checked." in done.summary


async def test_helper_strips_voluntary_goal_line_and_never_falls_back_to_progress_talk(
    tmp_path: Path,
) -> None:
    """W5B-8: voluntary Goal: line before comparison is stripped; empty visible report does
    not fall back to raw_last_text progress talk."""
    from tstd.config import DelegateConfig

    ws = _workspace(tmp_path)
    (ws / "a.txt").write_text("hello\n", encoding="utf-8")

    # 1. Voluntary Goal: met on first reply before comparison.
    parent = Session(str(ws))
    mock = MockProvider(
        sequences={
            "test-worker": [
                _call("fs_read", path="a.txt"),
                _say("Found hello in a.txt.\n\nGoal: met"),
                _say("Goal: met"),
            ]
        }
    )
    rt = _bind_runtime(parent, _parent_dispatcher(ws), mock)
    rt.config.loop = LoopConfig()
    done = await run_child_task(parent, ChildTask(task="Read a.txt.", kind="research"))
    assert "Goal:" not in done.summary
    assert all("Goal:" not in s.text for s in done.steps if s.kind == "reply")

    # 2. Pure progress talk stripped; ask_for_answer hits cap -> no progress talk leaked.
    parent2 = Session(str(ws))
    mock2 = MockProvider(
        sequences={
            "test-worker": [
                _list("in_progress", goal=GOAL),
                _call("fs_write", **PAGE),
                _call("shell", command="cat page.html"),
                _list("done"),
                _say("Yes, page.html exists."),
                _call("shell", command="test -s page.html"),
                _say("All items on the list are checked and verified.\n\nGoal: met"),
            ]
        }
    )
    rt2 = _bind_runtime(parent2, _parent_dispatcher(ws), mock2)
    rt2.config.loop = LoopConfig()
    rt2.config.delegate = DelegateConfig(max_iterations=7)
    done2 = await run_child_task(parent2, ChildTask(task="Write page.html."))
    assert "All items on the list are checked" not in done2.summary


async def test_coding_helper_stops_immediately_when_gave_up_on_goal(tmp_path: Path) -> None:
    """W5B-10: coding helper checks rules.steps.gave_up_on_goal after rules.after_calls instead
    of burning all child_max iterations."""
    from tstd.config import DelegateConfig

    ws = _workspace(tmp_path)
    parent = Session(str(ws))
    mock = MockProvider(sequences={"test-worker": [_call("fs_write", **PAGE) for _ in range(8)]})
    rt = _bind_runtime(parent, _parent_dispatcher(ws), mock)
    rt.config.loop = LoopConfig()
    rt.config.delegate = DelegateConfig(max_iterations=6)
    done = await run_child_task(parent, ChildTask(task="continue"))
    assert len(mock.calls) < 6
    assert done.stopped is None
    assert "Outcome: not finished." in done.summary


async def test_background_helper_job_cost_includes_keep_warm_spend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """W5B-11: background helper job.cost_usd includes helper KeepWarm spend without inflating
    job.calls."""
    from tstd.tools.delegate_background import spawn as start_background_worker

    ws = _workspace(tmp_path)
    clock = Clock()
    monkeypatch.setattr(keep_warm, "_now", clock.time)
    monkeypatch.setattr(keep_warm, "_sleep", clock.sleep)
    keep_warm._OFF.clear()

    started = asyncio.Event()
    gate = asyncio.Event()

    async def _slow_read(**_: Any) -> str:
        started.set()
        await gate.wait()
        return "hi\n"

    dispatcher = _parent_dispatcher(ws)
    dispatcher.register_handler("fs_read", _slow_read)

    parent = Session(str(ws))
    rule = KeepPromptWarmRule(host="mock.local", models=["test-worker"])
    config = _worker_config(rule)
    config.loop = LoopConfig(enforcement="off")
    provider = _WorkerRemembering(
        clock,
        [
            Script(kind="tool_call", tool_name="fs_read", tool_arguments='{"path": "notes.md"}'),
            Script(kind="text", content="Done."),
        ],
    )
    parent.config = config
    runtime = _bind_runtime(parent, dispatcher, provider)
    runtime.config = config
    parent.cost_tracker = CostTracker(config)

    await start_background_worker(
        parent,
        ChildTask(task="Read notes.md.", kind="research", call_id="c_bg", parent_call_id="c_bg"),
    )
    job = next(iter(parent.workers.all()))
    await asyncio.wait_for(started.wait(), 5.0)
    await _settle()
    await clock.on(720)
    gate.set()
    assert job.handle is not None
    await asyncio.wait_for(job.handle, 5.0)
    assert len(provider.small_calls()) >= 1
    assert job.calls == 2
    assert job.cost_usd == pytest.approx(parent.cost_tracker.session_cost())
    keep_warm._OFF.clear()
