"""Fit a request's images to a learned size budget (TD-5480).

After a "too big" refusal the session budgets image bytes; a request over
that budget has its oldest images made smaller first (long side 1280 px,
JPEG), and drops the oldest only if that is not enough, never the newest
two. The images here are real PNGs, so Pillow does the shrinking.
"""

from __future__ import annotations

import base64
import functools
import io
from typing import Any

from PIL import Image

from tstd.image_fit import (
    DROPPED_NOTE,
    KEEP_NEWEST,
    SHRINK_LONG_SIDE,
    fit_images,
    image_bytes,
    shrink_image_url,
)
from tstd.provider import ChatMessage, content_as_text
from tstd.size_recovery import count_images


@functools.cache
def screenshot_png(width: int = 1400, height: int = 700, mode: str = "L") -> bytes:
    """A PNG as hard to compress as a busy screenshot, larger than the shrink size."""
    image = Image.effect_noise((width, height), 40).convert(mode)
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def png_url(data: bytes | None = None) -> str:
    return "data:image/png;base64," + base64.b64encode(data or screenshot_png()).decode("ascii")


def _decoded(url: str) -> Image.Image:
    return Image.open(io.BytesIO(base64.b64decode(url.partition(",")[2])))


def _shot(call_id: str, url: str) -> ChatMessage:
    content: list[dict[str, Any]] = [
        {"type": "text", "text": f"Image: {call_id}.png (image/png)"},
        {"type": "image_url", "image_url": {"url": url}},
    ]
    return ChatMessage(role="tool", content=content, tool_call_id=call_id)


def _urls(messages: list[ChatMessage]) -> list[str]:
    return [
        part["image_url"]["url"]
        for message in messages
        if isinstance(message.content, list)
        for part in message.content
        if part.get("type") == "image_url"
    ]


# ── One image ───────────────────────────────────────────────────────────


def test_a_large_screenshot_becomes_a_smaller_jpeg() -> None:
    url = png_url()
    small = shrink_image_url(url)
    assert small is not None
    assert small.url.startswith("data:image/jpeg;base64,")
    assert len(small.url) < len(url) // 2
    assert small.before == (1400, 700)
    assert small.after == (SHRINK_LONG_SIDE, 640)
    image = _decoded(small.url)
    assert image.format == "JPEG"
    assert image.size == (SHRINK_LONG_SIDE, 640)


def test_a_transparent_screenshot_is_flattened() -> None:
    small = shrink_image_url(png_url(screenshot_png(mode="RGBA")))
    assert small is not None
    assert _decoded(small.url).mode == "RGB"


def test_a_shrunk_image_is_not_shrunk_again() -> None:
    small = shrink_image_url(png_url())
    assert small is not None
    assert shrink_image_url(small.url) is None


def test_what_cannot_be_read_is_left_alone() -> None:
    assert shrink_image_url("https://example.com/shot.png") is None
    assert shrink_image_url("data:image/png;base64,not base64!") is None
    broken = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n" * 50).decode()
    assert shrink_image_url(broken) is None


# ── A request ───────────────────────────────────────────────────────────


async def test_images_under_the_budget_are_left_as_they_are() -> None:
    messages = [_shot(f"s{index}", png_url()) for index in range(3)]
    before = _urls(messages)
    fit = await fit_images(messages, image_bytes(messages))
    assert not fit.changed
    assert _urls(messages) == before


async def test_the_oldest_images_shrink_first_and_only_until_they_fit() -> None:
    messages = [_shot(f"s{index}", png_url()) for index in range(4)]
    before = _urls(messages)
    fit = await fit_images(messages, image_bytes(messages) - 1)
    assert (fit.shrunk, fit.dropped) == (1, 0)
    after = _urls(messages)
    assert len(after) == 4
    assert after[0].startswith("data:image/jpeg;base64,")
    assert after[1:] == before[1:]
    assert fit.bytes_after == image_bytes(messages) <= fit.bytes_before - 1
    # The model is told the size changed, so positions in it can be mapped.
    assert "shrunk from 1400x700 to 1280x640 px" in content_as_text(messages[0].content)


async def test_images_go_only_when_shrinking_is_not_enough_and_the_newest_two_stay() -> None:
    messages = [_shot(f"s{index}", png_url()) for index in range(6)]
    fit = await fit_images(messages, 1)
    assert KEEP_NEWEST == 2
    assert (fit.shrunk, fit.dropped) == (2, 4)
    assert count_images(messages) == 2
    assert all(url.startswith("data:image/jpeg") for url in _urls(messages))
    assert DROPPED_NOTE in content_as_text(messages[0].content)
    assert isinstance(messages[-1].content, list)


async def test_images_that_cannot_shrink_are_dropped_oldest_first() -> None:
    broken = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n" * 300).decode()
    messages = [_shot(f"s{index}", broken) for index in range(5)]
    fit = await fit_images(messages, int(image_bytes(messages) * 0.75))
    assert (fit.shrunk, fit.dropped) == (0, 2)
    assert count_images(messages) == 3
    assert isinstance(messages[0].content, str)
    assert isinstance(messages[2].content, list)
