"""What the scrub hides of keys, and says it hid (TD-5581)."""

from __future__ import annotations

import pytest

from tstd import logging as tstd_logging
from tstd.logging import REDACTED, redact_secrets, register_secret_value
from tstd.protocol import ToolResult, UserTurn
from tstd.session import _redact_event


@pytest.fixture
def no_known(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tstd_logging, "_KNOWN_SECRETS", ())


@pytest.mark.parametrize("value", ["Tulip-77/x", "pos+1", "blue*7", "Summer-2024", "a1b2-c3/d4"])
@pytest.mark.parametrize("flag", ["--password", "--token", "--api-key", "--secret"])
def test_a_flags_value_is_no_sum(flag: str, value: str) -> None:
    assert redact_secrets(f"login {flag} {value} --yes") == f"login {flag} {REDACTED} --yes"


@pytest.mark.parametrize(
    "text",
    [
        "next_token = pos+1",
        "max_token=offset+limit",
        "--token secret1",
        "--token docs/auth/v2.md",
        "--password 4096",
        "--token $TOKEN",
        "--token /run/secrets/db.pem",
    ],
)
def test_code_and_paths_stay(text: str) -> None:
    assert redact_secrets(text) == text


@pytest.mark.parametrize(
    "key", ["lm-studio", "LM-Studio", "not-needed", "sk-no-key-required", "no-key-required"]
)
def test_the_word_for_no_key_is_no_secret(key: str, no_known: None) -> None:
    said = f"I use {key} on this machine"
    before = redact_secrets(said)
    register_secret_value(key)
    register_secret_value(f"Bearer {key}")
    assert redact_secrets(said) == before


def test_a_key_that_only_holds_such_a_word_is_one(no_known: None) -> None:
    register_secret_value("lm-studio-7f3a9c")
    assert redact_secrets("I use lm-studio-7f3a9c here") == f"I use {REDACTED} here"


KEY = "sk-ant-api03-" + "Ab3" * 12


def test_a_result_with_a_hidden_key_says_the_model_read_it() -> None:
    def result(output: str) -> ToolResult:
        row = ToolResult(session_id="s", tool_call_id="c", status="success", output=output, seq=1)
        logged = _redact_event(row)
        assert isinstance(logged, ToolResult)
        return logged

    hidden = result(f"KEY={KEY}")
    assert KEY not in hidden.output and hidden.masked is True
    assert result("nothing to hide").masked is None
    # Hidden before the model read it, as a web page is: nothing is said.
    assert result(f"KEY={REDACTED}").masked is None


def test_a_message_with_a_hidden_key_says_so_unless_no_model_read_it() -> None:
    def turn(masked: bool | None) -> bool | None:
        row = UserTurn(session_id="s", turn_id="t", content=f"use {KEY}", masked=masked, seq=1)
        logged = _redact_event(row)
        assert isinstance(logged, UserTurn) and KEY not in logged.content
        return logged.masked

    assert turn(None) is True
    assert turn(False) is False  # a hook refused it
