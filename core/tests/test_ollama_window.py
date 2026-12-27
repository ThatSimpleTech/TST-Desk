"""Ollama says how much text it really holds (TD-5518).

The walkthrough assumed 32,768 tokens for any server on this computer. On a
smaller graphics card Ollama holds 4,096, less than the app's own text, and
cuts the start of every request without a word. The test at the end of the
walkthrough now asks Ollama, asks for a larger window when it is too small,
and says so when that is refused.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from tests.standin_server import Call, Events, Reply, StandIn, chat_reply
from tstd.config import default_config_yaml, load_config
from tstd.config_write import save_active_preset, save_model_preset
from tstd.daemon import Daemon
from tstd.data_version import NewerData, set_read_only
from tstd.model_setup import default_context_window, default_max_output
from tstd.protocol import ModelTested

TIERS = ("brain", "worker", "validator")


class Ollama:
    """The parts of Ollama's API the app uses, holding its models in memory."""

    def __init__(self, default: int = 4096, most: int = 131_072) -> None:
        self.default = default
        self.most = most
        # The window each model is asked to open with, None for the default.
        self.models: dict[str, int | None] = {"gemma4:latest": None}
        self.loaded: dict[str, int] = {}
        self.refuses_copies = False
        self.short_of_memory = False  # a model asked to hold more does not load
        self.deaf_to_num_ctx = False  # it loads, with the default window

    def answer(self, call: Call) -> Reply | Events:
        name = call.body.get("model", "")
        key = name if ":" in name else f"{name}:latest"
        if call.path in ("/v1/chat/completions", "/api/generate"):
            if key not in self.models:
                return Reply({"error": {"message": f"model '{name}' not found"}}, 404)
            wants = self.models[key]
            if wants is not None and self.short_of_memory:
                return Reply({"error": "model requires more system memory"}, 500)
            held = self.default if wants is None or self.deaf_to_num_ctx else wants
            self.loaded[key] = held
            if call.path == "/api/generate":
                return Reply({"model": name, "response": "", "done": True, "done_reason": "load"})
            return chat_reply(call, "I am working.")
        if call.path == "/api/ps":
            rows = [
                {"name": n, "model": n, "size": 1, "size_vram": 1, "context_length": w}
                for n, w in self.loaded.items()
            ]
            return Reply({"models": rows})
        if call.path == "/api/show":
            if key not in self.models:
                return Reply({"error": f"model '{name}' not found"}, 404)
            info = {"general.architecture": "gemma4", "gemma4.context_length": self.most}
            return Reply({"parameters": "", "model_info": info, "capabilities": ["completion"]})
        if call.path == "/api/create":
            if self.refuses_copies:
                return Reply({"error": "read-only file system"}, 500)
            self.models[key] = call.body["parameters"]["num_ctx"]
            return Reply({"status": "success"})
        if call.path == "/api/delete":
            self.models.pop(key, None)
            return Reply({})
        return Reply({"error": "404 page not found"}, 404)


def _paths(server: StandIn) -> list[str]:
    return [call.path for call in server.calls]


@pytest.fixture
async def ollama() -> AsyncIterator[tuple[Ollama, StandIn]]:
    fake = Ollama()
    async with StandIn(fake.answer) as server:
        yield fake, server


def _add(tmp_path: Path, url: str, slug: str = "gemma4") -> Daemon:
    """An engine whose one model was just added by the walkthrough."""
    tmp_path.mkdir(exist_ok=True)
    path = tmp_path / "config.yaml"
    path.write_text(default_config_yaml(), encoding="utf-8")
    window = default_context_window(url)
    save_model_preset(
        "local",
        label="Local",
        description="",
        base_url=url,
        slug=slug,
        credential=None,
        context_window=window,
        max_output_tokens=default_max_output(window),
        path=path,
    )
    save_active_preset("local", path)
    return Daemon(data_dir=tmp_path)


