"""The follow-through check in the agent loop (TD-5428).

An interactive turn whose reply makes no tool call but announces a next
step is asked once to carry on, with the progress guard's labels.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

import pytest

from tests.test_cap_enforcement import make_echo_session, wait_for_state
from tests.test_delegate import _parent_dispatcher, _workspace
from tests.test_dispatch import make_config, start_loop, wait_for_turn
from tests.test_progress_guard import _brain_calls, _deltas, _pause_reason
from tstd.boundary_config import BoundaryConfig, CapsSection
from tstd.mock import MockProvider, Script
from tstd.progress_guard import (
    CONTINUE_INSTRUCTION,
    FOLLOW_THROUGH_INSTRUCTION,
    MAX_AUTO_CONTINUES,
    PROGRESS_CHECK_INSTRUCTION,
    TOOL_WINDOW,
    ProgressGuard,
    tool_note,
)
from tstd.protocol import (
    FOLLOW_THROUGH_REPLACED,
    AssistantDelta,
    AssistantRetract,
    ToolCall,
    TurnComplete,
)
from tstd.provider import ChatCompletionRequest
from tstd.reply_retry import shown_deltas
from tstd.router import TierRouter
from tstd.session import Session, SessionRunner

ANNOUNCES = "I've read the notes. Next I'll extract the unfinished actions."
AGAIN = "Almost there. Now I will group them by owner."


def _say(text: str, **extra: object) -> Script:
    return Script(kind="stream", content=text, **extra)  # type: ignore[arg-type]


def _echo(message: str, narration: str = "") -> Script:
    return Script(
        kind="tool_call",
        tool_name="echo",
        tool_arguments=json.dumps({"message": message}),
        narration=narration,
    )


async def _run(
    tmp_path: Path,
    *scripts: Script,
    autonomy: bool = False,
    skip_all: bool = False,
    delegate: bool = False,
    caps: CapsSection | None = None,
) -> tuple[Session, MockProvider, SessionRunner]:
    boundary = BoundaryConfig() if caps is None else BoundaryConfig(caps=caps)
    session, dispatcher = make_echo_session(tmp_path, boundary)
    session.autonomy = autonomy
    session.delegate_depth = 1 if delegate else 0
    if skip_all:
        dispatcher.skip_all_fn = lambda: True
    mock = MockProvider(sequences={"test-brain": list(scripts)}, default=_say("unscripted"))
    runner = await start_loop(
        session, TierRouter(lead_turns=80), mock, make_config(), dispatcher.registry, dispatcher
    )
    await session.add_user_message("extract the open actions")
    return session, mock, runner


def _asked(mock: MockProvider, instruction: str = FOLLOW_THROUGH_INSTRUCTION) -> list[int]:
    """The brain calls whose request ends on *instruction*."""
    calls: list[ChatCompletionRequest] = _brain_calls(mock)  # type: ignore[assignment]
    return [i for i, call in enumerate(calls) if call.messages[-1].content == instruction]


def _turns(session: Session) -> list[TurnComplete]:
    return [e for e in session.event_log.all_events if isinstance(e, TurnComplete)]


def _shown(session: Session) -> str:
    """What the chat shows: the deltas no retract took back."""
    return "".join(shown_deltas(session.event_log.all_events))


def _retracts(session: Session) -> list[AssistantRetract]:
    return [e for e in session.event_log.all_events if isinstance(e, AssistantRetract)]


def _tool_calls(session: Session) -> list[ToolCall]:
    return [e for e in session.event_log.all_events if isinstance(e, ToolCall)]


async def _finish(session: Session, runner: SessionRunner, count: int = 1) -> TurnComplete:
    turn = await wait_for_turn(session, count, 8.0)
    await runner.cancel()
    assert isinstance(turn, TurnComplete)
    return turn


async def test_continue_then_a_tool_call_carries_the_same_turn_on(tmp_path: Path) -> None:
    session, mock, runner = await _run(
        tmp_path,
        _say(ANNOUNCES),
        _say("CONTINUE: echo the actions"),
        _echo("actions"),
        _say("Three actions are open."),
    )
    turn = await _finish(session, runner)
    calls = _brain_calls(mock)
    assert len(calls) == 4
    assert _asked(mock) == [1]
    nudge, resumed = calls[1], calls[2]
    assert nudge.tools is None  # type: ignore[attr-defined]
    assert resumed.tools  # type: ignore[attr-defined]
    last = resumed.messages[-1]  # type: ignore[attr-defined]
    assert (last.role, last.content) == ("user", CONTINUE_INSTRUCTION)
    assert [c.name for c in _tool_calls(session)] == ["echo"]
    assert len(_turns(session)) == 1
    assert turn.stopped_after_continue is False
    assert turn.failed is False
    assert f"{ANNOUNCES}\n\nNext: echo the actions\n\n" in _deltas(session)
    # The stored nudge and its follow-up belong to the turn and are no user turn.
    added = [m for m in session.conversation if m.role == "user"][1:]
    assert [m.content for m in added] == [FOLLOW_THROUGH_INSTRUCTION, CONTINUE_INSTRUCTION]
    assert all(m.steer and m.check for m in added)


async def test_a_tool_call_with_no_label_carries_on_and_runs_once(tmp_path: Path) -> None:
    session, mock, runner = await _run(
        tmp_path,
        _say(ANNOUNCES),
        _echo("too early", narration="Reading them."),
        _echo("actions"),
        _say("Three actions are open."),
    )
    turn = await _finish(session, runner)
    # The call made with tools off is not run; the next one is.
    assert [c.arguments for c in _tool_calls(session)] == [{"message": "actions"}]
    assert _asked(mock) == [1]
    assert turn.stopped_after_continue is False
    roles = [m.role for m in session.conversation if m.role != "system"]
    assert roles == ["user", "assistant", "user", "assistant", "tool", "assistant"]


async def test_done_replaces_the_reply_on_one_bubble(tmp_path: Path) -> None:
    session, mock, runner = await _run(
        tmp_path, _say(ANNOUNCES), _say("DONE: Three actions are open.")
    )
    turn = await _finish(session, runner)
    assert len(_brain_calls(mock)) == 2
    assert turn.stopped_after_continue is False
    assert turn.failed is False
    # The reply is taken back and the answer is the reply: no second copy.
    assert _shown(session) == "Three actions are open."
    (retract,) = _retracts(session)
    assert retract.reason == FOLLOW_THROUGH_REPLACED
    first = next(e for e in session.event_log.all_events if isinstance(e, AssistantDelta))
    assert retract.response_id == first.response_id is not None
    # The saved conversation holds the answer in the reply's place and no nudge.
    assistant = [m.content for m in session.conversation if m.role == "assistant"]
    assert assistant == ["Three actions are open."]
    assert all(m.content != FOLLOW_THROUGH_INSTRUCTION for m in session.conversation)
    assert session.conversation[-1].role == "assistant"
    assert _pause_reason(session) == ""


async def test_blocked_adds_what_it_needs_under_the_reply(tmp_path: Path) -> None:
    session, _mock, runner = await _run(
        tmp_path, _say(ANNOUNCES), _say("BLOCKED: which folder holds the notes?")
    )
    turn = await _finish(session, runner)
    assert turn.stopped_after_continue is False
    assert _retracts(session) == []
    assert _shown(session) == f"{ANNOUNCES}\n\nwhich folder holds the notes?\n\n"
    assert session.conversation[-1].content == "which folder holds the notes?"


async def test_blocked_that_says_the_reply_again_replaces_it(tmp_path: Path) -> None:
    session, _mock, runner = await _run(
        tmp_path, _say(ANNOUNCES), _say(f"BLOCKED: {ANNOUNCES} Which folder?")
    )
    await _finish(session, runner)
    assert _shown(session).count("extract the unfinished actions") == 1
    assert [m.content for m in session.conversation if m.role == "assistant"] == [
        f"{ANNOUNCES} Which folder?"
    ]


@pytest.mark.parametrize(
    "answer", ["The notes are in the shared folder.", "Nothing else to do.", AGAIN]
)
async def test_an_answer_with_no_label_keeps_the_reply_and_marks_it(
    tmp_path: Path, answer: str
) -> None:
    """Review round 2: an unlabelled answer never stands in for the reply or sits under it."""
    session, mock, runner = await _run(tmp_path, _say(ANNOUNCES), _say(answer))
    turn = await _finish(session, runner)
    assert len(_brain_calls(mock)) == 2
    assert turn.stopped_after_continue is True
    assert _shown(session) == ANNOUNCES
    assert [m.content for m in session.conversation if m.role == "assistant"] == [ANNOUNCES]


async def test_a_done_answer_that_still_announces_a_step_is_shown_and_marked(
    tmp_path: Path,
) -> None:
    session, mock, runner = await _run(tmp_path, _say(ANNOUNCES), _say(f"DONE: {AGAIN}"))
    turn = await _finish(session, runner)
    assert len(_brain_calls(mock)) == 2
    assert turn.stopped_after_continue is True
    assert _shown(session) == AGAIN


@pytest.mark.parametrize(
    "answer",
    [
        _say(""),
        _say("CONTINUE:"),
        Script(kind="error", status_code=400, error_code="bad_request"),
    ],
    ids=["empty", "no-step", "error"],
)
async def test_a_model_that_still_stops_keeps_the_reply_and_marks_it(
    tmp_path: Path, answer: Script
) -> None:
    session, mock, runner = await _run(tmp_path, _say(ANNOUNCES), answer)
    turn = await _finish(session, runner)
    assert len(_brain_calls(mock)) == 2
    assert turn.stopped_after_continue is True
    assert turn.failed is False
    assert _shown(session) == ANNOUNCES
    assert _retracts(session) == []
    assert _pause_reason(session) == ""


async def test_it_asks_once_a_turn_and_marks_the_second_stop(tmp_path: Path) -> None:
    session, mock, runner = await _run(
        tmp_path,
        _say(ANNOUNCES),
        _say("CONTINUE: echo the actions"),
        _echo("actions"),
        _say(AGAIN),
    )
    turn = await _finish(session, runner)
    assert len(_brain_calls(mock)) == 4
    assert _asked(mock) == [1]
    assert turn.stopped_after_continue is True


async def test_the_next_turn_may_be_asked_again(tmp_path: Path) -> None:
    session, mock, runner = await _run(
        tmp_path,
        _say(ANNOUNCES),
        _say("DONE: first"),
        _say(AGAIN),
        _say("DONE: second"),
    )
    await wait_for_turn(session, 1, 8.0)
    await session.add_user_message("and the rest")
    await _finish(session, runner, 2)
    assert _asked(mock) == [1, 3]


@pytest.mark.parametrize(
    "reply",
    ["I'll be here if you need anything.", "Three actions are open.", "Shall I group them?"],
)
async def test_a_reply_that_announces_nothing_gets_no_nudge(tmp_path: Path, reply: str) -> None:
    session, mock, runner = await _run(tmp_path, _say(reply))
    turn = await _finish(session, runner)
    assert len(_brain_calls(mock)) == 1
    assert turn.stopped_after_continue is False


async def test_skip_all_is_still_checked(tmp_path: Path) -> None:
    """The manager's correction: approvals off is the owner's own setting."""
    session, mock, runner = await _run(tmp_path, _say(ANNOUNCES), skip_all=True)
    await _finish(session, runner)
    assert len(_brain_calls(mock)) >= 2


@pytest.mark.parametrize("kind", ["autonomy", "delegate"])
async def test_autonomy_and_children_are_never_checked(tmp_path: Path, kind: str) -> None:
    session, mock, runner = await _run(tmp_path, _say(ANNOUNCES), **{kind: True})
    turn = await _finish(session, runner)
    assert len(_brain_calls(mock)) == 1
    assert turn.stopped_after_continue is False


async def test_a_real_delegate_worker_is_not_checked(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    session = Session(str(ws))
    dispatcher = _parent_dispatcher(ws)
    mock = MockProvider(
        sequences={
            "test-brain": [
                Script(
                    kind="tool_call",
                    tool_name="delegate",
                    tool_arguments='{"task": "Read notes.md"}',
                ),
                _say("The worker answered."),
            ],
            "test-worker": [Script(kind="text", content=ANNOUNCES)],
        }
    )
    runner = await start_loop(
        session, TierRouter(), mock, make_config(), dispatcher.registry, dispatcher
    )
    await session.add_user_message("Delegate the read")
    await _finish(session, runner)
    assert len([c for c in mock.calls if c.model == "test-worker"]) == 1
    assert all(m.content != FOLLOW_THROUGH_INSTRUCTION for c in mock.calls for m in c.messages)


async def test_a_reached_cap_marks_the_reply_without_another_call(tmp_path: Path) -> None:
    session, mock, runner = await _run(
        tmp_path, _say(ANNOUNCES), caps=CapsSection(max_iterations=1)
    )
    turn = await _finish(session, runner)
    assert len(_brain_calls(mock)) == 1
    assert turn.stopped_after_continue is True


async def test_stop_during_the_nudge_ends_the_turn_as_stopped(tmp_path: Path) -> None:
    session, mock, runner = await _run(
        tmp_path, _say(ANNOUNCES), _say("DONE: never shown", chunk_delay=0.5)
    )
    for _ in range(400):
        if _asked(mock):
            break
        await asyncio.sleep(0.01)
    assert _asked(mock) == [1]
    await session.stop_turn()
    turn = await _finish(session, runner)
    assert turn.error_code == "stopped"
    assert turn.stopped_after_continue is False
    assert "never shown" not in _deltas(session)


async def test_each_match_is_logged_with_its_phrase(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="tstd.follow_through"):
        session, _mock, runner = await _run(tmp_path, _say(ANNOUNCES), _say(AGAIN))
        await _finish(session, runner)
    found = [
        r.__dict__["extra_fields"]
        for r in caplog.records
        if r.getMessage() == "reply announces a next step"
    ]
    assert [(f["phrase"], f["nudge"]) for f in found] == [("next i'll", True)]
    assert "unfinished actions" not in str(found)


# ── The counter shared with the progress guard ───────────────────────────


def _windows(count: int) -> list[Script]:
    """*count* full tool windows, each answered CONTINUE by the progress check."""
    scripts: list[Script] = []
    for window in range(count):
        scripts.extend(_echo(f"read-{window}-{i}") for i in range(TOOL_WINDOW))
        scripts.append(_say(f"CONTINUE: read batch {window}"))
    return scripts


async def test_with_the_three_windows_spent_there_is_no_nudge(tmp_path: Path) -> None:
    session, mock, runner = await _run(tmp_path, *_windows(MAX_AUTO_CONTINUES), _say(ANNOUNCES))
    turn = await _finish(session, runner)
    assert len(_asked(mock, PROGRESS_CHECK_INSTRUCTION)) == MAX_AUTO_CONTINUES
    assert _asked(mock) == []
    assert turn.stopped_after_continue is True


async def test_a_followed_through_continue_spends_one_of_the_three(tmp_path: Path) -> None:
    session, mock, runner = await _run(
        tmp_path,
        *_windows(MAX_AUTO_CONTINUES - 1),
        _say(ANNOUNCES),
        _say("CONTINUE: read the rest"),
        *[_echo(f"rest-{i}") for i in range(TOOL_WINDOW)],
    )
    await wait_for_state(session, "paused", 8.0)
    assert "three checks" in _pause_reason(session)
    assert len(_asked(mock)) == 1
    assert len(_asked(mock, PROGRESS_CHECK_INSTRUCTION)) == MAX_AUTO_CONTINUES - 1
    await runner.cancel()


def test_nothing_gives_a_turn_a_second_nudge() -> None:
    guard = ProgressGuard()
    assert guard.can_follow_through()
    guard.follow_through_used = True
    guard.on_resume()
    guard.note_tools([tool_note("fs_write", {"path": "a"}, status="success")])
    assert not guard.can_follow_through()


# ── The progress check's own unlabelled answer ───────────────────────────


async def test_an_unlabelled_progress_answer_is_followed_through(tmp_path: Path) -> None:
    reads = [_echo(f"read-{i}") for i in range(TOOL_WINDOW)]
    session, mock, runner = await _run(
        tmp_path, *reads, _say(ANNOUNCES), _say("DONE: Three actions are open.")
    )
    turn = await _finish(session, runner)
    assert _asked(mock) == [TOOL_WINDOW + 1]
    assert turn.stopped_after_continue is False
    # The progress check's own answer is replaced too, not shown twice.
    assert _shown(session).endswith("Three actions are open.")
    assert ANNOUNCES not in _shown(session)
    assert len(_retracts(session)) == 1
    assert [m.content for m in session.conversation if m.role == "assistant"][-1] == (
        "Three actions are open."
    )


async def test_an_unlabelled_progress_answer_that_still_stops_is_marked(tmp_path: Path) -> None:
    reads = [_echo(f"read-{i}") for i in range(TOOL_WINDOW)]
    session, _mock, runner = await _run(tmp_path, *reads, _say(ANNOUNCES), _say(AGAIN))
    turn = await _finish(session, runner)
    assert turn.stopped_after_continue is True


async def test_a_labelled_progress_answer_is_taken_as_it_is(tmp_path: Path) -> None:
    reads = [_echo(f"read-{i}") for i in range(TOOL_WINDOW)]
    session, mock, runner = await _run(tmp_path, *reads, _say(f"BLOCKED: {ANNOUNCES}"))
    turn = await _finish(session, runner)
    assert _asked(mock) == []
    assert turn.stopped_after_continue is False


def test_the_terminal_says_a_reply_was_replaced_not_asked_again() -> None:
    from tstd.cli import REPLACED_NOTICE, RETRACT_NOTICE, retract_notice

    assert retract_notice({"reason": FOLLOW_THROUGH_REPLACED}) == REPLACED_NOTICE
    assert retract_notice({"reason": "stream_stalled"}) == RETRACT_NOTICE


async def test_a_permission_hand_back_ends_the_turn_with_no_nudge_and_no_tool(
    tmp_path: Path,
) -> None:
    """The manager's case (review round 1): the nudge got CONTINUE and the tool ran with no yes."""
    session, mock, runner = await _run(
        tmp_path, _say('Reply "yes" and I\'ll run it.'), _say("CONTINUE"), _echo("ran")
    )
    turn = await _finish(session, runner)
    assert len(_brain_calls(mock)) == 1
    assert _asked(mock) == []
    assert _tool_calls(session) == []
    assert turn.stopped_after_continue is False


