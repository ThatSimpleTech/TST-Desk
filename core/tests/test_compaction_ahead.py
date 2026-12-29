"""TD-5512: a summary written ahead does not slow the answer.

When the model that answers is also the one that writes the summaries, on
one server of the person's own, the summary waits for the turn to end and gives way to the
next one. On any setup the summaries are written one at a time, waiting in
line does not use up a summary's timeout, and one that failed is written
again. A summary that is stopped hangs up its connection.
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import json
import re
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from tests.test_audit_writer import make_record
from tests.test_compaction import pad, tiny_config, tiny_tier
from tests.test_compaction_model import (
    COUNTER,
    GOOD,
    FakeWorker,
    _access,
    _seed_workspace,
    conversation,
    model_config,
    summarizer,
    summary_text,
    worker_tier,
)
from tests.test_context_fit import make_dispatcher
from tests.test_loop import mock_factory, wait_for_turn
from tests.test_revive_seal import SID, _seals, _seed_cut_turn, _stop
from tstd.audit import AuditStore
from tstd.audit_writer import AuditWriter
from tstd.compaction_model import (
    DEFAULT_SUMMARY_PROMPT,
    CompactionSummarizer,
    compact_auto,
)
from tstd.compaction_wire import attach_summarizer
from tstd.config import CompactionConfig, CredentialConfig, ModelConfig, TierConfig
from tstd.context import PromptAssembler
from tstd.cost import CostTracker
from tstd.daemon import Daemon
from tstd.loop import agent_loop
from tstd.mock import MockProvider, Script
from tstd.prompt_images import cap_prompt_images
from tstd.protocol import AssistantDelta, ContextCompacted, TurnComplete, UserTurn
from tstd.provider import (
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatMessage,
    ProviderClient,
    ProviderError,
    StreamChunk,
    complete_streamed,
    content_as_text,
)
from tstd.router import TierRouter
from tstd.session import Session, SessionRunner
from tstd.session_persist import SessionPersist


async def spin(times: int = 10) -> None:
    for _ in range(times):
        await asyncio.sleep(0)


def one_model(**overrides: object) -> TierConfig:
    """The tier that answers, when it is the worker's own model and server."""
    return tiny_tier().model_copy(update={"slug": worker_tier().slug, **overrides})


def asked_about(request: ChatCompletionRequest) -> str:
    return content_as_text(request.messages[1].content)


def next_turn(messages: list[ChatMessage], n: int, chars: int = 800) -> list[ChatMessage]:
    """*messages* with its last question answered and question *n* asked."""
    return [
        *messages,
        ChatMessage(role="assistant", content=pad(f"answer {n - 1}", chars)),
        ChatMessage(role="user", content=pad(f"question {n}", chars)),
    ]


def answered(messages: list[ChatMessage]) -> list[ChatMessage]:
    """*messages* once the turn is over."""
    return [*messages, ChatMessage(role="assistant", content=pad("done", 40))]


def second_question() -> list[ChatMessage]:
    """Turn 2 is in: near the budget, with turn 1 the next to be folded."""
    return [*conversation(1), ChatMessage(role="user", content=pad("question 1", 800))]


def two_spans() -> list[ChatMessage]:
    """Turn 3 is in, still under the budget: two spans can be folded next."""
    return [*conversation(2, chars=400), ChatMessage(role="user", content="turn 3")]


# ── One model for both: after the answer, not beside it ───────────────────


async def test_the_model_that_answers_writes_nothing_while_the_turn_runs() -> None:
    worker = FakeWorker()
    helper = summarizer(worker)
    messages = second_question()
    for _step in range(3):
        assert not helper.prefetch(messages, one_model(), COUNTER, None)
        await spin()
    assert worker.requests == []
    helper.turn_over(answered(messages))
    await spin()
    assert len(worker.requests) == 1
    # The next turn's fold is served by it: no second call.
    compacted, stats = await compact_auto(
        next_turn(messages, 2), one_model(), COUNTER, None, carry="", summarizer=helper
    )
    assert stats is not None
    assert "## Goal" in summary_text(compacted)
    assert len(worker.requests) == 1


async def test_after_the_turn_only_the_span_that_can_still_be_folded_is_written() -> None:
    worker = FakeWorker()
    helper = summarizer(worker)
    helper.prefetch(two_spans(), one_model(), COUNTER, None)
    helper.turn_over(answered(two_spans()))
    await spin()
    # The other span is for a fold in the middle of the turn that just ended.
    (request,) = worker.requests
    assert "question 1" in asked_about(request)


async def test_the_next_answer_stops_a_summary_that_is_still_being_written() -> None:
    worker = FakeWorker()
    worker.gate = asyncio.Event()  # never set
    helper = summarizer(worker)
    messages = second_question()
    helper.prefetch(messages, one_model(), COUNTER, None)
    helper.turn_over(answered(messages))
    await spin()
    (running,) = helper._ahead.values()
    messages = next_turn(messages, 2, chars=40)
    helper.prefetch(messages, one_model(), COUNTER, None)
    await spin()
    assert running.task.cancelled()
    assert len(worker.requests) == 1
    # It is not lost: the summary is written once that turn is over.
    worker.gate = None
    helper.turn_over(answered(messages))
    await spin()
    assert len(worker.requests) == 2
    assert "answer 1" in asked_about(worker.requests[1])  # with the turn since


async def test_the_next_answer_stops_a_summary_even_when_nothing_is_near_the_budget() -> None:
    worker = FakeWorker()
    worker.gate = asyncio.Event()
    helper = summarizer(worker)
    helper.prefetch(second_question(), one_model(), COUNTER, None)
    helper.turn_over(answered(second_question()))
    await spin()
    (running,) = helper._ahead.values()
    helper.prefetch(conversation(1, chars=40), one_model(), COUNTER, None)
    await spin()
    assert running.task.cancelled()
    helper.turn_over(conversation(1, chars=40))
    await spin()
    assert len(worker.requests) == 1  # nothing to write


async def test_a_message_already_waiting_goes_before_the_summary() -> None:
    worker = FakeWorker()
    helper = summarizer(worker)
    helper.prefetch(second_question(), one_model(), COUNTER, None)
    helper.turn_over(answered(second_question()), more_waiting=True)
    await spin()
    assert worker.requests == []
    # That message started no turn after all (a hook refused it, say).
    helper.turn_over(answered(second_question()))
    await spin()
    assert len(worker.requests) == 1


async def test_a_fold_that_needs_the_summary_now_does_not_wait_for_the_turn() -> None:
    worker = FakeWorker()
    helper = summarizer(worker)
    messages = second_question()
    helper.prefetch(messages, one_model(), COUNTER, None)
    # No turn_over: the same turn goes on and crosses the budget.
    compacted, stats = await asyncio.wait_for(
        compact_auto(
            next_turn(messages, 2),
            one_model(),
            COUNTER,
            None,
            carry="",
            summarizer=helper,
            abort=Session("/nonexistent-td5512"),
        ),
        2,
    )
    assert stats is not None
    assert "## Goal" in summary_text(compacted)
    assert len(worker.requests) == 1
    # What is left is still near the budget: the next fold is written after the turn.
    helper.prefetch(compacted, one_model(), COUNTER, None)
    await spin()
    assert len(worker.requests) == 1
    helper.turn_over(answered(compacted))
    await spin()
    (_, after) = worker.requests
    assert "question 1" in asked_about(after)
    assert "question 2" not in asked_about(after)


