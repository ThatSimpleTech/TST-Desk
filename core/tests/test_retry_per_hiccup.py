"""A long turn's retries are one per hiccup, not one per turn (TD-5465).

The empty-reply retry (LIVE2-13) and the shrink-and-resend after a "too
big" refusal (TD-5456) are re-armed after each call that goes through. A
hiccup early in a long turn no longer uses up the retry a later one needs;
the same hiccup in a row still fails the turn, an empty reply once the agent
was told about it.
"""

from __future__ import annotations

import json
from pathlib import Path

from tests.test_cap_enforcement import make_echo_session
from tests.test_dispatch import start_loop, wait_for_turn
from tests.test_size_recovery import _refusal, _size_rows, _tier
from tstd.boundary_config import BoundaryConfig
from tstd.config import CompactionConfig, ModelConfig, Preset, TierConfig
from tstd.mock import MockProvider, Script
from tstd.output_cap import EMPTY_REPLY_NOTE
from tstd.protocol import TurnComplete
from tstd.provider import content_as_text
from tstd.router import TierRouter
from tstd.session import Session
from tstd.size_recovery import MAX_SIZE_RETRIES

_EMPTY = Script(kind="stream", reasoning="Hmm, well")
_ANSWER = Script(kind="stream", content="All done.")
#: The answer to the app's question at the end of three or more calls without a list.
_MET = Script(kind="stream", content="Goal: met")


def _echo(n: int) -> Script:
    return Script(kind="tool_call", tool_name="echo", tool_arguments=json.dumps({"message": n}))


def _config() -> ModelConfig:
    def tier(slug: str) -> TierConfig:
        return TierConfig(
            slug=slug,
            base_url="http://mock.local/v1",
            input_price=1.0,
            output_price=2.0,
            cache_read_price=0.5,
            context_window=100_000,
            max_output_tokens=1_000,
        )

    return ModelConfig(
        presets={
            "test": Preset(
                brain=tier("test-brain"), worker=tier("test-worker"), validator=tier("test-worker")
            )
        },
        active_preset="test",
    )


def _size_config() -> ModelConfig:
    """The size-recovery tests' gateway model, with a worker of its own."""
    return ModelConfig(
        presets={
            "test": Preset(
                brain=_tier(slug="gateway-model"),
                worker=_tier(slug="gateway-worker"),
                validator=_tier(slug="gateway-worker"),
            )
        },
        active_preset="test",
        compaction=CompactionConfig(summary="extractive"),
    )


async def _run(
    tmp_path: Path, scripts: list[Script], config: ModelConfig, model: str = "test-brain"
) -> tuple[TurnComplete, MockProvider, Session]:
    session, dispatcher = make_echo_session(tmp_path, BoundaryConfig())
    mock = MockProvider(
        sequences={model: scripts},
        scripts={model: Script(kind="stream", content="UNEXPECTED EXTRA CALL")},
    )
    runner = await start_loop(
        session, TierRouter(lead_turns=80), mock, config, dispatcher.registry, dispatcher
    )
    try:
        await session.add_user_message("work through it")
        turn = await wait_for_turn(session, 1, 10.0)
    finally:
        await runner.cancel()
    return turn, mock, session


def _turn_calls(mock: MockProvider, model: str = "test-brain") -> int:
    """The turn's own calls: streamed, to the brain's model."""
    return len([call for call in mock.calls if call.model == model and call.stream])


# ── Empty replies ────────────────────────────────────────────────────────


async def test_an_early_and_a_late_empty_reply_are_both_asked_again(tmp_path: Path) -> None:
    scripts = [_EMPTY, _echo(1), _echo(2), _EMPTY, _echo(3), _ANSWER, _MET]
    turn, mock, _ = await _run(tmp_path, scripts, _config())

    # Before TD-5465 the second empty reply failed the turn as empty_completion.
    assert (turn.failed, turn.error_code) == (False, None)
    assert _turn_calls(mock) == len(scripts)


def _told(mock: MockProvider) -> list[int]:
    """How often each of the turn's calls carried the note about an empty reply."""
    return [
        sum(content_as_text(m.content).count(EMPTY_REPLY_NOTE) for m in call.messages)
        for call in mock.calls
        if call.model == "test-brain" and call.stream
    ]


async def test_an_agent_whose_reply_is_empty_twice_is_told_and_goes_on(tmp_path: Path) -> None:
    scripts = [_echo(1), _EMPTY, _EMPTY, _echo(2), _ANSWER]
    turn, mock, session = await _run(tmp_path, scripts, _config())

    assert (turn.failed, turn.error_code) == (False, None)
    # Once, after its two tries. The note stays in the conversation as it was sent.
    assert _told(mock) == [0, 0, 0, 1, 1, 1][: _turn_calls(mock)]
    results = [m for m in session.conversation if m.role == "tool"]
    assert EMPTY_REPLY_NOTE in content_as_text(results[0].content)


async def test_an_agent_that_never_started_is_told_after_the_message(tmp_path: Path) -> None:
    turn, mock, session = await _run(tmp_path, [_EMPTY, _EMPTY, _ANSWER], _config())

    assert not turn.failed
    assert _told(mock) == [0, 0, 1]
    roles = [(m.role, m.check) for m in session.conversation if m.role != "system"]
    assert roles == [("user", False), ("user", True), ("assistant", False)]


async def test_three_empty_replies_in_a_row_still_fail(tmp_path: Path) -> None:
    turn, mock, _ = await _run(tmp_path, [_echo(1), _EMPTY, _EMPTY, _EMPTY], _config())

    assert (turn.failed, turn.error_code) == (True, "empty_completion")
    assert _turn_calls(mock) == 4


async def test_a_later_row_of_empty_replies_is_told_again(tmp_path: Path) -> None:
    scripts = [_EMPTY, _EMPTY, _echo(1), _EMPTY, _EMPTY, _ANSWER]
    turn, mock, _ = await _run(tmp_path, scripts, _config())

    assert not turn.failed
    assert _told(mock)[:6] == [0, 0, 1, 1, 1, 2]


# ── "Too big" refusals ───────────────────────────────────────────────────


async def test_a_late_refusal_gets_its_own_shrinks(tmp_path: Path) -> None:
    assert MAX_SIZE_RETRIES == 2
    scripts = [_refusal(), _echo(1), _refusal(), _refusal(), _ANSWER]
    turn, mock, session = await _run(tmp_path, scripts, _size_config(), model="gateway-model")

    # Before TD-5465 the third refusal of the turn failed it, though the
    # first was answered long before.
    assert (turn.failed, turn.error_code) == (False, None)
    assert _turn_calls(mock, "gateway-model") == len(scripts)
    assert len(_size_rows(session)) == 3


async def test_refusals_in_a_row_still_fail_after_two_shrinks(tmp_path: Path) -> None:
    scripts = [_echo(1), _refusal(), _refusal(), _refusal()]
    turn, mock, session = await _run(tmp_path, scripts, _size_config(), model="gateway-model")

    assert (turn.failed, turn.error_code) == (True, "context_length_exceeded")
    assert _turn_calls(mock, "gateway-model") == 4
    assert len(_size_rows(session)) == MAX_SIZE_RETRIES
