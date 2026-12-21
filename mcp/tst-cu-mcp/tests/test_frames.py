"""Screenshot frame ids and the "unchanged" reply, through the real tool.

Capture is a fake that returns whatever pixels the test sets, so the
contract is checked end to end without a display: the client sends
``since_id``, the server answers with or without the image.
"""

from __future__ import annotations

import json
from io import BytesIO
from typing import Any

import pytest
from mcp.client.client import Client
from mcp.types import TextContent
from PIL import Image

from tst_cu_mcp.capture import ScreenshotResult
from tst_cu_mcp.displays import DisplayInfo
from tst_cu_mcp.server import build_server

_DISPLAY = DisplayInfo(
    display_id=7, index=0, x=0, y=0, width=200, height=100, scale=1.0, is_main=True
)


def _png(colour: tuple[int, int, int]) -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (4, 2), colour).save(buffer, format="PNG")
    return buffer.getvalue()


class Screen:
    """What a capture would see now, and how many captures ran."""

    def __init__(self) -> None:
        self.png = _png((10, 20, 30))
        self.captures = 0

    def capture(
        self,
        *,
        display_index: int | None = None,
        region: tuple[int, int, int, int] | None = None,
        max_long_edge: int = 0,
    ) -> ScreenshotResult:
        del display_index, max_long_edge
        self.captures += 1
        return ScreenshotResult(
            png_bytes=self.png,
            image_px_width=4,
            image_px_height=2,
            region_points=region or (0, 0, 200, 100),
            display=_DISPLAY,
            downscaled=False,
        )


@pytest.fixture
def screen(monkeypatch: pytest.MonkeyPatch) -> Screen:
    fake = Screen()
    monkeypatch.setattr("tst_cu_mcp.server.capture", fake.capture)
    return fake


async def shot(client: Client, **arguments: Any) -> tuple[list[str], dict[str, Any]]:
    result = await client.call_tool("screenshot", arguments)
    assert result.is_error is False, result
    kinds = [str(getattr(block, "type", "")) for block in result.content]
    text = next(block.text for block in result.content if isinstance(block, TextContent))
    return kinds, json.loads(text)


class TestFrameIds:
    async def test_every_full_screenshot_gets_the_next_id(self, screen: Screen) -> None:
        async with Client(build_server(), mode="legacy") as client:
            kinds, first = await shot(client)
            _, second = await shot(client)
        assert kinds == ["image", "text"]
        assert first["frame_id"] == 1
        assert second["frame_id"] == 2
        assert "status" not in first

    async def test_ids_belong_to_the_process_not_the_client(self, screen: Screen) -> None:
        async with Client(build_server(), mode="legacy") as client:
            await shot(client)
        async with Client(build_server(), mode="legacy") as client:
            _, payload = await shot(client)
        assert payload["frame_id"] == 2


class TestUnchanged:
    async def test_the_same_pixels_come_back_as_unchanged(self, screen: Screen) -> None:
        async with Client(build_server(), mode="legacy") as client:
            _, first = await shot(client, max_long_edge=640)
            kinds, again = await shot(client, max_long_edge=640, since_id=1)
        assert kinds == ["text"]
        assert again == {**first, "status": "unchanged", "frame_id": 1}
        # The screen was still captured; only the image was left out.
        assert screen.captures == 2

    async def test_it_stays_unchanged_while_nothing_changes(self, screen: Screen) -> None:
        async with Client(build_server(), mode="legacy") as client:
            await shot(client)
            await shot(client, since_id=1)
            kinds, payload = await shot(client, since_id=1)
        assert kinds == ["text"]
        assert payload["frame_id"] == 1

    async def test_changed_pixels_send_a_new_frame(self, screen: Screen) -> None:
        async with Client(build_server(), mode="legacy") as client:
            await shot(client)
            screen.png = _png((10, 20, 31))
            kinds, payload = await shot(client, since_id=1)
        assert kinds == ["image", "text"]
        assert payload["frame_id"] == 2
        assert "status" not in payload

    async def test_an_older_id_gets_a_full_frame(self, screen: Screen) -> None:
        async with Client(build_server(), mode="legacy") as client:
            await shot(client)
            await shot(client)
            kinds, payload = await shot(client, since_id=1)
        assert kinds == ["image", "text"]
        assert payload["frame_id"] == 3

    @pytest.mark.parametrize(
        "change",
        [
            {"max_long_edge": 320},
            {"region": {"x": 0, "y": 0, "width": 50, "height": 50}},
        ],
    )
    async def test_a_different_request_gets_a_full_frame(
        self, screen: Screen, change: dict[str, Any]
    ) -> None:
        async with Client(build_server(), mode="legacy") as client:
            await shot(client)
            kinds, payload = await shot(client, since_id=1, **change)
        assert kinds == ["image", "text"]
        assert payload["frame_id"] == 2

    async def test_without_since_id_the_image_always_comes(self, screen: Screen) -> None:
        async with Client(build_server(), mode="legacy") as client:
            await shot(client)
            kinds, payload = await shot(client)
        assert kinds == ["image", "text"]
        assert payload["frame_id"] == 2