async def test_a_finished_summary_outlives_the_next_answer() -> None:
    worker = FakeWorker()
    helper = summarizer(worker)
    messages = second_question()
    helper.prefetch(messages, one_model(), COUNTER, None)
    helper.turn_over(answered(messages))
    await spin()
    # The next turn starts without a fold, and folds in the middle.
    messages = next_turn(messages, 2, chars=40)
    helper.prefetch(messages, one_model(), COUNTER, None)
    assert await helper.summarize(messages[1:3]) == GOOD
    assert len(worker.requests) == 1


async def test_after_a_long_turn_the_summary_covers_that_turn_too() -> None:
    """The next turn folds a long task whole (TD-5178), so that is what is written."""
    worker = FakeWorker()
    helper = summarizer(worker)
    messages = [*conversation(1, chars=40), ChatMessage(role="user", content="a long task")]
    for step in range(10):
        messages.append(ChatMessage(role="assistant", content=pad(f"step {step}", 200)))
    helper.prefetch(messages, one_model(), COUNTER, None)
    helper.turn_over(messages)
    await spin()
    (request,) = worker.requests
    assert "step 9" in asked_about(request)  # the task's last step
    compacted, stats = await compact_auto(
        [*messages, ChatMessage(role="user", content=pad("and now?", 800))],
        one_model(),
        COUNTER,
        None,
        carry="",
        summarizer=helper,
    )
    assert stats is not None
    assert "## Goal" in summary_text(compacted)
    assert len(worker.requests) == 1


@pytest.mark.parametrize(("question", "kept"), [(40, "a long task"), (800, "and now?")])
async def test_after_a_nearly_long_enough_turn_both_folds_are_ready(
    question: int, kept: str
) -> None:
    """The next question decides whether the long task goes too (TD-5178)."""
    worker = FakeWorker()
    helper = summarizer(worker)
    messages = [*conversation(1, chars=400), ChatMessage(role="user", content="a long task")]
    for step in range(10):
        messages.append(ChatMessage(role="assistant", content=pad(f"step {step}", 140)))
    helper.prefetch(messages, one_model(), COUNTER, None)
    helper.turn_over(messages)
    await spin(20)
    first, second = worker.requests
    assert "step 9" not in asked_about(first)
    assert "step 9" in asked_about(second)
    compacted, stats = await compact_auto(
        [*messages, ChatMessage(role="user", content=pad("and now?", question))],
        one_model(),
        COUNTER,
        None,
        carry="",
        summarizer=helper,
    )
    assert stats is not None
    assert content_as_text(compacted[2].content).startswith(kept)
    assert len(worker.requests) == 2


async def test_the_thinking_of_a_long_task_does_not_change_what_is_written() -> None:
    """The next turn's request leaves that thinking out, and folds by what is left."""
    worker = FakeWorker()
    helper = summarizer(worker)
    messages = [*conversation(1, chars=400), ChatMessage(role="user", content="a long task")]
    for step in range(10):
        thought = pad(f"thinking {step}", 100)
        messages.append(
            ChatMessage(
                role="assistant", content=pad(f"step {step}", 140), reasoning_content=thought
            )
        )
    helper.prefetch(messages, one_model(echo_reasoning=True), COUNTER, None)
    helper.turn_over(messages)
    await spin(20)
    written = len(worker.requests)
    compacted, stats = await compact_auto(
        [*messages, ChatMessage(role="user", content="and now?")],
        one_model(echo_reasoning=True),
        COUNTER,
        None,
        carry="",
        summarizer=helper,
    )
    assert stats is not None
    assert compacted[2].content == "a long task"
    assert len(worker.requests) == written


async def test_an_image_left_out_later_does_not_lose_the_summary() -> None:
    worker = FakeWorker()
    helper = summarizer(worker)
    messages = second_question()
    picture = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}
    question = {"type": "text", "text": pad("question 0", 800)}
    messages[1] = ChatMessage(role="user", content=[question, picture])
    helper.prefetch(messages, one_model(), COUNTER, None)
    helper.turn_over(answered(messages))
    await spin()
    messages = next_turn(messages, 2, chars=40)
    messages[-1] = ChatMessage(role="user", content=[{"type": "text", "text": "this?"}, picture])
    assert cap_prompt_images(messages, 1) == 1
    helper.prefetch(messages, one_model(), COUNTER, None)
    assert await helper.summarize(messages[1:3]) == GOOD
    assert len(worker.requests) == 1


@pytest.mark.parametrize(
    ("worker_url", "tier", "waits"),
    [
        ("http://localhost:8001/v1", {"base_url": "http://127.0.0.1:8001/v1"}, True),
        ("http://gpu.test:8001/v1", {"base_url": "http://gpu.test:8001/v1/"}, True),
        ("http://gpu.test:8001/v1", {"base_url": "http://gpu.test:8002/v1"}, False),
        ("http://gpu.test:8001/v1", {"base_url": "http://other.test:8001/v1"}, False),
        (
            "http://gpu.test:8001/v1",
            {"base_url": "http://gpu.test:8001/v1", "slug": "another-model"},
            False,
        ),
        ("http://gpubox:8001/v1", {"base_url": "http://gpubox:8001/v1"}, True),
        ("https://192.168.1.5/v1", {"base_url": "https://192.168.1.5/v1"}, True),
        ("https://gpubox:8443/v1", {"base_url": "https://gpubox:8443/v1"}, True),
        ("https://gpu.internal/v1", {"base_url": "https://gpu.internal/v1"}, True),
        ("https://api.example.com/v1", {"base_url": "https://api.example.com/v1"}, False),
    ],
    ids=[
        "loopback-spelling",
        "trailing-slash",
        "other-port",
        "other-host",
        "other-model",
        "name-on-the-network",
        "https-on-the-network",
        "https-name-on-the-network",
        "https-private-name",
        "hosted-service",
    ],
)
async def test_only_the_same_model_on_the_same_own_server_waits(
    worker_url: str, tier: dict[str, str], waits: bool
) -> None:
    worker = FakeWorker()
    helper = CompactionSummarizer(
        CompactionConfig(summary="model"),
        worker_tier().model_copy(update={"base_url": worker_url}),
        worker,
        lambda: _access(Path("/nonexistent-td5512")),
    )
    started = helper.prefetch(second_question(), one_model(**tier), COUNTER, None)
    await spin()
    assert started is not waits
    assert len(worker.requests) == (0 if waits else 1)


async def test_a_preset_switch_and_the_end_of_the_chat_drop_a_waiting_summary() -> None:
    for end in ("rebind", "close"):
        worker = FakeWorker()
        helper = summarizer(worker)
        helper.prefetch(second_question(), one_model(), COUNTER, None)
        if end == "rebind":
            other = worker_tier().model_copy(update={"slug": "other-worker"})
            helper.rebind(CompactionConfig(summary="model"), other)
        else:
            helper.close()
        helper.turn_over(answered(second_question()))
        await spin()
        assert worker.requests == [], end


# ── One at a time, on any setup ───────────────────────────────────────────


