"""TD-5435 repro: a tier with no ``vision`` line on a host that says the model takes images.

The owner's tier pointed at an OpenAI-compatible host whose public
``GET /v1/models`` returns ``"vision": true`` for the model, and never wrote
``vision: true``. Before TD-5435 an attached image was refused all the same.
The provider here is a scripted server on loopback: no key, no spend. The
daemon learns the model card the way Settings' Refresh (and the background
refresh) does, and the image then goes through.
"""

from __future__ import annotations

import base64
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from tstd.config import default_config_yaml
from tstd.daemon import Daemon

PNG_BYTES = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x01\x00\x00\x00\x01\x00\x08\x06"

# A name no built-in family matches, so only the host's answer can turn it on.
SLUG = "acme-omni-1"


class _Models(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path != "/v1/models":
            self.send_response(404)
            self.end_headers()
            return
        body = json.dumps(
            {"object": "list", "data": [{"id": SLUG, "object": "model", "vision": True}]}
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        return


@pytest.fixture
def host() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Models)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/v1"
    finally:
        server.shutdown()
        server.server_close()


def _owner_config(base_url: str) -> str:
    """The shipped config with one entry whose tiers carry no ``vision`` line."""
    tier = (
        f"      slug: {SLUG}\n"
        f"      base_url: {base_url}\n"
        "      input_price: 0.0\n"
        "      output_price: 0.0\n"
        "      cache_read_price: 0.0\n"
        "      context_window: 32768\n"
        "      max_output_tokens: 4096\n"
    )
    block = "presets:\n  owner:\n" + "".join(
        f"    {role}:\n{tier}" for role in ("brain", "worker", "validator")
    )
    shipped = default_config_yaml()
    assert "\npresets: {}\n" in shipped
    return shipped.replace("\npresets: {}\n", "\n" + block, 1) + "active_preset: owner\n"


async def _ask(daemon: Daemon, payload: dict[str, Any]) -> dict[str, Any] | None:
    response = await daemon._handle_message(json.dumps(payload), None)
    return None if response is None else dict(json.loads(response))


async def test_image_on_a_tier_with_no_vision_line_follows_the_host(
    tmp_path: Path, host: str
) -> None:
    data = tmp_path / "data"
    data.mkdir()
    (data / "config.yaml").write_text(_owner_config(host), encoding="utf-8")
    daemon = Daemon(data_dir=data)
    try:
        assert daemon.config.active_preset == "owner"
        workspace = tmp_path / "ws"
        workspace.mkdir()
        opened = await _ask(daemon, {"type": "open_workspace", "path": str(workspace)})
        assert opened is not None
        session_id = str(opened["session_id"])

        # What Settings' Refresh sends; the background refresh runs the same code.
        refreshed = await _ask(daemon, {"type": "refresh_model_cards", "preset": "owner"})
        assert refreshed is not None and refreshed["type"] != "error", refreshed

        image = base64.b64encode(PNG_BYTES).decode("ascii")
        reply = await _ask(
            daemon,
            {
                "type": "user_message",
                "session_id": session_id,
                "content": "what is in this picture?",
                "attachments": [{"name": "shot.png", "content_b64": image}],
            },
        )
        # None is the daemon's "queued" answer; an error reply names the refusal.
        assert reply is None, reply
    finally:
        await daemon._shutdown()
