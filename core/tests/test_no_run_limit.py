"""TD-5438: no limit on how long an interactive turn runs.

The owner: "There should not be a limit on how long it can run." These
run the whole loop with the mock provider: long turns that keep making
progress are never paused, a check answered through the follow-through
path opens fresh windows, the follow-through nudge survives the caps when
approvals are off, and the empty-reply and overflow retries are one per
hiccup, not one per turn.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

from tests.test_cap_enforcement import make_echo_session, wait_for_state
from tests.test_dispatch import make_config, start_loop, wait_for_turn
from tests.test_progress_guard import _brain_calls, _pause_reason
from tstd.boundary_config import BoundaryConfig, CapsSection
from tstd.mock import MockProvider, Script
from tstd.progress_guard import (
    FOLLOW_THROUGH_INSTRUCTION,
    MODEL_CALL_WINDOW,
    PROGRESS_CHECK_INSTRUCTION,
    TOOL_WINDOW,
)
from tstd.router import TierRouter
from tstd.session import Session

ANNOUNCES = "I've read the notes. Next I'll extract the unfinished actions."


def _say(text: str) -> Script:
    return Script(kind="stream", content=text)


def _echo(message: str, narration: str = "") -> Script:
    return Script(
        kind="tool_call",
        tool_name="echo",
        tool_arguments=json.dumps({"message": message}),
        narration=narration,
    )


def _empty() -> Script:
    return Script(kind="stream", reasoning="Hmm, well")


def _overflow() -> Script:
    return Script(
        kind="error",
        error_code="context_overflow",
        status_code=400,
        content="This model's maximum context length is 8192 tokens.",
    )


async def _run(
    tmp_path: Path,
    scripts: Sequence[Script],
    *,
    skip_all: bool = True,
    caps: CapsSection | None = None,
) -> tuple[Session, MockProvider, object]:
    boundary = BoundaryConfig() if caps is None else BoundaryConfig(caps=caps)
    session, dispatcher = make_echo_session(tmp_path, boundary)
    if skip_all:
        dispatcher.skip_all_fn = lambda: True
    mock = MockProvider(sequences={"test-brain": list(scripts)}, default=_say("unscripted"))
    runner = await start_loop(
        session,
        TierRouter(lead_turns=5000),
        mock,
        make_config(),
        dispatcher.registry,
        dispatcher,
    )
    await session.add_user_message("go")
    return session, mock, runner


def _ending_on(mock: MockProvider, text: str) -> list[int]:
    return [i for i, call in enumerate(_brain_calls(mock)) if call.messages[-1].content == text]


async def test_six_tool_windows_in_a_row_never_pause(tmp_path: Path) -> None:
    scripts: list[Script] = []
    for window in range(6):
        scripts += [_echo(f"r{window}-{i}") for i in range(TOOL_WINDOW)]
        scripts.append(_say(f"CONTINUE: step {window}"))
    scripts.append(_say("Finished."))
    session, mock, runner = await _run(tmp_path, scripts)
    turn = await wait_for_turn(session, 1, 60.0)
    await runner.cancel()  # type: ignore[attr-defined]
    # Before TD-5438 the fourth window paused: "three checks did not finish the turn".
    assert len(_ending_on(mock, PROGRESS_CHECK_INSTRUCTION)) == 6
    assert _pause_reason(session) == ""
    assert turn.failed is False


async def test_three_model_call_windows_ask_and_never_pause(tmp_path: Path) -> None:
    scripts: list[Script] = []
    for window in range(3):
        scripts += [
            _echo(f"r{window}-{i}", narration=f"Reading {window}-{i}.")
            for i in range(MODEL_CALL_WINDOW)
        ]
        scripts.append(_say(f"CONTINUE: part {window}"))
    scripts.append(_say("Finished."))
    session, mock, runner = await _run(tmp_path, scripts)
    turn = await wait_for_turn(session, 1, 120.0)
    await runner.cancel()  # type: ignore[attr-defined]
    # Before TD-5438 call 52 paused: "52 model calls without a file write".
    assert len(_ending_on(mock, PROGRESS_CHECK_INSTRUCTION)) == 3
    assert _pause_reason(session) == ""
    assert turn.failed is False


async def test_a_check_answered_through_follow_through_opens_fresh_windows(
    tmp_path: Path,
) -> None:
    # Review of TD-5438: the 52-call count was not reset on this path, so
    # the model was asked again after every call and a repeat paused it.
    scripts = [_echo(f"r-{i}", narration=f"Reading {i}.") for i in range(MODEL_CALL_WINDOW)]
    scripts += [
        _say(ANNOUNCES),  # the progress check's answer: no label, announces a step
        _say("CONTINUE: extract the actions"),  # the follow-through nudge's answer
        _echo("work-1", narration="Extracting."),
        _echo("work-2", narration="Grouping."),
        _echo("work-3", narration="Sorting."),
        _say("Finished."),
    ]
    session, mock, runner = await _run(tmp_path, scripts)
    turn = await wait_for_turn(session, 1, 60.0)
    await runner.cancel()  # type: ignore[attr-defined]
    assert len(_ending_on(mock, PROGRESS_CHECK_INSTRUCTION)) == 1
    assert len(_ending_on(mock, FOLLOW_THROUGH_INSTRUCTION)) == 1
    assert _pause_reason(session) == ""
    assert (turn.failed, turn.stopped_after_continue) == (False, False)


async def test_past_the_call_cap_with_approvals_off_the_nudge_still_comes(
    tmp_path: Path,
) -> None:
    # Review of TD-5438: cap_reached ignored skip-all, so past the caps every
    # "Next I'll ..." ended the turn as stopped short with approvals off.
    session, mock, runner = await _run(
        tmp_path,
        [_say(ANNOUNCES), _say("DONE: the actions are extracted.")],
        caps=CapsSection(max_iterations=1),
    )
    turn = await wait_for_turn(session, 1, 20.0)
    await runner.cancel()  # type: ignore[attr-defined]
    assert len(_ending_on(mock, FOLLOW_THROUGH_INSTRUCTION)) == 1
    assert turn.stopped_after_continue is False


async def test_past_the_spend_cap_with_approvals_off_the_nudge_still_comes(
    tmp_path: Path,
) -> None:
    session, mock, runner = await _run(
        tmp_path,
        [_say(ANNOUNCES), _say("DONE: the actions are extracted.")],
        caps=CapsSection(spend_usd=0),
    )
    turn = await wait_for_turn(session, 1, 20.0)
    await runner.cancel()  # type: ignore[attr-defined]
    assert len(_ending_on(mock, FOLLOW_THROUGH_INSTRUCTION)) == 1
    assert turn.stopped_after_continue is False


async def test_two_empty_replies_apart_do_not_fail_a_long_turn(tmp_path: Path) -> None:
    # Before TD-5438 the retry was one per turn: a second hiccup anywhere in
    # a long turn failed it.
    scripts = [_echo("a"), _empty(), _echo("b"), _empty(), _echo("c"), _say("Finished.")]
    session, mock, runner = await _run(tmp_path, scripts)
    turn = await wait_for_turn(session, 1, 30.0)
    await runner.cancel()  # type: ignore[attr-defined]
    assert (turn.failed, turn.error_code) == (False, None)
    assert len(_brain_calls(mock)) == 6


async def test_two_empty_replies_in_a_row_still_fail(tmp_path: Path) -> None:
    session, _mock, runner = await _run(tmp_path, [_echo("a"), _empty(), _empty()])
    turn = await wait_for_turn(session, 1, 30.0)
    await runner.cancel()  # type: ignore[attr-defined]
    assert (turn.failed, turn.error_code) == (True, "empty_completion")


async def test_two_overflows_apart_are_each_retried(tmp_path: Path) -> None:
    scripts = [_echo("a"), _overflow(), _echo("b"), _overflow(), _say("Finished.")]
    session, mock, runner = await _run(tmp_path, scripts)
    turn = await wait_for_turn(session, 1, 30.0)
    await runner.cancel()  # type: ignore[attr-defined]
    assert (turn.failed, turn.error_code) == (False, None)
    assert len(_brain_calls(mock)) == 5


async def test_two_overflows_in_a_row_still_fail(tmp_path: Path) -> None:
    session, _mock, runner = await _run(tmp_path, [_echo("a"), _overflow(), _overflow()])
    turn = await wait_for_turn(session, 1, 30.0)
    await runner.cancel()  # type: ignore[attr-defined]
    assert (turn.failed, turn.error_code) == (True, "context_overflow")


async def test_a_follow_through_in_the_main_loop_opens_fresh_windows(tmp_path: Path) -> None:
    # Review round 2: 51 narrated calls, then a reply that announces a step.
    # Its nudge's CONTINUE used to leave the 52-call count at 52, so the
    # progress check ran at once and a repeat of the step paused the turn.
    scripts = [_echo(f"r-{i}", narration=f"Reading {i}.") for i in range(MODEL_CALL_WINDOW - 1)]
    scripts += [
        _say(ANNOUNCES),
        _say("CONTINUE: extract the actions"),
        _echo("work-1", narration="Extracting."),
        _echo("work-2", narration="Grouping."),
        _say("Finished."),
    ]
    session, mock, runner = await _run(tmp_path, scripts)
    turn = await wait_for_turn(session, 1, 60.0)
    await runner.cancel()  # type: ignore[attr-defined]
    assert len(_ending_on(mock, FOLLOW_THROUGH_INSTRUCTION)) == 1
    assert _ending_on(mock, PROGRESS_CHECK_INSTRUCTION) == []
    assert _pause_reason(session) == ""
    assert (turn.failed, turn.stopped_after_continue) == (False, False)


async def test_the_same_call_cut_at_the_cap_again_and_again_pauses(tmp_path: Path) -> None:
    # Review round 2: a call cut at the output cap never reached the guard, so
    # a model repeating it was never seen going round once 52 calls asked.
    cut = Script(
        kind="tool_call",
        tool_name="echo",
        tool_arguments='{"message": "a very long',
        finish_reason="length",
    )
    session, mock, runner = await _run(tmp_path, [cut] * 10)
    await wait_for_state(session, "paused", 30.0)
    await runner.cancel()  # type: ignore[attr-defined]
    assert "repeated" in _pause_reason(session)
    assert len(_brain_calls(mock)) <= 4


async def test_answering_the_nudge_with_a_call_and_talking_again_pauses(tmp_path: Path) -> None:
    # Final review: a reply that announces a step, a follow-through answered
    # with a tool call (not run, no tools offered), then the same reply again.
    # Each round reset the windows and the call was never noted: 80 rounds,
    # 161 model calls, no tool run and no pause.
    session, mock, runner = await _run(tmp_path, [_say(ANNOUNCES), _echo("x")] * 40)
    await wait_for_state(session, "paused", 60.0)
    await runner.cancel()  # type: ignore[attr-defined]
    assert "repeated" in _pause_reason(session)
    assert len(_brain_calls(mock)) <= 8


def test_only_a_named_step_opens_fresh_windows() -> None:
    from tstd.progress_guard import ProgressGuard

    guard = ProgressGuard()
    for _ in range(MODEL_CALL_WINDOW):
        guard.note_model_call()
    guard.note_follow_through("read the notes", named=False)
    guard.note_check_continued()
    assert guard.before_model_call() == "check"
    guard.note_follow_through("extract the actions")
    guard.note_check_continued()
    assert guard.before_model_call() == "proceed"


def test_the_done_check_sending_back_opens_fresh_windows() -> None:
    from tstd.progress_guard import ProgressGuard

    guard = ProgressGuard()
    for _ in range(MODEL_CALL_WINDOW):
        guard.note_model_call()
    guard.note_sent_back()
    assert guard.before_model_call() == "proceed"


class _Reactive(MockProvider):
    """Runs echo(x), announces a step, answers the nudge with echo(x), and
    answers progress checks in prose: a model going round between nudges."""

    def __init__(self) -> None:
        super().__init__(default=_say("unscripted"))
        self._next = _say("unscripted")

    def _pick(self, request: object) -> Script:
        last = request.messages[-1]  # type: ignore[attr-defined]
        content = getattr(last, "content", "")
        if len(_brain_calls(self)) > 300:
            return _say("Finished.")
        if content == FOLLOW_THROUGH_INSTRUCTION:
            return _echo("x")
        if content == PROGRESS_CHECK_INSTRUCTION:
            return _say(ANNOUNCES)
        if getattr(last, "role", "") == "tool":
            return _say(ANNOUNCES)
        return _echo("x", narration="Reading x.")

    def _script_for(self, model: str) -> Script:  # type: ignore[override]
        return self._next

    async def chat_completion(self, request):  # type: ignore[no-untyped-def,override]
        self._next = self._pick(request)
        return await super().chat_completion(request)

    async def chat_completion_stream(self, request):  # type: ignore[no-untyped-def,override]
        self._next = self._pick(request)
        async for chunk in super().chat_completion_stream(request):
            yield chunk


async def test_the_same_real_call_between_nudges_still_pauses(tmp_path: Path) -> None:
    # Confirmation review: the untried call was noted with no arguments, so
    # it never matched the run echo(x) and the streak never grew: 302 model
    # calls, 100 identical runs, no pause.
    session, dispatcher = make_echo_session(tmp_path, BoundaryConfig())
    dispatcher.skip_all_fn = lambda: True
    mock = _Reactive()
    runner = await start_loop(
        session, TierRouter(lead_turns=5000), mock, make_config(), dispatcher.registry, dispatcher
    )
    await session.add_user_message("go")
    await wait_for_state(session, "paused", 90.0)
    await runner.cancel()
    assert "repeated" in _pause_reason(session)
    assert len(_brain_calls(mock)) <= 10