async def test_two_summaries_are_written_one_after_the_other() -> None:
    worker = FakeWorker()
    worker.gate = asyncio.Event()
    helper = summarizer(worker)
    assert helper.prefetch(two_spans(), tiny_tier(), COUNTER, None)
    await spin()
    assert len(worker.requests) == 1
    # First the one this turn can still need.
    assert "question 1" not in asked_about(worker.requests[0])
    worker.gate.set()
    await spin(20)
    assert len(worker.requests) == 2
    assert "question 1" in asked_about(worker.requests[1])


async def test_after_the_turn_a_worker_of_its_own_writes_only_what_can_still_be_folded() -> None:
    """The other span would hold up the one the next turn needs."""
    worker = FakeWorker()
    worker.gate = asyncio.Event()
    helper = summarizer(worker)
    messages = two_spans()
    helper.prefetch(messages, tiny_tier(), COUNTER, None)
    await spin()
    assert len(worker.requests) == 1  # for a fold in the middle of the turn
    helper.turn_over(answered(messages))
    await spin()
    assert len(worker.requests) == 2
    assert "answer 1" in asked_about(worker.requests[1])
    worker.gate.set()
    assert await helper.summarize(messages[1:5]) == GOOD
    assert len(worker.requests) == 2


@pytest.mark.parametrize("finished", [True, False])
async def test_a_turn_that_ends_smaller_keeps_the_summary_written_during_it(
    finished: bool,
) -> None:
    """The next turn folds the same turns, however full the last one ended."""
    worker = FakeWorker()
    worker.gate = asyncio.Event()
    helper = summarizer(worker)
    before = [*conversation(1, chars=400), ChatMessage(role="user", content="a big file")]
    assert helper.prefetch(
        [*before, ChatMessage(role="assistant", content=pad("the file", 1600))],
        tiny_tier(),
        COUNTER,
        None,
    )
    await spin()
    if finished:
        worker.gate.set()
        await spin()
    helper.turn_over(answered(before))  # the file was cleared from the turn
    await spin()
    worker.gate.set()
    assert await helper.summarize(before[1:3]) == GOOD
    assert len(worker.requests) == 1


async def test_a_long_task_costs_a_worker_of_its_own_no_summary_after_it() -> None:
    """It is written when the next turn needs it: nobody may come back."""
    worker = FakeWorker()
    helper = summarizer(worker)
    messages = [conversation(0)[0], ChatMessage(role="user", content="a long task")]
    for step in range(10):
        messages.append(ChatMessage(role="assistant", content=pad(f"step {step}", 200)))
    helper.prefetch(messages, tiny_tier(), COUNTER, None)
    helper.turn_over(messages)
    await spin()
    assert worker.requests == []


async def test_a_long_task_leaves_compact_the_summary_that_is_ready() -> None:
    """``/compact`` folds the turns before the task, not the task itself."""
    worker = FakeWorker()
    helper = summarizer(worker)
    messages = [*conversation(1, chars=400), ChatMessage(role="user", content="a long task")]
    for step in range(10):
        messages.append(ChatMessage(role="assistant", content=pad(f"step {step}", 200)))
    assert helper.prefetch(messages, tiny_tier(), COUNTER, None)
    await spin()
    helper.turn_over(messages)
    assert await helper.summarize(messages[1:3]) == GOOD
    assert len(worker.requests) == 1


async def test_a_fold_that_needs_the_second_summary_does_not_wait_for_the_first() -> None:
    worker = FakeWorker()
    first = asyncio.Event()  # never set
    worker.gate = first
    helper = summarizer(worker)
    messages = two_spans()
    helper.prefetch(messages, tiny_tier(), COUNTER, None)
    await spin()
    assert len(worker.requests) == 1
    worker.gate = None  # only the first one hangs
    compacted, stats = await asyncio.wait_for(
        compact_auto(
            next_turn(messages, 3),
            tiny_tier(),
            COUNTER,
            None,
            carry="",
            summarizer=helper,
            abort=Session("/nonexistent-td5512"),
        ),
        2,
    )
    assert stats is not None
    assert "## Goal" in summary_text(compacted)
    assert len(worker.requests) == 2


# ── The timeout counts the writing, not the waiting ───────────────────────


async def test_waiting_for_the_summary_before_it_is_not_part_of_the_timeout() -> None:
    limit = 1.0

    async def slow(request: ChatCompletionRequest) -> ChatCompletionResponse | ProviderError:
        await asyncio.sleep(limit * 0.6)
        return await FakeWorker()(request)

    helper = CompactionSummarizer(
        CompactionConfig(summary="model", summary_timeout_seconds=limit),
        worker_tier(),
        slow,
        lambda: _access(Path("/nonexistent-td5512")),
    )
    helper.prefetch(two_spans(), tiny_tier(), COUNTER, None)
    # Together they take longer than the limit; neither does alone.
    results = await asyncio.gather(*(a.task for a in helper._ahead.values()))
    assert results == [GOOD, GOOD]


def _sse(text: str) -> bytes:
    chunk = {
        "id": "s",
        "model": "m",
        "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": "stop"}],
    }
    return f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode()


