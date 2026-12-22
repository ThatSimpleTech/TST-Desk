"""Stop ends a turn's side calls too, not only its reply (ERR2A-05, audit).

The reply stream was raced against Stop, but a compaction summary and a
worker verdict were not: against a server that never answered, either one
held a stopped turn for the call's whole timeout.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from tests.test_compaction import tiny_tier
from tests.test_compaction_model import COUNTER, _access, conversation, model_config
from tests.test_loop import make_config, start_loop, wait_for_turn
from tests.test_shell_tools import make_shell_dispatcher
from tstd.abortable import TurnAborted, call_until_abort
from tstd.compaction_model import compact_auto
from tstd.config import TierConfig
from tstd.cost import CostTracker
from tstd.mock import MockProvider, Script
from tstd.provider import (
    ChatCompletionRequest,
    ChatCompletionResponse,
    ProviderError,
    StreamChunk,
)
from tstd.router import TierRouter
from tstd.session import Session
from tstd.tools import handlers, web_search
from tstd.tools.web_extract import STOPPED_BEFORE_ANSWER
from tstd.tools.web_page import FetchedPage


async def _in_a_turn(session: Session) -> Session:
    # Stop is ignored by an idle session; a turn waiting on a card takes it.
    await session.set_state("running")
    await session.set_state("awaiting_approval")
    return session


async def test_a_side_call_ends_when_the_turn_is_stopped() -> None:
    session = await _in_a_turn(Session("/tmp/ws"))
    cancelled = asyncio.Event()

    async def hangs() -> str:
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return "never"

    async def stop_soon() -> None:
        await asyncio.sleep(0.1)
        await session.stop_turn()

    started = time.monotonic()
    stopper = asyncio.create_task(stop_soon())
    with pytest.raises(TurnAborted):
        await call_until_abort(hangs(), session)
    await stopper
    assert time.monotonic() - started < 1.0
    assert cancelled.is_set(), "the call itself was cancelled"


async def test_a_side_call_that_answers_is_returned() -> None:
    async def answers() -> str:
        return "yes"

    assert await call_until_abort(answers(), Session("/tmp/ws")) == "yes"


class _HangingStream:
    """A worker whose summary stream never sends a chunk."""

    def __init__(self) -> None:
        self.cancelled = asyncio.Event()

    def chat_completion_stream(
        self, request: ChatCompletionRequest
    ) -> AsyncIterator[StreamChunk | ProviderError]:
        async def stream() -> AsyncIterator[StreamChunk | ProviderError]:
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                self.cancelled.set()
                raise
            yield StreamChunk(content="never")

        return stream()


async def test_stop_during_a_fold_folds_nothing_and_keeps_the_summary_coming() -> None:
    from tstd.compaction_wire import attach_summarizer

    config = model_config()
    session = await _in_a_turn(Session("/nonexistent-err2a05"))
    worker = _HangingStream()

    async def client_for(tier: TierConfig) -> object:
        return worker

    helper = attach_summarizer(
        session, config, client_for, CostTracker(config), lambda: _access(Path("/x"))
    )

    async def stop_soon() -> None:
        await asyncio.sleep(0.2)
        await session.stop_turn()

    messages = conversation(3)
    stopper = asyncio.create_task(stop_soon())
    started = time.monotonic()
    compacted, stats = await asyncio.wait_for(
        compact_auto(
            messages, tiny_tier(), COUNTER, None, carry="", summarizer=helper, abort=session
        ),
        5,
    )
    await stopper
    assert time.monotonic() - started < 2.0
    assert stats is None and compacted is messages, "a stopped turn folds nothing"
    # The summary is still being written for the next turn, not thrown away.
    await asyncio.sleep(0.1)
    assert not worker.cancelled.is_set()
    assert helper._ahead, "the summary is kept for a later fold of the same span"
    helper.close()


async def test_a_stopped_turn_raises_no_new_card() -> None:
    # Review of ERR2A-05: a verdict cut short by Stop fails closed into
    # "ask"; that must not open a card on the stopped turn.
    from tstd.protocol import ApprovalRequest
    from tstd.tools.registry import Tool

    session = await _in_a_turn(Session("/tmp/ws"))
    await session.stop_turn()
    tool = Tool(name="shell", description="", parameters={"type": "object", "properties": {}})
    outcome = await asyncio.wait_for(
        session.request_approval("tc", tool, {}, "B", "run it", "asks"),  # type: ignore[arg-type]
        2,
    )
    assert outcome.approved is False and "stopped" in outcome.message
    assert not [e for e in session.event_log.all_events if isinstance(e, ApprovalRequest)]


class _HangingWorker(MockProvider):
    """The reply comes at once; the worker's verdict never does."""

    def __init__(self) -> None:
        super().__init__(sequences={"test-brain": [Script(kind="stream", content="all done")]})
        self.verdict_cancelled = asyncio.Event()

    async def chat_completion(
        self, request: ChatCompletionRequest
    ) -> ChatCompletionResponse | ProviderError:
        if request.model != "test-worker":
            return await super().chat_completion(request)
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            self.verdict_cancelled.set()
            raise
        raise AssertionError("unreachable")