async def _test(daemon: Daemon) -> ModelTested:
    return await daemon._test_model(None)


def _saved(daemon: Daemon) -> list[tuple[str | None, int, int]]:
    """Each role's model, window and reply room, from the file."""
    preset = load_config(daemon.config_path).presets["local"]
    tiers = [preset.tier_map()[name] for name in TIERS]
    return [(t.slug, t.context_window, t.max_output_tokens) for t in tiers]


@pytest.mark.shipped_config
class TestOllamaWindow:
    async def test_a_small_window_is_raised_with_a_larger_copy(
        self, tmp_path: Path, ollama: tuple[Ollama, StandIn]
    ) -> None:
        fake, server = ollama
        daemon = _add(tmp_path, server.url)

        tested = await _test(daemon)

        created = next(c.body for c in server.calls if c.path == "/api/create")
        assert created["from"] == "gemma4"
        assert created["parameters"] == {"num_ctx": 32_768}
        assert created["stream"] is False
        name = created["model"]
        assert name != "gemma4"
        assert fake.models["gemma4:latest"] is None  # the person's own model is as it was
        assert tested.ok
        assert tested.window is not None
        assert tested.window.tokens == 32_768
        assert tested.window.warning == ""
        assert name in tested.window.note
        # Chats use the larger one, and the engine has it without a restart.
        assert _saved(daemon) == [(name, 32_768, 8_192)] * 3
        assert daemon.config.presets["local"].worker.slug == name

    async def test_a_refused_raise_is_a_warning_with_the_fix(
        self, tmp_path: Path, ollama: tuple[Ollama, StandIn]
    ) -> None:
        fake, server = ollama
        fake.refuses_copies = True
        daemon = _add(tmp_path, server.url)

        tested = await _test(daemon)

        assert "/api/create" in _paths(server)
        assert tested.ok
        window = tested.window
        assert window is not None
        assert window.tokens == 4_096
        assert "4k" in window.warning
        assert "32k" in window.warning
        commands = [fix.command for fix in window.fixes]
        assert any("OLLAMA_CONTEXT_LENGTH=32768" in command for command in commands)
        # The saved window is the real one, and the reply still fits in it.
        assert _saved(daemon) == [("gemma4", 4_096, 1_024)] * 3

    @pytest.mark.parametrize("trouble", ["short_of_memory", "deaf_to_num_ctx"])
    async def test_a_copy_that_does_not_help_is_taken_away_again(
        self, tmp_path: Path, ollama: tuple[Ollama, StandIn], trouble: str
    ) -> None:
        fake, server = ollama
        setattr(fake, trouble, True)
        daemon = _add(tmp_path, server.url)
        before = set(fake.models)

        tested = await _test(daemon)

        assert tested.ok
        assert tested.window is not None
        assert tested.window.warning
        assert set(fake.models) == before
        assert _saved(daemon) == [("gemma4", 4_096, 1_024)] * 3

    async def test_a_copy_another_entry_uses_is_kept(
        self, tmp_path: Path, ollama: tuple[Ollama, StandIn]
    ) -> None:
        fake, server = ollama
        first = await _test(_add(tmp_path / "one", server.url))
        assert first.window is not None
        copies = set(fake.models)
        fake.loaded.clear()
        fake.short_of_memory = True

        await _test(_add(tmp_path / "two", server.url))

        assert set(fake.models) == copies
        assert _paths(server).count("/api/create") == 1

    @pytest.mark.parametrize("held", [32_768, 262_144])
    async def test_a_window_that_is_large_enough_is_used_as_it_is(
        self, tmp_path: Path, ollama: tuple[Ollama, StandIn], held: int
    ) -> None:
        fake, server = ollama
        fake.default = held
        daemon = _add(tmp_path, server.url)

        tested = await _test(daemon)

        assert tested.window is not None
        assert tested.window.tokens == held
        assert tested.window.warning == ""
        assert "/api/create" not in _paths(server)
        assert _saved(daemon) == [("gemma4", held, default_max_output(held))] * 3

    async def test_check_again_after_the_person_raised_it(
        self, tmp_path: Path, ollama: tuple[Ollama, StandIn]
    ) -> None:
        fake, server = ollama
        fake.refuses_copies = True
        daemon = _add(tmp_path, server.url)
        assert (await _test(daemon)).window.warning  # type: ignore[union-attr]

        fake.default = 65_536
        again = await _test(daemon)

        assert again.window is not None
        assert again.window.warning == ""
        assert _saved(daemon) == [("gemma4", 65_536, 16_384)] * 3

    async def test_a_model_that_holds_little_itself_says_so(
        self, tmp_path: Path, ollama: tuple[Ollama, StandIn]
    ) -> None:
        fake, server = ollama
        fake.most = 8_192
        daemon = _add(tmp_path, server.url)

        tested = await _test(daemon)

        window = tested.window
        assert window is not None
        assert window.tokens == 8_192  # as much as it can hold
        assert "8k" in window.warning
        assert [fix.command for fix in window.fixes] == [""]
        assert "another model" in window.fixes[0].text

    async def test_a_read_only_data_folder_changes_nothing(
        self, tmp_path: Path, ollama: tuple[Ollama, StandIn]
    ) -> None:
        """Written by a newer version: the warning is shown, nothing is changed."""
        _fake, server = ollama
        daemon = _add(tmp_path, server.url)
        set_read_only(NewerData(format=99, written_by="9.9.9"))
        try:
            tested = await _test(daemon)
        finally:
            set_read_only(None)

        assert tested.window is not None
        assert tested.window.tokens == 4_096
        assert tested.window.warning
        assert "/api/create" not in _paths(server)
        assert _saved(daemon) == [("gemma4", 32_768, 8_192)] * 3

    async def test_the_other_windows_are_told(
        self,
        tmp_path: Path,
        ollama: tuple[Ollama, StandIn],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _fake, server = ollama
        daemon = _add(tmp_path, server.url)
        told: list[str] = []

        async def broadcast(message: str, **_over: Any) -> None:
            told.append(message)

        monkeypatch.setattr(daemon.ws_server, "broadcast", broadcast)
        tested = await _test(daemon)
        assert tested.window is not None
        assert any('"setup_state"' in message and "32k" in message for message in told)


@pytest.mark.shipped_config
class TestOtherServers:
    async def test_a_server_that_is_not_ollama_keeps_what_was_assumed(self, tmp_path: Path) -> None:
        def answer(call: Call) -> Reply | Events:
            if call.path == "/v1/chat/completions":
                return chat_reply(call, "I am working.")
            return Reply({"detail": "Not Found"}, 404)

        async with StandIn(answer) as server:
            daemon = _add(tmp_path, server.url)
            tested = await _test(daemon)
        assert tested.ok
        assert tested.window is None
        assert _paths(server) == ["/v1/chat/completions", "/api/ps"]
        assert _saved(daemon) == [("gemma4", 32_768, 8_192)] * 3

    async def test_a_hosted_server_is_never_asked(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with StandIn(lambda call: chat_reply(call, "I am working.")) as server:
            daemon = _add(tmp_path, server.url)
            monkeypatch.setattr("tstd.daemon.is_private_or_loopback_url", lambda _url: False)
            tested = await _test(daemon)
        assert tested.ok
        assert _paths(server) == ["/v1/chat/completions"]

    async def test_a_model_that_did_not_answer_is_not_asked_about(self, tmp_path: Path) -> None:
        async with StandIn(lambda _call: Reply({"error": {"message": "no"}}, 400)) as server:
            tested = await _test(_add(tmp_path, server.url))
        assert not tested.ok
        assert tested.window is None
        assert "/api/ps" not in _paths(server)