class Server:
    """A model server that says when each request came and when its caller hung up.

    ``mode``: ``answer`` writes a summary, ``silent`` never sends a byte (a
    model still reading the prompt), ``pings`` sends keep-alives for ever.
    """

    def __init__(self, mode: str) -> None:
        self.mode = mode
        self.asked = asyncio.Event()
        self.hung_up = asyncio.Event()
        self.url = ""

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(ConnectionError, asyncio.IncompleteReadError):
            head = await reader.readuntil(b"\r\n\r\n")
            size = next(
                int(line.split(b":")[1])
                for line in head.split(b"\r\n")
                if line.lower().startswith(b"content-length")
            )
            await reader.readexactly(size)
            self.asked.set()
            if self.mode != "silent":
                writer.write(
                    b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
                    b"Connection: close\r\n\r\n"
                )
            if self.mode == "answer":
                writer.write(_sse(GOOD))
                await writer.drain()
            else:
                pings = asyncio.create_task(self._ping(writer))
                # End of file here is the caller closing its connection.
                await reader.read()
                pings.cancel()
                self.hung_up.set()
        writer.close()

    async def _ping(self, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(ConnectionError):
            while self.mode == "pings":
                writer.write(b": still reading\n\n")
                await writer.drain()
                await asyncio.sleep(0.02)

    async def __aenter__(self) -> Server:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.url = f"http://127.0.0.1:{self._server.sockets[0].getsockname()[1]}/v1"
        return self

    async def __aexit__(self, *_exc: object) -> None:
        self._server.close()


def over_http(client: ProviderClient, **overrides: object) -> CompactionSummarizer:
    async def complete(request: ChatCompletionRequest) -> ChatCompletionResponse | ProviderError:
        return await complete_streamed(client, request)

    return CompactionSummarizer(
        CompactionConfig(summary="model", **overrides),  # type: ignore[arg-type]
        worker_tier(),
        complete,
        lambda: _access(Path("/nonexistent-td5512")),
    )


async def test_waiting_for_a_slot_on_the_server_is_not_part_of_the_timeout() -> None:
    # ``model_concurrency`` gives this server one call at a time, and an
    # answer (another chat's, say) has it for longer than the timeout.
    async with Server("answer") as server:
        client = ProviderClient(server.url, None)
        client.gate = asyncio.Semaphore(1)
        helper = over_http(client, summary_timeout_seconds=1.5)
        await client.gate.acquire()
        writing = asyncio.create_task(helper.summarize(conversation(1)[1:]))
        await asyncio.sleep(1.8)
        assert not writing.done()
        assert not server.asked.is_set()
        client.gate.release()
        assert await asyncio.wait_for(writing, 5) == GOOD
        await client.close()


async def test_the_timeout_still_ends_a_summary_that_got_its_slot() -> None:
    async with Server("silent") as server:
        client = ProviderClient(server.url, None)
        client.gate = asyncio.Semaphore(1)
        helper = over_http(client, summary_timeout_seconds=0.3)
        assert await asyncio.wait_for(helper.summarize(conversation(1)[1:]), 5) is None
        # The slot is free again for the next call.
        await asyncio.wait_for(client.gate.acquire(), 1)
        await client.close()


# ── A summary that is stopped hangs up ────────────────────────────────────


@pytest.mark.parametrize("mode", ["silent", "pings"])
async def test_a_summary_that_times_out_closes_its_connection(mode: str) -> None:
    async with Server(mode) as server:
        client = ProviderClient(server.url, None)
        helper = over_http(client, summary_timeout_seconds=0.3)
        assert await helper.summarize(conversation(1)[1:]) is None
        assert server.asked.is_set()
        await asyncio.wait_for(server.hung_up.wait(), 1)
        await client.close()


@pytest.mark.parametrize("mode", ["silent", "pings"])
async def test_a_summary_the_next_answer_stops_closes_its_connection(mode: str) -> None:
    async with Server(mode) as server:
        client = ProviderClient(server.url, None)
        helper = over_http(client)
        messages = second_question()
        helper.prefetch(messages, one_model(), COUNTER, None)
        helper.turn_over(answered(messages))
        await asyncio.wait_for(server.asked.wait(), 5)
        helper.prefetch(next_turn(messages, 2, chars=40), one_model(), COUNTER, None)
        await asyncio.wait_for(server.hung_up.wait(), 1)
        await client.close()


# The library leaves the socket of a connect that was stopped to the collector.
@pytest.mark.filterwarnings("ignore:unclosed:ResourceWarning")
async def test_a_summary_stopped_while_it_connects_is_stopped() -> None:
    """The library that opens the connection can lose a cancel as it succeeds."""
    messages = second_question()
    for steps in range(24):
        async with Server("silent") as server:
            client = ProviderClient(server.url, None)
            helper = over_http(client)
            helper.prefetch(messages, one_model(), COUNTER, None)
            helper.turn_over(answered(messages))
            (running,) = helper._ahead.values()
            await spin(steps)
            helper.prefetch(next_turn(messages, 2, chars=40), one_model(), COUNTER, None)
            await asyncio.wait({running.task}, timeout=2)
            assert running.task.done(), f"stopped after {steps} steps of the loop"
            await client.close()
        gc.collect()  # here, not in a later test


# ── A summary that failed is written again ────────────────────────────────


async def test_a_fold_writes_again_what_failed_in_the_background() -> None:
    worker = FakeWorker(answer=ProviderError(code="server_error", message="busy"))
    helper = summarizer(worker)
    messages = second_question()
    helper.prefetch(messages, tiny_tier(), COUNTER, None)
    await spin()
    assert len(worker.requests) == 1
    worker.answer = GOOD
    compacted, stats = await compact_auto(
        next_turn(messages, 2), tiny_tier(), COUNTER, None, carry="", summarizer=helper
    )
    assert stats is not None
    assert "## Goal" in summary_text(compacted)
    assert len(worker.requests) == 2


async def test_a_fold_writes_again_what_timed_out_in_the_background() -> None:
    worker = FakeWorker()
    worker.gate = asyncio.Event()  # never set
    helper = summarizer(worker, summary_timeout_seconds=0.05)
    messages = second_question()
    helper.prefetch(messages, tiny_tier(), COUNTER, None)
    await asyncio.sleep(0.2)
    worker.gate = None
    compacted, stats = await compact_auto(
        next_turn(messages, 2), tiny_tier(), COUNTER, None, carry="", summarizer=helper
    )
    assert stats is not None
    assert "## Goal" in summary_text(compacted)
    assert len(worker.requests) == 2


async def test_a_failed_summary_is_tried_again_in_the_next_turn_not_at_every_step() -> None:
    worker = FakeWorker(answer="I could not summarize this.")
    helper = summarizer(worker)
    messages = second_question()
    for _step in range(4):
        helper.prefetch(messages, tiny_tier(), COUNTER, None)
        await spin()
    assert len(worker.requests) == 1
    helper.turn_over(answered(messages))
    worker.answer = GOOD
    assert helper.prefetch(messages, tiny_tier(), COUNTER, None)
    await spin()
    assert len(worker.requests) == 2
    (ahead,) = helper._ahead.values()
    assert ahead.task.result() == GOOD


async def test_a_worker_that_cannot_summarize_is_waited_for_once() -> None:
    """After that a fold whose summary has failed takes the extractive one at once."""
    worker = FakeWorker(answer="I could not summarize this.")
    helper = summarizer(worker)

    async def written_ahead(messages: list[ChatMessage]) -> None:
        helper.prefetch(messages, one_model(), COUNTER, None)
        helper.turn_over(answered(messages))
        await spin()

    messages = second_question()
    await written_ahead(messages)
    assert await helper.summarize(messages[1:3]) is None
    assert len(worker.requests) == 2  # ahead, and again for the fold
    messages = next_turn(messages, 2)
    await written_ahead(messages)
    assert await helper.summarize(messages[1:5]) is None
    assert len(worker.requests) == 3  # ahead only
    # It is still asked after every turn, and once it can, a failure is a
    # passing one again.
    worker.answer = GOOD
    messages = next_turn(messages, 3)
    await written_ahead(messages)
    assert await helper.summarize(messages[1:7]) == GOOD
    worker.answer = "I could not summarize this."
    messages = next_turn(messages, 4)
    await written_ahead(messages)
    worker.answer = GOOD
    assert await helper.summarize(messages[1:9]) == GOOD
    assert len(worker.requests) == 6


@pytest.mark.parametrize("tier", [one_model(), tiny_tier()], ids=["one-model", "own-worker"])
async def test_a_worker_that_cannot_summarize_is_not_waited_for_in_the_middle_of_a_turn(
    tier: TierConfig,
) -> None:
    """The turn's first request leaves the failed summary for its fold to find."""
    worker = FakeWorker(answer="I could not summarize this.")
    helper = summarizer(worker)
    messages = second_question()
    calls = []
    for n in (2, 3, 4):
        helper.prefetch(messages, tier, COUNTER, None)
        await spin()
        helper.turn_over(answered(messages))
        await spin()
        before = messages
        messages = next_turn(messages, n)
        helper.prefetch(messages, tier, COUNTER, None)
        await spin()
        asked = len(worker.requests)
        assert await helper.summarize(before[1:-1]) is None
        calls.append(len(worker.requests) - asked)
    assert calls == [1, 0, 0]


async def test_a_summary_nobody_folded_shows_that_the_worker_can_again() -> None:
    worker = FakeWorker(answer="I could not summarize this.")
    helper = summarizer(worker)
    messages = second_question()
    assert await helper.summarize(messages[1:3]) is None
    worker.answer = GOOD
    helper.prefetch(messages, tiny_tier(), COUNTER, None)
    await spin()  # written, and not folded
    worker.answer = "I could not summarize this."
    messages = next_turn(messages, 2)
    helper.prefetch(messages, tiny_tier(), COUNTER, None)
    await spin(20)
    worker.answer = GOOD
    assert await helper.summarize(messages[1:5]) == GOOD


@pytest.mark.parametrize("waiting", [False, True])
async def test_a_new_worker_does_not_inherit_the_failures_of_the_old(waiting: bool) -> None:
    worker = FakeWorker(answer="I could not summarize this.")
    helper = summarizer(worker)
    messages = second_question()
    other = worker_tier().model_copy(update={"slug": "other-worker"})
    if waiting:  # the switch comes while a /compact waits for the old one
        worker.gate = asyncio.Event()
        asked = asyncio.create_task(helper.summarize(messages[1:3]))
        await spin()
        helper.rebind(CompactionConfig(summary="model"), other)
        worker.gate.set()
        assert await asked is None
    else:
        assert await helper.summarize(messages[1:3]) is None
        helper.rebind(CompactionConfig(summary="model"), other)
    helper.prefetch(messages, tiny_tier(), COUNTER, None)
    await spin()
    worker.answer = GOOD
    assert await helper.summarize(messages[1:3]) == GOOD


async def test_a_summary_that_fails_after_its_turn_is_tried_again_in_the_next() -> None:
    worker = FakeWorker(answer="I could not summarize this.")
    worker.gate = asyncio.Event()
    helper = summarizer(worker)
    messages = second_question()
    helper.prefetch(messages, tiny_tier(), COUNTER, None)
    await spin()
    helper.turn_over(answered(messages))  # still being written
    worker.gate.set()
    await spin()  # and now it failed
    messages = next_turn(messages, 2, chars=40)
    for _step in range(3):
        helper.prefetch(messages, tiny_tier(), COUNTER, None)
        await spin(20)
    # The one that failed, once more, and the one for the turn since.
    assert len(worker.requests) == 3
    assert asked_about(worker.requests[1]) == asked_about(worker.requests[0])


async def test_a_fold_waiting_on_a_summary_that_fails_does_not_start_another() -> None:
    worker = FakeWorker(answer="I could not summarize this.")
    worker.gate = asyncio.Event()
    helper = summarizer(worker)
    messages = second_question()
    helper.prefetch(messages, tiny_tier(), COUNTER, None)
    folding = asyncio.create_task(
        compact_auto(
            next_turn(messages, 2),
            tiny_tier(),
            COUNTER,
            None,
            carry="",
            summarizer=helper,
            abort=Session("/nonexistent-td5512"),
        )
    )
    await spin()
    worker.gate.set()
    compacted, stats = await asyncio.wait_for(folding, 2)
    assert stats is not None
    assert "User: question 0" in summary_text(compacted)  # the extractive one
    assert len(worker.requests) == 1


async def test_a_compact_that_was_stopped_leaves_nothing_behind() -> None:
    worker = FakeWorker()
    worker.gate = asyncio.Event()  # never set
    helper = summarizer(worker)
    messages = second_question()
    dropped = messages[1:3]
    stopped = asyncio.create_task(helper.summarize(dropped))
    await spin()
    stopped.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await stopped
    worker.gate = None
    # The same turns are written again, for the next fold or by it.
    assert helper.prefetch(messages, tiny_tier(), COUNTER, None)
    assert await helper.summarize(dropped) == GOOD
    assert len(worker.requests) == 2


async def test_compact_takes_the_summary_being_written_while_the_chat_is_idle() -> None:
    worker = FakeWorker()
    worker.gate = asyncio.Event()
    helper = summarizer(worker)
    messages = second_question()
    helper.prefetch(messages, one_model(), COUNTER, None)
    helper.turn_over(answered(messages))
    await spin()
    asked = asyncio.create_task(helper.summarize(messages[1:3]))
    await spin()
    worker.gate.set()
    assert await asyncio.wait_for(asked, 2) == GOOD
    assert len(worker.requests) == 1


async def test_a_summary_that_failed_beside_the_brain_is_tried_again_once_idle() -> None:
    """The worker took the turn over, so nothing more was written during it."""
    worker = FakeWorker(answer="I could not summarize this.")
    helper = summarizer(worker)
    messages = second_question()
    helper.prefetch(messages, tiny_tier(), COUNTER, None)
    await spin()
    worker.answer = GOOD
    helper.prefetch(messages, one_model(), COUNTER, None)
    await spin()
    assert len(worker.requests) == 1
    helper.turn_over(answered(messages))
    await spin()
    assert len(worker.requests) == 2  # before any compaction asks for it
    assert await helper.summarize(messages[1:3]) == GOOD
    assert len(worker.requests) == 2


@pytest.mark.filterwarnings("ignore:unclosed:ResourceWarning")
async def test_stop_ends_a_compact_whose_summary_is_connecting() -> None:
    messages = second_question()
    for steps in range(24):
        async with Server("silent") as server:
            client = ProviderClient(server.url, None)
            helper = over_http(client)
            asked = asyncio.create_task(helper.summarize(messages[1:3]))
            await spin(steps)
            running = [ahead.task for ahead in helper._ahead.values()]
            asked.cancel()
            await asyncio.wait({asked, *running}, timeout=2)
            assert asked.cancelled(), f"stopped after {steps} steps of the loop"
            assert all(task.done() for task in running), f"after {steps} steps of the loop"
            await client.close()
        gc.collect()  # here, not in a later test


@pytest.mark.parametrize("chars", [800, 40])
@pytest.mark.parametrize("guidance", ["", "keep the file names"])
async def test_the_end_of_a_turn_leaves_a_compact_its_summary(chars: int, guidance: str) -> None:
    """The loop can come round again meanwhile: a review ends, a hook refuses a message."""
    worker = FakeWorker()
    worker.gate = asyncio.Event()
    helper = summarizer(worker)
    messages = [*conversation(1, chars=chars), ChatMessage(role="user", content="and now?")]
    helper.prefetch(messages, one_model(), COUNTER, None)
    done = answered(messages)
    asked = asyncio.create_task(helper.summarize(done[1:3], guidance))
    await spin()
    helper.turn_over(done)
    await spin()
    worker.gate.set()
    assert await asyncio.wait_for(asked, 2) == GOOD
    assert len(worker.requests) == 1


async def test_a_preset_switch_leaves_a_compact_its_summary() -> None:
    worker = FakeWorker()
    worker.gate = asyncio.Event()
    helper = summarizer(worker)
    asked = asyncio.create_task(helper.summarize(second_question()[1:3]))
    await spin()
    other = worker_tier().model_copy(update={"slug": "other-worker"})
    helper.rebind(CompactionConfig(summary="model"), other)
    worker.gate.set()
    assert await asyncio.wait_for(asked, 2) == GOOD
    assert len(worker.requests) == 1


async def test_the_next_answer_stops_the_summary_of_a_compact() -> None:
    """Its result would be dropped anyway: the conversation has moved on."""
    worker = FakeWorker()
    worker.gate = asyncio.Event()  # never set
    helper = summarizer(worker)
    messages = second_question()
    asked = asyncio.create_task(helper.summarize(messages[1:3]))
    await spin()
    helper.prefetch(next_turn(messages, 2, chars=40), one_model(), COUNTER, None)
    assert await asyncio.wait_for(asked, 2) is None


async def test_a_summary_left_by_stop_is_not_joined_by_another() -> None:
    worker = FakeWorker()
    worker.gate = asyncio.Event()
    helper = summarizer(worker)
    messages = two_spans()
    session = Session("/nonexistent-td5512")
    folding = asyncio.create_task(helper.summarize(messages[1:3], abort=session))
    await spin()
    folding.cancel()  # the wait ends, as Stop ends it; the summary goes on
    with contextlib.suppress(asyncio.CancelledError):
        await folding
    helper.prefetch(messages, tiny_tier(), COUNTER, None)
    await spin(20)
    assert len(worker.requests) == 1
    worker.gate.set()
    await spin(20)
    assert len(worker.requests) == 2
    helper.close()


# ── In the loop ───────────────────────────────────────────────────────────


class OneModel(MockProvider):
    """One model that answers turns and writes summaries, and takes a while.

    Another *brain* answers the turns when a test names one.

    ``order`` is every call by kind; ``beside`` is each call that started
    while another was still running.
    """

    def __init__(
        self, answers: list[Script], summary_seconds: float = 0.0, brain: str = "test-worker"
    ) -> None:
        super().__init__(sequences={brain: answers})
        self.summary_seconds = summary_seconds
        self.order: list[str] = []
        self.running: list[str] = []
        self.beside: list[tuple[str, list[str]]] = []

    async def chat_completion_stream(
        self, request: ChatCompletionRequest
    ) -> AsyncIterator[StreamChunk | ProviderError]:
        summary = request.messages[0].content == DEFAULT_SUMMARY_PROMPT
        kind = "summary" if summary else "answer"
        self.order.append(kind)
        if self.running:
            self.beside.append((kind, list(self.running)))
        self.running.append(kind)
        try:
            if summary:
                await asyncio.sleep(self.summary_seconds)
                written = MockProvider(default=Script(kind="stream", content=GOOD))
                async for chunk in written.chat_completion_stream(request):
                    yield chunk
            else:
                await asyncio.sleep(0.03)
                async for chunk in super().chat_completion_stream(request):
                    yield chunk
        finally:
            self.running.remove(kind)


def one_model_config(window: int = 600, **overrides: object) -> ModelConfig:
    config = tiny_config(context_window=window)
    settings = CompactionConfig(summary="model", **overrides)  # type: ignore[arg-type]
    worker = config.tier("worker")
    preset = config.presets["test"].model_copy(update={"brain": worker})
    return config.model_copy(update={"compaction": settings, "presets": {"test": preset}})


async def _start(
    tmp_path: Path, mock: MockProvider, config: ModelConfig, **loop_args: Any
) -> tuple[Session, SessionRunner]:
    session = Session(str(tmp_path / "ws"))
    runner = SessionRunner(
        session,
        loop_factory=lambda s: agent_loop(
            s,
            TierRouter(lead_turns=10),
            mock_factory(mock),
            config,
            **loop_args,
        ),
    )
    await runner.start()
    return session, runner


def folds(session: Session) -> list[ContextCompacted]:
    return [e for e in session.event_log.all_events if isinstance(e, ContextCompacted)]


async def _until(ready: Any, what: str) -> None:
    for _ in range(200):
        if ready():
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"timed out waiting for {what}")


