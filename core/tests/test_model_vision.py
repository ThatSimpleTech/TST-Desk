"""A tier with no ``vision`` line follows its model (TD-5435).

What a host's model list says comes first, then the shipped ``vision_models``
name list, then off. ``vision: true`` or ``false`` always wins. Every host
here is an ``httpx.MockTransport`` or a scripted server on loopback; nothing
leaves the machine and no key is read.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar

import httpx
import pytest
import yaml

from tests.test_add_model import _start, _stop
from tests.test_context_fit import _tier as _gateway_tier
from tests.test_loop import mock_factory, wait_for_turn
from tests.test_model_cards import Hosts, _config, _refresh, _tier
from tests.test_read_tools import make_dispatcher
from tstd import model_vision
from tstd.attachments import AttachmentError, AttachmentLimits, decode_attachments
from tstd.config import ModelConfig, Preset, config_from_data, default_config_yaml
from tstd.daemon import Daemon
from tstd.discovery import discover_model
from tstd.loop import agent_loop
from tstd.mock import MockProvider, Script
from tstd.model_setup import list_endpoint_models, parse_model_list
from tstd.model_vision import (
    VISION_FILE,
    ImageSupport,
    VisionStore,
    image_support,
    name_takes_images,
    process_vision_store,
    takes_images,
)
from tstd.protocol import EndpointModel, TierState
from tstd.router import TierRouter
from tstd.session import QueuedUserMessage, Session, SessionRunner

PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x01\x00\x00\x00\x01\x00\x08\x06"
OPENROUTER = "https://openrouter.ai/api/v1"
GATEWAY = "http://127.0.0.1:4000"
LOCAL = "http://127.0.0.1:8000/v1"

SHIPPED: list[str] = yaml.safe_load(default_config_yaml())["vision_models"]


def _rows(*entries: dict[str, Any]) -> list[EndpointModel]:
    rows = parse_model_list({"data": list(entries)})
    assert rows is not None
    return rows


def _vision_of(entry: dict[str, Any]) -> bool | None:
    return _rows({"id": "m", **entry})[0].vision


# ── What a model list says ────────────────────────────────────────────────


class TestListFormats:
    def test_openrouter_input_modalities(self) -> None:
        assert _vision_of({"architecture": {"input_modalities": ["text", "image"]}}) is True
        assert _vision_of({"architecture": {"input_modalities": ["text", "file"]}}) is False

    def test_openrouter_older_modality_string(self) -> None:
        assert _vision_of({"architecture": {"modality": "text+image->text"}}) is True
        # An image *out* is not an image in.
        assert _vision_of({"architecture": {"modality": "text->text+image"}}) is False

    def test_openai_compatible_vision_flag(self) -> None:
        assert _vision_of({"object": "model", "vision": True}) is True
        assert _vision_of({"object": "model", "vision": False}) is False
        assert _vision_of({"object": "model"}) is None
        # A string is not the flag.
        assert _vision_of({"object": "model", "vision": "yes"}) is None

    def test_litellm_model_info_on_the_row(self) -> None:
        assert _vision_of({"model_info": {"supports_vision": True}}) is True
        assert _vision_of({"model_info": {"supports_vision": False}}) is False
        assert _vision_of({"model_info": {"supports_vision": None}}) is None

    async def test_litellm_model_info_route(self) -> None:
        hosts = Hosts(
            {GATEWAY: {"data": [{"id": "big"}, {"id": "split"}, {"id": "quiet"}]}},
            info={
                GATEWAY: {
                    "data": [
                        {"model_name": "big", "model_info": {"supports_vision": True}},
                        # A request may land on either deployment.
                        {"model_name": "split", "model_info": {"supports_vision": True}},
                        {"model_name": "split", "model_info": {"supports_vision": False}},
                        {"model_name": "quiet", "model_info": {"max_input_tokens": 8192}},
                    ]
                }
            },
        )
        async with hosts.client() as client:
            listed = await list_endpoint_models(GATEWAY, None, client=client)
        vision = {row.id: row.vision for row in listed.models}
        assert vision == {"big": True, "split": False, "quiet": None}

    async def test_no_extra_request_is_made_for_it(self) -> None:
        """/model/info is asked only where windows were already missing (TD-5189)."""
        listing = {"data": [{"id": "m", "context_length": 8192}]}
        hosts = Hosts({OPENROUTER: listing}, info={OPENROUTER: {"data": []}})
        async with hosts.client() as client:
            await list_endpoint_models(OPENROUTER, None, client=client)
        assert [url for url, _ in hosts.requests] == [f"{OPENROUTER}/models"]


# ── The shipped name list ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    "slug",
    [
        "openai/gpt-4o",
        "gpt-4o-2024-08-06",
        "gpt-4o-mini",
        "openai/gpt-4.1-nano",
        "gpt-5",
        "gpt-5-mini-2025-08-07",
        "openai/gpt-5.1-codex",
        "o3",
        "o4-mini",
        "anthropic/claude-3.5-sonnet",
        "claude-3-haiku-20240307",
        "claude-3-7-sonnet-20250219",
        "anthropic/claude-sonnet-4.5",
        "claude-opus-4-1-20250805",
        "claude-haiku-4-5",
        "google/gemini-2.5-flash",
        "models/gemini-2.5-pro",
        "gemini-2.0-flash-001",
        "gemini-2.0-flash-lite",
        "google/gemini-3-pro-preview",
        "gemini-3-pro-image-preview",
        "gemini-1.5-flash-8b",
        "gemini-2.5-flash-preview-05-20",
        "google/gemma-3-27b-it",
        "gemma3:4b",
        "gemma3",
        "x-ai/grok-4",
        "meta-llama/llama-4-scout-17b-16e-instruct",
        "llama4:scout",
        "llama3.2-vision:11b",
        "meta-llama/Llama-3.2-11B-Vision-Instruct",
        "grok-2-vision-1212",
        "qwen2.5vl:7b",
        "Qwen/Qwen2.5-VL-72B-Instruct",
        "pixtral-12b-2409",
        "llava:13b",
        "minicpm-v:8b",
        "moondream",
    ],
)
def test_a_family_that_takes_images_is_on_by_name(slug: str) -> None:
    assert name_takes_images(slug, SHIPPED)


@pytest.mark.parametrize(
    "slug",
    [
        "o1-mini",
        "o3-mini",
        "o3-mini-2025-01-31",
        "o4-mini-deep-research",
        "gpt-4o-audio-preview",
        "gpt-4o-mini-tts",
        "gpt-4o-realtime-preview-2024-12-17",
        "gpt-3.5-turbo",
        "text-embedding-3-small",
        "claude-3-5-haiku-20241022",
        "anthropic/claude-3.5-haiku",
        "gemini-2.5-flash-preview-tts",
        "gemini-2.5-pro-preview-tts",
        # Not released names: a speech sibling of a listed family stays off.
        "gemini-2.0-flash-tts",
        "gemini-3-pro-preview-tts",
        "gemini-3-flash-tts",
        "gemini-pro",
        "gemma3:1b",
        "google/gemma-3-1b-it",
        "grok-code-fast-1",
        "grok-3",
        "deepseek/deepseek-v4-flash",
        "moonshotai/kimi-k3",
        "z-ai/glm-5.2",
        "qwen3-coder",
        "acme-omni-1",
    ],
)
def test_an_unknown_or_text_only_model_is_off_by_name(slug: str) -> None:
    assert not name_takes_images(slug, SHIPPED)


class TestNameList:
    def test_an_older_config_without_the_key_gets_the_shipped_list(self) -> None:
        loaded = config_from_data({"presets": {}}, Path("config.yaml"))
        assert loaded.vision_models == SHIPPED

    def test_an_empty_list_matches_nothing(self) -> None:
        loaded = config_from_data({"presets": {}, "vision_models": []}, Path("config.yaml"))
        assert loaded.vision_models == []
        bare = config_from_data({"presets": {}, "vision_models": None}, Path("config.yaml"))
        assert bare.vision_models == []

    def test_a_pattern_matches_without_prefix_or_case(self) -> None:
        assert name_takes_images("Acme/My-VL-Model", ["my-vl-*"])
        assert not name_takes_images("acme/other", ["my-vl-*"])


# ── Which answer wins ─────────────────────────────────────────────────────


def _cfg(patterns: list[str] | None = None) -> ModelConfig:
    return ModelConfig(vision_models=SHIPPED if patterns is None else patterns)


def _store(base_url: str, slug: str, vision: bool) -> VisionStore:
    store = VisionStore()
    store.learn(base_url, [EndpointModel(id=slug, vision=vision)])
    return store


class TestResolve:
    def test_explicit_true_wins_over_a_host_that_says_no(self) -> None:
        tier = _tier("acme-1", vision=True)
        store = _store(OPENROUTER, "acme-1", False)
        assert image_support(_cfg(), tier, store) == ImageSupport(True, "config")

    def test_explicit_false_wins_over_the_host_and_the_name(self) -> None:
        tier = _tier("openai/gpt-4o", vision=False)
        store = _store(OPENROUTER, "openai/gpt-4o", True)
        assert image_support(_cfg(), tier, store) == ImageSupport(False, "config")

    def test_the_host_wins_over_the_name(self) -> None:
        store = _store(OPENROUTER, "openai/gpt-4o", False)
        assert image_support(_cfg(), _tier("openai/gpt-4o"), store) == ImageSupport(False, "host")
        store = _store(OPENROUTER, "acme-1", True)
        assert image_support(_cfg(), _tier("acme-1"), store) == ImageSupport(True, "host")

    def test_the_name_decides_when_no_host_said(self) -> None:
        assert image_support(_cfg(), _tier("openai/gpt-4o"), VisionStore()) == ImageSupport(
            True, "name"
        )
        assert not takes_images(_cfg([]), _tier("openai/gpt-4o"), VisionStore())

    def test_an_unknown_model_stays_off(self) -> None:
        assert image_support(_cfg(), _tier("acme-1"), VisionStore()) == ImageSupport(False, "none")

    def test_a_loopback_tier_not_yet_discovered_is_off(self) -> None:
        tier = _tier(None, LOCAL, None)
        assert image_support(_cfg(["*"]), tier, VisionStore()) == ImageSupport(False, "none")

    def test_the_answer_is_per_host(self) -> None:
        store = _store("https://other.example/v1", "acme-1", True)
        assert not takes_images(_cfg(), _tier("acme-1"), store)

    def test_a_trailing_slash_and_other_capitals_are_the_same_model(self) -> None:
        store = _store(OPENROUTER + "/", "Acme-1", True)
        assert takes_images(_cfg(), _tier("acme-1"), store)

    def test_deciding_makes_no_request(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def refuse(*_a: Any, **_k: Any) -> httpx.Response:
            raise AssertionError("a request was made to decide image support")

        monkeypatch.setattr(httpx.AsyncClient, "send", refuse)
        assert takes_images(_cfg(), _tier("openai/gpt-4o"), VisionStore())
        assert not takes_images(_cfg(), _tier("acme-1"), VisionStore())


# ── The store ─────────────────────────────────────────────────────────────


class TestStore:
    def test_the_last_answer_is_kept_until_a_host_says_otherwise(self) -> None:
        store = VisionStore()
        assert store.learn(LOCAL, [EndpointModel(id="m", vision=True)]) == 1
        first = store.generation
        # Listed again with no word on images: the answer stays.
        assert store.learn(LOCAL, [EndpointModel(id="m")]) == 0
        assert store.known(LOCAL, "m") is True
        assert store.generation == first
        # Listed again saying no: the answer changes.
        assert store.learn(LOCAL, [EndpointModel(id="m", vision=False)]) == 1
        assert store.known(LOCAL, "m") is False
        assert store.generation == first + 1

    async def test_answers_outlive_a_restart(self, tmp_path: Path) -> None:
        path = tmp_path / VISION_FILE
        store = VisionStore()
        store.enable_persistence(path)
        store.learn(
            LOCAL, [EndpointModel(id="M", vision=True), EndpointModel(id="t", vision=False)]
        )
        # Learning is memory only; the write is the awaited save, off the loop.
        assert not path.exists()
        await store.save()
        saved = json.loads(path.read_text(encoding="utf-8"))
        assert saved["version"] == 1
        again = VisionStore()
        again.enable_persistence(path)
        assert again.known(LOCAL, "m") is True
        assert again.known(LOCAL, "t") is False

    async def test_a_store_without_a_path_writes_nothing(self, tmp_path: Path) -> None:
        store = VisionStore()
        store.learn(LOCAL, [EndpointModel(id="m", vision=True)])
        await store.save()
        assert store.path is None
        assert await asyncio.to_thread(lambda: list(tmp_path.iterdir())) == []

    @pytest.mark.parametrize(
        "text",
        [
            "not json",
            '{"version": 2, "models": []}',
            '{"version": true, "models": []}',
            '["a list"]',
            '{"version": 1, "models": {"a": 1}}',
        ],
    )
    def test_a_bad_file_is_relearned_and_logged(
        self, tmp_path: Path, text: str, caplog: pytest.LogCaptureFixture
    ) -> None:
        path = tmp_path / VISION_FILE
        path.write_text(text, encoding="utf-8")
        store = VisionStore()
        with caplog.at_level(logging.WARNING, logger="tstd.model_vision"):
            store.enable_persistence(path)
        assert store.known(LOCAL, "m") is None
        assert any("model image support file" in r.getMessage() for r in caplog.records)

    async def test_saves_in_a_row_leave_the_newest_answers(self, tmp_path: Path) -> None:
        path = tmp_path / VISION_FILE
        store = VisionStore()
        store.enable_persistence(path)
        store.learn(LOCAL, [EndpointModel(id="m", vision=True)])
        first = asyncio.create_task(store.save())
        store.learn(LOCAL, [EndpointModel(id="m", vision=False)])
        await asyncio.gather(first, store.save())
        again = VisionStore()
        again.enable_persistence(path)
        assert again.known(LOCAL, "m") is False

    def test_malformed_entries_are_left_out(self, tmp_path: Path) -> None:
        path = tmp_path / VISION_FILE
        good = {"base_url": LOCAL, "model": "m", "vision": True}
        bad = [{"base_url": LOCAL, "model": "x", "vision": "yes"}, {"model": "y"}, 3]
        path.write_text(json.dumps({"version": 1, "models": [good, *bad]}), encoding="utf-8")
        store = VisionStore()
        store.enable_persistence(path)
        assert store.known(LOCAL, "m") is True
        assert store.known(LOCAL, "x") is None


# ── Where lists are read ──────────────────────────────────────────────────


class TestLearning:
    async def test_the_card_refresh_teaches_it_and_writes_no_config(self) -> None:
        listing = {
            "data": [
                {"id": "acme/omni", "architecture": {"input_modalities": ["text", "image"]}},
                {"id": "acme/text", "architecture": {"input_modalities": ["text"]}},
            ]
        }
        config = _config(_tier("acme/omni"), _tier("acme/text"))
        results = await _refresh(config, Hosts({OPENROUTER: listing}))
        assert all("vision" not in result.values for result in results)
        brain = config.presets["p"].brain
        worker = config.presets["p"].worker
        assert brain is not None and worker is not None
        assert takes_images(config, brain)
        assert not takes_images(config, worker)

    async def test_a_failed_listing_changes_nothing(self) -> None:
        process_vision_store().learn(OPENROUTER, [EndpointModel(id="acme/omni", vision=True)])
        config = _config(_tier("acme/omni"))
        await _refresh(config, Hosts({}, fail={OPENROUTER}))
        assert process_vision_store().known(OPENROUTER, "acme/omni") is True

    async def test_slug_discovery_teaches_it(self) -> None:
        hosts = Hosts({LOCAL: {"data": [{"id": "local-vl", "vision": True}]}})
        async with hosts.client() as client:
            assert await discover_model(LOCAL, client=client) == "local-vl"
        assert process_vision_store().known(LOCAL, "local-vl") is True


# ── The refusal ───────────────────────────────────────────────────────────


class TestRefusal:
    def _refuse(self, *, set_off: bool) -> str:
        item = type("A", (), {"name": "shot.png", "content_b64": base64.b64encode(PNG).decode()})
        with pytest.raises(AttachmentError) as excinfo:
            decode_attachments([item()], AttachmentLimits(), vision_set_off=set_off)
        assert excinfo.value.code == "attachment_no_vision"
        return excinfo.value.message

    def test_a_model_that_does_not_report_it_says_so_and_how_to_force_it(self) -> None:
        message = self._refuse(set_off=False)
        assert "does not report image support" in message
        assert "set vision: true" in message
        assert "Nothing was sent." in message

    def test_a_tier_set_off_says_its_config_is_why(self) -> None:
        message = self._refuse(set_off=True)
        assert "sets vision: false" in message
        assert "does not report" not in message


# ── Through the daemon ────────────────────────────────────────────────────


class _Server(BaseHTTPRequestHandler):
    # Set per test on a subclass (the ``server`` fixture).
    body: ClassVar[dict[str, Any]] = {}
    hits: ClassVar[list[str]] = []

    def do_GET(self) -> None:
        type(self).hits.append(self.path)
        if self.path != "/v1/models":
            self.send_response(404)
            self.end_headers()
            return
        data = json.dumps(type(self).body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: Any) -> None:
        return


@pytest.fixture
def server() -> Iterator[tuple[str, type[_Server]]]:
    handler = type("Handler", (_Server,), {"body": {"data": []}, "hits": []})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}/v1", handler
    finally:
        httpd.shutdown()
        httpd.server_close()


def _config_text(base_url: str, slug: str, vision: str = "") -> str:
    tier = (
        f"      slug: {slug}\n      base_url: {base_url}\n{vision}"
        "      input_price: 0.0\n      output_price: 0.0\n      cache_read_price: 0.0\n"
        "      context_window: 32768\n      max_output_tokens: 4096\n"
    )
    block = "presets:\n  m:\n" + "".join(
        f"    {r}:\n{tier}" for r in ("brain", "worker", "validator")
    )
    return default_config_yaml().replace("\npresets: {}\n", "\n" + block, 1) + "active_preset: m\n"


class _Chat:
    """A daemon on *data* with one chat open; sends are captured, never run."""

    def __init__(self, daemon: Daemon, session_id: str) -> None:
        self.daemon = daemon
        self.session_id = session_id
        self.sent: list[QueuedUserMessage] = []

    @classmethod
    async def open(cls, data: Path, workspace: Path) -> _Chat:
        daemon = Daemon(data_dir=data)
        # What ``Daemon.run`` does at start (test_run_turns_persistence_on);
        # this daemon is driven through ``_handle_message`` alone.
        model_vision.enable_vision_persistence(data)
        reply = await cls._ask(daemon, {"type": "open_workspace", "path": str(workspace)})
        assert reply is not None
        chat = cls(daemon, str(reply["session_id"]))
        sess = daemon.session_registry.get(chat.session_id)
        assert sess is not None

        async def capture(content: str | QueuedUserMessage, **_kw: bool) -> None:
            chat.sent.append(
                QueuedUserMessage.plain(content) if isinstance(content, str) else content
            )

        sess.add_user_message = capture  # type: ignore[method-assign]
        return chat

    @staticmethod
    async def _ask(daemon: Daemon, payload: dict[str, Any]) -> dict[str, Any] | None:
        response = await daemon._handle_message(json.dumps(payload), None)
        return None if response is None else dict(json.loads(response))

    async def ask(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        return await self._ask(self.daemon, payload)

    async def send_image(self) -> dict[str, Any] | None:
        image = base64.b64encode(PNG).decode("ascii")
        return await self.ask(
            {
                "type": "user_message",
                "session_id": self.session_id,
                "content": "look",
                "attachments": [{"name": "shot.png", "content_b64": image}],
            }
        )

    def last_tier_state(self) -> TierState:
        sess = self.daemon.session_registry.get(self.session_id)
        assert sess is not None
        return [e for e in sess.event_log.all_events if isinstance(e, TierState)][-1]

    def vision_reported(self) -> list[bool]:
        sess = self.daemon.session_registry.get(self.session_id)
        assert sess is not None
        return [e.vision for e in sess.event_log.all_events if isinstance(e, TierState)]


def _setup(tmp_path: Path, text: str) -> tuple[Path, Path]:
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    (data / "config.yaml").write_text(text, encoding="utf-8")
    workspace = tmp_path / "ws"
    workspace.mkdir(exist_ok=True)
    return data, workspace


class TestDaemon:
    async def test_run_turns_persistence_on(self, tmp_path: Path) -> None:
        _daemon, task, ws = await _start(tmp_path, MockProvider(default=Script(kind="text")))
        try:
            assert process_vision_store().path == tmp_path / VISION_FILE
        finally:
            await _stop(task, ws)

    async def test_a_known_family_is_offered_images_with_no_request(
        self, tmp_path: Path, server: tuple[str, type[_Server]]
    ) -> None:
        base_url, handler = server
        data, workspace = _setup(tmp_path, _config_text(base_url, "gpt-4o"))
        chat = await _Chat.open(data, workspace)
        try:
            assert chat.vision_reported() == [True]
            assert chat.last_tier_state().vision_source == "name"
            assert await chat.send_image() is None
            assert len(chat.sent) == 1
            assert handler.hits == []
        finally:
            await chat.daemon._shutdown()

    async def test_an_unknown_model_is_refused_with_no_request(
        self, tmp_path: Path, server: tuple[str, type[_Server]]
    ) -> None:
        base_url, handler = server
        handler.body = {"data": [{"id": "acme-omni-1", "vision": True}]}
        data, workspace = _setup(tmp_path, _config_text(base_url, "acme-omni-1"))
        chat = await _Chat.open(data, workspace)
        try:
            assert chat.vision_reported() == [False]
            reply = await chat.send_image()
            assert reply is not None and reply["code"] == "attachment_no_vision"
            assert "does not report image support" in reply["message"]
            # The send never asked the host: it is a list only a refresh reads.
            assert handler.hits == []
            assert chat.sent == []
        finally:
            await chat.daemon._shutdown()

    async def test_a_refresh_tells_the_open_chat(
        self, tmp_path: Path, server: tuple[str, type[_Server]]
    ) -> None:
        base_url, handler = server
        handler.body = {"data": [{"id": "acme-omni-1", "vision": True}]}
        data, workspace = _setup(tmp_path, _config_text(base_url, "acme-omni-1"))
        chat = await _Chat.open(data, workspace)
        try:
            refreshed = await chat.ask({"type": "refresh_model_cards", "preset": "m"})
            assert refreshed is not None and refreshed["type"] == "setup_state"
            assert chat.vision_reported() == [False, True]
            assert chat.last_tier_state().vision_source == "host"
            hits = len(handler.hits)
            assert await chat.send_image() is None
            assert len(handler.hits) == hits
            # The answer is not written into config: the tier still follows its model.
            saved = yaml.safe_load((data / "config.yaml").read_text(encoding="utf-8"))
            assert all("vision" not in role for role in saved["presets"]["m"].values())
        finally:
            await chat.daemon._shutdown()

    async def test_vision_false_wins_over_a_host_that_says_yes(
        self, tmp_path: Path, server: tuple[str, type[_Server]]
    ) -> None:
        base_url, handler = server
        handler.body = {"data": [{"id": "gpt-4o", "vision": True}]}
        data, workspace = _setup(
            tmp_path, _config_text(base_url, "gpt-4o", "      vision: false\n")
        )
        chat = await _Chat.open(data, workspace)
        try:
            await chat.ask({"type": "refresh_model_cards", "preset": "m"})
            assert process_vision_store().known(base_url, "gpt-4o") is True
            reply = await chat.send_image()
            assert reply is not None and reply["code"] == "attachment_no_vision"
            assert "sets vision: false" in reply["message"]
            assert set(chat.vision_reported()) == {False}
            assert chat.last_tier_state().vision_source == "config"
        finally:
            await chat.daemon._shutdown()

    async def test_vision_true_wins_over_a_host_that_says_no(
        self, tmp_path: Path, server: tuple[str, type[_Server]]
    ) -> None:
        base_url, handler = server
        handler.body = {"data": [{"id": "acme-text", "vision": False}]}
        data, workspace = _setup(
            tmp_path, _config_text(base_url, "acme-text", "      vision: true\n")
        )
        chat = await _Chat.open(data, workspace)
        try:
            await chat.ask({"type": "refresh_model_cards", "preset": "m"})
            assert process_vision_store().known(base_url, "acme-text") is False
            assert await chat.send_image() is None
            assert set(chat.vision_reported()) == {True}
        finally:
            await chat.daemon._shutdown()

    async def test_the_add_a_model_list_teaches_it(
        self, tmp_path: Path, server: tuple[str, type[_Server]]
    ) -> None:
        base_url, handler = server
        handler.body = {"data": [{"id": "acme-omni-1", "vision": True}]}
        data, workspace = _setup(tmp_path, _config_text(base_url, "acme-omni-1"))
        chat = await _Chat.open(data, workspace)
        try:
            listed = await chat.ask({"type": "list_endpoint_models", "base_url": base_url})
            assert listed is not None and listed["models"][0]["vision"] is True
            assert chat.vision_reported() == [False, True]
            assert await chat.send_image() is None
        finally:
            await chat.daemon._shutdown()

    async def test_the_last_answer_holds_after_a_restart(
        self,
        tmp_path: Path,
        server: tuple[str, type[_Server]],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        base_url, handler = server
        handler.body = {"data": [{"id": "acme-omni-1", "vision": True}]}
        data, workspace = _setup(tmp_path, _config_text(base_url, "acme-omni-1"))
        chat = await _Chat.open(data, workspace)
        await chat.ask({"type": "refresh_model_cards", "preset": "m"})
        await chat.daemon._shutdown()
        assert (data / VISION_FILE).is_file()
        # A new process: memory starts empty, the file is all it has.
        monkeypatch.setattr(model_vision, "_PROCESS_STORE", VisionStore())
        hits = len(handler.hits)
        chat = await _Chat.open(data, workspace)
        try:
            assert chat.vision_reported() == [True]
            assert await chat.send_image() is None
            assert len(handler.hits) == hits
        finally:
            await chat.daemon._shutdown()

    async def test_a_grok_chat_still_takes_images_whatever_the_tier_says(
        self, tmp_path: Path, server: tuple[str, type[_Server]]
    ) -> None:
        base_url, _handler = server
        data, workspace = _setup(
            tmp_path, _config_text(base_url, "acme-text", "      vision: false\n")
        )
        chat = await _Chat.open(data, workspace)
        try:
            sess = chat.daemon.session_registry.get(chat.session_id)
            assert sess is not None
            sess.engine = "grok"
            assert await chat.send_image() is None
        finally:
            await chat.daemon._shutdown()


# ── Through the loop ──────────────────────────────────────────────────────


class TestLoop:
    async def test_fs_read_returns_an_image_to_a_tier_known_by_name(self, tmp_path: Path) -> None:
        """No vision line; the name matches: the model sees the picture (TD-5130)."""
        (tmp_path / "shot.png").write_bytes(PNG)
        mock = MockProvider(
            sequences={
                "gateway-model": [
                    Script(
                        kind="tool_call",
                        tool_name="fs_read",
                        tool_arguments=json.dumps({"path": "shot.png"}),
                    ),
                    Script(kind="stream", content="A picture."),
                ]
            }
        )
        tier = _gateway_tier()
        assert tier.vision is None
        config = ModelConfig(
            presets={"t": Preset(brain=tier, worker=tier, validator=tier)},
            active_preset="t",
            vision_models=["gateway-*"],
        )
        session = Session(str(tmp_path))
        dispatcher = make_dispatcher(tmp_path)
        runner = SessionRunner(
            session,
            loop_factory=lambda s: agent_loop(
                s,
                TierRouter(),
                mock_factory(mock),
                config,
                tool_registry=dispatcher.registry,
                tool_dispatcher=dispatcher,
            ),
        )
        await runner.start()
        try:
            await session.add_user_message("Look at shot.png.")
            turn = await wait_for_turn(session, 1, 15.0)
            assert turn.failed is False
        finally:
            await runner.cancel()
        tool = [m for m in mock.calls[1].messages if m.role == "tool"]
        assert isinstance(tool[0].content, list)
        assert [part["type"] for part in tool[0].content] == ["text", "image_url"]
        reported = [e.vision for e in session.event_log.all_events if isinstance(e, TierState)]
        assert reported and all(reported)
