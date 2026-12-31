"""Unattended autonomy scheduler (TD-4101).

Covers: iterate without a further user message; Class A/B never prompt;
Class B still ledgers; a refused Class C call is told and the run goes on
(TD-5593); cap faults notify and
complete (they do not pause); the SessionRunner progresses with no
viewer attached; start_autonomy launches that session.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.machine_helpers import eventually
from tests.test_cap_enforcement import (
    big_tool_call_sequence,
    make_echo_session,
    wait_for_state,
)
from tests.test_dispatch import make_classifier, make_config, start_loop, wait_for_turn
from tests.test_loop import start_loop as start_text_loop
from tests.test_two_daemons import _Steps
from tstd.autonomy import Boundary, DecisionRequest
from tstd.autonomy.charter import Charter
from tstd.autonomy.classifier import DecisionClassifier
from tstd.autonomy.ledger import DecisionLedger
from tstd.autonomy.runner import (
    CONTINUE_PREFIX,
    DOD_MET,
    WAITS_FOR_YOU,
    advance_autonomy,
    continue_prompt,
    first_prompt,
    should_notify,
    stop_reason,
)
from tstd.autonomy.supervisor import maybe_check_drift
from tstd.autonomy.worker import AmbiguousClassifier
from tstd.boundary_config import BoundaryConfig, CapsSection
from tstd.daemon import Daemon
from tstd.loop import session_boundary
from tstd.mock import MockProvider, Script
from tstd.policy import PolicyConfig
from tstd.protocol import (
    ApprovalRequest,
    BoundaryUpdate,
    DecisionLogged,
    ToolResult,
    TurnComplete,
)
from tstd.router import TierRouter
from tstd.session import Session
from tstd.tools import ToolDispatcher, create_registry, register_builtin_handlers
from tstd.tools.boundary import PathGuard


def make_charter(
    *,
    max_iterations: int = 2,
    spend_usd: float = 25.0,
    wall_clock_hours: float = 8.0,
    definition_of_done: list[str] | None = None,
    allowed_commands: list[str] | None = None,
    source_of_truth: list[str] | None = None,
) -> Charter:
    return Charter.model_validate(
        {
            "objective": "Ship the CSV importer",
            "definition_of_done": definition_of_done or ["The suite is green"],
            "source_of_truth": source_of_truth or [],
            "boundary": {
                "writable_paths": ["**"],
                "allowed_commands": allowed_commands or ["echo"],
                "network": "deny",
            },
            "caps": {
                "spend_usd": spend_usd,
                "wall_clock_hours": wall_clock_hours,
                "max_iterations": max_iterations,
            },
            "stop_conditions": [],
        }
    )


def _wire_autonomy(session: Session, charter: Charter) -> list[str]:
    session.autonomy = True
    session.charter = charter
    session.boundary_config.boundary = charter.boundary
    session.boundary_config.caps = charter.caps
    notified: list[str] = []

    async def _notify(message: str) -> None:
        notified.append(message)

    session.autonomy_notify = _notify
    return notified


# ── Scheduler unit ───────────────────────────────────────────────────────


class TestScheduler:
    def test_first_prompt_states_the_objective(self) -> None:
        charter = make_charter()
        text = first_prompt(charter)
        assert "Ship the CSV importer" in text
        assert "Do not wait for a user" in text

    def test_continue_prompt_counts_what_the_limit_counts(self) -> None:
        """EN-73: it set the turns against a limit of model calls."""
        charter = make_charter(max_iterations=40)
        assert "Finished 3 turns, 17 of 40 model calls used." in continue_prompt(charter, 3, 17)
        assert "Finished 1 turn. " in continue_prompt(charter, 1)

    async def test_the_next_step_counts_the_model_calls(self, tmp_path: Path) -> None:
        session = Session(str(tmp_path))
        _wire_autonomy(session, make_charter(max_iterations=40))
        session.delegate_runtime = SimpleNamespace(iterations=12, child_calls=5)
        assert await advance_autonomy(session)
        assert "17 of 40 model calls" in session._user_message_queue.get_nowait().provider

    def test_iteration_cap_is_a_stop(self) -> None:
        charter = make_charter(max_iterations=2)
        assert stop_reason(charter=charter, finished_turns=1) is None
        reason = stop_reason(charter=charter, finished_turns=2)
        assert reason is not None
        assert reason.startswith("iteration cap")
        assert should_notify(reason)

    def test_a_wait_for_the_person_notifies_and_clean_complete_does_not(self) -> None:
        assert should_notify(WAITS_FOR_YOU)
        assert should_notify(DOD_MET)
        assert not should_notify("definition of done")

    async def test_advance_queues_then_stops(self) -> None:
        session = Session("/tmp/ws")
        session.autonomy = True
        session.charter = make_charter(max_iterations=2)
        assert await advance_autonomy(session) is True
        assert session.autonomy_turns == 1
        assert await advance_autonomy(session) is False
        assert session.autonomy_stop_reason is not None
        assert session.autonomy_stop_reason.startswith("iteration cap")

    async def test_advance_hooks_supervisor_every_n(self, tmp_path: Path) -> None:
        session = Session(str(tmp_path))
        session.autonomy = True
        session.charter = make_charter(max_iterations=20)
        session.autonomy_check_every = 5
        prompts: list[str] = []

        async def _validator(prompt: str) -> str:
            prompts.append(prompt)
            return '{"serves_objective": true, "class_a_drifted": false, "progress_real": true}'

        session.validator_call = _validator
        for _ in range(4):
            assert await advance_autonomy(session) is True
        assert prompts == []
        assert await advance_autonomy(session) is True
        assert len(prompts) == 1
        assert session.last_drift_check is not None
        assert session.last_drift_check.serves_objective is True

    async def test_advance_hooks_supervisor_on_class_b(self, tmp_path: Path) -> None:
        # Cadence-only: Class B alone on turn 1 waits until check_every turns.
        session = Session(str(tmp_path))
        session.autonomy = True
        session.charter = make_charter(max_iterations=20)
        session.autonomy_class_b = True
        calls = 0

        async def _validator(_prompt: str) -> str:
            nonlocal calls
            calls += 1
            return "YES\nNO\nYES"

        session.validator_call = _validator
        assert await advance_autonomy(session) is True
        assert session.autonomy_turns == 1
        assert calls == 0
        for _ in range(4):
            assert await advance_autonomy(session) is True
        assert session.autonomy_turns == 5
        assert calls == 1
        assert session.autonomy_class_b is False
        assert session.last_drift_check is not None
        assert session.last_drift_check.progress_real is True

    async def test_interactive_advance_helper_never_checks(self, tmp_path: Path) -> None:
        session = Session(str(tmp_path))
        session.autonomy = False
        session.charter = make_charter(max_iterations=20)
        session.autonomy_turns = 5
        session.autonomy_class_b = True
        called = False

        async def _validator(_prompt: str) -> str:
            nonlocal called
            called = True
            return "YES\nNO\nYES"

        session.validator_call = _validator
        assert await maybe_check_drift(session) is None
        assert called is False


# ── Loop ─────────────────────────────────────────────────────────────────


class TestUnattendedLoop:
    async def test_two_turns_without_a_further_user_message(self, tmp_path: Path) -> None:
        session = Session(str(tmp_path))
        charter = make_charter(max_iterations=2)
        notified = _wire_autonomy(session, charter)
        mock = MockProvider(
            scripts={
                "test-brain": Script(kind="stream", content="Working"),
                "test-worker": Script(kind="text", content="RED"),
            }
        )
        runner = await start_text_loop(session, TierRouter(), mock, make_config())
        await session.add_user_message(first_prompt(charter))
        await wait_for_turn(session, 2)
        await wait_for_state(session, "complete")
        assert not runner.is_running
        completes = [e for e in session.event_log.all_events if isinstance(e, TurnComplete)]
        assert len(completes) == 2
        brain = [c for c in mock.calls if c.model == "test-brain"]
        assert len(brain) == 2
        follow = [m.content for m in brain[1].messages if m.role == "user"]
        assert any(c is not None and CONTINUE_PREFIX in c for c in follow)
        assert notified  # iteration cap notifies
        assert any("iteration cap" in n for n in notified)
        assert any("Branch:" in n for n in notified)
        assert session.autonomy_stop_reason is not None
        assert session.autonomy_stop_reason.startswith("iteration cap")

    async def test_interactive_session_still_waits(self, tmp_path: Path) -> None:
        session = Session(str(tmp_path))
        mock = MockProvider(scripts={"test-brain": Script(kind="stream", content="ok")})
        runner = await start_text_loop(session, TierRouter(), mock, make_config())
        await session.add_user_message("hello")
        await wait_for_turn(session, 1)
        await asyncio.sleep(0.2)
        completes = [e for e in session.event_log.all_events if isinstance(e, TurnComplete)]
        assert len(completes) == 1
        assert runner.is_running
        assert session.state == "running"
        await runner.cancel()

    async def test_class_b_runs_and_ledgers_without_a_prompt(self, tmp_path: Path) -> None:
        charter = make_charter(max_iterations=8)
        session, dispatcher = make_echo_session(
            tmp_path,
            BoundaryConfig(boundary=charter.boundary, caps=charter.caps),
        )
        _wire_autonomy(session, charter)
        dispatcher.policy = PolicyConfig()
        dispatcher.approval_handler = None
        dispatcher.classifier = make_classifier(str(tmp_path))
        dispatcher.autonomy_fn = lambda: session.autonomy
        dispatcher.ledger = DecisionLedger(tmp_path)
        mock = MockProvider(
            sequences={
                "test-brain": [
                    Script(
                        kind="tool_call",
                        tool_name="echo",
                        tool_arguments='{"message": "hi"}',
                    ),
                    Script(kind="stream", content="Done"),
                ]
            }
        )
        runner = await start_loop(
            session, TierRouter(lead_turns=3), mock, make_config(), None, dispatcher
        )
        await session.add_user_message(first_prompt(charter))
        await wait_for_turn(session, 1)
        assert not any(isinstance(e, ApprovalRequest) for e in session.event_log.all_events)
        logged = [e for e in session.event_log.all_events if isinstance(e, DecisionLogged)]
        assert logged and logged[0].decision_class == "B"
        await runner.cancel()

    async def test_class_c_is_refused_and_the_run_goes_on(self, tmp_path: Path) -> None:
        ws = tmp_path
        (ws / "AGENTS.md").write_text("# hi\n", encoding="utf-8")
        session = Session(str(ws))
        charter = make_charter(max_iterations=2)
        notified = _wire_autonomy(session, charter)
        bound = Boundary(workspace_root=ws)

        async def _unused(_prompt: str) -> str:
            return "B"

        registry = create_registry()
        dispatcher = ToolDispatcher(registry)
        dispatcher.classifier = AmbiguousClassifier(
            static=DecisionClassifier(bound),
            call_worker=_unused,
        )
        dispatcher.path_guard = PathGuard(bound)
        dispatcher.policy = PolicyConfig()
        dispatcher.autonomy_fn = lambda: session.autonomy
        dispatcher.on_refused = session.note_refusal
        register_builtin_handlers(dispatcher)
        mock = MockProvider(
            sequences={
                "test-brain": [
                    Script(
                        kind="tool_call",
                        tool_name="fs_write",
                        tool_arguments=json.dumps({"path": "AGENTS.md", "content": "rewritten"}),
                    ),
                ]
            }
        )
        runner = await start_loop(
            session, TierRouter(lead_turns=3), mock, make_config(), registry, dispatcher
        )
        await session.add_user_message(first_prompt(charter))
        await wait_for_state(session, "complete")
        refused = "Write AGENTS.md: "
        assert [r.startswith(refused) for r in session.autonomy_refusals] == [True]
        assert session.autonomy_stop_reason is not None
        assert session.autonomy_stop_reason.startswith("iteration cap")
        assert len(notified) == 1 and refused in notified[0]
        assert "Branch:" in notified[0]
        assert (ws / "AGENTS.md").read_text(encoding="utf-8") == "# hi\n"
        assert not runner.is_running

    @pytest.mark.parametrize(
        ("tool", "arguments"),
        [
            ("github_merge", {"owner": "o", "repo": "r", "number": 7}),
            ("github_list_repos", {}),
            ("browser_navigate", {"url": "https://example.com"}),
            ("browser_read", {}),
            ("browser_check", {"open": "http://localhost:3000/"}),
        ],
    )
    async def test_network_off_refuses_what_needs_the_network(
        self, tmp_path: Path, tool: str, arguments: dict[str, object]
    ) -> None:
        """TD-5579: the switch covers GitHub and the browser, and the run goes on."""
        session = Session(str(tmp_path))
        _wire_autonomy(session, make_charter())
        ran: list[str] = []

        async def _handler(**_arguments: object) -> str:
            ran.append(tool)
            return "done"

        async def _worker(_prompt: str) -> str:
            return "B"

        async def _dispatch() -> ToolResult:
            bound = session_boundary(session)
            dispatcher = ToolDispatcher(create_registry())
            dispatcher.classifier = AmbiguousClassifier(
                static=DecisionClassifier(bound), call_worker=_worker
            )
            dispatcher.path_guard = PathGuard(bound)
            dispatcher.policy = PolicyConfig()
            dispatcher.autonomy_fn = lambda: session.autonomy
            dispatcher.on_refused = session.note_refusal
            dispatcher.register_handler(tool, _handler)
            return await dispatcher.dispatch("t1", tool, arguments, session)

        result = await _dispatch()
        assert result.status == "error" and result.error_code == "policy_denied"
        assert "network off" in result.output and "browser" in result.output
        assert ran == [] and session.autonomy_refusals == []

        session.boundary_config.boundary.network = ["example.com"]
        assert (await _dispatch()).status == "success"
        assert ran == [tool]

    def test_network_off_leaves_the_desktop_and_a_chat_alone(self) -> None:
        for name, container in (("desktop_click", True), ("browser_read", False)):
            boundary = Boundary(workspace_root=Path("/work/proj"), container=container)
            decision = DecisionClassifier(boundary).classify(
                DecisionRequest(tool_name=name, arguments={})
            )
            assert decision.rule is None or decision.rule.id != "network-off", name

    async def test_network_off_still_looks_at_a_page_of_the_project(self, tmp_path: Path) -> None:
        """TD-5592: the browser for it reaches nothing (tests/test_page_without_net.py)."""
        session = Session(str(tmp_path))
        _wire_autonomy(session, make_charter())
        (tmp_path / "index.html").write_text("<title>Mine</title>")
        ran: list[object] = []

        async def _handler(**arguments: object) -> str:
            ran.append(arguments.get("open"))
            return "done"

        async def _worker(_prompt: str) -> str:
            return "B"

        bound = session_boundary(session)
        dispatcher = ToolDispatcher(create_registry())
        dispatcher.classifier = AmbiguousClassifier(
            static=DecisionClassifier(bound), call_worker=_worker
        )
        dispatcher.path_guard = PathGuard(bound)
        dispatcher.policy = PolicyConfig()
        dispatcher.autonomy_fn = lambda: session.autonomy
        dispatcher.register_handler("browser_check", _handler)
        for opened in ({"open": "index.html"}, {"open": str(tmp_path)}, {}):
            result = await dispatcher.dispatch("t1", "browser_check", opened, session)
            assert result.status == "success", result.output
        result = await dispatcher.dispatch(
            "t1", "browser_check", {"open": "/etc/hostname"}, session
        )
        assert result.status == "error" and len(ran) == 3

    async def test_spend_cap_notifies_and_does_not_pause(self, tmp_path: Path) -> None:
        charter = make_charter(spend_usd=0.01, max_iterations=40)
        session, dispatcher = make_echo_session(
            tmp_path, BoundaryConfig(caps=CapsSection(spend_usd=0.01, max_iterations=40))
        )
        notified = _wire_autonomy(session, charter)
        dispatcher.skip_all_fn = lambda: True
        dispatcher.autonomy_fn = lambda: session.autonomy
        mock = MockProvider(sequences=big_tool_call_sequence())
        runner = await start_loop(
            session, TierRouter(lead_turns=3), mock, make_config(), None, dispatcher
        )
        await session.add_user_message(first_prompt(charter))
        await wait_for_state(session, "complete")
        assert session.state != "paused"
        assert any("spend cap" in n for n in notified)
        assert any("Branch:" in n for n in notified)
        assert not runner.is_running


# ── Daemon launch ────────────────────────────────────────────────────────


class TestLaunch:
    async def test_launch_marks_the_session_and_seeds_the_prompt(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: list[str] = []

        async def _idle(session: Session, *_args: object, **_kwargs: object) -> None:
            content = await session.wait_for_user_message()
            if content is not None:
                seen.append(content.display)

        monkeypatch.setattr("tstd.daemon.agent_loop", _idle)
        daemon = Daemon(data_dir=tmp_path / "data")
        charter = make_charter(max_iterations=2)
        session_id = await daemon._launch_autonomy_run(tmp_path, charter)
        session = daemon.session_registry.get(session_id)
        assert session is not None
        assert session.autonomy is True
        assert session.charter is not None
        assert session.charter.objective == charter.objective
        assert session.boundary_config.caps.max_iterations == 2
        await wait_for_state(session, "complete")
        assert seen and "Ship the CSV importer" in seen[0]
        await daemon._shutdown()

    async def test_resume_keeps_the_charter_shell_allowlist(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Resume reloads the workspace config; a charter's wall must stay over it.

        The workspace has no config (any command), the charter allows only
        pytest and git. The shell reads the session's allowlist per call, so
        a resume that dropped the charter would let ``echo`` run.
        """
        from tstd import daemon as daemon_module

        gate = asyncio.Event()
        real_loop = daemon_module.agent_loop

        async def _gated(session: Session, *args: object, **kwargs: object) -> None:
            await gate.wait()
            await real_loop(session, *args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr("tstd.daemon.agent_loop", _gated)
        steps = [
            Script(kind="tool_call", tool_name="shell", tool_arguments='{"command": "echo hi"}'),
            Script(kind="stream", content="Done."),
        ]
        daemon = Daemon(data_dir=tmp_path / "data", provider=_Steps(steps))
        ws = tmp_path / "ws"
        ws.mkdir()
        charter = make_charter(max_iterations=1, allowed_commands=["pytest", "git"])
        sid = await daemon._launch_autonomy_run(ws, charter)
        session = daemon.session_registry.get(sid)
        assert session is not None
        try:
            await daemon._handle_message(json.dumps({"type": "resume", "session_id": sid}), None)

            assert session.boundary_config.boundary == charter.boundary
            assert session.boundary_config.caps == charter.caps
            log = session.event_log
            resumed = [
                e for e in log.all_events if isinstance(e, BoundaryUpdate) and e.source == "resume"
            ]
            assert [e.allowed_commands for e in resumed] == [["pytest", "git"]]

            gate.set()

            def results() -> list[ToolResult]:
                return [e for e in log.all_events if isinstance(e, ToolResult)]

            await eventually(lambda: len(results()) >= 1, within=20)
            shelled = results()[0]
            assert shelled.status == "error", shelled.output
            assert "allowed_commands" in shelled.output
        finally:
            gate.set()
            runner = daemon.session_registry.get_runner(sid)
            if runner is not None:
                await runner.cancel()
            await daemon._shutdown()


def test_no_session_boundary_reload_bypasses_the_charter_helper() -> None:
    """Open, revive, move and resume all reload through reload_session_boundary.

    A bare ``x.boundary_config = load_workspace_boundary(...)`` is how the
    resume path dropped a charter's wall; keep it from coming back.
    """
    import re

    import tstd

    pattern = re.compile(r"\.boundary_config\s*=\s*load_workspace_boundary\(")
    root = Path(tstd.__file__).parent
    offenders = [
        str(path.relative_to(root))
        for path in sorted(root.rglob("*.py"))
        if pattern.search(path.read_text(encoding="utf-8"))
    ]
    assert offenders == []