def assembler(tmp_path: Path) -> PromptAssembler:
    _seed_workspace(tmp_path / "ws")
    return PromptAssembler(tmp_path / "ws", home_dir=tmp_path / "home")


async def test_the_loop_writes_the_summary_after_the_answer_and_uses_it(tmp_path: Path) -> None:
    reply = Script(kind="stream", content=pad("reply", 200))
    mock = OneModel([reply] * 3)
    session, runner = await _start(
        tmp_path, mock, one_model_config(), prompt_assembler=assembler(tmp_path)
    )
    for i in range(1, 4):
        await session.add_user_message(pad(f"turn{i}", 800))
        await wait_for_turn(session, i)
        if i == 2:
            await _until(lambda: mock.order.count("summary") and not mock.running, "a summary")
    # Turn 3 folded turn 1 with the summary written while the chat was idle.
    assert mock.order[:4] == ["answer", "answer", "summary", "answer"]
    assert mock.beside == []
    assert len(folds(session)) == 1
    await runner.cancel()


async def test_what_a_summary_cost_is_on_record_while_the_chat_is_idle(tmp_path: Path) -> None:
    store = AuditStore(tmp_path / "audit.db")
    writer = AuditWriter(store)
    writer.start()
    reply = Script(kind="stream", content=pad("reply", 200))
    mock = OneModel([reply] * 3)
    session = Session(str(tmp_path / "ws"))
    writer.attach_session(session)
    runner = SessionRunner(
        session,
        loop_factory=lambda s: agent_loop(
            s,
            TierRouter(lead_turns=10),
            mock_factory(mock),
            one_model_config(),
            prompt_assembler=assembler(tmp_path),
            audit_sink=writer,
        ),
    )
    await runner.start()

    async def calls() -> list[tuple[str, bool]]:
        await writer._queue.join()
        rows = store._conn.execute("SELECT tier, turn_key IS NULL FROM model_calls ORDER BY ts")
        return [(tier, bool(no_turn)) for tier, no_turn in rows]

    for i in (1, 2):
        await session.add_user_message(pad(f"turn{i}", 800))
        await wait_for_turn(session, i)
    await _until(lambda: mock.order.count("summary") and not mock.running, "a summary")
    await spin(20)
    assert await calls() == [("brain", False), ("brain", False), ("worker", True)]
    await runner.cancel()
    await writer.close()


