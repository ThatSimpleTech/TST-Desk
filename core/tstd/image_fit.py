"""Fit a request's images to the size a host took (TD-5480).

After a host refuses a request as too big (TD-5456), the session budgets
the images a request carries at a share of what the refused one carried
(:class:`tstd.size_recovery.SizeLimits`). Here a request over that budget
is brought under it. Every older image is made smaller in that one step:
scaled so its long side is at most ``SHRINK_LONG_SIDE`` and saved as a JPEG
at ``SHRINK_QUALITY``. Older is what is neither among the newest
``KEEP_NEWEST`` nor new to the model: several can come at once, read in one
step or attached to one message, and each is to be seen as it is once. If
that is not enough those are made smaller too, oldest first, and only then
do the oldest images leave the request. The newest ``KEEP_NEWEST`` never do:
the model can still set an after beside a before.

One step for all of them (TD-5556), because a changed image makes the host
read the chat again from there on: its prompt cache matches a prefix. Made
smaller one by one, only until the request fitted, nearly every new
screenshot changed an old one. The room a whole step makes holds many new
images, and until it is used up nothing sent before changes.

Sizes are data URL lengths: base64 text, as the request body carries it.
Images are changed in place, so the smaller copy is the one the session
saves and every later request sends; a shrunk image is not shrunk again.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import io
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Final

from .provider import ChatMessage

#: Longest side of a shrunk image, in pixels.
SHRINK_LONG_SIDE: Final = 1280
#: JPEG quality of a shrunk image.
SHRINK_QUALITY: Final = 75
#: The newest images a size budget makes smaller last and never drops: a
#: before and an after.
KEEP_NEWEST: Final = 2

#: What stands where an image was dropped to fit the budget.
DROPPED_NOTE: Final = (
    "[Image not shown: the request was too big for the model's host. "
    "Read or attach it again to see it.]"
)


def shrunk_note(before: tuple[int, int], after: tuple[int, int]) -> str:
    """What precedes a scaled image, so pixel positions in it can be mapped back."""
    return (
        f"[Image shrunk from {before[0]}x{before[1]} to {after[0]}x{after[1]} px "
        "so the request fits.]"
    )


@dataclass(frozen=True)
class Shrunk:
    """A smaller copy of one image."""

    url: str
    before: tuple[int, int]
    after: tuple[int, int]


@dataclass(frozen=True)
class ImageFit:
    """What fitting a request's images to a budget did."""

    shrunk: int
    dropped: int
    bytes_before: int
    bytes_after: int

    @property
    def changed(self) -> bool:
        return bool(self.shrunk or self.dropped)


def _image_url(part: dict[str, Any]) -> str:
    image = part.get("image_url")
    url = image.get("url") if isinstance(image, dict) else None
    return url if isinstance(url, str) else ""


def _image_slots(messages: Sequence[ChatMessage]) -> list[tuple[int, int, str]]:
    """(message, part, url) of every ``image_url`` part, oldest first."""
    slots: list[tuple[int, int, str]] = []
    for index, message in enumerate(messages):
        if isinstance(message.content, list):
            for part_index, part in enumerate(message.content):
                if isinstance(part, dict) and part.get("type") == "image_url":
                    slots.append((index, part_index, _image_url(part)))
    return slots


def image_bytes(messages: Sequence[ChatMessage]) -> int:
    """Bytes the images in *messages* add to a request body."""
    return sum(len(url) for _, _, url in _image_slots(messages))


def shrink_image_url(url: str) -> Shrunk | None:
    """A smaller JPEG of the image in the data URL *url*, or None.

    None when *url* is not base64 image data, the image cannot be read,
    it is already a JPEG no longer than ``SHRINK_LONG_SIDE`` (shrunk
    before, or small to begin with), or the JPEG would not be smaller.
    Blocking: decoding a large screenshot takes a while.
    """
    head, comma, payload = url.partition(",")
    if not comma or not head.startswith("data:image/") or not head.endswith(";base64"):
        return None
    try:
        raw = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError):
        return None
    # Imported here: only a session a host refused ever needs it.
    from PIL import Image, ImageOps

    try:
        with Image.open(io.BytesIO(raw)) as image:
            if image.format == "JPEG" and max(image.size) <= SHRINK_LONG_SIDE:
                return None
            # A phone stores an upright photo lying down, with a mark that says how to turn
            # it. The copy has no such mark, so it is turned here.
            ImageOps.exif_transpose(image, in_place=True)
            before = image.size
            if image.has_transparency_data:
                rgba = image.convert("RGBA")
                flat = Image.new("RGB", rgba.size, (255, 255, 255))
                flat.paste(rgba, mask=rgba.getchannel("A"))
            else:
                flat = image.convert("RGB")
            flat.thumbnail((SHRINK_LONG_SIDE, SHRINK_LONG_SIDE), Image.Resampling.LANCZOS)
            out = io.BytesIO()
            flat.save(out, format="JPEG", quality=SHRINK_QUALITY, optimize=True)
    # Any image the conversation carries comes here, and Pillow reports a
    # bad one in many ways (OSError, SyntaxError, a decompression bomb).
    # One it cannot read stays as it is; the budget drops it if need be.
    except Exception:
        return None
    smaller = "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode("ascii")
    if len(smaller) >= len(url):
        return None
    return Shrunk(smaller, before, flat.size)


