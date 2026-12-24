"""The dictation switch and the microphone are one setting (TD-5538).

Settings wrote a file of its own while the microphone read ``speech.enabled``,
so On changed nothing in the message box, and with dictation set up by hand it
sent the recording to the other, empty, server setting.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import tstd.config as config_module
import tstd.daemon as daemon_module
from tstd.config import cached_config, ensure_user_config, load_config
from tstd.daemon import Daemon
from tstd.managed_policy import parse_policy
from tstd.protocol import Transcript
from tstd.voice import load_voice, save_voice

SERVER = "http://127.0.0.1:8080/v1"


@pytest.fixture(autouse=True)
def _own_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    cached_config.cache_clear()


def _write(tmp_path: Path, *, speech: str = "", voice: str = "", enabled: bool = False) -> Path:
    path = ensure_user_config(tmp_path / "data" / "config.yaml")
    text = path.read_text(encoding="utf-8")
    head, block = text.split("\nspeech:\n", 1)
    block = block.replace("enabled: false", f"enabled: {str(enabled).lower()}", 1)
    block = block.replace('base_url: ""', f'base_url: "{speech}"', 1)
    before, voice_block = head.split("\nvoice:\n", 1)
    voice_block = voice_block.replace('base_url: ""', f'base_url: "{voice}"', 1)
    path.write_text(f"{before}\nvoice:\n{voice_block}\nspeech:\n{block}", encoding="utf-8")
    return path


def _daemon(tmp_path: Path) -> Daemon:
    cached_config.cache_clear()
    return Daemon(data_dir=tmp_path / "data")


async def _ask(daemon: Daemon, payload: dict[str, Any]) -> dict[str, Any]:
    raw = await daemon._handle_message(json.dumps(payload), None)
    assert raw is not None
    reply: dict[str, Any] = json.loads(raw)
    return reply


async def _switch(daemon: Daemon, enabled: bool) -> dict[str, Any]:
    return await _ask(daemon, {"type": "set_voice", "enabled": enabled})


def _state(reply: dict[str, Any]) -> tuple[bool, bool, bool, bool]:
    assert reply["type"] == "setup_state", reply
    return (
        reply["voice_enabled"],
        reply["speech_enabled"],
        reply["voice_has_endpoint"],
        reply["speech_ready"],
    )


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Which of the two server settings a recording was sent to."""
    calls: list[str] = []

    async def to_speech(config: Any, _audio: str, _mime: str) -> Transcript:
        calls.append(f"speech {config.speech.base_url}")
        return Transcript(ok=True, text="hello")

    async def to_voice(_audio: bytes, _mime: str, config: Any) -> str:
        calls.append(f"voice {config.base_url}")
        return "hello"

    monkeypatch.setattr(daemon_module, "transcribe_speech", to_speech)
    monkeypatch.setattr(daemon_module, "transcribe_audio", to_voice)
    return calls


CLIP = {"type": "transcribe", "audio_b64": "AAEC", "mime": "audio/webm"}


async def test_the_switch_turns_the_microphone_on_and_off(tmp_path: Path) -> None:
    path = _write(tmp_path, speech=SERVER)
    daemon = _daemon(tmp_path)
    assert _state(await _ask(daemon, {"type": "get_setup_state"})) == (False, False, True, False)
    comments = [line for line in path.read_text(encoding="utf-8").splitlines() if "#" in line]

    assert _state(await _switch(daemon, True)) == (True, True, True, True)
    assert load_config(path).speech.enabled is True
    assert _state(await _switch(daemon, False)) == (False, False, True, False)
    assert load_config(path).speech.enabled is False
    after = [line for line in path.read_text(encoding="utf-8").splitlines() if "#" in line]
    assert after == comments


async def test_with_no_server_the_microphone_is_there_and_the_window_is_told(
    tmp_path: Path,
) -> None:
    _write(tmp_path)
    assert _state(await _switch(_daemon(tmp_path), True)) == (True, True, False, False)


async def test_dictation_set_up_by_hand_reads_as_on_and_still_works(
    tmp_path: Path, sent: list[str]
) -> None:
    _write(tmp_path, speech=SERVER, enabled=True)
    daemon = _daemon(tmp_path)
    assert _state(await _ask(daemon, {"type": "get_setup_state"})) == (True, True, True, True)
    await _switch(daemon, True)
    assert (await _ask(daemon, CLIP))["text"] == "hello"
    assert sent == [f"speech {SERVER}"]


async def test_a_server_named_under_voice_is_used_when_speech_names_none(
    tmp_path: Path, sent: list[str]
) -> None:
    _write(tmp_path, voice=SERVER)
    daemon = _daemon(tmp_path)
    assert _state(await _switch(daemon, True)) == (True, True, True, True)
    assert (await _ask(daemon, CLIP))["text"] == "hello"
    assert sent == [f"voice {SERVER}"]


async def test_a_recording_is_refused_while_the_switch_is_off(tmp_path: Path) -> None:
    _write(tmp_path, voice=SERVER)
    reply = await _ask(_daemon(tmp_path), CLIP)
    assert (reply["ok"], reply["detail"]) == (False, "speech_disabled")


async def test_a_switch_left_on_by_an_earlier_version_stays_on(tmp_path: Path) -> None:
    path = _write(tmp_path, speech=SERVER)
    save_voice(tmp_path / "data", True)
    daemon = _daemon(tmp_path)
    assert _state(await _ask(daemon, {"type": "get_setup_state"})) == (True, True, True, True)
    assert load_config(path).speech.enabled is True
    # Carried over once: turning it off is not undone by the next start.
    assert load_voice(tmp_path / "data") is False
    await _switch(daemon, False)
    assert _daemon(tmp_path).config.speech.enabled is False


async def test_an_old_switch_without_a_config_file_does_not_stop_the_start(
    tmp_path: Path,
) -> None:
    save_voice(tmp_path / "data", True)
    assert _daemon(tmp_path).config.speech.enabled is True


async def test_a_broken_file_does_not_stop_the_start(tmp_path: Path) -> None:
    path = _write(tmp_path)
    save_voice(tmp_path / "data", True)
    path.write_text("speech: [\n", encoding="utf-8")
    assert _daemon(tmp_path).config_trouble is not None
    assert load_voice(tmp_path / "data") is True, "tried again at the next start"


async def test_a_file_that_cannot_be_written_says_so_to_the_switch(tmp_path: Path) -> None:
    path = _write(tmp_path)
    daemon = _daemon(tmp_path)
    path.write_text("speech: [\n", encoding="utf-8")
    reply = await _switch(daemon, True)
    assert (reply["type"], reply["in_reply_to"]) == ("error", "set_voice")
    assert "config.yaml" in reply["message"]
    assert daemon.config.speech.enabled is False


async def test_a_server_the_organisation_does_not_allow_is_named_as_the_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write(tmp_path, speech="https://speech.other.example/v1")
    before = path.read_bytes()
    policy = parse_policy("allow:\n  model_hosts: [models.corp.example]\n", tmp_path / "p.yaml")
    monkeypatch.setattr(config_module, "read_policy", lambda: policy)
    reply = await _switch(_daemon(tmp_path), True)
    assert path.read_bytes() == before, "a refused On would turn dictation on by itself later"
    assert (reply["type"], reply["in_reply_to"]) == ("error", "set_voice")
    assert "organisation" in reply["message"]