async def test_a_summary_inside_a_turn_is_on_record_with_the_turn(tmp_path: Path) -> None:
    store = AuditStore(tmp_path / "audit.db")
    writer = AuditWriter(store)
    writer.start()
    reply = Script(kind="stream", content=pad("reply", 200))
    mock = OneModel([reply] * 3)
    session = Session(str(tmp_path / "ws"))
    writer.attach_session(session)
    runner = SessionRunner(
        session,
        loop_factory=lambda s: agent_loop(
            s,
            TierRouter(lead_turns=10),
            mock_factory(mock),
            one_model_config(background_percent=0),
            prompt_assembler=assembler(tmp_path),
            audit_sink=writer,
        ),
    )
    await runner.start()
    for i in (1, 2, 3):
        await session.add_user_message(pad(f"turn{i}", 800))
        await wait_for_turn(session, i)
    assert mock.order == ["answer", "answer", "summary", "answer"]
    await writer._queue.join()
    rows = store._conn.execute(
        "SELECT m.tier, t.turn_index FROM model_calls m LEFT JOIN turns t"
        " ON t.turn_key = m.turn_key"
        " ORDER BY m.ts"
    )
    assert list(rows) == [("brain", 1), ("brain", 2), ("worker", 3), ("brain", 3)]
    await runner.cancel()
    await writer.close()


