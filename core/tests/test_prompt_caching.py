"""Claude models get prompt caching by themselves (TD-5526).

A chat sends all of itself again at every step. Most servers keep what they
have read and bill it at a fraction the next time; Claude models do so only
when the request asks. The app never asked, and with a key from Anthropic
itself there was no way to: their Chat Completions endpoint has no caching.

The stand-ins here keep a prompt only when asked to, one shaped like
OpenRouter and one like Anthropic's own server.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

from tests.standin_server import (
    Call,
    Events,
    PromptCache,
    Reply,
    StandIn,
    chat_reply,
    messages_reply,
    text_block,
    tool_block,
)
from tests.test_cap_enforcement import make_echo_session
from tests.test_delegate import _bind_runtime, _parent_dispatcher, _workspace
from tests.test_dispatch import make_classifier, start_loop, wait_for_turn
from tests.test_stop_check import _boundary, _deltas
from tstd.config import (
    ModelConfig,
    Preset,
    PromptCachingRule,
    ProviderRetryConfig,
    TierConfig,
    load_config,
)
from tstd.daemon import Daemon
from tstd.mock import MockProvider, Script
from tstd.model_cards import CardTarget, match
from tstd.model_setup import parse_model_list
from tstd.prompt_caching import as_asked, caching, find_rule
from tstd.protocol import CostUpdate, EndpointModel, EndpointModels
from tstd.provider import (
    ChatCompletionRequest,
    ChatMessage,
    ProviderClient,
    RetryConfig,
)
from tstd.router import TierRouter
from tstd.session import Session
from tstd.tools.delegate import run_worker_child

MARKER = {"type": "ephemeral"}
CHAT = PromptCachingRule(host="127.0.0.1", models=["claude-*"])
OWN_API = PromptCachingRule(
    host="127.0.0.1",
    models=["claude-*"],
    api="messages",
    cache_read_share=0.1,
    cache_write_share=1.25,
)
BOTH_HOSTS = pytest.mark.parametrize("rule", [CHAT, OWN_API], ids=["openrouter", "anthropic"])


def _answers(cache: PromptCache) -> Callable[[Call], Reply | Events]:
    """A server with both APIs whose model calls one tool, then answers."""

    def chat(call: Call) -> Reply | Events:
        read, kept, plain = cache.split(call.body)
        usage = {
            "prompt_tokens": read + kept + plain,
            "completion_tokens": 7,
            "prompt_tokens_details": {"cached_tokens": read, "cache_write_tokens": kept},
        }
        if any(message["role"] == "tool" for message in call.body["messages"]):
            return chat_reply(call, "The tool said hi.", usage)
        if not call.body.get("tools"):
            return chat_reply(call, "Plain answer.", usage)
        asked = {"index": 0, "id": "call_1", "function": {"name": "echo", "arguments": ARGUMENTS}}
        first = {"index": 0, "delta": {"tool_calls": [asked]}, "finish_reason": "tool_calls"}
        return Events(
            [{"id": "c", "choices": [first]}, {"id": "c", "choices": [], "usage": usage}, "[DONE]"]
        )

    def own(call: Call) -> Reply | Events:
        read, kept, plain = cache.split(call.body)
        usage = {
            "input_tokens": plain,
            "cache_read_input_tokens": read,
            "cache_creation_input_tokens": kept,
            "output_tokens": 7,
        }
        if '"tool_result"' in json.dumps(call.body["messages"]):
            return messages_reply(call, text_block("The tool said hi."), usage=usage)
        if not call.body.get("tools"):
            return messages_reply(call, text_block("Plain answer."), usage=usage)
        asked = tool_block("toolu_1", "echo", {"message": "hi"})
        return messages_reply(call, asked, stop_reason="tool_use", usage=usage)

    def answer(call: Call) -> Reply | Events:
        if call.path == "/v1/chat/completions":
            return chat(call)
        if call.path == "/v1/messages":
            return own(call)
        return Reply({"detail": "Not Found"}, 404)

    return answer


ARGUMENTS = '{"message": "hi"}'


def _tier(url: str, slug: str = "claude-new", **over: Any) -> TierConfig:
    fields: dict[str, Any] = {
        "slug": slug,
        "base_url": url,
        "input_price": 4.0,
        "output_price": 20.0,
        "cache_read_price": 0.4,
        "cache_write_price": 5.0,
        "context_window": 200_000,
        "max_output_tokens": 1_000,
    }
    return TierConfig(**{**fields, **over})


def _config(url: str, *rules: PromptCachingRule, **over: Any) -> ModelConfig:
    tier = _tier(url, **over)
    return ModelConfig(
        presets={"test": Preset(brain=tier, worker=tier, validator=tier)},
        active_preset="test",
        provider_retry=ProviderRetryConfig(max_retries=0),
        prompt_caching=list(rules),
    )


def _daemon(config: ModelConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Daemon:
    monkeypatch.setattr("tstd.daemon.cached_config", lambda: config)
    return Daemon(data_dir=tmp_path / "data")


async def _chat(app: Daemon, workspace: Path) -> Session:
    """One message that takes the model two steps."""
    session, dispatcher = make_echo_session(workspace, _boundary())
    dispatcher.classifier = make_classifier(str(workspace))
    brain = await app._client_for(app.config.tier("brain"))
    await start_loop(
        session, TierRouter(lead_turns=80), brain, app.config, dispatcher.registry, dispatcher
    )
    await session.add_user_message("say hi with the tool")
    done = await wait_for_turn(session, 1)
    assert not done.failed, done.error_code
    assert "The tool said hi." in _deltas(session)
    await brain.close()  # type: ignore[attr-defined]
    return session


# ── The row's own test ───────────────────────────────────────────────────


@BOTH_HOSTS
async def test_the_second_step_of_a_chat_reads_its_start_from_the_cache(
    rule: PromptCachingRule, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with StandIn(_answers(PromptCache())) as server:
        app = _daemon(_config(server.url, rule), tmp_path, monkeypatch)
        session = await _chat(app, tmp_path)
        first, second = server.calls
        assert {first.path, second.path} == {"/v1/messages" if rule.api else "/v1/chat/completions"}
        assert first.body["cache_control"] == second.body["cache_control"] == MARKER

        # All of the first step comes back at the cache price; what is new
        # since then is kept for the third.
        start = _size(first)
        rest = _size(second) - start
        assert rest > 0
        costs = [e for e in session.event_log.all_events if isinstance(e, CostUpdate)]
        paid = start * 5.0 + (start * 0.4 + rest * 5.0) + 2 * 7 * 20.0
        # The meter rounds each call to a millionth of a dollar.
        assert costs[-1].session_cost == pytest.approx(paid / 1e6, abs=1.1e-6)


def _size(call: Call) -> int:
    return sum(PromptCache().split(call.body))


# ── When it is asked for ─────────────────────────────────────────────────


@BOTH_HOSTS
async def test_switched_off_a_chat_is_as_it_was(
    rule: PromptCachingRule, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with StandIn(_answers(PromptCache())) as server:
        config = _config(server.url, rule, prompt_cache=False)
        await _chat(_daemon(config, tmp_path, monkeypatch), tmp_path)
        assert [call.path for call in server.calls] == ["/v1/chat/completions"] * 2
        assert not any("cache_control" in call.body for call in server.calls)


async def test_a_model_no_rule_names_is_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with StandIn(_answers(PromptCache())) as server:
        config = _config(server.url, OWN_API, slug="other-model")
        await _chat(_daemon(config, tmp_path, monkeypatch), tmp_path)
        assert [call.path for call in server.calls] == ["/v1/chat/completions"] * 2
        assert not any("cache_control" in call.body for call in server.calls)


@BOTH_HOSTS
async def test_a_call_nothing_follows_does_not_pay_for_storing(
    rule: PromptCachingRule, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Setup's test is one; it does go to the API the chat will use."""
    async with StandIn(_answers(PromptCache())) as server:
        app = _daemon(_config(server.url, rule), tmp_path, monkeypatch)
        assert (await app._test_model(None)).ok
        assert await app._provider_probe() is None
        asked = [call for call in server.calls if call.method == "POST"]
        assert {call.path for call in asked} == {
            "/v1/messages" if rule.api else "/v1/chat/completions"
        }
        assert not any("cache_control" in call.body for call in asked)


