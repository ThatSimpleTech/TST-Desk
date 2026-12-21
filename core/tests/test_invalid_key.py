"""A key with a character no HTTP header takes (TD-5503).

Saving one is refused with the character's place. One that is already in
the keychain answers "this key isn't valid" before anything is sent,
where httpx raised a codec error, or an error that quoted the key.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from tstd.config import VoiceConfig, cached_config
from tstd.daemon import Daemon
from tstd.keychain import KeychainError, check_api_key, unsendable_key_position
from tstd.model_setup import list_endpoint_models
from tstd.provider import (
    ChatCompletionRequest,
    ChatMessage,
    ProviderClient,
    ProviderError,
    RetryConfig,
)
from tstd.voice import VoiceError, transcribe_audio

# (key, place of its first unusable character)
BAD_KEYS = [
    ("sk-se\u20accret-sentinel", 6),
    ("\ufeffsk-secret-sentinel", 1),
    ("sk-secret-sentinel\u200b", 19),
    ("sk-secret\rsentinel", 10),
    ("sk-secret-sentinel  ", 19),
]


@pytest.fixture(autouse=True)
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    cached_config.cache_clear()


def _never_sent(request: httpx.Request) -> httpx.Response:
    raise AssertionError("a request went out")


@pytest.mark.parametrize(("key", "position"), BAD_KEYS)
def test_a_key_is_refused_by_place_and_never_quoted(key: str, position: int) -> None:
    assert unsendable_key_position(key) == position
    with pytest.raises(KeychainError) as exc:
        check_api_key(key)
    text = str(exc.value)
    assert f"position {position}" in text
    assert "sentinel" not in text
    assert text.isascii()


def test_an_ordinary_key_passes() -> None:
    assert unsendable_key_position("sk-or-v1-0123 abc~!") is None
    check_api_key("sk-or-v1-0123 abc~!")


async def test_a_refused_key_leaves_no_name_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored: list[str] = []

    async def store(key: str, name: str = "openrouter") -> None:
        stored.append(name)

    monkeypatch.setattr("tstd.daemon.store_api_key", store)
    daemon = Daemon(data_dir=tmp_path / "data")
    before = set(daemon.config.credentials)
    raw = json.dumps({"type": "set_api_key", "api_key": BAD_KEYS[0][0], "name": "My server"})
    reply = json.loads(await daemon._handle_message(raw, None) or "{}")
    assert reply["type"] == "error"
    assert reply["code"] == "key_store_failed"
    assert "position 6" in reply["message"]
    assert "sentinel" not in json.dumps(reply)
    assert stored == []
    assert set(daemon.config.credentials) == before
    assert not daemon.config_path.exists() or "My server" not in daemon.config_path.read_text()
    await daemon._shutdown()


@pytest.mark.parametrize(("key", "position"), BAD_KEYS)
async def test_a_saved_one_answers_plainly_and_sends_nothing(
    key: str, position: int, caplog: pytest.LogCaptureFixture
) -> None:
    client = ProviderClient(
        base_url="http://mock/v1",
        api_key=key,
        client=httpx.AsyncClient(transport=httpx.MockTransport(_never_sent)),
        retry_config=RetryConfig(max_retries=2),
    )
    request = ChatCompletionRequest(model="m", messages=[ChatMessage(role="user", content="Hi")])
    whole = await client.chat_completion(request)
    streamed = [chunk async for chunk in client.chat_completion_stream(request)]
    assert len(streamed) == 1
    for answer in (whole, streamed[0]):
        assert isinstance(answer, ProviderError)
        assert answer.code == "invalid_api_key"
        assert answer.retryable is False
        assert answer.message.startswith("This key isn't valid")
        assert f"position {position}" in answer.message
        assert "sentinel" not in repr(answer)
    assert "sentinel" not in caplog.text


async def test_the_model_list_and_dictation_say_the_same(monkeypatch: pytest.MonkeyPatch) -> None:
    key, position = BAD_KEYS[0]
    async with httpx.AsyncClient(transport=httpx.MockTransport(_never_sent)) as client:
        listed = await list_endpoint_models("http://mock/v1", key, client=client)
        assert listed.error is not None
        assert listed.error.startswith("This key isn't valid")
        assert f"position {position}" in listed.error

        async def saved(name: str) -> str:
            return key

        monkeypatch.setattr("tstd.voice.get_api_key", saved)
        with pytest.raises(VoiceError) as exc:
            await transcribe_audio(
                b"RIFF",
                "audio/webm",
                VoiceConfig(base_url="http://mock/v1", credential="speech"),
                client=client,
            )
    assert exc.value.code == "invalid_api_key"
    assert exc.value.message.startswith("This key isn't valid")


async def test_doctor_blames_the_key_not_the_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def probe(self: Daemon, *args: Any, **kwargs: Any) -> ProviderError:
        return ProviderError(code="invalid_api_key", message="This key isn't valid: x")

    monkeypatch.setattr(Daemon, "_provider_probe", probe)
    daemon = Daemon(data_dir=tmp_path / "data")
    rows = {row.name: row for row in await daemon._doctor_key_provider_rows()}
    assert rows["api_key"].status == "fail"
    assert rows["api_key"].detail == "This key isn't valid: x"
    assert rows["provider"].status == "skip"
    await daemon._shutdown()