async def test_stop_ends_a_goal_check_waiting_on_the_worker() -> None:
    session = Session("/tmp/ws")
    session.goal = "the tests pass"  # the turn's end asks the worker
    provider = _HangingWorker()
    runner = await start_loop(session, TierRouter(lead_turns=80), provider, make_config())
    try:
        await session.add_user_message("finish it")
        await asyncio.sleep(0.4)
        begun = time.monotonic()
        await session.stop_turn()
        first = await asyncio.wait_for(wait_for_turn(session, 1), 5)
        assert time.monotonic() - begun < 2.0
        assert first.error_code == "stopped"
        await asyncio.wait_for(provider.verdict_cancelled.wait(), 2)
    finally:
        await runner.cancel()


async def test_stop_ends_a_web_fetch_question_waiting_on_the_worker() -> None:
    from types import SimpleNamespace

    from tstd.tools.web_extract import extract_answer
    from tstd.tools.web_page import FetchedPage

    session = await _in_a_turn(Session("/tmp/ws"))
    worker = _HangingStream()

    async def factory(*_args: object, **_kwargs: object) -> object:
        return worker

    session.delegate_runtime = SimpleNamespace(  # type: ignore[assignment]
        provider_factory=factory, config=make_config(), session_start=time.time()
    )
    page = FetchedPage(url="https://a.test", text="the answer is 42 " * 50)

    async def stop_soon() -> None:
        await asyncio.sleep(0.2)
        await session.stop_turn()

    stopper = asyncio.create_task(stop_soon())
    started = time.monotonic()
    answer = await asyncio.wait_for(extract_answer(session, page, "what is it?", 0), 5)
    await stopper
    assert time.monotonic() - started < 2.0
    assert "stopped before the worker answered" in answer
    await asyncio.wait_for(worker.cancelled.wait(), 2)


async def test_a_stopped_question_search_or_listing_is_not_an_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TD-5501: what the stop left out is told as a failed call, not as a result."""
    page = FetchedPage(url="https://a.test/", text="the answer is 42")

    async def fetched(*_args: object, **_kwargs: object) -> FetchedPage:
        return page

    async def stopped(*_args: object, **_kwargs: object) -> str:
        return STOPPED_BEFORE_ANSWER

    async def allowed(*_args: object, **_kwargs: object) -> None:
        return None

    monkeypatch.setattr(web_search, "_check_address", allowed)
    monkeypatch.setattr(web_search, "_download", fetched)
    monkeypatch.setattr(web_search, "extract_answer", stopped)

    def until_told(*_args: object, stop: threading.Event, **_kwargs: object) -> str:
        stop.wait(5)
        return "too late to matter"

    monkeypatch.setattr(handlers, "grep", until_told)
    monkeypatch.setattr(handlers, "_list_dir", until_told)
    session = Session(str(tmp_path))
    session._stop_turn_event.set()
    dispatcher = make_shell_dispatcher(tmp_path)

    asked = await dispatcher.dispatch(
        "c1", "web_fetch", {"url": "https://a.test/", "question": "what is it?"}, session
    )
    assert (asked.status, asked.error_code) == ("error", "web_fetch_failed")
    assert STOPPED_BEFORE_ANSWER in asked.output

    searched = await dispatcher.dispatch(
        "c2", "fs_grep", {"pattern": "needle", "path": "."}, session
    )
    assert (searched.status, searched.error_code) == ("error", "search_failed")
    assert "stopped" in searched.output

    listed = await dispatcher.dispatch("c3", "fs_list", {"path": "."}, session)
    assert (listed.status, listed.error_code) == ("error", "list_failed")
    assert "stopped" in listed.output
