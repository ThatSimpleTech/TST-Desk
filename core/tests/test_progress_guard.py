"""Interactive progress guard (TD-5002, TD-5464).

The same tool batch repeated ``IDENTICAL_ROUNDS`` times in a row pauses
the turn; a write, or the user pressing Resume, clears the streak. A long
turn with varied calls never pauses and is never asked a tool-free
question. Autonomy sessions and delegate children are left alone.
"""

from __future__ import annotations

import json
from pathlib import Path

from tests.test_cap_enforcement import make_echo_session, wait_for_state
from tests.test_dispatch import make_config, start_loop, wait_for_turn
from tstd.mock import MockProvider, Script
from tstd.progress_guard import IDENTICAL_ROUNDS, ProgressGuard, tool_note
from tstd.protocol import ApprovalRequest, AssistantDelta, TurnComplete
from tstd.protocol import SessionState as SessionStateEvent
from tstd.router import TierRouter
from tstd.session import Session

#: More distinct tool rounds than the old 12-call window and 52-call budget.
LONG_RUN = 60


def test_the_streak_threshold() -> None:
    assert IDENTICAL_ROUNDS == 4


def _reads(n: int, key: str = "k") -> list[tuple[str, str, bool]]:
    return [("fs_read", json.dumps({key: i}), False) for i in range(n)]


class TestGuardRules:
    def test_a_long_run_of_varied_calls_never_pauses(self) -> None:
        guard = ProgressGuard()
        for i in range(LONG_RUN * 5):
            guard.note_tools(_reads(1, key=f"k{i}"))
            assert guard.before_model_call() == "proceed"

    def test_the_same_batch_four_times_pauses(self) -> None:
        guard = ProgressGuard()
        same = [("shell", '{"command":"ls"}', False)]
        for _ in range(IDENTICAL_ROUNDS - 1):
            guard.note_tools(same)
            assert guard.before_model_call() == "proceed"
        guard.note_tools(same)
        assert guard.before_model_call() == "pause"
        assert guard.pause_reason == "progress guard: the same tool call repeated 4 times"

    def test_a_different_command_breaks_the_streak(self) -> None:
        guard = ProgressGuard()
        guard.note_tools([("shell", '{"command":"ls"}', False)])
        guard.note_tools([("shell", '{"command":"ls"}', False)])
        guard.note_tools([("shell", '{"command":"pwd"}', False)])
        assert guard.identical_streak == 1
        assert guard.before_model_call() == "proceed"

    def test_a_write_clears_the_streak(self) -> None:
        guard = ProgressGuard()
        same = [("shell", '{"command":"ls"}', False)]
        for _ in range(IDENTICAL_ROUNDS - 1):
            guard.note_tools(same)
        guard.note_tools([tool_note("fs_write", {"path": "a.ts"}, status="success")])
        assert guard.identical_streak == 0
        guard.note_tools(same)
        assert guard.before_model_call() == "proceed"

    def test_a_failed_write_is_not_progress(self) -> None:
        guard = ProgressGuard()
        failed = [tool_note("fs_edit", {"path": "a.ts"}, status="error")]
        for _ in range(IDENTICAL_ROUNDS):
            guard.note_tools(failed)
        assert guard.before_model_call() == "pause"

    def test_a_parallel_batch_is_one_round(self) -> None:
        guard = ProgressGuard()
        guard.note_tools(_reads(LONG_RUN))
        assert guard.identical_streak == 1
        assert guard.before_model_call() == "proceed"

    def test_resume_clears_the_streak(self) -> None:
        guard = ProgressGuard()
        same = [("shell", '{"command":"ls"}', False)]
        for _ in range(IDENTICAL_ROUNDS):
            guard.note_tools(same)
        assert guard.before_model_call() == "pause"
        guard.on_resume()
        assert guard.before_model_call() == "proceed"
        assert guard.identical_streak == 0
        assert guard.pause_reason == ""


def _echoes(n: int, *tail: Script) -> dict[str, list[Script]]:
    calls = [
        Script(
            kind="tool_call",
            tool_name="echo",
            tool_arguments=json.dumps({"message": f"read-{i}"}),
        )
        for i in range(n)
    ]
    calls.extend(tail)
    return {"test-brain": calls}


def _deltas(session: Session) -> str:
    return "".join(e.delta for e in session.event_log.all_events if isinstance(e, AssistantDelta))


def _pause_reason(session: Session) -> str:
    reasons = [
        e.reason or ""
        for e in session.event_log.all_events
        if isinstance(e, SessionStateEvent) and e.state == "paused"
    ]
    return reasons[-1] if reasons else ""


def _brain_calls(mock: MockProvider) -> list[object]:
    return [call for call in mock.calls if call.model == "test-brain"]


def _request_text(request: object) -> str:
    messages = getattr(request, "messages", [])
    parts: list[str] = []
    for message in messages:
        content = getattr(message, "content", None)
        if isinstance(content, str):
            parts.append(content)
    return " ".join(parts)