async def test_a_summary_that_ends_with_the_turn_leaves_the_turn_its_calls(tmp_path: Path) -> None:
    """The turn counts as over a moment before its row is written."""
    store = AuditStore(tmp_path / "audit.db")
    writer = AuditWriter(store)
    writer.start()
    session = Session(str(tmp_path / "ws"))
    writer.attach_session(session)
    writer.record_model_call(session.id, make_record(), is_classifier=False)
    summary = replace(make_record(tier="worker"), source="compaction")
    writer.record_model_call(session.id, summary, is_classifier=False)
    await session.event_log.add(
        TurnComplete(session_id=session.id, tier="brain", tokens=1, cost=0.1, duration=1, seq=1)
    )
    await writer._queue.join()
    rows = store._conn.execute("SELECT tier, turn_key IS NULL FROM model_calls ORDER BY tier")
    assert list(rows) == [("brain", 0), ("worker", 1)]
    await writer.close()


@pytest.mark.parametrize("set_back", [False, True])
async def test_a_turn_cut_by_a_restart_does_not_report_the_summary_before_it(
    tmp_path: Path, set_back: bool
) -> None:
    """Also when the clock was set back while the turn ran."""
    called = 1450.0 if set_back else 1600.0
    data, workspace = tmp_path / "data", tmp_path / "ws"
    data.mkdir()
    workspace.mkdir()
    await _seed_cut_turn(data, workspace)
    log = SessionPersist(data)
    log.append_event(SID, UserTurn(session_id=SID, turn_id="t2", content="b", seq=5, ts=1500.0))
    log.append_event(SID, AssistantDelta(session_id=SID, delta="B", seq=6, ts=called - 1))
    store = AuditStore(data / "audit.db")
    store.append_session(SID, str(workspace), started_at=1000.0)
    store.append_model_call(SID, None, "worker", "m", 900, 0, 100, 0.25, ts=1400.0)
    store.append_model_call(SID, None, "brain", "m", 1800, 0, 200, 0.5, ts=called)
    store.close()
    daemon = Daemon(data_dir=data, provider=MockProvider(default=Script(kind="stream")))
    daemon._audit_writer = AuditWriter(daemon._open_audit())
    daemon._audit_writer.start()
    try:
        await daemon._restore_sessions()
        restored = daemon.session_registry.get(SID)
        assert restored is not None
        (seal,) = _seals(list(restored.event_log.all_events))
        assert (seal.cost, seal.tokens) == (0.5, 2000)
    finally:
        await _stop(daemon)
        await daemon._audit_writer.close()


@pytest.mark.parametrize(("window", "percent"), [(40_000, 75), (700, 0)])
async def test_the_loop_writes_no_summary_nobody_will_need(
    tmp_path: Path, window: int, percent: int
) -> None:
    reply = Script(kind="stream", content=pad("reply", 200))
    mock = OneModel([reply] * 2)
    session, runner = await _start(
        tmp_path,
        mock,
        one_model_config(window=window, background_percent=percent),
        prompt_assembler=assembler(tmp_path),
    )
    for i in (1, 2):
        await session.add_user_message(pad(f"turn{i}", 800))
        await wait_for_turn(session, i)
    await asyncio.sleep(0.1)
    assert mock.order == ["answer", "answer"]
    await runner.cancel()


async def test_the_loop_writes_the_summary_again_after_a_turn_with_no_answer(
    tmp_path: Path,
) -> None:
    reply = Script(kind="stream", content=pad("reply", 200))
    mock = OneModel([reply] * 3)
    session, runner = await _start(
        tmp_path, mock, one_model_config(), prompt_assembler=assembler(tmp_path)
    )

    async def ask(text: str, turn: int) -> None:
        mock.order.append(text[:5])
        await session.add_user_message(text)
        await wait_for_turn(session, turn)
        await asyncio.sleep(0.1)
        await _until(lambda: not mock.running, "the summary")

    await ask(pad("turn1", 800), 1)
    await ask(pad("turn2", 800), 2)
    await ask("/goal", 3)
    await ask(pad("turn4", 800), 4)
    # The question after ``/goal`` is answered at once, from the summary written since.
    assert mock.order[mock.order.index("turn4") :][:2] == ["turn4", "answer"]
    assert folds(session)
    await runner.cancel()


