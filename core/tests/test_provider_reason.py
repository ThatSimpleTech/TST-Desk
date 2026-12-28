"""The reason a model server gives reaches the person, whole and without a key (TD-5573).

Each body goes through the real client, as an HTTP error, as a whole reply
under a 200 and as an event inside a stream, and then through the words a
failed turn is told in.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.test_context_fit import _failure_detail, _forge_config, _run
from tests.test_loop import wait_for_turn
from tstd import logging as tstd_logging
from tstd.context_fit import SHRUNK_NOTE, transcript_failure_text
from tstd.failure_wording import provider_sentence
from tstd.mock import MockProvider, Script
from tstd.provider import (
    ChatCompletionRequest,
    ChatMessage,
    ProviderClient,
    ProviderError,
    RetryConfig,
    context_length_message,
)
from tstd.refusal_words import reason_in
from tstd.server_wait import about_the_request
from tstd.session import Session
from tstd.wires import ModelApi

KEY = "sk-proj-abcdefghijklmnop1234567890"  # tst-secret-ok
#: No known shape: hidden only because it was saved for a host.
SAVED_KEY = "zq7Lm2Vx9Tb4Rw8Kc1Nd6Pf3Hs5Jg0Ya"  # tst-secret-ok
SSE = {"content-type": "text/event-stream"}


def _client(reply: Callable[[], httpx.Response], api: ModelApi = "chat") -> ProviderClient:
    transport = httpx.MockTransport(lambda _request: reply())
    client = ProviderClient(
        "https://gateway.example.test/v1",
        None,
        client=httpx.AsyncClient(transport=transport),
        retry_config=RetryConfig(max_retries=0),
    )
    client.api = api
    return client


def _request() -> ChatCompletionRequest:
    return ChatCompletionRequest(model="m", messages=[ChatMessage(role="user", content="hi")])


async def _error(status: int, body: Any, api: ModelApi = "chat") -> ProviderError:
    """The error the client makes of *body*, JSON unless it is text."""
    sent = {"text": body} if isinstance(body, str) else {"json": body}
    client = _client(lambda: httpx.Response(status, **sent), api)
    result = await client.chat_completion(_request())
    await client.close()
    assert isinstance(result, ProviderError), result
    return result


async def _streamed(body: Any, api: ModelApi = "chat") -> ProviderError:
    """The same for an event that is the first thing in a stream."""
    text = f"data: {json.dumps(body)}\n\ndata: [DONE]\n\n"
    client = _client(lambda: httpx.Response(200, text=text, headers=SSE), api)
    items = [item async for item in client.chat_completion_stream(_request())]
    await client.close()
    [error] = items
    assert isinstance(error, ProviderError), error
    return error


def _shown(error: ProviderError, *, shrunk: bool = False) -> str:
    return transcript_failure_text(
        error.code,
        error.message,
        model="m",
        context_window=8192,
        shrunk=shrunk,
        status=error.status_code,
    )


# ── too big: what to do about it stays ───────────────────────────────────


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ({"detail": "payload too large"}, "payload too large"),
        ({"error": "payload too large"}, "payload too large"),
        ({"error": {"message": "Request body too large."}}, "Request body too large"),
        ({"error": {"message": 'too many: ["a.png", "b.png"]'}}, 'too many: ["a.png", "b.png"]'),
        ({"error": {"message": 'refused {"size": 9}'}}, "refused {…}"),
        ("payload too large", "payload too large"),
    ],
)
async def test_a_413_says_what_to_do_whatever_its_body(body: Any, reason: str) -> None:
    error = await _error(413, body)
    assert error.code == "context_length_exceeded"
    assert _shown(error) == error.message == context_length_message(reason)
    assert "Reduce the conversation" in error.message
    assert error.message.endswith(f"Provider detail: {reason}.")
    assert _shown(error, shrunk=True) == f"{error.message} {SHRUNK_NOTE}"


@pytest.mark.parametrize("body", [{"code": 413}, "", {"error": {}}])
async def test_a_413_without_a_reason_still_says_what_to_do(body: Any) -> None:
    assert _shown(await _error(413, body)) == context_length_message()


async def test_a_413_inside_a_200_says_what_to_do() -> None:
    body = {"error": {"message": 'too many: ["a.png"]', "code": 413}}
    for error in (await _error(200, body), await _streamed(body)):
        assert _shown(error) == context_length_message('too many: ["a.png"]')


# ── the reason, out of each form it comes in ─────────────────────────────

INNER = {"error": {"message": "image too small", "type": "invalid_request_error", "code": None}}
CHECK = {"type": "missing", "loc": ["body", "messages", 0, "name"], "msg": "Field required"}
CHECKED = {**CHECK, "input": "the chat's own words"}

FORMS: dict[str, tuple[Any, str]] = {
    "openai": (INNER, "image too small"),
    "openai, a list in the sentence": (
        {"error": {"message": 'effort must be one of ["low", "high"]'}},
        'effort must be one of ["low", "high"]',
    ),
    "anthropic": (
        {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}},
        "Overloaded",
    ),
    "openrouter, the upstream's sentence": (
        {"error": {"message": "Provider returned error", "metadata": {"raw": "m is busy."}}},
        "m is busy.",
    ),
    "openrouter, the upstream's body as text": (
        {"error": {"message": "Provider returned error", "metadata": {"raw": json.dumps(INNER)}}},
        "image too small",
    ),
    "openrouter, the upstream's body": (
        {"error": {"message": "Provider returned error", "metadata": {"raw": INNER}}},
        "image too small",
    ),
    "openrouter, no reason from the upstream": (
        {"error": {"message": "Provider returned error", "metadata": {"raw": '{"code": 7}'}}},
        "Provider returned error",
    ),
    "openrouter, a web page from the upstream": (
        {"error": {"message": "Provider returned error", "metadata": {"raw": "<html><p>x"}}},
        "Provider returned error",
    ),
    "litellm, a body as json": (
        {"error": {"message": f"litellm.APIError: HostedException - {json.dumps(INNER)}"}},
        "image too small",
    ),
    "litellm, a body as python prints it": (
        {"error": {"message": f"litellm.APIError: Error code: 400 - {INNER}"}},
        "image too small",
    ),
    "litellm, a failed fallback after it": (
        {
            "error": {
                "message": "litellm.APIError: Loading model\nError doing the fallback: X - "
                + json.dumps(INNER)
            }
        },
        "litellm.APIError: Loading model",
    ),
    "litellm, both as json": (
        {
            "error": {
                "message": 'litellm.APIError: X - {"error": {"message": "Loading model"}}\n'
                f"Error doing the fallback: X - {json.dumps(INNER)}"
            }
        },
        "Loading model",
    ),
    "litellm, its own refusal": ({"detail": {"error": "Budget is used up"}}, "Budget is used up"),
    "vllm, at the top": (
        {"object": "error", "message": "top_k is too small", "type": "BadRequestError"},
        "top_k is too small",
    ),
    "vllm, a check as python prints it": (
        {"object": "error", "message": str([CHECKED])},
        "messages.0.name: Field required",
    ),
    "a check of the request": (
        {"detail": [CHECKED, {**CHECKED, "loc": ["body", "model"]}]},
        "messages.0.name: Field required; model: Field required",
    ),
    "llama.cpp": (
        {"error": {"code": 503, "message": "Loading model", "type": "unavailable_error"}},
        "Loading model",
    ),
    "ollama": ({"error": "model requires more memory"}, "model requires more memory"),
    "google": ([{"error": {"code": 400, "message": "Unknown name"}}], "Unknown name"),
    "a code and its description": (
        {"error": "invalid_grant", "error_description": "The grant has expired"},
        "The grant has expired",
    ),
    "a reason after 400 letters": ({"trace": "t" * 400, "detail": "host is off"}, "host is off"),
    "a sentence that starts with a bracket": (
        {"error": {"message": "[Errno 111] Connection refused"}},
        "[Errno 111] Connection refused",
    ),
    # What a complaint quotes is the chat's, however much it reads like a reason.
    "a sentence that quotes the request": (
        {"error": {"message": 'Cannot parse arguments: {"message": "Lunch at noon"}, invalid'}},
        "Cannot parse arguments: {…}, invalid",
    ),
    "a sentence that quotes a schema": (
        {"error": {"message": 'bad tool schema {"type": "strin"} in tool read'}},
        "bad tool schema {…} in tool read",
    ),
    "braces that hold no object": (
        {"error": {"message": "undefined {{ name }} in the prompt"}},
        "undefined {{ name }} in the prompt",
    ),
    "plain text": ("upstream connect error", "upstream connect error"),
}


@pytest.mark.parametrize("name", FORMS)
async def test_the_providers_own_reason_is_shown(name: str) -> None:
    body, reason = FORMS[name]
    error = await _error(400, body)
    assert error.message == reason
    assert _shown(error) == f"The provider refused the request (400: {reason.rstrip('.')})."


@pytest.mark.parametrize(
    "body",
    [
        '{"ok": false, "id": 7}',
        '{"error": {"code": 502}}',
        "[]",
        '{"detail": "cut off in the mid',
        '{"error":' * 50_000,
    ],
    ids=["no words", "a code only", "a list of nothing", "cut short", "nested too deep"],
)
async def test_a_body_without_a_reason_names_the_status(body: str) -> None:
    error = await _error(502, body)
    assert error.message == "The provider gave no reason (HTTP 502)."
    assert _shown(error) == "The model server isn't answering (502)."


async def test_a_gateways_hint_stays_with_the_upstreams_reason() -> None:
    meta = {"raw": '{"error": {"message": "Upstream is full."}}', "remedy_hint": "Add a key."}
    error = await _error(429, {"error": {"message": "Provider returned error", "metadata": meta}})
    assert _shown(error) == (
        "The provider is busy or limiting requests (429: Upstream is full. Add a key)."
    )


# ── an error under a 200 ─────────────────────────────────────────────────


@pytest.mark.parametrize("api", ["chat", "responses", "messages"])
@pytest.mark.parametrize(
    "body",
    [
        {"error": "the model runner has stopped"},
        {"object": "error", "message": "the model runner has stopped", "code": 500},
        {"error": True, "message": "the model runner has stopped"},
    ],
    ids=["ollama", "vllm", "a flag"],
)
async def test_an_error_under_a_200_gives_its_reason(api: ModelApi, body: dict[str, Any]) -> None:
    """It was "Failed to parse response: 'choices'", or a stream that said nothing."""
    for error in (await _error(200, body, api), await _streamed(body, api)):
        assert _shown(error).startswith("The model server isn't answering (50")
        assert "the model runner has stopped" in _shown(error)
        assert error.retryable is True


async def test_a_full_window_said_in_a_plain_string_is_one() -> None:
    body = {"error": "prompt is too long: 9000 tokens"}
    for error in (await _error(200, body), await _streamed(body)):
        assert error.code == "context_overflow"


# ── keys ─────────────────────────────────────────────────────────────────


@pytest.fixture
def saved_key(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    monkeypatch.setattr(tstd_logging, "_KNOWN_SECRETS", ())
    tstd_logging.register_secret_value(SAVED_KEY)
    yield SAVED_KEY


def _no_part_of(key: str, text: str) -> bool:
    return not any(key[at : at + 6] in text for at in range(len(key) - 6))


@pytest.mark.parametrize("before", [0, 170, 185, 285], ids=lambda n: f"after {n}")
@pytest.mark.parametrize("form", ["message", "detail", "text"])
@pytest.mark.parametrize("key", [KEY, SAVED_KEY], ids=["known shape", "saved"])
async def test_no_part_of_a_key_is_shown(saved_key: str, key: str, form: str, before: int) -> None:
    """Cut first and hidden after, the front half of a saved key stayed in the chat."""
    said = "x " * (before // 2) + f"{key} may not use this model"
    body: Any = {"message": {"error": {"message": said}}, "detail": {"detail": said}, "text": said}
    for status in (400, 413, 502):
        error = await _error(status, body[form])
        assert _no_part_of(key, error.message)
        assert _no_part_of(key, _shown(error))
    assert _no_part_of(key, provider_sentence(said))


async def test_no_part_of_a_key_is_in_the_log_of_an_unread_reply(
    saved_key: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.DEBUG):
        await _error(200, {"note": "x" * 475 + f" {saved_key}"})
        text = f"data: {'x' * 190} {saved_key}\n\ndata: [DONE]\n\n"
        client = _client(lambda: httpx.Response(200, text=text, headers=SSE))
        assert [item async for item in client.chat_completion_stream(_request())]
        await client.close()
    logged = " ".join(str(record.__dict__.get("extra_fields")) for record in caplog.records)
    assert "xxx" in logged
    assert _no_part_of(saved_key, logged)


async def test_a_failed_turn_keeps_a_key_out_of_the_chat_and_the_next_request(
    tmp_path: Path, saved_key: str
) -> None:
    refused = Script(
        kind="error",
        error_code="bad_request",
        status_code=400,
        content="x " * 90 + f"{saved_key} may not",
    )
    mock = MockProvider(sequences={"gateway-model": [refused, Script(kind="stream", content="ok")]})
    session = Session(str(tmp_path))
    runner = await _run(session, mock, _forge_config(), tmp_path)
    try:
        await session.add_user_message("hi")
        turn = await wait_for_turn(session, 1, 10.0)
        await session.add_user_message("again")
        await wait_for_turn(session, 2, 10.0)
    finally:
        await runner.cancel()
    assert turn.failed is True
    assert "refused the request (400: x x" in _failure_detail(turn)
    everything = " ".join(event.model_dump_json() for event in session.event_log.all_events)
    assert _no_part_of(saved_key, everything)
    assert _no_part_of(saved_key, str(mock.calls[-1].messages))


# ── what reads the message goes on reading it ────────────────────────────


async def test_the_rules_that_look_for_a_setting_still_get_the_whole_message() -> None:
    inner = json.dumps({"error": {"message": "Unknown parameter", "param": "seed"}})
    error = await _error(400, {"error": {"message": f"litellm.X: {inner}"}})
    assert error.message == "Unknown parameter"
    assert '"param": "seed"' in error.heard
    plain = await _error(400, {"error": {"message": "Unknown parameter"}})
    assert plain.heard == ""


async def test_a_refusal_about_the_grammar_is_still_known_as_one() -> None:
    inner = json.dumps({"error": {"code": 500, "message": "Unexpected empty grammar stack"}})
    error = await _error(500, {"error": {"message": f"litellm.X: Y - {inner}"}})
    assert about_the_request(error.status_code, error.message)


def test_a_reason_is_not_cut_where_it_is_read() -> None:
    long = "word " * 200
    assert reason_in(json.dumps({"detail": long})) == long.strip()