@BOTH_HOSTS
async def test_a_marker_of_the_persons_own_wins(rule: PromptCachingRule) -> None:
    longer = {"type": "ephemeral", "ttl": "1h"}
    async with StandIn(_answers(PromptCache())) as server:
        client = ProviderClient(server.url, None, retry_config=RetryConfig(max_retries=0))
        client.api = rule.api
        await client.chat_completion(
            ChatCompletionRequest(
                model="claude-new",
                messages=[ChatMessage(role="user", content="hi")],
                extra_body={"cache_control": longer},
                cache_prompt=True,
            )
        )
        assert server.calls[0].body["cache_control"] == longer


@pytest.mark.parametrize("on", [True, False])
async def test_a_helpers_steps_ask_too(tmp_path: Path, on: bool) -> None:
    workspace = _workspace(tmp_path)
    parent = Session(str(workspace))
    mock = MockProvider(default=Script(kind="text", content="done"))
    runtime = _bind_runtime(parent, _parent_dispatcher(workspace), mock)
    worker = runtime.config.tier("worker")
    worker.prompt_cache = on
    host = urlsplit(worker.base_url).hostname or ""
    runtime.config.prompt_caching = [PromptCachingRule(host=host, models=["test-*"])]
    await run_worker_child(parent=parent, task="look around")
    assert [call.cache_prompt for call in mock.calls] == [on]


