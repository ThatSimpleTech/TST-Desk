"""Fit a request's images to a learned size budget (TD-5480).

After a "too big" refusal the session budgets image bytes; a request over
that budget has every image but the newest two and those the model has not
answered yet made smaller at once (long side 1280 px, JPEG; TD-5556), then
those if need be, and drops the oldest only if that is not enough, never the
newest two. The images here are real PNGs, so Pillow does the shrinking.
"""

from __future__ import annotations

import base64
import functools
import io
from typing import Any

from PIL import ExifTags, Image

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


def test_an_upright_photo_stays_upright() -> None:
    """A phone stores it lying down with a mark, and the smaller copy has no mark."""
    lying = Image.effect_noise((2000, 1500), 60).convert("RGB")
    lying.paste((255, 0, 0), (0, 0, 2000, 300))
    exif = Image.Exif()
    exif[ExifTags.Base.Orientation] = 6
    out = io.BytesIO()
    lying.save(out, format="JPEG", quality=95, exif=exif)
    shrunk = shrink_image_url("data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode())
    assert shrunk is not None
    assert (shrunk.before, shrunk.after) == ((1500, 2000), (960, 1280))
    small = _decoded(shrunk.url).convert("RGB")
    assert small.size == (960, 1280)
    # The top edge of what was stored is the right edge of the photo as it is seen.
    red, green, _ = small.resize((3, 3), Image.Resampling.BOX).getpixel((2, 1))
    assert red > 150 > green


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


async def test_over_the_budget_every_image_but_the_newest_two_shrinks_at_once() -> None:
    messages = [_shot(f"s{index}", png_url()) for index in range(5)]
    messages.append(ChatMessage(role="assistant", content="The pages look right."))
    before = _urls(messages)
    # One image made smaller would be enough; the next new one would then
    # change an old message again, and the host's prompt cache with it.
    fit = await fit_images(messages, image_bytes(messages) - 1)
    assert (fit.shrunk, fit.dropped) == (3, 0)
    after = _urls(messages)
    assert len(after) == 5
    assert all(url.startswith("data:image/jpeg;base64,") for url in after[:3])
    assert after[3:] == before[3:]
    assert fit.bytes_after == image_bytes(messages) <= fit.bytes_before - 1
    # The model is told the size changed, so positions in it can be mapped.
    assert "shrunk from 1400x700 to 1280x640 px" in content_as_text(messages[0].content)


async def test_the_newest_two_shrink_only_when_the_older_ones_are_not_enough() -> None:
    full, small = len(png_url()), shrink_image_url(png_url())
    assert small is not None
    # Room for three small ones and one at full size: the newest keeps its size.
    messages = [_shot(f"s{index}", png_url()) for index in range(4)]
    fit = await fit_images(messages, 3 * len(small.url) + full)
    assert (fit.shrunk, fit.dropped) == (3, 0)
    assert _urls(messages) == [small.url] * 3 + [png_url()]
    # Room for the small ones only: the newest goes last.
    fit = await fit_images(messages, 4 * len(small.url))
    assert (fit.shrunk, fit.dropped) == (1, 0)
    assert _urls(messages) == [small.url] * 4


def _looks(*batches: int) -> list[ChatMessage]:
    """Steps of the model that each read that many screenshots; the last is not answered yet."""
    messages: list[ChatMessage] = []
    for step, count in enumerate(batches):
        messages.append(ChatMessage(role="assistant", content=f"Step {step}"))
        messages += [_shot(f"s{step}-{index}", png_url()) for index in range(count)]
    return messages


async def test_images_the_model_has_not_answered_yet_keep_their_size() -> None:
    messages = _looks(3, 5)
    before = _urls(messages)
    fit = await fit_images(messages, image_bytes(messages) - 1)
    # All that the model has answered, though the newest two are not among them.
    assert (fit.shrunk, fit.dropped) == (3, 0)
    after = _urls(messages)
    assert all(url.startswith("data:image/jpeg;base64,") for url in after[:3])
    assert after[3:] == before[3:]
    # Once it has answered them they are older images like any other.
    messages += _looks(1)
    fit = await fit_images(messages, image_bytes(messages) - 1)
    assert (fit.shrunk, fit.dropped) == (4, 0)
    assert _urls(messages)[-2:] == before[-2:]


async def test_unanswered_images_shrink_oldest_first_when_the_answered_ones_are_not_enough() -> (
    None
):
    full, small = len(png_url()), shrink_image_url(png_url())
    assert small is not None
    messages = _looks(2, 5)
    # Room for the small copies of the answered two and of two more.
    fit = await fit_images(messages, 4 * len(small.url) + 3 * full)
    assert (fit.shrunk, fit.dropped) == (4, 0)
    assert _urls(messages) == [small.url] * 4 + [png_url()] * 3
    # Not one is safe from being dropped but the newest two, as for any image.
    fit = await fit_images(messages, 1)
    assert (fit.shrunk, fit.dropped) == (2, 5)
    assert _urls(messages) == [small.url] * 2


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