LONG_ANNOUNCES = (
    "The report covers every folder. " * 20
    + "That is the full account. Next I'll extract the actions."
)


async def test_a_check_cut_off_at_the_token_limit_never_replaces_the_reply(
    tmp_path: Path,
) -> None:
    session, mock, runner = await _run(
        tmp_path, _say(ANNOUNCES), _say("DONE: Everything is", finish_reason="length")
    )
    turn = await _finish(session, runner)
    assert len(_brain_calls(mock)) == 2
    assert turn.stopped_after_continue is True
    assert _shown(session) == ANNOUNCES
    assert _retracts(session) == []
    assert [m.content for m in session.conversation if m.role == "assistant"] == [ANNOUNCES]


async def test_a_short_unlabelled_answer_never_replaces_a_long_reply(tmp_path: Path) -> None:
    session, _mock, runner = await _run(tmp_path, _say(LONG_ANNOUNCES), _say("Okay."))
    turn = await _finish(session, runner)
    assert turn.stopped_after_continue is True
    assert _shown(session) == LONG_ANNOUNCES
    assert _retracts(session) == []


async def test_a_done_that_only_repeats_the_reply_is_not_shown_twice(tmp_path: Path) -> None:
    session, _mock, runner = await _run(tmp_path, _say(ANNOUNCES), _say(f"DONE: {ANNOUNCES}"))
    turn = await _finish(session, runner)
    assert turn.stopped_after_continue is False
    assert _shown(session) == ANNOUNCES
    assert _retracts(session) == []


def test_the_stopped_short_marker_survives_a_restart(tmp_path: Path) -> None:
    """The flag rides on the persisted ``turn_complete`` event: no schema change."""
    from tstd.session_persist import SessionPersist

    persist = SessionPersist(tmp_path)
    persist.append_event(
        "chat-1",
        TurnComplete(
            session_id="chat-1",
            seq=1,
            tokens=1,
            cost=0.0,
            tier="brain",
            duration=0.1,
            stopped_after_continue=True,
        ),
    )
    loaded = SessionPersist(tmp_path).load("chat-1")
    assert loaded is not None
    assert [e.stopped_after_continue for e in loaded.events if isinstance(e, TurnComplete)] == [
        True
    ]