async def test_two_roles_on_one_server_can_differ(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with StandIn(_answers(PromptCache())) as server:
        app = _daemon(_config(server.url, OWN_API), tmp_path, monkeypatch)
        on = await app._client_for(_tier(server.url))
        off = await app._client_for(_tier(server.url, prompt_cache=False))
        assert on is not off
        assert await app._client_for(_tier(server.url)) is on


# ── The rules ────────────────────────────────────────────────────────────


@pytest.mark.shipped_config
@pytest.mark.parametrize(
    ("url", "slug", "asked", "api"),
    [
        ("https://openrouter.ai/api/v1", "anthropic/claude-opus-5.6", True, None),
        ("https://openrouter.ai/api/v1", "~anthropic/claude-opus-latest", True, None),
        ("https://openrouter.ai/api/v1", "openai/gpt-5.5", None, None),
        ("https://api.anthropic.com/v1", "claude-opus-5-6", True, "messages"),
        ("https://api.anthropic.com/v1/", "claude-haiku-4-5", True, "messages"),
        ("https://gateway.example/v1", "claude-opus-5-6", None, None),
        ("https://api.anthropic.com.example/v1", "claude-opus-5-6", None, None),
    ],
)
def test_the_shipped_rules(
    tmp_path: Path, url: str, slug: str, asked: bool | None, api: str | None
) -> None:
    config = load_config(tmp_path / "config.yaml")
    tier = _tier(url, slug)
    assert caching(config, tier) is asked
    assert as_asked(config, tier).api == api


@pytest.mark.shipped_config
@pytest.mark.parametrize(
    ("slug", "share"),
    [
        ("claude-fable-5-2", 0.025),
        ("claude-mythos-5-1", 0.025),
        ("claude-fable-5", 0.1),
        ("claude-opus-5-6", 0.05),
        ("claude-sonnet-5-5", 0.05),
        ("claude-opus-5", 0.1),
        ("claude-haiku-5-5", 0.1),
    ],
)
def test_the_shipped_shares(tmp_path: Path, slug: str, share: float) -> None:
    config = load_config(tmp_path / "config.yaml")
    rule = find_rule(config, "https://api.anthropic.com/v1", slug)
    assert rule is not None
    assert (rule.cache_read_share, rule.cache_write_share) == (share, 1.25)


def test_an_api_the_entry_names_itself_wins() -> None:
    config = _config("http://127.0.0.1:1/v1", OWN_API)
    pinned = _tier("http://127.0.0.1:1/v1", api="chat")
    assert as_asked(config, pinned).api == "chat"
    # The marker would mean nothing there, so there is nothing to switch.
    assert caching(config, pinned) is None


def test_an_empty_list_turns_it_off_for_all(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_text("presets: {}\nprompt_caching:\n", encoding="utf-8")
    assert load_config(path).prompt_caching == []


# ── Prices ───────────────────────────────────────────────────────────────


def test_a_model_list_gives_both_cache_prices() -> None:
    pricing = {
        "prompt": "0.000004",
        "completion": "0.00002",
        "input_cache_read": "0.0000002",
        "input_cache_write": "0.000005",
    }
    rows = parse_model_list({"data": [{"id": "anthropic/claude-new", "pricing": pricing}]})
    assert rows is not None
    assert (rows[0].cache_read_price, rows[0].cache_write_price) == (0.2, 5.0)


def _refreshed(tier: TierConfig, row: EndpointModel, rule: PromptCachingRule) -> dict[str, Any]:
    listing = EndpointModels(base_url=tier.base_url, models=[row])
    return match(CardTarget("test", "brain", None, tier), tier.base_url, listing, rule).values


def test_refresh_takes_the_hosts_prices_over_the_rules() -> None:
    row = EndpointModel(id="claude-new", input_price=4.0, cache_read_price=0.2)
    tier = _tier("https://host.example/v1", cache_read_price=4.0, cache_write_price=None)
    found = _refreshed(tier, row, OWN_API)
    assert found["cache_read_price"] == 0.2
    assert found["cache_write_price"] == 5.0


@pytest.mark.parametrize("unset", [0.0, 4.0], ids=["zero", "the input price"])
def test_refresh_fills_in_what_nobody_set(unset: float) -> None:
    row = EndpointModel(id="claude-new")
    tier = _tier("https://host.example/v1", cache_read_price=unset, cache_write_price=None)
    found = _refreshed(tier, row, OWN_API)
    assert (found["cache_read_price"], found["cache_write_price"]) == (0.4, 5.0)


def test_refresh_leaves_a_persons_own_numbers() -> None:
    tier = _tier("https://host.example/v1", cache_read_price=0.3, cache_write_price=0.0)
    found = _refreshed(tier, EndpointModel(id="claude-new"), OWN_API)
    assert "cache_read_price" not in found
    assert "cache_write_price" not in found


# ── Add a model, and the switch ──────────────────────────────────────────


RULE_LINES = """
prompt_caching:
  - host: 127.0.0.1
    models: [claude-*]
    api: messages
    cache_read_share: 0.1
    cache_write_share: 1.25
"""


@pytest.fixture
def app(tmp_path: Path) -> Daemon:
    (tmp_path / "config.yaml").write_text(f"presets: {{}}\n{RULE_LINES}", encoding="utf-8")
    return Daemon(data_dir=tmp_path)


async def _send(app: Daemon, kind: str, **fields: Any) -> dict[str, Any]:
    reply = await app._handle_message(json.dumps({"type": kind, **fields}), None)
    assert reply is not None
    answer: dict[str, Any] = json.loads(reply)
    return answer


async def test_a_model_added_in_setup_asks_for_caching(app: Daemon) -> None:
    """Nothing to switch on, and the meter knows what a cached token costs."""
    async with StandIn(_answers(PromptCache())) as server:
        added = {"label": "Claude", "base_url": server.url, "slug": "claude-new"}
        state = await _send(app, "add_model", **added, input_price=4.0, output_price=20.0)
        brain = app.config.tier("brain")
        assert (brain.cache_read_price, brain.cache_write_price) == (0.4, 5.0)
        card = state["tier_cards"]["brain"]
        assert (card["prompt_cache"], card["cache_write_price"]) == (True, 5.0)
        assert as_asked(app.config, brain).api == "messages"


async def test_the_servers_own_cache_prices_are_kept(app: Daemon) -> None:
    listed = {"input_price": 4.0, "cache_read_price": 0.2, "cache_write_price": 4.5}
    added = {"label": "Claude", "base_url": "http://127.0.0.1:1/v1", "slug": "claude-new"}
    await _send(app, "add_model", **added, **listed)
    brain = app.config.tier("brain")
    assert (brain.cache_read_price, brain.cache_write_price) == (0.2, 4.5)


async def test_the_switch(app: Daemon) -> None:
    added = {"label": "Claude", "base_url": "http://127.0.0.1:1/v1", "slug": "claude-new"}
    await _send(app, "add_model", **added)
    name = app.config.active_preset
    state = await _send(app, "set_prompt_cache", preset=name, tier="worker", on=False)
    assert {tier: card["prompt_cache"] for tier, card in state["tier_cards"].items()} == {
        "brain": True,
        "worker": False,
        "validator": True,
    }
    assert load_config(app.config_path).presets[name].tier_map()["worker"].prompt_cache is False
    state = await _send(app, "set_prompt_cache", preset=name, tier="worker", on=True)
    assert state["tier_cards"]["worker"]["prompt_cache"] is True

    refused = await _send(app, "set_prompt_cache", preset="nope", tier="worker", on=True)
    assert refused["code"] == "bad_request"


async def test_a_model_that_needs_no_marker_has_no_switch(app: Daemon) -> None:
    added = {"label": "Other", "base_url": "http://127.0.0.1:1/v1", "slug": "other"}
    state = await _send(app, "add_model", **added)
    assert state["tier_cards"]["brain"]["prompt_cache"] is None
