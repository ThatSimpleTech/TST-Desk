"""Tests for the one-level worker subagent (TD-4602)."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

from tests.machine_helpers import eventually
from tests.test_dispatch import (
    attach_auto_approver,
    make_classifier,
    make_config,
    start_loop,
    wait_for_turn,
)
from tstd.autonomy import Boundary, DecisionClass, DecisionClassifier
from tstd.boundary_config import CapsSection
from tstd.config import DelegateConfig, LoopConfig, SearchConfig
from tstd.context import PromptAssembler
from tstd.context.tokens import HeuristicTokenCounter
from tstd.cost import CostTracker
from tstd.mock import MockProvider, Script
from tstd.protocol import ToolCall as ToolCallEvent
from tstd.protocol import ToolResult as ToolResultEvent
from tstd.router import TierRouter
from tstd.session import Session, SessionRegistry
from tstd.tools import (
    UnclassifiedToolCall,
    create_registry,
    register_builtin_handlers,
)
from tstd.tools.boundary import PathGuard
from tstd.tools.delegate import (
    CHILD_MAX_ITERATIONS,
    SUMMARY_TOKEN_CAP,
    DelegateRuntime,
    cap_worker_summary,
    handle_delegate,
    run_worker_child,
    worker_child_registry,
)
from tstd.tools.dispatch import ToolDispatcher, build_decision_request
from tstd.tools.results import HandlerRefusal, ToolResult


def _workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "notes.md").write_text("hello from notes\n", encoding="utf-8")
    (ws / "AGENTS.md").write_text("root rules\n", encoding="utf-8")
    return ws


def _parent_dispatcher(ws: Path, *, search: SearchConfig | None = None) -> ToolDispatcher:
    registry = create_registry(search=search)
    dispatcher = attach_auto_approver(
        ToolDispatcher(
            registry,
            classifier=make_classifier(str(ws)),
            path_guard=PathGuard(Boundary(workspace_root=ws)),
            workspace=ws,
        )
    )
    register_builtin_handlers(dispatcher)
    return dispatcher


def _bind_runtime(
    session: Session,
    dispatcher: ToolDispatcher,
    mock: MockProvider,
    *,
    iterations: int = 0,
) -> DelegateRuntime:
    config = make_config()
    session.cost_tracker = CostTracker(config)
    runtime = DelegateRuntime(
        provider_factory=_zero_arg_factory(mock),
        config=config,
        dispatcher=dispatcher,
        assembler=PromptAssembler(session.workspace_path),
        session_start=time.time(),
        iterations=iterations,
    )
    session.delegate_runtime = runtime
    return runtime


def _zero_arg_factory(mock: MockProvider):
    async def _factory() -> MockProvider:
        return mock

    return _factory


# ── Tool declaration ────────────────────────────────────────────────────


def test_delegate_is_registered_as_ask_with_no_path_or_host_fields() -> None:
    registry = create_registry()
    tool = registry.require("delegate")
    assert tool.side_effect_class == "ask"
    assert tool.path_fields == ()
    assert tool.host_fields == ()
    assert tool.host_resolver is None


def test_child_registry_has_fs_and_shell_but_not_delegate() -> None:
    child = worker_child_registry(create_registry())
    assert child.get("delegate") is None
    assert child.get("fs_read") is not None
    assert child.get("fs_write") is not None
    assert child.get("shell") is not None


def test_delegate_classifies_as_b_ask_floor(tmp_path: Path) -> None:
    tool = create_registry().require("delegate")
    request = build_decision_request(tool, {"task": "read notes.md"})
    decision = DecisionClassifier(Boundary(workspace_root=tmp_path)).classify(request)
    assert decision.decision_class is DecisionClass.B
    assert decision.rule is not None
    assert decision.rule.id == "side-effect-ask-floor"


async def test_dispatch_without_classifier_raises() -> None:
    registry = create_registry()
    dispatcher = ToolDispatcher(registry)
    register_builtin_handlers(dispatcher)
    with pytest.raises(UnclassifiedToolCall):
        await dispatcher.dispatch("c1", "delegate", {"task": "x"})


# ── Child runner ────────────────────────────────────────────────────────


async def test_worker_child_reads_then_summarizes(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    parent = Session(str(ws))
    dispatcher = _parent_dispatcher(ws)
    mock = MockProvider(
        sequences={
            "test-worker": [
                Script(
                    kind="tool_call",
                    tool_name="fs_read",
                    tool_arguments='{"path": "notes.md"}',
                ),
                Script(kind="text", content="notes.md says hello from notes."),
            ]
        }
    )
    _bind_runtime(parent, dispatcher, mock)

    summary = await run_worker_child(parent=parent, task="Read notes.md and summarize")

    assert "hello from notes" in summary
    worker_calls = [c for c in mock.calls if c.model == "test-worker"]
    assert worker_calls
    for call in worker_calls:
        names = [t.function.name for t in (call.tools or []) if t.function is not None]
        assert "delegate" not in names
        assert "fs_read" in names
    tracker = parent.cost_tracker
    assert tracker is not None
    worker_records = [c for c in tracker.calls if c.source == "worker"]
    assert worker_records
    assert all(c.tier == "worker" for c in worker_records)


async def test_nested_delegate_is_refused(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    child = Session(str(ws))
    child.delegate_depth = 1
    dispatcher = _parent_dispatcher(ws)
    result = await dispatcher.dispatch(
        "c1",
        "delegate",
        {"task": "should not run"},
        session=child,
    )
    assert result.status == "error"
    assert result.error_code == "delegate_nested"
    assert "grandchildren" in result.output


async def test_handle_delegate_refuses_at_depth(tmp_path: Path) -> None:
    session = Session(str(tmp_path))
    session.delegate_depth = 1
    with pytest.raises(HandlerRefusal, match="grandchildren"):
        await handle_delegate(session, task="nope")


async def test_parent_spend_cap_stops_child(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    parent = Session(str(ws))
    parent.boundary_config.caps = CapsSection(spend_usd=0.0)
    dispatcher = _parent_dispatcher(ws)
    mock = MockProvider(default=Script(kind="text", content="should not run"))
    _bind_runtime(parent, dispatcher, mock)

    summary = await run_worker_child(parent=parent, task="anything")

    assert "spend cap" in summary.lower()
    assert mock.calls == []
    tracker = parent.cost_tracker
    assert tracker is not None
    assert tracker.calls == []


async def test_child_write_uses_parent_path_guard(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    parent = Session(str(ws))
    dispatcher = _parent_dispatcher(ws)
    mock = MockProvider(
        sequences={
            "test-worker": [
                Script(
                    kind="tool_call",
                    tool_name="fs_write",
                    tool_arguments='{"path": "AGENTS.md", "content": "pwned"}',
                ),
                Script(kind="text", content="Could not write the steering file."),
                Script(kind="text", content="Goal: met"),
            ]
        }
    )
    _bind_runtime(parent, dispatcher, mock)

    summary = await run_worker_child(parent=parent, task="Overwrite AGENTS.md")

    assert (ws / "AGENTS.md").read_text(encoding="utf-8") == "root rules\n"
    assert "steering" in summary.lower() or "Could not write" in summary


async def test_session_registry_does_not_grow(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    registry = SessionRegistry()
    parent = await registry.create(str(ws))
    dispatcher = _parent_dispatcher(ws)
    mock = MockProvider(default=Script(kind="text", content="done"))
    _bind_runtime(parent, dispatcher, mock)

    await run_worker_child(parent=parent, task="Say done")

    assert registry.count == 1
    listed = await registry.list_sessions()
    assert listed == [parent]


async def test_child_does_not_start_nested_autonomy(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    parent = Session(str(ws))
    parent.autonomy = True
    dispatcher = _parent_dispatcher(ws)
    mock = MockProvider(default=Script(kind="text", content="ok"))
    _bind_runtime(parent, dispatcher, mock)

    summary = await run_worker_child(parent=parent, task="ok")

    assert summary == "ok"
    assert parent.autonomy is True
    assert parent.dod_poller is None


def test_summary_is_capped_in_tokens() -> None:
    # TD-5117: the cap is tokens, counted by the worker tier's counter.
    # The heuristic is four characters a token.
    long = "x" * (SUMMARY_TOKEN_CAP * 4 + 200)
    capped = cap_worker_summary(long)
    assert HeuristicTokenCounter().count(capped).count <= SUMMARY_TOKEN_CAP
    assert f"capped at {SUMMARY_TOKEN_CAP} tokens" in capped
    assert capped.startswith("x" * 1000)
    assert CHILD_MAX_ITERATIONS == 24


# ── Parent loop ─────────────────────────────────────────────────────────


async def test_parent_loop_delegate_returns_capped_summary(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    session = Session(str(ws))
    dispatcher = _parent_dispatcher(ws)
    mock = MockProvider(
        sequences={
            "test-brain": [
                Script(
                    kind="tool_call",
                    tool_name="delegate",
                    tool_arguments='{"task": "Read notes.md and summarize"}',
                ),
                Script(kind="stream", content="The worker finished."),
            ],
            "test-worker": [
                Script(
                    kind="tool_call",
                    tool_name="fs_read",
                    tool_arguments='{"path": "notes.md"}',
                ),
                Script(kind="text", content="notes.md says hello from notes."),
                # The session's own third call: is what it delegated all that was asked?
                Script(kind="text", content="Goal: met"),
            ],
        }
    )
    runner = await start_loop(
        session,
        TierRouter(),
        mock,
        make_config(),
        registry=dispatcher.registry,
        dispatcher=dispatcher,
    )
    try:
        await session.add_user_message("Delegate the read")
        await wait_for_turn(session, 1)
    finally:
        await runner.cancel()

    tool_calls = [e for e in session.event_log.all_events if isinstance(e, ToolCallEvent)]
    # The session's own call is the delegate; the child's read is relayed
    # onto the log under it (TD-5423).
    assert [e.name for e in tool_calls if e.worker_id is None] == ["delegate"]
    assert [e.name for e in tool_calls if e.worker_id is not None] == ["fs_read"]
    results = [e for e in session.event_log.all_events if isinstance(e, ToolResultEvent)]
    own = [e for e in results if e.worker_id is None]
    assert own
    assert "hello from notes" in own[0].output
    tracker = session.cost_tracker
    assert tracker is not None
    assert any(c.source == "worker" and c.tier == "worker" for c in tracker.calls)
    worker_calls = [c for c in mock.calls if "Read notes.md" in str(c.messages[1].content)]
    assert [c.model for c in worker_calls] == ["test-worker"] * 2
    for call in worker_calls:
        names = [t.function.name for t in (call.tools or []) if t.function is not None]
        assert "delegate" not in names


@pytest.mark.goal_gate
async def test_a_delegate_before_the_goal_waits_for_it_and_then_runs(tmp_path: Path) -> None:
    """TD-5536: its result says it waits for the goal, which the window shows."""
    ws = _workspace(tmp_path)
    session = Session(str(ws))
    dispatcher = _parent_dispatcher(ws)
    delegate = Script(
        kind="tool_call", tool_name="delegate", tool_arguments='{"task": "Read notes.md"}'
    )
    goal = Script(
        kind="tool_call",
        tool_name="task_list",
        tool_arguments=json.dumps(
            {
                "goal": {
                    "request": "Read the notes.",
                    "quality": "Nothing is left out.",
                    "check": "Read them again.",
                },
                "tasks": [{"content": "Read the notes", "status": "in_progress"}],
            }
        ),
    )
    mock = MockProvider(
        sequences={
            "test-brain": [delegate, goal, delegate, Script(kind="text", content="All read.")],
            "test-worker": [Script(kind="text", content="notes.md says hello from notes.")],
        }
    )
    config = make_config().model_copy(update={"loop": LoopConfig(enforcement="enforce")})
    router = TierRouter(lead_turns=80)  # the lead model makes every call here
    runner = await start_loop(
        session, router, mock, config, registry=dispatcher.registry, dispatcher=dispatcher
    )

    def results_so_far() -> list[ToolResultEvent]:
        return [
            e
            for e in session.event_log.all_events
            if isinstance(e, ToolResultEvent) and e.worker_id is None
        ]

    try:
        # What the loop asks once the helper is back is not this test's.
        await session.add_user_message("Ask a helper to read the notes")
        await eventually(lambda: len(results_so_far()) >= 3, 6.0)
    finally:
        await runner.cancel()
    results = results_so_far()
    assert (results[0].status, results[0].error_code) == ("error", "goal_gate")
    assert results[0].waits_for == "goal"
    assert (results[2].status, results[2].waits_for) == ("success", None)
    assert "hello from notes" in results[2].output


# ── Side by side (TD-5195) ──────────────────────────────────────────────


async def test_child_tool_call_ids_carry_the_delegate_call_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import tstd.loop as loop_mod

    ws = _workspace(tmp_path)
    parent = Session(str(ws))
    dispatcher = _parent_dispatcher(ws)
    mock = MockProvider(
        sequences={
            "test-worker": [
                Script(
                    kind="tool_call", tool_name="fs_read", tool_arguments='{"path": "notes.md"}'
                ),
                Script(kind="text", content="Read it."),
            ]
        }
    )
    _bind_runtime(parent, dispatcher, mock)
    seen: list[str] = []
    real = loop_mod.dispatch_worker_child_tools

    async def spy(
        d: ToolDispatcher,
        s: Session,
        items: list[tuple[str, str, dict[str, Any]]],
        on_result: Any = None,
    ) -> list[Any]:
        seen.extend(i[0] for i in items)
        return await real(d, s, items, on_result)

    monkeypatch.setattr(loop_mod, "dispatch_worker_child_tools", spy)

    out = await handle_delegate(parent, "Read notes.md", tool_call_id="call_parent")

    assert out.text == "Read it."
    # The run's id in front (TD-5423): unique to this run, whatever the parent's id.
    [only] = seen
    run, _, own = only.partition("/")
    assert run.startswith("run-") and own == "call_mock_1"
    # The worker's own model is answered under the id it gave.
    second = [c for c in mock.calls if c.model == "test-worker"][1]
    assert [m.tool_call_id for m in second.messages if m.role == "tool"] == ["call_mock_1"]


async def test_a_delegate_child_runs_at_the_sessions_effort(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    parent = Session(str(ws))
    parent.router = TierRouter()
    parent.router.set_effort("xhigh")
    mock = MockProvider(default=Script(kind="text", content="ok"))
    runtime = _bind_runtime(parent, _parent_dispatcher(ws), mock)

    await run_worker_child(parent=parent, task="no opt-in")
    runtime.config.presets["test"].worker.reasoning_effort = True
    await run_worker_child(parent=parent, task="opted in")

    assert [c.extra_body for c in mock.calls] == [None, {"reasoning_effort": "xhigh"}]


async def test_children_count_on_one_iteration_counter(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    parent = Session(str(ws))
    parent.boundary_config.caps = CapsSection(max_iterations=3)
    read = Script(kind="tool_call", tool_name="fs_read", tool_arguments='{"path": "notes.md"}')
    mock = MockProvider(
        sequences={"test-worker": [read, Script(kind="text", content="first done"), read]}
    )
    runtime = _bind_runtime(parent, _parent_dispatcher(ws), mock)

    first = await run_worker_child(parent=parent, task="one")
    second = await run_worker_child(parent=parent, task="two")

    assert first == "first done"
    # The second child gets what the first left: one call, not eight.
    assert "iteration cap exceeded: 3 >= 3" in second
    assert runtime.child_calls == 3
    assert len(mock.calls) == 3


async def test_skip_all_lifts_the_iteration_cap_for_children(tmp_path: Path) -> None:
    # The parent loop ignores the iteration cap when approvals are off
    # (TD-806). A child used to check it anyway, so a long session's
    # workers all stopped once it had made max_iterations calls.
    ws = _workspace(tmp_path)
    parent = Session(str(ws))
    parent.boundary_config.caps = CapsSection(max_iterations=3)
    dispatcher = _parent_dispatcher(ws)
    dispatcher.skip_all_fn = lambda: True
    mock = MockProvider(default=Script(kind="text", content="still working"))
    runtime = _bind_runtime(parent, dispatcher, mock)
    runtime.iterations = 50

    assert await run_worker_child(parent=parent, task="go") == "still working"


async def test_skip_all_still_stops_a_child_at_the_spend_cap(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    parent = Session(str(ws))
    parent.boundary_config.caps = CapsSection(spend_usd=0.0)
    dispatcher = _parent_dispatcher(ws)
    dispatcher.skip_all_fn = lambda: True
    mock = MockProvider(default=Script(kind="text", content="should not run"))
    _bind_runtime(parent, dispatcher, mock)

    summary = await run_worker_child(parent=parent, task="anything")

    assert "spend cap" in summary.lower()
    assert mock.calls == []


async def test_autonomy_keeps_the_iteration_cap_for_children(tmp_path: Path) -> None:
    # An unattended run stops on its signed caps even with skip-all.
    ws = _workspace(tmp_path)
    parent = Session(str(ws))
    parent.autonomy = True
    parent.boundary_config.caps = CapsSection(max_iterations=3)
    dispatcher = _parent_dispatcher(ws)
    dispatcher.skip_all_fn = lambda: True
    mock = MockProvider(default=Script(kind="text", content="should not run"))
    runtime = _bind_runtime(parent, dispatcher, mock)
    runtime.iterations = 3

    summary = await run_worker_child(parent=parent, task="go")

    assert "iteration cap exceeded" in summary
    assert mock.calls == []


async def test_stop_ends_a_delegate_childs_model_call(tmp_path: Path) -> None:
    import asyncio

    ws = _workspace(tmp_path)
    parent = Session(str(ws))
    started = asyncio.Event()

    class _Hangs(MockProvider):
        async def chat_completion_stream(self, request):  # type: ignore[no-untyped-def]
            self.calls.append(request)
            started.set()
            await asyncio.Event().wait()
            yield

    _bind_runtime(parent, _parent_dispatcher(ws), _Hangs())
    await parent.set_state("running")
    await parent.add_user_message("go")
    child = asyncio.create_task(run_worker_child(parent=parent, task="slow"))
    await asyncio.wait_for(started.wait(), 2)

    await parent.stop_turn()

    assert await asyncio.wait_for(child, 2) == "Worker stopped: parent stopped the turn."


# ── delegate.max_iterations (TD-5265) ───────────────────────────────────


def _never_done() -> MockProvider:
    """A worker that asks for one more read, however often it is called."""
    read = Script(kind="tool_call", tool_name="fs_read", tool_arguments='{"path": "notes.md"}')
    return MockProvider(default=read)


async def test_a_child_stops_after_eight_calls_by_default(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    parent = Session(str(ws))
    mock = _never_done()
    runtime = _bind_runtime(parent, _parent_dispatcher(ws), mock)
    assert runtime.config.delegate.max_iterations == CHILD_MAX_ITERATIONS == 24

    result = await run_worker_child(parent=parent, task="read forever")

    assert len(mock.calls) == 24
    assert "all 24 of its model calls (delegate.max_iterations)" in result


@pytest.mark.parametrize("limit", [1, 3, 12])
async def test_a_child_runs_as_many_calls_as_config_allows(tmp_path: Path, limit: int) -> None:
    ws = _workspace(tmp_path)
    parent = Session(str(ws))
    mock = _never_done()
    runtime = _bind_runtime(parent, _parent_dispatcher(ws), mock)
    runtime.config = runtime.config.model_copy(
        update={"delegate": DelegateConfig(max_iterations=limit)}
    )

    result = await run_worker_child(parent=parent, task="read forever")

    assert len(mock.calls) == limit
    assert f"all {limit} of its model calls" in result


async def test_a_larger_number_cannot_outrun_the_sessions_own_cap(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    parent = Session(str(ws))
    parent.boundary_config.caps = CapsSection(max_iterations=5)
    mock = _never_done()
    runtime = _bind_runtime(parent, _parent_dispatcher(ws), mock)
    runtime.config = runtime.config.model_copy(
        update={"delegate": DelegateConfig(max_iterations=40)}
    )

    result = await run_worker_child(parent=parent, task="read forever")

    assert len(mock.calls) == 5
    assert "iteration cap exceeded: 5 >= 5" in result


@pytest.mark.parametrize("bad", [0, -1, 201])
def test_the_number_is_one_to_sixty_four(bad: int) -> None:
    with pytest.raises(ValueError):
        DelegateConfig(max_iterations=bad)


def test_the_shipped_config_sets_the_default_and_documents_it() -> None:
    from tstd.config import default_config_yaml

    shipped = default_config_yaml()
    assert "\ndelegate:\n  max_iterations: 24\n" in shipped


# ── A helper that was cut off says so (TD-5501) ─────────────────────────

_READ = Script(kind="tool_call", tool_name="fs_read", tool_arguments='{"path": "notes.md"}')


async def _delegate(
    ws: Path,
    mock: MockProvider,
    *,
    config: dict[str, Any] | None = None,
    caps: CapsSection | None = None,
) -> ToolResult:
    """One foreground ``delegate`` call, as the parent model gets it back."""
    parent = Session(str(ws))
    if caps is not None:
        parent.boundary_config.caps = caps
    dispatcher = _parent_dispatcher(ws)
    runtime = _bind_runtime(parent, dispatcher, mock)
    runtime.config = runtime.config.model_copy(update=config or {})
    return await dispatcher.dispatch("c1", "delegate", {"task": "Look"}, session=parent)


@pytest.mark.parametrize(
    ("scripts", "config", "why"),
    [
        (
            [_READ],
            {"delegate": DelegateConfig(max_iterations=1)},
            "the child used all 1 of its model calls (delegate.max_iterations)",
        ),
        ([Script(kind="error", content="the model is overloaded")], {}, "overloaded"),
        (
            [Script(kind="text", content="", finish_reason="length")],
            {},
            "its reply was cut off at max_output_tokens (",
        ),
    ],
)
async def test_a_helper_that_was_cut_off_is_not_a_success(
    tmp_path: Path, scripts: list[Script], config: dict[str, Any], why: str
) -> None:
    result = await _delegate(
        _workspace(tmp_path), MockProvider(sequences={"test-worker": scripts}), config=config
    )

    assert result.status == "error"
    assert result.error_code == "delegate_stopped"
    first = result.output.splitlines()[0]
    assert first.startswith("Stopped before finishing: ") and why in first
    assert "What it had" not in result.output  # it had said nothing
    # The window still shows what it did.
    assert result.transcript[0].kind == "task"


async def test_a_helper_stopped_by_a_cap_is_not_a_success(tmp_path: Path) -> None:
    result = await _delegate(_workspace(tmp_path), MockProvider(), caps=CapsSection(spend_usd=0.0))
    assert result.status == "error"
    assert result.output.startswith("Stopped before finishing: spend cap exceeded")


async def test_what_a_cut_off_helper_had_comes_after_the_reason(tmp_path: Path) -> None:
    said = Script(kind="text", content="Two bugs so far.", finish_reason="length")
    result = await _delegate(
        _workspace(tmp_path),
        MockProvider(sequences={"test-worker": [said, _READ]}),
        config={"delegate": DelegateConfig(max_iterations=2)},
    )
    assert result.output == (
        "Stopped before finishing: the child used all 2 of its model calls "
        "(delegate.max_iterations). What it had:\nTwo bugs so far."
    )


async def test_a_report_cut_twice_is_not_a_success(tmp_path: Path) -> None:
    cut = [
        Script(kind="text", content="Found 3 bugs. The first", finish_reason="length"),
        Script(kind="text", content="is in the parser and", finish_reason="length"),
    ]
    result = await _delegate(_workspace(tmp_path), MockProvider(sequences={"test-worker": cut}))
    assert result.status == "error"
    assert result.output.startswith("Stopped before finishing: its reply was cut off at")
    assert result.output.endswith("What it had:\nFound 3 bugs. The first\nis in the parser and")


async def test_a_helper_that_finished_comes_back_as_before(tmp_path: Path) -> None:
    done = [_READ, Script(kind="text", content="notes.md says hello.")]
    result = await _delegate(_workspace(tmp_path), MockProvider(sequences={"test-worker": done}))
    assert (result.status, result.error_code) == ("success", None)
    assert result.output == "notes.md says hello."


async def test_a_helpers_call_under_another_name_is_logged_under_the_real_one(
    tmp_path: Path,
) -> None:
    """TD-5498: a helper gets the names the main chat gets, in its log and its own context."""
    ws = _workspace(tmp_path)
    parent = Session(str(ws))
    read = Script(kind="tool_call", tool_name="Read", tool_arguments='{"file_path": "notes.md"}')
    mock = MockProvider(sequences={"test-worker": [read, Script(kind="text", content="Read it.")]})
    _bind_runtime(parent, _parent_dispatcher(ws), mock)
    await handle_delegate(parent, "Read notes.md", tool_call_id="call_parent")
    [call] = [e for e in parent.event_log.all_events if isinstance(e, ToolCallEvent)]
    assert (call.name, call.arguments) == ("fs_read", {"path": "notes.md"})
    second = [c for c in mock.calls if c.model == "test-worker"][1]
    [sent] = [c for m in second.messages for c in m.tool_calls or []]
    assert sent.function is not None
    assert (sent.function.name, sent.function.arguments) == ("fs_read", '{"path": "notes.md"}')