async def _run(
    tmp_path: Path,
    sequences: dict[str, list[Script]],
    *,
    autonomy: bool = False,
    skip_all: bool = False,
    delegate: bool = False,
):
    session, dispatcher = make_echo_session(tmp_path, session_boundary())
    session.autonomy = autonomy
    session.delegate_depth = 1 if delegate else 0
    if skip_all:
        dispatcher.skip_all_fn = lambda: True
    mock = MockProvider(sequences=sequences)
    # Every tool round counts as a router turn. Stay on the scripted brain
    # model for the whole guard window.
    runner = await start_loop(
        session, TierRouter(lead_turns=80), mock, make_config(), None, dispatcher
    )
    await session.add_user_message("build the feature")
    return session, mock, runner


def session_boundary():
    from tstd.boundary_config import BoundaryConfig

    return BoundaryConfig()


class TestLoop:
    async def test_a_long_run_of_varied_calls_finishes(self, tmp_path: Path) -> None:
        # Distinct tool calls past the old windows run on with no question and no pause.
        session, mock, runner = await _run(
            tmp_path,
            _echoes(LONG_RUN, Script(kind="stream", content="All done.")),
            skip_all=False,
        )
        turn = await wait_for_turn(session, 1, 8.0)
        assert isinstance(turn, TurnComplete)
        assert turn.failed is False
        assert _deltas(session) == "All done."
        assert all("Progress check" not in _request_text(call) for call in _brain_calls(mock))
        assert _pause_reason(session) == ""
        assert not [e for e in session.event_log.all_events if isinstance(e, ApprovalRequest)]
        await runner.cancel()

    async def test_narration_with_a_tool_call_runs_on(self, tmp_path: Path) -> None:
        call = Script(
            kind="tool_call",
            narration="Let me read the next file.",
            tool_name="echo",
            tool_arguments='{"message": "more"}',
        )
        session, _mock, runner = await _run(
            tmp_path,
            _echoes(LONG_RUN, call, Script(kind="stream", content="Finished.")),
            skip_all=False,
        )
        turn = await wait_for_turn(session, 1, 8.0)
        assert isinstance(turn, TurnComplete)
        assert _pause_reason(session) == ""
        assert "Finished." in _deltas(session)
        await runner.cancel()

    async def test_a_long_run_gets_no_injected_notes(self, tmp_path: Path) -> None:
        # No "Next: ..." line and no "Progress check" prompt mid-turn.
        session, mock, runner = await _run(
            tmp_path,
            _echoes(LONG_RUN + 5, Script(kind="stream", content="Done")),
        )
        turn = await wait_for_turn(session, 1, 8.0)
        assert isinstance(turn, TurnComplete)
        assert "Next:" not in _deltas(session)
        assert "Done" in _deltas(session)
        brain = _brain_calls(mock)
        assert len(brain) == LONG_RUN + 6
        assert all("Progress check" not in _request_text(call) for call in brain)
        await runner.cancel()

    async def test_resume_continues_the_same_turn(self, tmp_path: Path) -> None:
        # Pausing on an identical-call loop can still be resumed cleanly by the user.
        same = Script(kind="tool_call", tool_name="echo", tool_arguments='{"message": "hi"}')
        session, _mock, runner = await _run(
            tmp_path,
            {
                "test-brain": [
                    *([same] * IDENTICAL_ROUNDS),
                    Script(kind="stream", content="Done after resume"),
                ]
            },
        )
        await wait_for_state(session, "paused", 8.0)
        await session.resume()
        turn = await wait_for_turn(session, 1, 8.0)
        assert isinstance(turn, TurnComplete)
        assert "Done after resume" in _deltas(session)
        assert session.state == "running"
        await runner.cancel()

    async def test_the_same_call_repeated_pauses(self, tmp_path: Path) -> None:
        same = Script(kind="tool_call", tool_name="echo", tool_arguments='{"message": "hi"}')
        session, mock, runner = await _run(
            tmp_path,
            {"test-brain": [*([same] * IDENTICAL_ROUNDS), Script(kind="stream", content="nope")]},
        )
        await wait_for_state(session, "paused", 8.0)
        assert "same tool call" in _pause_reason(session)
        assert len(_brain_calls(mock)) == IDENTICAL_ROUNDS
        await runner.cancel()

    async def test_autonomy_is_left_alone(self, tmp_path: Path) -> None:
        session, mock, runner = await _run(
            tmp_path,
            _echoes(LONG_RUN, Script(kind="stream", content="Done")),
            autonomy=True,
        )
        turn = await wait_for_turn(session, 1, 8.0)
        assert isinstance(turn, TurnComplete)
        assert _deltas(session) == "Done"
        assert session.state != "paused"
        brain = _brain_calls(mock)
        assert len(brain) == LONG_RUN + 1
        assert all("Progress check" not in _request_text(call) for call in brain)
        await runner.cancel()

    async def test_a_delegate_child_does_not_pause(self, tmp_path: Path) -> None:
        session, mock, runner = await _run(
            tmp_path,
            _echoes(LONG_RUN, Script(kind="stream", content="Done")),
            delegate=True,
        )
        turn = await wait_for_turn(session, 1, 8.0)
        assert isinstance(turn, TurnComplete)
        assert _deltas(session) == "Done"
        assert session.state != "paused"
        brain = _brain_calls(mock)
        assert all("Progress check" not in _request_text(call) for call in brain)
        await runner.cancel()
