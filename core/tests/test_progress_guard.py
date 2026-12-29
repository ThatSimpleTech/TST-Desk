"""Interactive progress guard (TD-5002, TD-5464, TD-5475).

The same tool batch repeated ``IDENTICAL_ROUNDS`` times in a row gets the
model a note and the turn goes on. A turn a person can resume pauses only
after ``REPEATS_AFTER_WARNING`` more; one nobody can resume (``tst run
--on-ask deny-and-continue``, a scheduled job) is warned again and never
paused. A write, a different batch, a changed result, a poll of a job that
is still running, or Resume clears the streak. A long
turn with varied calls is never warned, paused or asked a tool-free
question. Autonomy sessions and delegate children are left alone.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from tests.test_cap_enforcement import make_echo_session, wait_for_state
from tests.test_dispatch import make_config, start_loop, wait_for_turn
from tests.test_shell_tools import make_shell_dispatcher
from tstd.mock import MockProvider, Script
from tstd.progress_guard import (
    IDENTICAL_ROUNDS,
    REPEATS_AFTER_WARNING,
    ProgressGuard,
    ToolNote,
    tool_note,
)
from tstd.protocol import ApprovalRequest, AssistantDelta, RunPermissions, TurnComplete
from tstd.protocol import SessionState as SessionStateEvent
from tstd.router import TierRouter
from tstd.session import QueuedUserMessage, Session
from tstd.tools.delegate_background import delegate_output, register_delegate_job_tools
from tstd.tools.shell_job_tools import register_shell_job_tools, shell_job_output

#: More distinct tool rounds than the old 12-call window and 52-call budget.
LONG_RUN = 60


def test_the_streak_thresholds() -> None:
    assert IDENTICAL_ROUNDS == 4
    assert REPEATS_AFTER_WARNING == 4


def _reads(n: int, key: str = "k") -> list[ToolNote]:
    return [tool_note("fs_read", {key: i}, status="success", output="x") for i in range(n)]


def _ls(output: str = "a.txt") -> list[ToolNote]:
    return [tool_note("shell", {"command": "ls"}, status="success", output=output)]


async def test_a_long_output_saved_again_is_still_the_same_result(tmp_path: Path) -> None:
    """TD-5499: each run saves to a new file, and its name is no news."""
    session, shell = Session(str(tmp_path)), make_shell_dispatcher(tmp_path)
    arguments = {"command": f'"{sys.executable}" -c "print(8 * chr(120) * 9000)"'}
    outputs = [await shell.dispatch(f"c{n}", "shell", arguments, session) for n in range(2)]
    assert "the full output is in " in outputs[0].output
    assert outputs[0].output != outputs[1].output
    first, second = (
        tool_note("shell", arguments, status=o.status, output=o.output) for o in outputs
    )
    assert first == second


def _gates(guard: ProgressGuard, batches: int, *, unattended: bool = False) -> list[str]:
    """Note the same ``ls`` *batches* times; the gate after each."""
    gates: list[str] = []
    for _ in range(batches):
        guard.note_tools(_ls())
        gates.append(guard.before_model_call(unattended=unattended))
    return gates


class TestGuardRules:
    def test_a_long_run_of_varied_calls_never_warns(self) -> None:
        guard = ProgressGuard()
        for i in range(LONG_RUN * 5):
            guard.note_tools(_reads(1, key=f"k{i}"))
            assert guard.before_model_call() == "proceed"
            assert guard.before_model_call(unattended=True) == "proceed"

    def test_the_same_batch_four_times_warns_and_goes_on(self) -> None:
        guard = ProgressGuard()
        gates = _gates(guard, IDENTICAL_ROUNDS)
        assert gates == ["proceed"] * (IDENTICAL_ROUNDS - 1) + ["warn"]
        assert guard.pause_reason == ""
        assert guard.warning.startswith("[TST Desk] You have made the same call to shell 4 times")
        assert "same arguments, and got the same result each time" in guard.warning
        assert "next open todo item" in guard.warning
        # Asked again before another batch (a retried model call): no second note.
        assert guard.before_model_call() == "proceed"

    def test_a_changing_result_is_not_a_repeat(self) -> None:
        """TD-5504: the same call that shows something new each time is going somewhere."""
        guard = ProgressGuard()
        for i in range(LONG_RUN):
            guard.note_tools(_ls(output=f"build {i}% done"))
            assert guard.before_model_call() == "proceed"
            assert guard.identical_streak == 1

    def test_a_new_result_after_a_warning_starts_over(self) -> None:
        guard = ProgressGuard()
        assert _gates(guard, IDENTICAL_ROUNDS)[-1] == "warn"
        guard.note_tools(_ls(output="b.txt"))
        assert guard.before_model_call() == "proceed"
        # A fresh repeat is warned first, not paused.
        assert _gates(guard, IDENTICAL_ROUNDS)[-1] == "warn"

    def test_a_poll_of_something_running_is_never_counted(self) -> None:
        """TD-5504: a quiet build answers every poll with the same empty output."""
        guard = ProgressGuard()
        poll = tool_note(
            "shell_job_output", {"job_id": "job-1"}, status="success", output="(none)", waiting=True
        )
        read = tool_note("fs_read", {"path": "build.log"}, status="success", output="")
        for batch in ([poll], [poll, read]):
            for _ in range(LONG_RUN):
                guard.note_tools(batch)
                assert guard.before_model_call() == "proceed"
                assert guard.identical_streak == 0

    def test_a_sleep_before_each_poll_is_waiting_too(self) -> None:
        """TD-5504: ``sleep 60`` and then a poll, in one batch or in two."""
        guard = ProgressGuard()
        sleep = tool_note("shell", {"command": "sleep 60"}, status="success", output="exit code: 0")
        poll = tool_note(
            "shell_job_output", {"job_id": "job-1"}, status="success", output="(none)", waiting=True
        )
        for rounds in ([[sleep], [poll]], [[sleep, poll]]):
            for _ in range(LONG_RUN):
                for batch in rounds:
                    guard.note_tools(batch)
                    assert guard.before_model_call() == "proceed"

    def test_reading_a_finished_job_over_and_over_is_a_repeat(self) -> None:
        guard = ProgressGuard()
        ended = tool_note(
            "shell_job_output", {"job_id": "job-1"}, status="success", output="exited with code 0"
        )
        for _ in range(IDENTICAL_ROUNDS):
            guard.note_tools([ended])
        assert guard.before_model_call() == "warn"

    def test_an_attended_turn_pauses_only_after_more_repeats(self) -> None:
        guard = ProgressGuard()
        gates = _gates(guard, IDENTICAL_ROUNDS + REPEATS_AFTER_WARNING)
        assert gates.count("warn") == 1
        assert gates[-1] == "pause"
        assert gates[:-1].count("pause") == 0
        assert guard.pause_reason == "progress guard: the same tool call repeated 8 times"

    def test_an_unattended_turn_is_warned_again_and_never_paused(self) -> None:
        guard = ProgressGuard()
        gates = _gates(guard, 40, unattended=True)
        assert "pause" not in gates
        assert gates.count("warn") == 40 // REPEATS_AFTER_WARNING
        assert [i + 1 for i, g in enumerate(gates) if g == "warn"][:3] == [4, 8, 12]
        assert "40 times" in guard.warning
        assert guard.pause_reason == ""

    def test_a_different_command_breaks_the_streak(self) -> None:
        guard = ProgressGuard()
        guard.note_tools(_ls())
        guard.note_tools(_ls())
        guard.note_tools([tool_note("shell", {"command": "pwd"}, status="success")])
        assert guard.identical_streak == 1
        assert guard.before_model_call() == "proceed"

    def test_a_different_batch_after_a_warning_starts_over(self) -> None:
        guard = ProgressGuard()
        assert _gates(guard, IDENTICAL_ROUNDS)[-1] == "warn"
        guard.note_tools([tool_note("shell", {"command": "pwd"}, status="success")])
        # A fresh repeat is warned first, not paused.
        assert _gates(guard, IDENTICAL_ROUNDS)[-1] == "warn"

    def test_a_write_clears_the_streak(self) -> None:
        guard = ProgressGuard()
        for _ in range(IDENTICAL_ROUNDS - 1):
            guard.note_tools(_ls())
        guard.note_tools([tool_note("fs_write", {"path": "a.ts"}, status="success")])
        assert guard.identical_streak == 0
        guard.note_tools(_ls())
        assert guard.before_model_call() == "proceed"

    def test_a_failed_write_is_not_progress(self) -> None:
        guard = ProgressGuard()
        failed = [tool_note("fs_edit", {"path": "a.ts"}, status="error")]
        for _ in range(IDENTICAL_ROUNDS):
            guard.note_tools(failed)
        assert guard.before_model_call() == "warn"
        assert "same call to fs_edit" in guard.warning

    def test_a_parallel_batch_is_one_round(self) -> None:
        guard = ProgressGuard()
        guard.note_tools(_reads(LONG_RUN))
        assert guard.identical_streak == 1
        assert guard.before_model_call() == "proceed"

    def test_a_repeated_batch_names_each_tool_once(self) -> None:
        guard = ProgressGuard()
        batch = [*_ls(), *_ls("b.txt"), tool_note("fs_read", {"path": "a"}, status="success")]
        for _ in range(IDENTICAL_ROUNDS):
            guard.note_tools(batch)
        assert guard.before_model_call() == "warn"
        assert "same calls (shell, fs_read) 4 times" in guard.warning

    def test_resume_clears_the_streak(self) -> None:
        guard = ProgressGuard()
        assert _gates(guard, IDENTICAL_ROUNDS + REPEATS_AFTER_WARNING)[-1] == "pause"
        guard.on_resume()
        assert guard.before_model_call() == "proceed"
        assert guard.identical_streak == 0
        assert guard.pause_reason == ""
        # After Resume the model is warned again before any pause.
        assert _gates(guard, IDENTICAL_ROUNDS)[-1] == "warn"


#: The answer to the app's question at the end of three or more calls without a list.
GOAL_MET = Script(kind="stream", content="Goal: met")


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
    deny_and_continue: bool = False,
    scheduled: bool = False,
):
    session, dispatcher = make_echo_session(tmp_path, session_boundary())
    session.autonomy = autonomy
    session.delegate_depth = 1 if delegate else 0
    session.scheduled_run = scheduled
    if skip_all:
        dispatcher.skip_all_fn = lambda: True
    mock = MockProvider(sequences=sequences)
    # Every tool round counts as a router turn. Stay on the scripted brain
    # model for the whole guard window.
    runner = await start_loop(
        session, TierRouter(lead_turns=80), mock, make_config(), None, dispatcher
    )
    message = "build the feature"
    await session.add_user_message(
        QueuedUserMessage(
            display=message,
            provider=message,
            run_permissions=RunPermissions(on_ask="deny_and_continue"),
        )
        if deny_and_continue
        else message
    )
    return session, mock, runner


def _same(n: int, *tail: Script) -> dict[str, list[Script]]:
    same = Script(kind="tool_call", tool_name="echo", tool_arguments='{"message": "hi"}')
    return {"test-brain": [*([same] * n), *tail]}


def _warnings(mock: MockProvider) -> list[int]:
    """The model calls (1-based) whose request carried a new repeat warning."""
    seen = 0
    found: list[int] = []
    for number, call in enumerate(_brain_calls(mock), 1):
        count = _request_text(call).count("You have made the same call to echo")
        if count > seen:
            found.append(number)
        seen = count
    return found


def session_boundary():
    from tstd.boundary_config import BoundaryConfig

    return BoundaryConfig()


class TestLoop:
    async def test_a_long_run_of_varied_calls_finishes(self, tmp_path: Path) -> None:
        # Distinct tool calls past the old windows run on with no question and no pause.
        session, mock, runner = await _run(
            tmp_path,
            _echoes(LONG_RUN, Script(kind="stream", content="All done."), GOAL_MET),
            skip_all=False,
        )
        turn = await wait_for_turn(session, 1, 8.0)
        assert isinstance(turn, TurnComplete)
        assert turn.failed is False
        assert _deltas(session) == "All done."  # the answer to the app isn't shown (TD-5607)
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
            _echoes(LONG_RUN + 5, Script(kind="stream", content="Done"), GOAL_MET),
        )
        turn = await wait_for_turn(session, 1, 8.0)
        assert isinstance(turn, TurnComplete)
        assert "Next:" not in _deltas(session)
        assert "Done" in _deltas(session)
        brain = _brain_calls(mock)
        assert len(brain) == LONG_RUN + 7
        assert all("Progress check" not in _request_text(call) for call in brain)
        await runner.cancel()

    async def test_the_same_call_repeated_is_warned_and_the_turn_goes_on(
        self, tmp_path: Path
    ) -> None:
        session, mock, runner = await _run(
            tmp_path, _same(IDENTICAL_ROUNDS, Script(kind="stream", content="Changed tack."))
        )
        turn = await wait_for_turn(session, 1, 8.0)
        assert isinstance(turn, TurnComplete)
        assert turn.failed is False
        assert _pause_reason(session) == ""
        assert "Changed tack." in _deltas(session)
        # The call after the fourth identical batch reads the note.
        assert _warnings(mock) == [IDENTICAL_ROUNDS + 1]
        note = _request_text(_brain_calls(mock)[-1])
        assert "4 times in a row with the same arguments, and got the same result" in note
        await runner.cancel()

    async def test_resume_continues_the_same_turn(self, tmp_path: Path) -> None:
        # A pause after the warning can still be resumed cleanly by the user.
        session, _mock, runner = await _run(
            tmp_path,
            _same(
                IDENTICAL_ROUNDS + REPEATS_AFTER_WARNING,
                Script(kind="stream", content="Done after resume"),
            ),
        )
        await wait_for_state(session, "paused", 8.0)
        await session.resume()
        turn = await wait_for_turn(session, 1, 8.0)
        assert isinstance(turn, TurnComplete)
        assert "Done after resume" in _deltas(session)
        assert session.state == "running"
        await runner.cancel()

    async def test_repeating_after_the_warning_pauses_an_attended_turn(
        self, tmp_path: Path
    ) -> None:
        repeats = IDENTICAL_ROUNDS + REPEATS_AFTER_WARNING
        session, mock, runner = await _run(
            tmp_path, _same(repeats, Script(kind="stream", content="nope"))
        )
        await wait_for_state(session, "paused", 8.0)
        assert _pause_reason(session) == "progress guard: the same tool call repeated 8 times"
        assert len(_brain_calls(mock)) == repeats
        assert _warnings(mock) == [IDENTICAL_ROUNDS + 1]
        await runner.cancel()

    async def test_waiting_on_a_quiet_job_is_never_paused(self, tmp_path: Path) -> None:
        """TD-5504: forty polls of a running build and of a worker, all with the same answer."""
        polls = 40
        session, dispatcher = make_echo_session(tmp_path, session_boundary())
        register_shell_job_tools(dispatcher.registry)
        dispatcher.register_handler("shell_job_output", shell_job_output)
        register_delegate_job_tools(dispatcher.registry)
        dispatcher.register_handler("delegate_output", delegate_output)

        async def kill() -> str | None:
            return None

        build = session.shell_jobs.new_job("make", kill)
        await session.shell_jobs.add(build)
        worker = session.workers.new(
            call_id="c", label="Look", kind="explore", task="Look around", agent=None
        )
        worker.state = "running"

        def poll(tool: str, **arguments: str) -> Script:
            return Script(kind="tool_call", tool_name=tool, tool_arguments=json.dumps(arguments))

        mock = MockProvider(
            sequences={
                "test-brain": [
                    *[poll("shell_job_output", job_id=build.job_id)] * polls,
                    *[poll("shell_job_output")] * polls,
                    *[poll("delegate_output", worker_id=worker.id)] * polls,
                    Script(kind="stream", content="Still building."),
                ]
            }
        )
        runner = await start_loop(
            session, TierRouter(lead_turns=200), mock, make_config(), None, dispatcher
        )
        await session.add_user_message("wait for the build")
        # The limit is for the next call. All 121 together take as long as the
        # computer's load lets them (TD-5606).
        while (calls := len(_brain_calls(mock))) <= 3 * polls:
            async with asyncio.timeout(8.0):
                while len(_brain_calls(mock)) == calls:
                    assert _pause_reason(session) == ""
                    await asyncio.sleep(0.01)
        text = _request_text(_brain_calls(mock)[-1])
        assert text.count("job-1: running") >= polls
        assert "You have made the same call" not in text
        assert _pause_reason(session) == ""
        await runner.cancel()

    async def test_a_poll_that_is_refused_is_not_waiting(self, tmp_path: Path) -> None:
        """TD-5504: a call that fails the same way each time shows nothing of the job."""
        session, dispatcher = make_echo_session(tmp_path, session_boundary())
        register_shell_job_tools(dispatcher.registry)
        dispatcher.register_handler("shell_job_output", shell_job_output)

        async def kill() -> str | None:
            return None

        await session.shell_jobs.add(session.shell_jobs.new_job("make", kill))
        bad = json.dumps({"job_id": "job-1", "wait_secs": "a while"})
        poll = Script(kind="tool_call", tool_name="shell_job_output", tool_arguments=bad)
        mock = MockProvider(
            sequences={
                "test-brain": [poll] * IDENTICAL_ROUNDS
                + [Script(kind="stream", content="It cannot be read.")]
            }
        )
        runner = await start_loop(
            session, TierRouter(lead_turns=200), mock, make_config(), None, dispatcher
        )
        await session.add_user_message("wait for the build")
        await wait_for_turn(session, 1)
        assert "You have made the same call" in _request_text(_brain_calls(mock)[-1])
        await runner.cancel()

    async def test_a_deny_and_continue_turn_is_never_paused(self, tmp_path: Path) -> None:
        repeats = 5 * IDENTICAL_ROUNDS
        session, mock, runner = await _run(
            tmp_path,
            _same(repeats, Script(kind="stream", content="Moved on."), GOAL_MET),
            deny_and_continue=True,
        )
        turn = await wait_for_turn(session, 1, 8.0)
        assert isinstance(turn, TurnComplete)
        assert turn.failed is False
        assert _pause_reason(session) == ""
        assert "Moved on." in _deltas(session)
        assert len(_brain_calls(mock)) == repeats + 2
        assert _warnings(mock) == [5, 9, 13, 17, 21]
        await runner.cancel()

    async def test_a_scheduled_turn_is_never_paused(self, tmp_path: Path) -> None:
        repeats = 3 * IDENTICAL_ROUNDS
        session, mock, runner = await _run(
            tmp_path, _same(repeats, Script(kind="stream", content="Moved on.")), scheduled=True
        )
        turn = await wait_for_turn(session, 1, 8.0)
        assert isinstance(turn, TurnComplete)
        assert _pause_reason(session) == ""
        assert _warnings(mock) == [5, 9, 13]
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
