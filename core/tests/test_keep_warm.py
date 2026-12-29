"""The provider's memory of a chat is kept awake while its turn waits (TD-5596).

The provider here remembers a request for five minutes after it was last read, as those
that were measured do, and the clock is moved by hand.
"""

from __future__ import annotations

import asyncio
import heapq
import json
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.standin_server import Call, Events, Reply, StandIn, chat_reply
from tests.test_dispatch import make_config, start_loop, wait_for_turn
from tests.test_shell_tools import make_shell_dispatcher
from tstd import keep_warm
from tstd.config import (
    KeepPromptWarmRule,
    ModelConfig,
    TierConfig,
    default_config_yaml,
    load_config,
)
from tstd.cost import CallRecord, CostTracker
from tstd.keep_warm import KeepWarm, keep_rule, kept_warm
from tstd.last_request import FullReads
from tstd.mock import MockProvider, Script
from tstd.policy import ApprovalOutcome
from tstd.protocol import CostUpdate, UserTurn
from tstd.provider import (
    SERVER_BUSY,
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatMessage,
    ProviderClient,
    ProviderError,
    RetryConfig,
    StreamChunk,
    Usage,
)
from tstd.router import TierRouter
from tstd.session import Session, SessionRunner
from tstd.tools.dispatch import ToolDispatcher
from tstd.tools.registry import Tool

HOST = "mock.local"
RULE = KeepPromptWarmRule(host=HOST, models=["test-brain"])
#: How long the provider here remembers, in seconds.
MEMORY = 300


