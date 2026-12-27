"""A failed call is worded by its status, not by the shape of its body (TD-5462).

A server that is down answered a 502 with a JSON body eight times, and the
chat said "The provider rejected the request." A 5xx now reads as a model
server that isn't answering, a 4xx as a refusal, a 429 as a busy provider,
and the provider's own sentence is kept in brackets, never its JSON.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.test_context_fit import _failure_detail, _forge_config, _run
from tests.test_loop import wait_for_turn
from tstd.context_fit import SHRUNK_NOTE, transcript_failure_text
from tstd.failure_wording import provider_sentence, why_no_answer, worded_failure
from tstd.mock import MockProvider, Script
from tstd.provider import content_as_text
from tstd.session import Session


def _text(code: str | None, message: str, status: int = 0) -> str:
    return transcript_failure_text(
        code, message, model="gateway-model", context_window=32768, status=status
    )


@pytest.mark.parametrize(
    "body",
    [
        '{"detail":"upstream is not answering"}',
        '{"error":"upstream is not answering"}',
        '{"message":"upstream is not answering"}',
        '{"error":{"message":"upstream is not answering","code":"E502"}}',
        'proxy said {"detail":"upstream is not answering"}',
    ],
)
def test_a_502_with_a_json_body_says_the_server_is_not_answering(body: str) -> None:
    assert _text("bad_gateway", body, 502) == (
        "The model server isn't answering (502: upstream is not answering)."
    )


@pytest.mark.parametrize(
    ("code", "status"),
    [
        ("server_error", 500),
        ("bad_gateway", 502),
        ("service_unavailable", 503),
        ("gateway_timeout", 504),
        ("overloaded", 529),
        ("provider_unavailable", 520),
    ],
)
def test_every_5xx_says_the_server_is_not_answering(code: str, status: int) -> None:
    text = _text(code, "Service Unavailable", status)
    assert text == f"The model server isn't answering ({status}: Service Unavailable)."
    assert "rejected" not in text
    assert "refused" not in text


@pytest.mark.parametrize(
    ("code", "status"),
    [("bad_request", 400), ("forbidden", 403), ("not_found", 404), ("request_refused", 422)],
)
def test_a_4xx_says_refused(code: str, status: int) -> None:
    text = _text(code, '{"error":{"message":"model is not allowed"}}', status)
    assert text == f"The provider refused the request ({status}: model is not allowed)."


def test_a_429_says_busy_not_refused() -> None:
    text = _text("rate_limited", "Too many requests, slow down.", 429)
    assert text == (
        "The provider is busy or limiting requests (429: Too many requests, slow down)."
    )


def test_a_body_with_no_sentence_keeps_the_status_only() -> None:
    assert _text("bad_gateway", '{"ok":false,"id":7}', 502) == (
        "The model server isn't answering (502)."
    )


def test_no_status_still_words_it_by_code() -> None:
    assert _text("service_unavailable", '{"detail":"upstream is not answering"}') == (
        "The model server isn't answering (upstream is not answering)."
    )


def test_a_raw_body_under_another_code_is_one_plain_sentence() -> None:
    text = _text("parse_error", '{"detail":"bad frame"}', 200)
    assert text == "The provider returned an error (200: bad frame)."


@pytest.mark.parametrize(
    ("code", "message"),
    [
        ("timeout", "Request timed out: read timeout"),
        ("connection_error", "Failed to connect to https://api.example.test/v1: refused"),
        ("auth_failed", "Authentication failed."),
        ("insufficient_credits", "Your account is out of credits."),
        ("template_error", "The model server's chat template refused this conversation."),
        (None, "Something else went wrong."),
    ],
)
def test_a_sentence_tst_desk_wrote_is_kept(code: str | None, message: str) -> None:
    assert _text(code, message, 0) == message


def test_a_web_page_answering_keeps_its_own_sentence() -> None:
    message = (
        "Something between TST Desk and api.example.test answered instead of the provider "
        "(a web page, HTTP 502): usually a proxy, firewall or gateway."
    )
    assert _text("bad_gateway", message, 502) == message


def test_context_overflow_and_the_shrunk_note_are_unchanged() -> None:
    overflow = transcript_failure_text(
        "context_overflow",
        '{"error":{"message":"too long"}}',
        model="gateway-model",
        context_window=32768,
        shrunk=True,
        status=400,
    )
    assert "gateway-model" in overflow
    assert overflow.endswith(SHRUNK_NOTE)
    assert "refused" not in overflow
    too_big = transcript_failure_text(
        "context_length_exceeded",
        "The request is too large for this model.",
        model="gateway-model",
        context_window=32768,
        shrunk=True,
        status=413,
    )
    assert too_big == "The request is too large for this model. " + SHRUNK_NOTE


def test_a_long_provider_sentence_is_cut_to_one_line() -> None:
    sentence = provider_sentence('{"detail":"' + "word " * 100 + '"}')
    assert len(sentence) <= 200
    assert sentence.endswith("…")
    assert "\n" not in provider_sentence('{"detail":"two\\nlines"}')


def test_prose_is_left_to_the_caller() -> None:
    assert worded_failure("auth_failed", "Authentication failed.") is None


def test_no_credit_is_said_where_no_card_says_it() -> None:
    """Beside the end of a turn that did not fail, the provider's own words stand alone."""
    said = "Your credit is used up."
    spent = f"the account at the provider has no credit left: {said}"
    assert why_no_answer("insufficient_credits", said) == spent
    assert why_no_answer("auth_failed", "The key was rejected.") == "The key was rejected."
    assert why_no_answer(None, said) == said


async def test_the_chat_says_a_502_server_is_not_answering(tmp_path: Path) -> None:
    body = '{"detail":"upstream is not answering"}'
    down = Script(kind="error", error_code="bad_gateway", status_code=502, content=body)
    mock = MockProvider(sequences={"gateway-model": [down] * 12})
    session = Session(str(tmp_path))
    runner = await _run(session, mock, _forge_config(), tmp_path)
    try:
        await session.add_user_message("hi")
        turn = await wait_for_turn(session, 1, 10.0)
    finally:
        await runner.cancel()

    assert turn.failed is True
    assert turn.error_code == "bad_gateway"
    shown = _failure_detail(turn)
    assert "The model server isn't answering (502: upstream is not answering)." in shown
    assert "rejected" not in shown
    # The model reads none of it on the next turn (TD-5530).
    assert not [m for m in session.conversation if m.role == "assistant"]
    asked = [content_as_text(m.content) for m in session.conversation if m.role == "user"]
    assert not any("502" in text for text in asked)