async def test_the_loop_keeps_the_summary_that_stop_left_running(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    steps: list[Script] = []
    for i in range(11):
        (workspace / f"notes{i}.txt").write_text(pad(f"notes {i}", 300), encoding="utf-8")
        args = json.dumps({"path": f"notes{i}.txt"})
        steps.append(Script(kind="tool_call", tool_name="fs_read", tool_arguments=args))
    mock = OneModel([*steps, Script(kind="stream", content="read them")], summary_seconds=1.0)
    dispatcher = make_dispatcher(workspace)
    session, runner = await _start(
        tmp_path,
        mock,
        one_model_config(window=5500, fold_at_tokens=0),  # the turn itself is not folded
        tool_registry=dispatcher.registry,
        tool_dispatcher=dispatcher,
    )
    await session.add_user_message("turn1: read them")
    await wait_for_turn(session, 1, 15)
    await _until(lambda: mock.running == ["summary"], "a summary")
    # The next turn waits for that summary, and is stopped while it does.
    await session.add_user_message("turn2: and now?")
    await asyncio.sleep(0.2)
    await session.stop_turn()
    await wait_for_turn(session, 2)
    await _until(lambda: not mock.running, "the summary")
    await asyncio.sleep(0.1)
    helper = session.compaction_summarizer
    assert helper is not None
    assert mock.order.count("summary") == 1
    assert [ahead.task.result() for ahead in helper._ahead.values()] == [GOOD]
    await runner.cancel()


@pytest.mark.parametrize("one", [True, False])
async def test_the_loop_has_the_next_summary_ready_after_a_stop(tmp_path: Path, one: bool) -> None:
    """The next turn folds one turn more than the stopped one did."""
    reply = Script(kind="stream", content=pad("reply", 200))
    mock = OneModel([reply] * 4, summary_seconds=0.6)
    config = one_model_config(background_percent=50)
    if not one:
        mock = OneModel([reply] * 4, summary_seconds=0.6, brain="test-brain")
        config = tiny_config(context_window=600).model_copy(
            update={"compaction": CompactionConfig(summary="model", background_percent=50)}
        )
    session, runner = await _start(tmp_path, mock, config, prompt_assembler=assembler(tmp_path))
    for i in (1, 2):
        await session.add_user_message(pad(f"turn{i}", 800))
        await wait_for_turn(session, i)
    helper = session.compaction_summarizer
    assert helper is not None
    helper.close()  # as after a restart: nothing is ready
    await session.add_user_message(pad("turn3", 800))
    await _until(lambda: helper._awaited is not None, "a compaction")
    await asyncio.sleep(0.1)
    await session.stop_turn()
    await wait_for_turn(session, 3)
    await asyncio.sleep(0.1)
    await _until(lambda: not mock.running and not helper._writing.locked(), "the summaries")
    mock.order.append("turn4")
    await session.add_user_message(pad("turn4", 800))
    await wait_for_turn(session, 4)
    assert mock.order[mock.order.index("turn4") + 1] == "answer"
    assert folds(session)
    await runner.cancel()


async def test_the_loop_stops_a_summary_when_the_next_message_comes(tmp_path: Path) -> None:
    reply = Script(kind="stream", content=pad("reply", 120))
    mock = OneModel([reply] * 3, summary_seconds=30)
    session, runner = await _start(
        tmp_path,
        mock,
        one_model_config(window=40_000, background_percent=1),
        prompt_assembler=assembler(tmp_path),
    )
    for i in range(1, 4):
        await session.add_user_message(pad(f"turn{i}", 800))
        await wait_for_turn(session, i)
        if i >= 2:
            await _until(lambda: mock.running == ["summary"], "a summary")
    assert mock.order == ["answer", "answer", "summary", "answer", "summary"]
    assert mock.beside == []
    await runner.cancel()
    await _until(lambda: not mock.running, "the summary to stop with the chat")


async def test_the_loop_lets_queued_messages_go_before_the_summary(tmp_path: Path) -> None:
    reply = Script(kind="stream", content=pad("reply", 120))
    mock = OneModel([reply] * 3, summary_seconds=30)
    session, runner = await _start(
        tmp_path,
        mock,
        one_model_config(window=40_000, background_percent=1),
        prompt_assembler=assembler(tmp_path),
    )
    for i in range(1, 4):
        await session.add_user_message(pad(f"turn{i}", 800))
    await wait_for_turn(session, 3)
    await _until(lambda: mock.running == ["summary"], "a summary")
    assert mock.order == ["answer"] * 3 + ["summary"]
    await runner.cancel()


async def test_the_loop_has_a_summary_ready_after_every_long_turn(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    steps: list[Script] = []
    for i in range(11):
        (workspace / f"notes{i}.txt").write_text(pad(f"notes {i}", 300), encoding="utf-8")
        args = json.dumps({"path": f"notes{i}.txt"})
        steps.append(Script(kind="tool_call", tool_name="fs_read", tool_arguments=args))
    # Eleven reads without a list: the app asks whether the goal is met.
    met = Script(kind="stream", content="Goal: met")
    turn = [*steps, Script(kind="stream", content="read them all"), met]
    mock = OneModel(turn * 5)
    dispatcher = make_dispatcher(workspace)
    session, runner = await _start(
        tmp_path,
        mock,
        one_model_config(window=5500),
        tool_registry=dispatcher.registry,
        tool_dispatcher=dispatcher,
    )
    for i in range(1, 6):
        mock.order.append("sent")
        await session.add_user_message(f"turn{i}: read them")
        await wait_for_turn(session, i, 15)
        await _until(lambda: not mock.running, "the model to be free")
        await asyncio.sleep(0.05)
        await _until(lambda: not mock.running, "the summary")
    assert len(folds(session)) >= 2
    assert mock.beside == []
    # Every summary came after a turn's last answer, never in front of one that waited.
    text = "".join({"sent": ">", "answer": "a", "summary": "S"}[kind] for kind in mock.order)
    assert re.fullmatch(r"(>a{13}S{1,2}){5}", text), text
    await runner.cancel()


async def test_the_loop_writes_no_summary_between_the_steps_of_a_turn(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "notes.txt").write_text(pad("notes", 400), encoding="utf-8")
    read = Script(kind="tool_call", tool_name="fs_read", tool_arguments='{"path": "notes.txt"}')
    reply = Script(kind="stream", content=pad("reply", 200))
    # Three reads without a list: the app asks whether the goal is met.
    met = Script(kind="stream", content="Goal: met")
    mock = OneModel([reply, read, read, read, reply, met])
    dispatcher = make_dispatcher(workspace)
    session, runner = await _start(
        tmp_path,
        mock,
        one_model_config(window=40_000, background_percent=5),
        tool_registry=dispatcher.registry,
        tool_dispatcher=dispatcher,
    )
    for i in (1, 2):
        await session.add_user_message(f"turn{i}")
        await wait_for_turn(session, i)
    await _until(lambda: "summary" in mock.order and not mock.running, "a summary")
    assert mock.order == ["answer"] * 6 + ["summary"]
    assert mock.beside == []
    await runner.cancel()


@pytest.mark.parametrize(
    ("keyed", "waits"),
    [(("brain", "worker"), True), (("worker",), False)],
    ids=["one-server", "two-servers"],
)
async def test_the_host_of_a_key_says_which_server_is_called(
    tmp_path: Path, keyed: tuple[str, ...], waits: bool
) -> None:
    """Both tiers name one URL; a key's own host is called in its place."""
    config = one_model_config(background_percent=50)
    preset = config.presets["test"]
    config = config.model_copy(
        update={
            "credentials": {"box": CredentialConfig(name="Box", base_url="http://box:8000/v1")},
            "presets": {
                "test": preset.model_copy(
                    update={
                        name: config.tier("worker").model_copy(update={"credential": "box"})
                        for name in keyed
                    }
                )
            },
        }
    )
    mock = OneModel([Script(kind="stream", content=pad("reply", 200))] * 3, summary_seconds=0.2)
    session, runner = await _start(tmp_path, mock, config, prompt_assembler=assembler(tmp_path))
    for i in (1, 2, 3):
        await session.add_user_message(pad(f"turn{i}", 800))
        await wait_for_turn(session, i)
        await _until(lambda: not mock.running, "the summary")
        await asyncio.sleep(0.05)
        await _until(lambda: not mock.running, "the summary")
    assert "summary" in mock.order
    assert bool(mock.beside) is not waits
    await runner.cancel()


async def test_a_key_that_moved_takes_the_summaries_with_it(tmp_path: Path) -> None:
    """A preset switch brings the key's new host: that server is asked and judged."""

    def keyed(host: str) -> ModelConfig:
        config = one_model_config()
        worker = config.tier("worker").model_copy(update={"credential": "box"})
        preset = config.presets["test"].model_copy(update={"worker": worker})
        credentials = {"box": CredentialConfig(name="Box", base_url=f"http://{host}:8000/v1")}
        return config.model_copy(update={"credentials": credentials, "presets": {"test": preset}})

    session = Session(str(tmp_path / "ws"))
    asked: list[str] = []

    async def client_for(tier: TierConfig) -> MockProvider:
        asked.append(tier.base_url)
        return MockProvider(default=Script(kind="stream", content=GOOD))

    config = keyed("box-a")
    helper = attach_summarizer(
        session, config, client_for, CostTracker(config), lambda: _access(tmp_path)
    )
    brain = one_model(base_url="http://box-a:8000/v1")
    assert not helper.prefetch(second_question(), brain, COUNTER, None)
    session.config = keyed("box-b")
    helper.rebind(session.config.compaction, session.config.tier("worker"))
    assert helper.prefetch(second_question(), brain, COUNTER, None)
    await _until(lambda: asked, "the summary")
    assert asked == ["http://box-b:8000/v1"]
    helper.close()


async def test_a_worker_of_its_own_still_writes_while_the_turn_runs(tmp_path: Path) -> None:
    """Nothing is held back when the summary slows no answer."""
    mock = MockProvider(
        scripts={"test-worker": Script(kind="stream", content=GOOD)},
        default=Script(kind="stream", content=pad("reply", 200), chunk_delay=0.01),
    )
    session, runner = await _start(
        tmp_path, mock, model_config(), prompt_assembler=assembler(tmp_path)
    )
    for i in (1, 2):
        await session.add_user_message(pad(f"turn{i}", 800))
        await wait_for_turn(session, i)
        if i == 2:
            # Already asked for when the turn ends, not after it.
            assert "test-worker" in [c.model for c in mock.calls]
    await runner.cancel()