def _older_count(messages: Sequence[ChatMessage], slots: Sequence[tuple[int, int, str]]) -> int:
    """How many images, from the oldest on, a step makes smaller together.

    All but the newest ``KEEP_NEWEST``, and but those no assistant message
    follows: the model has not answered them, so it has not seen them yet.
    """
    answer = max((i for i, m in enumerate(messages) if m.role == "assistant"), default=-1)
    seen = sum(message_index < answer for message_index, _, _ in slots)
    return min(seen, len(slots) - KEEP_NEWEST)


def _smaller_copies(
    urls: Sequence[str], older: int, over: int, stopping: Callable[[], bool]
) -> dict[int, Shrunk] | None:
    """Smaller copies of the first *older* images.

    Then of the rest too, oldest first, until *over* bytes are saved. None once
    *stopping* says the turn is over: it is asked before each image.
    """
    done: dict[int, Shrunk] = {}
    for index, url in enumerate(urls):
        if index >= older and over <= 0:
            break
        if stopping():
            return None
        smaller = shrink_image_url(url)
        if smaller is not None:
            done[index] = smaller
            over -= len(url) - len(smaller.url)
    return done


def _rebuilt(
    content: list[dict[str, Any]], shrunk: dict[int, Shrunk], dropped: set[int]
) -> str | list[dict[str, Any]]:
    """*content* with its shrunk images swapped in and its dropped ones noted."""
    parts: list[dict[str, Any]] = []
    for index, part in enumerate(content):
        if index in dropped:
            parts.append({"type": "text", "text": DROPPED_NOTE})
        elif index in shrunk:
            small = shrunk[index]
            if small.after != small.before:
                parts.append({"type": "text", "text": shrunk_note(small.before, small.after)})
            parts.append({**part, "image_url": {**part["image_url"], "url": small.url}})
        else:
            parts.append(part)
    if all(part.get("type") == "text" for part in parts):
        return "\n".join(str(part.get("text", "")) for part in parts)
    return parts


async def fit_images(
    messages: list[ChatMessage], budget: int, stopping: Callable[[], bool] = lambda: False
) -> ImageFit:
    """Bring the images in *messages* within *budget* bytes, in place.

    Over it, every image the model has answered is made smaller but the newest
    ``KEEP_NEWEST``; if that is not enough, the others are too, oldest first,
    and then images are dropped, oldest first, never the newest
    ``KEEP_NEWEST``. With those left it may still be over: they are what the
    model is working from.

    A step over many screenshots takes seconds, so it runs in a thread, and
    *stopping* (called there) ends it: nothing is changed then, and the next
    request takes the whole step.
    """
    slots = _image_slots(messages)
    urls = [url for _, _, url in slots]
    before = sum(map(len, urls))
    if before <= budget:
        return ImageFit(0, 0, before, before)
    older = _older_count(messages, slots)
    shrunk = await asyncio.to_thread(_smaller_copies, urls, older, before - budget, stopping)
    if shrunk is None:
        return ImageFit(0, 0, before, before)
    sizes = [len(shrunk[i].url) if i in shrunk else len(url) for i, url in enumerate(urls)]
    total = sum(sizes)
    dropped: set[int] = set()
    for index in range(len(slots) - KEEP_NEWEST):
        if total <= budget:
            break
        dropped.add(index)
        total -= sizes[index]
    changes: dict[int, tuple[dict[int, Shrunk], set[int]]] = {}
    for index, (message_index, part_index, _) in enumerate(slots):
        if index in dropped:
            changes.setdefault(message_index, ({}, set()))[1].add(part_index)
        elif index in shrunk:
            changes.setdefault(message_index, ({}, set()))[0][part_index] = shrunk[index]
    for message_index, (small, gone) in changes.items():
        message = messages[message_index]
        if isinstance(message.content, list):
            message.content = _rebuilt(message.content, small, gone)
    return ImageFit(len(shrunk.keys() - dropped), len(dropped), before, total)
