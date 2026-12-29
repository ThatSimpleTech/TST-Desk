"""TD-5519: a failed summary keeps the last good one, and says so.

When every try for a compaction's summary fails, the plain extract stands in.
It used to put the last summary first and keep only the first 2,000
characters of the whole, so one bad answer cut a good summary down to its
opening lines, dropped everything said since, and only the log knew.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.test_compaction import pad, tiny_tier
from tests.test_compaction_model import (
    COUNTER,
    GOOD,
    FakeWorker,
    _is_summary_call,
    _run,
    conversation,
    model_config,
    summarizer,
    summary_text,
)
from tstd.compaction import maybe_compact
from tstd.compaction_model import SUMMARY_HEADINGS, compact_auto
from tstd.compaction_words import WINDOW_SHARE, WORDS_MARK
from tstd.mock import Script
from tstd.protocol import ContextCompacted
from tstd.provider import (
    ChatMessage,
    FunctionCall,
    ProviderError,
    ToolCall,
    content_as_text,
)
from tstd.session import Session
from tstd.turn_fold import FoldState, fold_text

# A real summary runs longer than the plain extract's 2,000 characters.
LONG = "\n".join(
    [
        "## Goal",
        "Bill the clinic's customers. The user's rule: never use floats for money.",
        "## Decisions",
        *(f"- DECISION-{n}: {pad('because', 240)}" for n in range(9)),
        "## Files touched",
        "- src/billing.ts: created",
        "- src/tax.ts: changed",
        "## Open items",
        "- OPEN-1: rounding of refunds is not tested",
    ]
)
REFUSED = ProviderError("bad_request", "This model does not write summaries.")


def _later(messages: list[ChatMessage], turn: int, *, steps: int = 0) -> list[ChatMessage]:
    """*messages* with one more turn: a decision, tool steps, and an answer."""
    more = [ChatMessage(role="user", content=f"DECIDED-{turn}: {pad('do it this way', 400)}")]
    for step in range(steps):
        call = ToolCall(
            id=f"t{turn}-{step}", function=FunctionCall(name="fs_read", arguments='{"path": "a"}')
        )
        more += [
            ChatMessage(role="assistant", content=None, tool_calls=[call]),
            ChatMessage(role="tool", content=pad(f"line {step}", 400), tool_call_id=call.id),
        ]
    return [*messages, *more, ChatMessage(role="assistant", content=pad(f"DONE-{turn}", 400))]


async def _folded_once(worker: FakeWorker) -> list[ChatMessage]:
    """A conversation whose first compaction got a good summary."""
    compacted, stats = await compact_auto(
        conversation(4),
        tiny_tier(),
        COUNTER,
        None,
        carry="",
        summarizer=summarizer(worker, background_percent=0),
    )
    assert stats is not None and stats.fallback is None
    assert LONG in summary_text(compacted)
    return compacted


@pytest.mark.parametrize("steps", [0, 12], ids=["talk", "tool-steps"])
async def test_a_model_that_always_refuses_loses_neither_the_headings_nor_the_newest_decision(
    steps: int,
) -> None:
    messages = await _folded_once(FakeWorker(LONG))
    refusing = summarizer(FakeWorker(REFUSED), background_percent=0)
    sizes = []
    for turn in range(10):
        messages = _later(messages, turn, steps=steps)
        messages, stats = await compact_auto(
            messages, tiny_tier(), COUNTER, None, carry="", summarizer=refusing
        )
        assert stats is not None and stats.fallback == "This model does not write summaries."
        text = summary_text(messages)
        # The last good summary, whole and once.
        assert text.count(LONG) == 1
        assert all(text.count(heading) == 1 for heading in SUMMARY_HEADINGS)
        # The newest folded turn's decision under it; the last two stay whole.
        if turn >= 2:
            assert f"User: DECIDED-{turn - 2}:" in text.partition(LONG)[2]
        # What the user wrote stands under it, in a tenth of the window (TD-5597).
        shortened, words, own = text.partition(WORDS_MARK)
        assert COUNTER.count(words + own).count <= tiny_tier().context_window // WINDOW_SHARE
        sizes.append(len(shortened))
    # Each failure replaces the shortened messages; they do not pile up.
    assert max(sizes) <= len(LONG) + 2_300
    # The next summary that works is written from all of it.
    worker = FakeWorker(GOOD)
    working = summarizer(worker)
    working.worker = tiny_tier(context_window=32_768)
    messages, stats = await compact_auto(
        _later(messages, 10), tiny_tier(), COUNTER, None, carry="", summarizer=working
    )
    assert stats is not None and stats.fallback is None
    assert GOOD in summary_text(messages) and LONG not in summary_text(messages)
    assert LONG in content_as_text(worker.requests[0].messages[1].content)
    assert "DECIDED-8" in content_as_text(worker.requests[0].messages[1].content)


def test_with_no_good_summary_the_first_request_and_the_newest_messages_stay() -> None:
    messages = conversation(3)
    for turn in range(12):
        messages, _ = maybe_compact(_later(messages, turn), tiny_tier(), COUNTER)
    text = summary_text(messages)
    assert "User: question 0" in text
    assert "User: DECIDED-9:" in text and "Assistant: DONE-9" in text
    assert "DECIDED-2:" not in text
    assert text.index("question 0") < text.index("DECIDED-8:") < text.index("DECIDED-9:")
    assert len(text) <= 2_300


async def test_a_summary_that_copied_the_line_above_the_messages_is_kept_too() -> None:
    """The worker sees that line in an earlier extract and can repeat it."""
    failed = await _refused(conversation(4))
    marker = next(line for line in summary_text(failed).splitlines() if "shortened" in line)
    copied = f"{LONG}\n{marker}\nUser: question 0"
    messages, _ = await compact_auto(
        _later(failed, 0),
        tiny_tier(),
        COUNTER,
        None,
        carry="",
        summarizer=summarizer(FakeWorker(copied), background_percent=0),
    )
    messages = await _refused(_later(_later(messages, 1), 2))
    assert LONG in summary_text(messages)
    assert "User: DECIDED-0:" in summary_text(messages).partition(LONG)[2]


async def test_what_a_long_turn_wrote_before_it_folded_stays() -> None:
    """A turn's own fold (TD-5460) is no summary: its note is shortened like the turn."""
    state = FoldState(steps=40, notes=["The parser is DONE.", "Next: the PRINTER."], files=["a"])
    note = ChatMessage(role="system", content=fold_text(state, "Tasks: 9 open. " * 400))
    messages = conversation(4)
    messages.insert(2, note)
    text = summary_text(await _refused(messages))
    assert "Assistant: The parser is DONE.\nAssistant: Next: the PRINTER." in text
    assert "Tasks: 9 open." not in text  # the task list is carried by itself


