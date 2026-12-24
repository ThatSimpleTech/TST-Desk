"""A setting the model server refuses by name is left out and remembered (TD-5516).

Current hosted models refuse settings older ones took: OpenAI's refuse
``max_tokens`` and ask for ``max_completion_tokens``, Claude 4.7 and later
refuse a temperature other than the default, and some take no
``reasoning_effort``. Every call the app makes has to get past that: the
setup test, a chat, and the calls the app makes for itself.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.standin_server import Call, Events, Reply, StandIn, chat_reply
from tests.test_cap_enforcement import make_echo_session
from tests.test_compaction_model import _access
from tests.test_dispatch import make_classifier, start_loop, wait_for_turn
from tests.test_offturn_stream import _verify
from tests.test_stop_check import _boundary, _checks, _deltas
from tstd.autonomy.supervisor import invoke_validator
from tstd.compaction_model import CompactionSummarizer
from tstd.config import (
    CompactionConfig,
    ModelConfig,
    Preset,
    ProviderRetryConfig,
    TierConfig,
)
from tstd.daemon import Daemon
from tstd.memory_distill import DistillTurn, distill_session
from tstd.provider import (
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatMessage,
    ProviderClient,
    ProviderError,
    RetryConfig,
    complete_streamed,
)
from tstd.provider_refresh import RefreshingProvider
from tstd.router import TierRouter
from tstd.session import Session
from tstd.tools.web_extract import extract_answer
from tstd.tools.web_page import FetchedPage

SUMMARY = (
    "## Goal\nShip the parser.\n## Decisions\nUse a hand-written lexer.\n"
    "## Files touched\nsrc/lex.py: created\n## Open items\nnone"
)
REMEMBER = json.dumps(
    {"changes": [{"action": "create", "path": "parser.md", "content": "It is hand-written.\n"}]}
)


def _refusal(message: str, param: str | None = None, code: str | None = None) -> Reply:
    error = {"message": message, "type": "invalid_request_error", "param": param, "code": code}
    return Reply({"error": error}, 400)


def _strict(body: dict[str, Any]) -> Reply | None:
    """What a server that takes none of the older settings says to *body*."""
    if "max_tokens" in body:
        return _refusal(
            "Unsupported parameter: 'max_tokens' is not supported with this model. "
            "Use 'max_completion_tokens' instead.",
            "max_tokens",
            "unsupported_parameter",
        )
    if "temperature" in body:
        return _refusal("`temperature` is deprecated for this model.")
    if "reasoning_effort" in body:
        return _refusal("Unrecognized request argument supplied: reasoning_effort")
    return None


def _strict_model(call: Call) -> Reply | Events:
    if call.method == "GET":  # the setup test also asks whether this is Ollama
        return Reply({"error": "Not Found"}, 404)
    refused = _strict(call.body)
    if refused is not None:
        return refused
    asked = json.dumps(call.body["messages"])
    if "Conversation to summarize" in asked:
        return chat_reply(call, SUMMARY)
    if "workspace memory files" in asked:
        return chat_reply(call, REMEMBER)
    if call.body["model"] == "test-validator":
        return chat_reply(call, "verdict: pass\nThe file is right.")
    if "Question: how tall" in asked:
        return chat_reply(call, "12 metres.")
    # The written goal check wants one word; the chat and the rest want prose.
    return chat_reply(call, "GREEN" if call.body["model"] == "worker" else "Here you are.")


def _config(url: str, **over: Any) -> ModelConfig:
    def tier(slug: str) -> TierConfig:
        return TierConfig(
            slug=slug,
            base_url=url,
            input_price=1.0,
            output_price=2.0,
            cache_read_price=0.5,
            context_window=100_000,
            max_output_tokens=1_000,
            reasoning_effort=True,
        )

    return ModelConfig(
        presets={
            "test": Preset(brain=tier("brain"), worker=tier("worker"), validator=tier("validator"))
        },
        active_preset="test",
        provider_retry=ProviderRetryConfig(max_retries=0),
        **over,
    )


@pytest.fixture
async def server() -> AsyncIterator[StandIn]:
    async with StandIn(_strict_model) as standin:
        yield standin


@pytest.fixture
async def daemon(
    server: StandIn, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Daemon]:
    config = _config(server.url)
    monkeypatch.setattr("tstd.daemon.cached_config", lambda: config)
    app = Daemon(data_dir=tmp_path / "data")
    yield app
    for client in app._clients.values():
        await client.close()


def _names(call: Call) -> set[str]:
    return set(call.body) - {"model", "messages", "stream", "stream_options"}


# ── Every caller gets its answer ─────────────────────────────────────────


async def test_the_setup_test_works(daemon: Daemon, server: StandIn) -> None:
    tested = await daemon._test_model(None)
    assert tested.ok, tested.detail
    assert tested.reply == "Here you are."
    asked = [call.body for call in server.calls if call.method == "POST"]
    assert asked[-1]["max_completion_tokens"] == asked[0]["max_tokens"]
    assert "max_tokens" not in asked[-1]


async def test_a_chat_with_a_written_goal_check_works(
    daemon: Daemon, server: StandIn, tmp_path: Path
) -> None:
    session, dispatcher = make_echo_session(tmp_path, _boundary("the answer is polite"))
    dispatcher.classifier = make_classifier(str(tmp_path))
    config = daemon.config
    brain = await daemon._client_for(config.tier("brain"))
    await start_loop(
        session, TierRouter(lead_turns=80), brain, config, dispatcher.registry, dispatcher
    )
    await session.add_user_message("hello")
    done = await wait_for_turn(session, 1)
    assert not done.failed, done.error_code
    assert "Here you are." in _deltas(session)
    (check,) = _checks(session)
    assert check.outcome == "passed"
    # The effort the chat asked for went out, was refused, and is not sent again.
    chat = [c for c in server.calls if c.body["model"] == "brain"]
    assert "reasoning_effort" in _names(chat[0])
    assert _names(chat[-1]) == {"max_completion_tokens", "tools", "tool_choice"}


async def test_a_summary_works(daemon: Daemon, tmp_path: Path) -> None:
    client = await daemon._client_for(daemon.config.tier("worker"))

    async def complete(request: ChatCompletionRequest) -> ChatCompletionResponse | ProviderError:
        return await complete_streamed(client, request)

    summarizer = CompactionSummarizer(
        CompactionConfig(summary="model"),
        daemon.config.tier("worker"),
        complete,
        lambda: _access(tmp_path),
    )
    written, failed = await summarizer._write(
        [ChatMessage(role="user", content="write a parser")], ""
    )
    assert written is not None and not failed
    assert "hand-written lexer" in written


async def _supervisor(daemon: Daemon, tmp_path: Path) -> str:
    session = Session(str(tmp_path))
    return await invoke_validator(
        "Is it on course?",
        config=daemon.config,
        client_for=daemon._client_for,
        tracker=None,
        session=session,
    )


async def _distill(daemon: Daemon, tmp_path: Path) -> str:
    client = await daemon._client_for(daemon.config.tier("worker"))
    turns = [DistillTurn("user", "Write the lexer by hand."), DistillTurn("assistant", "Done.")]
    proposal = await distill_session(tmp_path, turns, client, daemon.config)
    assert proposal is not None
    return proposal.changes[0].after or ""


async def _extract(daemon: Daemon, tmp_path: Path) -> str:
    session = SimpleNamespace(
        delegate_runtime=SimpleNamespace(provider_factory=daemon._client_for, config=daemon.config)
    )
    page = FetchedPage(url="https://example.com/", text="The tower is 12 metres tall.")
    return await extract_answer(session, page, "how tall", 0)


@pytest.mark.parametrize(
    ("run", "want"),
    [
        (_supervisor, "Here you are."),
        (_distill, "It is hand-written."),
        (_extract, "12 metres."),
    ],
)
async def test_the_other_calls_of_its_own_work(
    daemon: Daemon,
    tmp_path: Path,
    run: Callable[[Daemon, Path], Awaitable[str]],
    want: str,
) -> None:
    assert want in await run(daemon, tmp_path)


async def test_the_work_check_works(daemon: Daemon, tmp_path: Path) -> None:
    client = await daemon._client_for(daemon.config.tier("validator"))
    assert isinstance(client, RefreshingProvider | ProviderClient)
    result = await _verify(tmp_path, client)
    assert result.verdict == "pass"


async def test_what_one_call_learned_the_next_one_uses(daemon: Daemon, server: StandIn) -> None:
    """Learned per server and model, by every client of the engine."""
    await daemon._test_model(None)
    refused_first = len(server.calls)
    assert refused_first > 1
    # A key check builds a client of its own.
    assert await daemon._provider_probe(api_key="typed") is None
    assert len(server.calls) == refused_first + 1
    assert _names(server.calls[-1]) == {"max_completion_tokens"}


async def test_another_model_on_the_same_server_is_asked_as_usual(
    daemon: Daemon, server: StandIn
) -> None:
    await daemon._test_model(None)
    before = len(server.calls)
    client = await daemon._client_for(daemon.config.tier("worker"))
    await client.chat_completion(_request(model="worker"))
    assert "max_tokens" in server.calls[before].body


# ── The person can see it ────────────────────────────────────────────────


async def test_the_setup_test_and_doctor_name_what_was_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def answer(call: Call) -> Reply | Events:
        if "max_tokens" in call.body:
            return _refusal("Unsupported parameter: 'max_tokens'", "max_tokens")
        return chat_reply(call, "Hi.")

    async with StandIn(answer) as standin:
        config = _config(standin.url)
        monkeypatch.setattr("tstd.daemon.cached_config", lambda: config)
        app = Daemon(data_dir=tmp_path / "data")
        with caplog.at_level(logging.WARNING, logger="tstd.provider"):
            tested = await app._test_model(None)
        assert tested.ok
        assert tested.left_out == ["max_tokens"]
        rows = {row.name: row for row in await app._doctor_key_provider_rows()}
        assert rows["provider"].status == "ok"
        assert "max_tokens" in rows["provider"].detail
    told = [r for r in caplog.records if "refused a setting" in r.message]
    assert len(told) == 1


# ── On the wire ──────────────────────────────────────────────────────────


def _request(**over: Any) -> ChatCompletionRequest:
    fields: dict[str, Any] = {
        "model": "m",
        "messages": [ChatMessage(role="user", content="hi")],
        "max_tokens": 100,
        "temperature": 0.0,
    }
    fields.update(over)
    return ChatCompletionRequest(**fields)


async def _send(
    client: ProviderClient, request: ChatCompletionRequest, stream: bool
) -> ProviderError | str:
    if stream:
        text = ""
        async for item in client.chat_completion_stream(request):
            if isinstance(item, ProviderError):
                return item
            text += item.delta.content or ""
        return text
    response = await client.chat_completion(request)
    if isinstance(response, ProviderError):
        return response
    return str(response.message.content)


def _client(server: StandIn) -> ProviderClient:
    return ProviderClient(server.url, None, retry_config=RetryConfig(max_retries=0))


Refuse = Callable[[dict[str, Any]], Reply | None]


def _when(setting: str, reply: Reply) -> Refuse:
    return lambda body: reply if setting in body else None


def _nested(body: dict[str, Any]) -> Reply | None:
    if "effort" in body.get("reasoning", {}):
        return _refusal("Unknown parameter: 'reasoning.effort'.", "reasoning.effort")
    return None


#: What real servers say, and the settings of the request that must be gone.
_WORDINGS: list[tuple[str, Refuse, dict[str, Any], set[str]]] = [
    (
        "OpenAI, a value",
        _when(
            "temperature",
            _refusal(
                "Unsupported value: 'temperature' does not support 0 with this model. "
                "Only the default (1) value is supported.",
                "temperature",
                "unsupported_value",
            ),
        ),
        {},
        {"max_tokens"},
    ),
    (
        "a validation list, as FastAPI servers send",
        _when(
            "top_k",
            Reply(
                {
                    "detail": [
                        {
                            "type": "extra_forbidden",
                            "loc": ["body", "top_k"],
                            "msg": "Extra inputs are not permitted",
                            "input": 7,
                        }
                    ]
                },
                422,
            ),
        ),
        {"extra_body": {"top_k": 7}},
        {"max_tokens", "temperature"},
    ),
    (
        "a gateway that quotes the server behind it",
        _when(
            "temperature",
            Reply(
                {
                    "error": {
                        "message": "Provider returned error",
                        "code": 400,
                        "metadata": {"raw": "invalid temperature: only 1 is allowed"},
                    }
                },
                400,
            ),
        ),
        {},
        {"max_tokens"},
    ),
    (
        "the same setting spelled another way",
        _when(
            "reasoning_effort",
            _refusal("Argument not supported on this model: reasoningEffort"),
        ),
        {"extra_body": {"reasoning_effort": "low"}},
        {"max_tokens", "temperature"},
    ),
    (
        "a local server whose model cannot think",
        _when("reasoning_effort", _refusal('"small:4b" does not support thinking')),
        {"extra_body": {"reasoning_effort": "low"}},
        {"max_tokens", "temperature"},
    ),
    (
        "a message that opens with the setting's name",
        _when("reasoning", _refusal("reasoning: Extra inputs are not permitted")),
        {"extra_body": {"reasoning": {"effort": "low"}}},
        {"max_tokens", "temperature"},
    ),
    (
        "one key inside a setting",
        _nested,
        {"extra_body": {"reasoning": {"effort": "low", "exclude": True}}},
        {"max_tokens", "temperature", "reasoning"},
    ),
]


@pytest.mark.parametrize("stream", [False, True], ids=["whole", "streamed"])
@pytest.mark.parametrize(
    ("refuse", "fields", "left"),
    [case[1:] for case in _WORDINGS],
    ids=[case[0] for case in _WORDINGS],
)
async def test_the_named_setting_goes_and_the_rest_stays(
    refuse: Refuse, fields: dict[str, Any], left: set[str], stream: bool
) -> None:
    async with StandIn(lambda call: refuse(call.body) or chat_reply(call, "ok")) as server:
        client = _client(server)
        assert await _send(client, _request(**fields), stream) == "ok"
        assert len(server.calls) == 2
        assert _names(server.calls[1]) == left
        # Remembered: the next request is right the first time.
        assert await _send(client, _request(**fields), stream) == "ok"
        assert len(server.calls) == 3


@pytest.mark.parametrize("stream", [False, True], ids=["whole", "streamed"])
@pytest.mark.parametrize(
    "message",
    [
        "The request could not be processed.",
        "Invalid value for 'messages[0].content'.",
        "Model m is overloaded with stop words, tools and a seed.",
    ],
)
async def test_a_refusal_that_names_no_setting_is_not_sent_again(
    message: str, stream: bool
) -> None:
    async with StandIn(lambda _call: _refusal(message)) as server:
        sent = _request(extra_body={"seed": 1, "stop": ["x"]})
        result = await _send(_client(server), sent, stream)
        assert isinstance(result, ProviderError)
        assert result.code == "bad_request"
        assert len(server.calls) == 1


async def test_a_refusal_inside_a_200_counts_too() -> None:
    """Some gateways answer 200 and put the error in the body or the stream."""

    def answer(call: Call) -> Reply | Events:
        if "temperature" not in call.body:
            return chat_reply(call, "ok")
        error = {"error": {"message": "Unsupported parameter: 'temperature'", "code": 400}}
        return Events([error]) if call.body.get("stream") else Reply(error)

    for stream in (False, True):
        async with StandIn(answer) as server:
            assert await _send(_client(server), _request(), stream) == "ok"
            assert len(server.calls) == 2


async def test_a_refused_value_does_not_rule_out_another_one() -> None:
    def answer(call: Call) -> Reply | Events:
        if call.body.get("reasoning_effort") == "minimal":
            return _refusal(
                "Unsupported value: 'reasoning_effort' does not support 'minimal' with this "
                "model. Supported values are: 'low', 'medium', and 'high'.",
                "reasoning_effort",
                "unsupported_value",
            )
        return chat_reply(call, "ok")

    async with StandIn(answer) as server:
        client = _client(server)
        for level in ("minimal", "high", "minimal"):
            sent = _request(extra_body={"reasoning_effort": level})
            assert await _send(client, sent, True) == "ok"
        levels = [call.body.get("reasoning_effort") for call in server.calls]
        assert levels == ["minimal", None, "high", None]


async def test_nothing_is_remembered_when_leaving_it_out_did_not_help() -> None:
    def answer(call: Call) -> Reply | Events:
        if "max_tokens" in call.body:
            return _refusal("max_tokens must be greater than the thinking budget")
        return _refusal("max_tokens: Field required")

    async with StandIn(answer) as server:
        client = _client(server)
        for _ in range(2):
            result = await _send(client, _request(), False)
            # The first refusal is the one the person can act on.
            assert isinstance(result, ProviderError)
            assert "greater than" in result.message
        assert ["max_tokens" in c.body for c in server.calls] == [True, False] * 2


async def test_a_server_that_keeps_naming_settings_is_not_asked_forever() -> None:
    def answer(call: Call) -> Reply | Events:
        names = sorted(_names(call))
        if not names:
            return _refusal("No.")
        return _refusal(f"Unknown parameter: '{names[0]}'. Use '{names[0]}_x' instead.")

    async with StandIn(answer) as server:
        result = await _send(_client(server), _request(), False)
        assert isinstance(result, ProviderError)
        assert result.message == "No."
        assert len(server.calls) == 5  # two settings, each renamed once and then left out


async def test_the_resend_is_not_one_of_the_retries_and_waits_for_nothing() -> None:
    """A full window or a busy server keeps its own handling."""
    seen: list[ProviderError] = []

    def answer(call: Call) -> Reply | Events:
        if "max_tokens" in call.body:
            return _refusal("This model's maximum context length is 8192 tokens. max_tokens 100")
        return chat_reply(call, "ok")

    async with StandIn(answer) as server:
        result = await _send(_client(server), _request(on_retry=seen.append), True)
        assert isinstance(result, ProviderError)
        assert result.code == "context_overflow"
        assert len(server.calls) == 1
    assert seen == []
