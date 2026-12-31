"""What a model server refused is still known after a restart (TD-5579)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.standin_server import StandIn
from tests.test_refused_settings import _config, _strict_model
from tstd.daemon import Daemon
from tstd.refused_store import REFUSED_FILE
from tstd.request_adapt import Refusal, RefusedSettings

SERVER = "http://127.0.0.1:9/v1"


async def _asked(
    monkeypatch: pytest.MonkeyPatch, data: Path, server: StandIn
) -> list[dict[str, Any]]:
    """What a fresh engine on *data* sends for one call to the model."""
    monkeypatch.setattr("tstd.daemon.cached_config", lambda: _config(server.url))
    daemon = Daemon(data_dir=data)
    seen = len(server.calls)
    tested = await daemon._test_model(None)
    assert tested.ok, tested.detail
    for client in daemon._clients.values():
        await client.close()
    return [call.body for call in server.calls[seen:] if call.method == "POST"]


async def test_the_first_call_after_a_restart_is_right(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with StandIn(_strict_model) as server:
        first = await _asked(monkeypatch, tmp_path, server)
        assert len(first) > 1  # refused, and sent again without the setting
        [again] = await _asked(monkeypatch, tmp_path, server)
        assert again.keys() == first[-1].keys()


def _learned(path: Path) -> RefusedSettings:
    known = RefusedSettings(path)
    known.learn(SERVER, "m", "chat", [Refusal("max_tokens", "max_completion_tokens")])
    known.learn(SERVER, "m", "chat", [Refusal("reasoning_effort", value="low", value_only=True)])
    known.learn_api(SERVER, "n", "responses")
    return known


def test_names_values_and_the_api_come_back(tmp_path: Path) -> None:
    path = tmp_path / REFUSED_FILE
    _learned(path)
    back = RefusedSettings(path)
    sent = {"max_tokens": 5, "reasoning_effort": "low"}
    assert back.without_known(SERVER, "m", "chat", sent) == {"max_completion_tokens": 5}
    # Only the value was refused: another one is still sent.
    other = {"reasoning_effort": "high"}
    assert back.without_known(SERVER, "m", "chat", other) == other
    assert (back.api(SERVER, "n"), back.api(SERVER, "m")) == ("responses", "chat")


def test_a_model_that_takes_turns_only_is_still_known(tmp_path: Path) -> None:
    """The line between a tool's result and a message sent meanwhile (TD-5581)."""
    path = tmp_path / REFUSED_FILE
    _learned(path).learn_in_turn(SERVER, "n")
    sent = {"messages": [{"role": "tool", "content": "1"}, {"role": "user", "content": "and?"}]}
    for known in (RefusedSettings(path), RefusedSettings(path)):
        roles = [m["role"] for m in known.without_known(SERVER, "n", "chat", sent)["messages"]]
        assert roles == ["tool", "assistant", "user"]
        assert known.without_known(SERVER, "m", "chat", sent) == sent
        assert known.api(SERVER, "n") == "responses"  # what else is known of it stays
        known.learn(SERVER, "o", "chat", [Refusal("max_tokens")])  # the file is written anew


def test_a_server_is_asked_again_after_a_month(tmp_path: Path) -> None:
    path = tmp_path / REFUSED_FILE
    _learned(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    for entry in data["entries"]:
        entry["learned"] = (datetime.now(UTC) - timedelta(days=31)).isoformat()
    path.write_text(json.dumps(data), encoding="utf-8")
    back = RefusedSettings(path)
    assert back.without_known(SERVER, "m", "chat", {"max_tokens": 5}) == {"max_tokens": 5}
    assert back.api(SERVER, "n") == "chat"


@pytest.mark.parametrize(
    "text", ["", "[]", '{"entries": [3]}', '{"entries": [{"learned": "2026"}]}', "\x00"]
)
def test_a_damaged_file_is_learned_again(tmp_path: Path, text: str) -> None:
    path = tmp_path / REFUSED_FILE
    path.write_text(text, encoding="utf-8")
    assert RefusedSettings(path).left_out(SERVER, "m") == []
    _learned(path)
    assert RefusedSettings(path).api(SERVER, "n") == "responses"


def test_nothing_is_written_while_nothing_is_refused(tmp_path: Path) -> None:
    RefusedSettings(tmp_path / REFUSED_FILE).learn(SERVER, "m", "chat", [])
    assert not list(tmp_path.iterdir())