async def _refused(messages: list[ChatMessage]) -> list[ChatMessage]:
    """*messages* after a compaction whose summary was refused."""
    helper = summarizer(FakeWorker(REFUSED), background_percent=0)
    compacted, stats = await compact_auto(
        messages, tiny_tier(), COUNTER, None, carry="", summarizer=helper
    )
    assert stats is not None and stats.fallback is not None
    return compacted


@pytest.mark.parametrize(
    ("answer", "finish", "reason"),
    [
        (REFUSED, "stop", "This model does not write summaries."),
        ("Sure, here you go.", "stop", "the answer was not a summary"),
        (GOOD, "length", "the answer was cut off at summary_max_tokens"),
    ],
    ids=["refused", "no-headings", "cut-off"],
)
async def test_the_reason_a_summary_failed_is_known(
    answer: str | ProviderError, finish: str, reason: str
) -> None:
    _, stats = await compact_auto(
        conversation(3),
        tiny_tier(),
        COUNTER,
        None,
        carry="",
        summarizer=summarizer(FakeWorker(answer, finish)),
    )
    assert stats is not None and stats.fallback == reason


def _compactions(session: Session) -> list[ContextCompacted]:
    return [e for e in session.event_log.all_events if isinstance(e, ContextCompacted)]


async def test_the_chat_says_that_a_summary_failed(tmp_path: Path) -> None:
    """In the running loop, and for ``/compact``."""
    session, mock, runner = await _run(
        tmp_path,
        model_config(background_percent=0),
        Script(kind="error", status_code=400, content="no summaries here"),
    )
    (event,) = _compactions(session)
    assert event.fallback is not None and "no summaries here" in event.fallback
    assert any(_is_summary_call(call) for call in mock.calls)
    assert await session.compact_now() is None
    assert _compactions(session)[-1].trigger == "manual"
    assert _compactions(session)[-1].fallback == event.fallback
    await runner.cancel()


async def test_a_summary_that_worked_and_a_plain_one_by_choice_say_nothing(tmp_path: Path) -> None:
    model = model_config()
    settings = model.compaction.model_copy(update={"summary": "extractive"})
    plain = model.model_copy(update={"compaction": settings})
    for name, config in (("model", model), ("plain", plain)):
        session, _, runner = await _run(
            tmp_path / name, config, Script(kind="stream", content=GOOD)
        )
        assert [event.fallback for event in _compactions(session)] == [None]
        await runner.cancel()
