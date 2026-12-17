"""A raised reply limit that worked is kept, and a cut tool call is retried (TD-5461).

TD-5233 raised ``max_tokens`` for one call after a reply spent the cap
thinking, and the next step started at the tier's cap again. A long build on
a reasoning model hit the same cap six times in one turn, and a tool call cut
at the cap only got a note to split it. Now a raised cap that comes back with
an answer is where later calls to that model start, within the window's room,
and a cut tool call is asked once more at the raised cap.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest

from tests.test_cap_enforcement import make_echo_session
from tests.test_dispatch import start_loop as start_dispatch_loop
from tests.test_loop import wait_for_turn
from tests.test_thinking_cap_retry import _CAP, _RAISED, _WINDOW, _config, _thinks_to_cap
from tstd.boundary_config import BoundaryConfig
from tstd.config import TierConfig
from tstd.mock import MockProvider, Script
from tstd.output_cap import cut_call_note, reply_room
from tstd.protocol import AssistantRetract, ToolResult
from tstd.reply_limit import ReplyLimits
from tstd.router import TierRouter
from tstd.session import Session

_ECHO = Script(kind="tool_call", tool_name="echo", tool_arguments='{"message": "hi"}')
_CUT = Script(
    kind="tool_call",
    tool_name="echo",
    tool_arguments='{"message": "a page that ran past the li',
    finish_reason="length",
)
_DONE = Script(kind="stream", content="Done.")
_REFUSED = Script(
    kind="error", error_code="insufficient_credits", status_code=402, content="refused"
)


def _tier(*, base_url: str = "http://mock.local/v1", cap: int = _CAP) -> TierConfig:
    return TierConfig(
        slug="test-brain",
        base_url=base_url,
        input_price=1.0,
        output_price=2.0,
        cache_read_price=0.5,
        context_window=_WINDOW,
        max_output_tokens=cap,
    )


async def _turns(
    tmp_path: Path, scripts: list[Script], messages: list[str]
) -> tuple[Session, MockProvider]:
    """Run one turn per message on an echo session; return the brain's calls."""
    session, dispatcher = make_echo_session(tmp_path, BoundaryConfig())
    mock = MockProvider(
        sequences={"test-brain": scripts},
        scripts={"test-brain": Script(kind="stream", content="UNEXPECTED EXTRA CALL")},
    )
    runner = await start_dispatch_loop(
        session, TierRouter(lead_turns=80), mock, _config(), None, dispatcher
    )
    try:
        for n, message in enumerate(messages, start=1):
            await session.add_user_message(message)
            await wait_for_turn(session, n)
    finally:
        await runner.cancel()
    return session, mock


def _caps(mock: MockProvider) -> list[int | None]:
    return [call.max_tokens for call in mock.calls if call.model == "test-brain"]


def _of(session: Session, kind: type[Any]) -> list[Any]:
    return [e for e in session.event_log.all_events if isinstance(e, kind)]


# ── ReplyLimits ─────────────────────────────────────────────────────────


def test_nothing_learned_starts_at_the_tiers_cap() -> None:
    assert ReplyLimits().start(_tier(), 10_000, _WINDOW) == _CAP


def test_a_learned_cap_is_the_start_while_the_window_has_room() -> None:
    limits = ReplyLimits()
    assert limits.learn(_tier(), _RAISED) is True
    assert limits.start(_tier(), 10_000, _WINDOW) == _RAISED


def test_a_learned_cap_shrinks_as_the_prompt_grows_but_never_below_the_tiers() -> None:
    limits = ReplyLimits()
    limits.learn(_tier(), _RAISED)
    grown = 200_000
    assert limits.start(_tier(), grown, _WINDOW) == reply_room(_WINDOW, grown)
    assert _CAP < reply_room(_WINDOW, grown) < _RAISED
    assert limits.start(_tier(), _WINDOW, _WINDOW) == _CAP


def test_only_a_larger_cap_is_kept_and_each_host_learns_its_own() -> None:
    limits = ReplyLimits()
    assert limits.learn(_tier(), _CAP) is False
    assert limits.learn(_tier(), _RAISED) is True
    assert limits.learn(_tier(), 65_536) is False
    other_host = _tier(base_url="http://other.local/v1")
    assert limits.start(other_host, 10_000, _WINDOW) == _CAP
    limits.forget(_tier())
    assert limits.start(_tier(), 10_000, _WINDOW) == _CAP


# ── A raised cap that worked ────────────────────────────────────────────


async def test_a_raised_cap_that_worked_is_where_later_calls_start(tmp_path: Path) -> None:
    session, mock = await _turns(
        tmp_path, [_thinks_to_cap(), _ECHO, _DONE, _DONE], ["build it", "and again"]
    )

    # Before TD-5461: [_CAP, _RAISED, _CAP, _CAP], and the next long think
    # paid for the cap a second time.
    assert _caps(mock) == [_CAP, _RAISED, _RAISED, _RAISED]
    assert session.reply_limits.learned == {"http://mock.local/v1|test-brain": _RAISED}


async def test_a_refused_raise_is_not_kept(tmp_path: Path) -> None:
    session, mock = await _turns(
        tmp_path, [_thinks_to_cap(), _REFUSED, _DONE], ["build it", "and again"]
    )

    assert _caps(mock) == [_CAP, _RAISED, _CAP]
    assert session.reply_limits.learned == {}


async def test_a_learned_cap_the_host_refuses_is_forgotten(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="tstd.loop"):
        session, mock = await _turns(
            tmp_path,
            [_thinks_to_cap(), _DONE, _REFUSED, _DONE],
            ["build it", "and again"],
        )

    # The second turn's learned start is refused before any output, so the
    # same call is made at the tier's cap instead of failing the turn.
    assert _caps(mock) == [_CAP, _RAISED, _RAISED, _CAP]
    assert session.reply_limits.learned == {}
    assert any("learned output cap was refused" in r.getMessage() for r in caplog.records)
    assert [m.content for m in session.conversation if m.role == "assistant"][-1] == "Done."


# ── A tool call cut at the cap ──────────────────────────────────────────


async def test_a_cut_tool_call_is_asked_again_at_the_raised_cap(tmp_path: Path) -> None:
    session, mock = await _turns(tmp_path, [_CUT, _ECHO, _DONE], ["write the page"])

    # Before TD-5461: the cut call got the split-it note at _CAP.
    assert _caps(mock) == [_CAP, _RAISED, _RAISED]
    (retract,) = _of(session, AssistantRetract)
    assert retract.reason == "output_cap_tool_call"
    assert [r.tool_call_id for r in _of(session, ToolResult)] == ["call_mock_1"]
    notes = [m for m in session.conversation if m.role == "tool" and "max_output_tokens" in str(m)]
    assert notes == []


async def test_a_call_cut_again_at_the_raised_cap_gets_the_note(tmp_path: Path) -> None:
    session, mock = await _turns(tmp_path, [_CUT, _CUT, _DONE], ["write the page"])

    assert _caps(mock) == [_CAP, _RAISED, _CAP]
    assert len(_of(session, AssistantRetract)) == 1
    tool_replies = [m.content for m in session.conversation if m.role == "tool"]
    assert tool_replies == [cut_call_note(_RAISED)]
    assert session.reply_limits.learned == {}