class Clock:
    """Time that only passes when a test says so."""

    def __init__(self) -> None:
        self.now = 1_800_000_000.0
        self._waits: list[tuple[float, int, asyncio.Future[None]]] = []
        self._next = 0

    def time(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self._next += 1
        done: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        heapq.heappush(self._waits, (self.now + seconds, self._next, done))
        await done

    async def on(self, seconds: float) -> None:
        """Let *seconds* pass, and everybody do what falls due meanwhile."""
        until = self.now + seconds
        await _settle()
        while self._waits and self._waits[0][0] <= until:
            due, _, done = heapq.heappop(self._waits)
            self.now = max(self.now, due)
            if not done.done():
                done.set_result(None)
                await _settle()
        self.now = until

    def leap(self, seconds: float) -> None:
        """The computer slept: the clock went on, and nobody's waiting did."""
        self.now += seconds
        self._waits = [(due + seconds, n, done) for due, n, done in self._waits]


async def _settle() -> None:
    for _ in range(12):
        await asyncio.sleep(0.001)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    made = Clock()
    monkeypatch.setattr(keep_warm, "_now", made.time)
    monkeypatch.setattr(keep_warm, "_sleep", made.sleep)
    return made


@pytest.fixture(autouse=True)
def _nothing_off() -> Iterator[None]:
    keep_warm._OFF.clear()
    yield
    keep_warm._OFF.clear()


class Remembering(MockProvider):
    """Remembers what it read last for five minutes, and says how much of a request
    that was. *small* answers the calls that ask for one word, when it is given."""

    def __init__(self, clock: Clock, replies: list[Script]) -> None:
        super().__init__(sequences={"test-brain": replies})
        self._clock = clock
        self._read: list[str] = []
        self._at = 0.0
        self.small: Callable[[], ChatCompletionResponse | ProviderError] | None = None
        self.renews = True

    def _usage(self, request: ChatCompletionRequest, out: int, *, small: bool = False) -> Usage:
        parts = [
            json.dumps(tool.function.parameters) for tool in request.tools or () if tool.function
        ]
        parts += [f"{m.role} {m.content}" for m in request.sent_messages()]
        same = 0
        if self._clock.now - self._at <= MEMORY:
            for old, new in zip(self._read, parts, strict=False):
                if old != new:
                    break
                same += len(new)
        if self.renews or not small:
            self._read, self._at = parts, self._clock.now
        # Tokens: a character each, so that the sums are easy to follow.
        return Usage(
            prompt_tokens=sum(map(len, parts)), completion_tokens=out, cached_prompt_tokens=same
        )

    async def chat_completion(
        self, request: ChatCompletionRequest
    ) -> ChatCompletionResponse | ProviderError:
        assert request.max_tokens == 1  # nothing else asks without a stream here
        self.calls.append(request)
        usage = self._usage(request, 4, small=True)
        if self.small is not None:
            return self.small()
        return _answer(usage)

    async def chat_completion_stream(
        self, request: ChatCompletionRequest
    ) -> AsyncIterator[StreamChunk | ProviderError]:
        usage = self._usage(request, 20)
        async for chunk in super().chat_completion_stream(request):
            if isinstance(chunk, StreamChunk) and chunk.usage is not None:
                chunk = replace(chunk, usage=usage)
            yield chunk

    def small_calls(self) -> list[ChatCompletionRequest]:
        return [call for call in self.calls if call.max_tokens == 1]


def _answer(usage: Usage) -> ChatCompletionResponse:
    message = ChatMessage(role="assistant", content="The")
    return ChatCompletionResponse(
        id="x", model="test-brain", message=message, finish_reason="length", usage=usage
    )


def _config(rule: KeepPromptWarmRule | None = RULE, **brain: Any) -> ModelConfig:
    """As the kind of model it was measured with: a remembered token costs a 50th."""
    config = make_config()
    prices = {"input_price": 0.3, "output_price": 1.2, "cache_read_price": 0.006}
    tier = config.tier("brain").model_copy(update=prices | brain)
    preset = config.presets["test"].model_copy(update={"brain": tier})
    return config.model_copy(
        update={"presets": {"test": preset}, "keep_prompt_warm": [rule] if rule else []}
    )


class Chat:
    """A running chat whose one tool, ``build``, takes as long as the test says."""

    def __init__(
        self,
        provider: Remembering,
        session: Session,
        runner: SessionRunner,
        dispatcher: ToolDispatcher,
    ) -> None:
        self.provider, self.session, self._runner = provider, session, runner
        self.dispatcher = dispatcher
        self.done = asyncio.Event()

    @property
    def tracker(self) -> CostTracker:
        assert self.session.cost_tracker is not None
        return self.session.cost_tracker

    def kept(self) -> list[CallRecord]:
        return [call for call in self.tracker.calls if call.source == keep_warm.SOURCE]

    async def ends(self, turn: int = 1) -> None:
        self.done.set()
        await wait_for_turn(self.session, turn, 10.0)

    async def close(self) -> None:
        await self._runner.cancel()


CALL = Script(kind="tool_call", tool_name="build", tool_arguments="{}", prompt_tokens=1)


async def _chat(
    root: Path, clock: Clock, config: ModelConfig, replies: list[Script] | None = None
) -> Chat:
    session = Session(str(root))
    dispatcher = make_shell_dispatcher(root)
    dispatcher.registry.register(
        Tool(name="build", description="Builds.", parameters={"type": "object", "properties": {}})
    )
    texts = replies or [CALL, Script(kind="text", content="Built.", prompt_tokens=1)]
    provider = Remembering(clock, texts)
    runner = await start_loop(
        session, TierRouter(lead_turns=80), provider, config, dispatcher.registry, dispatcher
    )
    chat = Chat(provider, session, runner, dispatcher)

    async def build(**_said: object) -> str:
        await chat.done.wait()
        return "ok"

    dispatcher.register_handler("build", build)
    await session.add_user_message("Build it. " + "The plan. " * 2_000)
    await asyncio.wait_for(_asked(provider, 1), 5.0)
    await _settle()
    return chat


async def _asked(provider: MockProvider, calls: int) -> None:
    while len(provider.calls) < calls:  # noqa: ASYNC110 - the provider tells nobody
        await asyncio.sleep(0.005)


def _reasons(chat: Chat) -> list[str]:
    assert chat.tracker.full_reads is not None
    return [line.reason for line in chat.tracker.full_reads.lines()]


# ── In a chat ───────────────────────────────────────────────────────────


async def test_a_command_of_twelve_minutes(tmp_path: Path, clock: Clock) -> None:
    chat = await _chat(tmp_path, clock, _config())
    try:
        await clock.on(720)
        first, *small = chat.provider.calls
        assert len(small) == 3  # after four, eight and twelve minutes
        for call in small:
            assert (call.max_tokens, call.stream) == (1, False)
            assert call.one_try and call.aside
            assert call.messages == first.messages and call.tools == first.tools
            assert (call.extra_body, call.cache_prompt) == (first.extra_body, first.cache_prompt)
        await chat.ends()
        last = chat.tracker.calls[-1]
        assert last.source == "" and (last.cached_prompt_tokens or 0) > 0.9 * last.prompt_tokens
        # What it took is in the chat's sum and on its meter, but not in the turn's.
        kept = chat.kept()
        assert len(kept) == 3 and all(call.cost > 0 for call in kept)
        own = [call for call in chat.tracker.calls if not call.source]
        assert chat.tracker.turn_cost() == pytest.approx(sum(c.cost for c in own), abs=1e-6)
        spent = sum(call.cost for call in [*own, *kept])
        assert chat.tracker.session_cost() == pytest.approx(spent, abs=1e-6)
        assert sum(call.cost for call in kept) < first_cost(chat) / 5
        # And the chat has nothing of the answers: one question, one call, its result, a reply.
        roles = [m.role for m in chat.session.conversation]
        assert roles == ["system", "user", "assistant", "tool", "assistant"]
        events = chat.session.event_log.all_events
        assert sum(isinstance(e, UserTurn) for e in events) == 1
        assert sum(isinstance(e, CostUpdate) for e in events) >= 5
    finally:
        await chat.close()


def first_cost(chat: Chat) -> float:
    return chat.tracker.calls[0].cost


async def test_without_a_rule_it_is_read_again(tmp_path: Path, clock: Clock) -> None:
    chat = await _chat(tmp_path, clock, _config(None))
    try:
        await clock.on(720)
        await chat.ends()
        assert chat.provider.small_calls() == []
        assert chat.tracker.calls[-1].cached_prompt_tokens == 0
    finally:
        await chat.close()


async def test_an_approval_after_twenty_minutes(tmp_path: Path, clock: Clock) -> None:
    config = _config()
    chat = await _chat(tmp_path, clock, config, [Script(kind="text", content="Yes?")])
    try:
        await wait_for_turn(chat.session, 1, 10.0)
        said = asyncio.Event()

        async def ask(*_args: object) -> ApprovalOutcome:
            await said.wait()
            return ApprovalOutcome(True)

        chat.dispatcher.approval_handler = ask
        chat.done.set()  # the command itself takes no time
        chat.provider._sequences["test-brain"] += [CALL, Script(kind="text", content="Done.")]
        await chat.session.add_user_message("Then build it.")
        await asyncio.wait_for(_asked(chat.provider, 2), 5.0)
        await _settle()
        await clock.on(20 * 60)
        assert len(chat.provider.small_calls()) == 5
        said.set()
        await wait_for_turn(chat.session, 2, 10.0)
        last = chat.tracker.calls[-1]
        assert (last.cached_prompt_tokens or 0) > 0.9 * last.prompt_tokens
    finally:
        await chat.close()


async def test_stop_ends_it(tmp_path: Path, clock: Clock) -> None:
    chat = await _chat(tmp_path, clock, _config())
    try:
        await clock.on(250)
        assert len(chat.provider.small_calls()) == 1
        await chat.session.stop_turn()
        await clock.on(3_600)  # the command takes its time to end
        assert len(chat.provider.small_calls()) == 1
        await chat.ends()
        assert len(chat.provider.calls) == 2
    finally:
        await chat.close()


async def test_a_call_under_way_does_not_hold_the_turn_up(tmp_path: Path, clock: Clock) -> None:
    chat = await _chat(tmp_path, clock, _config())
    hangs = asyncio.Event()

    async def never(request: ChatCompletionRequest) -> ProviderError:
        chat.provider.calls.append(request)
        await hangs.wait()
        raise AssertionError("it was to be given up")

    chat.provider.chat_completion = never  # type: ignore[method-assign]
    try:
        await clock.on(250)
        assert len(chat.provider.small_calls()) == 1
        await chat.ends()
        assert chat.kept() == []
        assert (chat.provider.calls[0].model, "test-brain") not in keep_warm._OFF
    finally:
        await chat.close()


async def test_while_the_turn_waits_for_its_workers(
    tmp_path: Path, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The model said its last word and a worker in the background is not done."""
    ready = asyncio.Event()
    waiting = [True]
    monkeypatch.setattr("tstd.loop.owes_the_turn", lambda _session: waiting and waiting.pop())

    async def workers(_session: Session) -> None:
        await ready.wait()

    monkeypatch.setattr("tstd.loop.wait_for_workers", workers)
    chat = await _chat(tmp_path, clock, _config(), [Script(kind="text", content="Soon.")])
    try:
        await clock.on(500)
        assert len(chat.provider.small_calls()) == 2
        ready.set()
        await wait_for_turn(chat.session, 1, 10.0)
    finally:
        await chat.close()


# ── When it ends ────────────────────────────────────────────────────────


class Pause:
    """One wait of a turn, without the turn."""

    def __init__(self, root: Path, clock: Clock, config: ModelConfig | None = None) -> None:
        self.session = Session(str(root))
        self.config = config or _config()
        self.tracker = CostTracker(self.config)
        self.tracker.full_reads = FullReads()
        self.keeper = KeepWarm(self.session, self.tracker, self.config)
        self.tracker.keep_warm = self.keeper
        self.session.cost_tracker = self.tracker
        self.provider = Remembering(clock, [])
        self.clock = clock

    def answered(self, *, took: float = 2.0, tokens: int = 20_000) -> None:
        chat = [ChatMessage(role="user", content="x" * tokens)]
        request = ChatCompletionRequest(model="test-brain", messages=chat, max_tokens=1_000)
        usage = self.provider._usage(request, 20)
        self.keeper.answered(
            self.provider, request, usage, "brain", self.config.tier("brain"), took=took
        )

    async def waits(self, seconds: float) -> int:
        """How many small calls a wait of so many seconds makes."""
        before = len(self.provider.calls)
        async with kept_warm(self.session):
            await self.clock.on(seconds)
        return len(self.provider.calls) - before


async def test_it_ends_when_it_costs_as_much_as_reading_once(tmp_path: Path, clock: Clock) -> None:
    pause = Pause(tmp_path, clock)
    pause.answered()
    calls = await pause.waits(24 * 3_600)
    tier = pause.config.tier("brain")
    more = 20_000 * (tier.input_price - tier.cache_read_price) / 1_000_000
    spent = sum(call.cost for call in pause.tracker.calls)
    assert spent < more and spent + pause.tracker.calls[-1].cost >= more
    assert calls == len(pause.tracker.calls) == 47
    # The next pause of the chat starts anew.
    pause.answered()
    assert await pause.waits(250) == 1


async def test_a_refusal_ends_it_until_the_app_starts_again(tmp_path: Path, clock: Clock) -> None:
    pause = Pause(tmp_path, clock)
    pause.provider.small = lambda: ProviderError(
        code="bad_request", message="max_tokens must be at least 16", status_code=400
    )
    pause.answered()
    assert await pause.waits(3_600) == 1
    pause.provider.small = None
    pause.answered()
    assert await pause.waits(3_600) == 0
    keep_warm._OFF.clear()  # as a new start does
    pause.answered()
    assert await pause.waits(250) == 1


@pytest.mark.parametrize(
    "usage",
    [
        Usage(prompt_tokens=20_000, completion_tokens=900, cached_prompt_tokens=20_000),
        Usage(prompt_tokens=20_000, completion_tokens=1, cached_prompt_tokens=0),
        Usage(prompt_tokens=20_000, completion_tokens=1, cached_prompt_tokens=400),
        Usage(prompt_tokens=20_000, completion_tokens=1),
        None,
    ],
    ids=["long answer", "nothing known", "only the start", "says nothing of it", "says nothing"],
)
async def test_what_shows_that_it_does_not_work_there(
    tmp_path: Path, clock: Clock, usage: Usage | None
) -> None:
    pause = Pause(tmp_path, clock)
    answer = replace(_answer(Usage()), usage=usage)
    pause.provider.small = lambda: answer
    pause.answered()
    assert await pause.waits(3_600) == 1
    # What was paid is counted all the same.
    assert len(pause.tracker.calls) == (usage is not None)
    pause.answered()
    assert await pause.waits(3_600) == 0


async def test_a_provider_that_does_not_renew_its_memory(tmp_path: Path, clock: Clock) -> None:
    pause = Pause(tmp_path, clock)
    pause.provider.renews = False
    pause.answered()
    assert await pause.waits(3_600) == 2  # the first still found it, the second did not
    pause.answered()
    assert await pause.waits(3_600) == 0


async def test_a_failure_that_passes_ends_only_this_pause(tmp_path: Path, clock: Clock) -> None:
    pause = Pause(tmp_path, clock)
    for status, code in ((429, "rate_limited"), (502, "server_error"), (0, "timeout")):
        failed = ProviderError(code=code, message="Later.", status_code=status, retryable=True)
        pause.provider.small = lambda failed=failed: failed
        pause.answered()
        assert await pause.waits(3_600) == 1, code
    pause.provider.small = None
    pause.answered()
    assert await pause.waits(250) == 1


async def test_a_full_server_is_looked_at_again(tmp_path: Path, clock: Clock) -> None:
    busy = ProviderError(code=SERVER_BUSY, message="", retryable=True)
    pause = Pause(tmp_path, clock)
    pause.provider.small = lambda: busy
    pause.answered()
    async with kept_warm(pause.session):
        await clock.on(260)
        assert pause.tracker.calls == []
        pause.provider.small = None
        await clock.on(10)
        assert len(pause.tracker.calls) == 1
    # Never free in time: this pause is over, and nothing is held against the server.
    pause.provider.small = lambda: busy
    pause.answered()
    asked = await pause.waits(600)
    assert 5 < asked < 20
    pause.provider.small = None
    pause.answered()
    assert await pause.waits(250) == 1


async def test_after_the_computer_slept(tmp_path: Path, clock: Clock) -> None:
    pause = Pause(tmp_path, clock)
    pause.answered()
    async with kept_warm(pause.session):
        await clock.on(100)
        clock.leap(8 * 3_600)
        await clock.on(3_600)
    assert pause.provider.calls == []
    pause.answered()
    assert await pause.waits(250) == 1


async def test_a_miss_that_shows_nothing_about_the_server(tmp_path: Path, clock: Clock) -> None:
    """The reply took so long that the memory was gone by its end, or the server's slots
    were free too late: the next pause tries again."""
    pause = Pause(tmp_path, clock)
    pause.answered(took=400)
    pause.provider._read = []
    assert await pause.waits(3_600) == 1
    busy = ProviderError(code=SERVER_BUSY, message="", retryable=True)
    pause.provider.small = lambda: busy
    pause.answered()
    async with kept_warm(pause.session):
        await clock.on(292)
        pause.provider.small, pause.provider._read = None, []
        await clock.on(3_600)
    assert len(pause.tracker.calls) == 2
    assert not keep_warm._OFF
    pause.answered()
    assert await pause.waits(3_600) > 10


async def test_not_over_the_spend_cap(tmp_path: Path, clock: Clock) -> None:
    pause = Pause(tmp_path, clock)
    tier = pause.config.tier("brain")
    pause.tracker.record("brain", Usage(prompt_tokens=1_000_000), tier)
    caps = pause.session.boundary_config.caps
    pause.session.boundary_config.caps = caps.model_copy(update={"spend_usd": 0.3})
    pause.answered()
    assert await pause.waits(3_600) == 0
    pause.session.boundary_config.caps = caps.model_copy(update={"spend_usd": 0.3001})
    pause.answered()
    assert await pause.waits(3_600) == 1  # it brought the chat to its cap


async def test_a_pause_that_was_kept_is_no_pause(tmp_path: Path, clock: Clock) -> None:
    """Should the provider read the chat again all the same, the wait was not why."""
    pause = Pause(tmp_path, clock)
    pause.answered()
    reads = pause.tracker.full_reads
    assert reads is not None
    chat = [ChatMessage(role="user", content="x" * 20_000)] * 2
    server, start = pause.config.tier("brain").base_url, clock.now
    sent = {"tools": None, "level": None, "price": 1e-6}
    first = Usage(prompt_tokens=40_000, cached_prompt_tokens=0)
    reads.note(server, "test-brain", chat, usage=first, asked=start, ended=start, **sent)  # type: ignore[arg-type]
    assert await pause.waits(600) == 2
    reads.note(server, "test-brain", chat, usage=first, asked=clock.now, ended=clock.now, **sent)  # type: ignore[arg-type]
    assert [line.reason for line in reads.lines()] == ["forgotten"]


# ── Which models ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("rule", "brain", "kept"),
    [
        (RULE, {}, True),
        (RULE, {"slug": "maker/test-brain"}, True),
        (RULE, {"slug": "test-other"}, False),
        (RULE, {"base_url": "http://other.local/v1"}, False),
        (RULE, {"prompt_cache": False}, False),
        (RULE, {"cache_read_price": 0.0}, False),  # nobody said what a remembered one costs
        (RULE, {"cache_read_price": 0.3}, False),  # the same as a new one
        (None, {}, False),
    ],
)
async def test_only_where_it_saves(
    tmp_path: Path, clock: Clock, rule: KeepPromptWarmRule | None, brain: dict[str, Any], kept: bool
) -> None:
    pause = Pause(tmp_path, clock, _config(rule, **brain))
    pause.answered()
    assert await pause.waits(250) == kept


async def test_nothing_is_kept_of_a_call_that_failed(tmp_path: Path, clock: Clock) -> None:
    pause = Pause(tmp_path, clock)
    pause.answered()
    request = ChatCompletionRequest(model="test-brain", messages=[])
    pause.keeper.answered(
        pause.provider, request, None, "brain", pause.config.tier("brain"), took=1.0
    )
    assert await pause.waits(3_600) == 0


def test_the_shipped_list_holds_the_one_model_it_was_measured_with() -> None:
    shipped = yaml.safe_load(default_config_yaml())["keep_prompt_warm"]
    assert shipped == [{"host": "openrouter.ai", "models": ["kimi-k3.2-flash"], "seconds": 240}]


def test_an_older_file_gets_the_list_and_an_empty_one_turns_it_off(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text("presets: {}\n", encoding="utf-8")
    assert len(load_config(path).keep_prompt_warm) == 1
    for off in ("keep_prompt_warm:\n", "keep_prompt_warm: []\n"):
        path.write_text(f"presets: {{}}\n{off}", encoding="utf-8")
        assert load_config(path).keep_prompt_warm == []


def test_the_first_rule_that_fits_gives_the_seconds() -> None:
    config = _config()
    other = RULE.model_copy(update={"models": ["*"], "seconds": 60.0})
    config = config.model_copy(update={"keep_prompt_warm": [RULE, other]})

    def seconds(tier: TierConfig) -> float:
        rule = keep_rule(config, tier)
        assert rule is not None
        return rule.seconds

    assert (seconds(config.tier("brain")), seconds(config.tier("worker"))) == (240, 60)


# ── The call itself ─────────────────────────────────────────────────────


def _aside(**more: Any) -> ChatCompletionRequest:
    chat = [ChatMessage(role="user", content="Hi")]
    return ChatCompletionRequest(
        model="m", messages=chat, max_tokens=1, one_try=True, aside=True, **more
    )


async def test_a_refusal_of_the_small_answer_is_not_learned() -> None:
    """Learned, ``max_tokens`` would be left out of the chat's own calls as well."""

    def strict(call: Call) -> Reply | Events:
        if call.body.get("max_tokens") == 1:
            words = "Unsupported parameter: 'max_tokens' is not supported with this model."
            return Reply({"error": {"message": words, "param": "max_tokens"}}, 400)
        return chat_reply(call, "Hello.")

    async with StandIn(strict) as server:
        client = ProviderClient(server.url, None, retry_config=RetryConfig(max_retries=3))
        answer = await client.chat_completion(_aside())
        assert isinstance(answer, ProviderError) and answer.status_code == 400
        assert len(server.calls) == 1
        assert client.refused.left_out(server.url, "m") == []
        own = replace(_aside(), aside=False, one_try=False, max_tokens=500)
        assert isinstance(await client.chat_completion(own), ChatCompletionResponse)
        assert server.calls[-1].body["max_tokens"] == 500
        await client.close()


async def test_it_takes_no_place_in_the_line() -> None:
    async with StandIn(lambda call: chat_reply(call, "Hello.")) as server:
        client = ProviderClient(server.url, None)
        client.gate = asyncio.Semaphore(1)
        async with client.gate:
            answer = await client.chat_completion(_aside())
            assert isinstance(answer, ProviderError) and answer.code == SERVER_BUSY
            assert server.calls == []
        assert isinstance(await client.chat_completion(_aside()), ChatCompletionResponse)
        assert not client.gate.locked()
        await client.close()
    assert "aside" not in _aside().to_dict()
