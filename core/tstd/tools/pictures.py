"""A tool's large picture is made smaller once, before the model sees it (TD-5595).

Every request carries the whole chat, and a screenshot is about a megabyte. After thirty of
them the host refused the request as too big, and the older ones were made smaller then
(``image_fit.py``). That changed what had been sent, so the provider read the chat again from
there on, at full price. Here a picture gets its final form as its result joins the chat, and
stays as it is in every request after.

Only what is large is touched. A picture under :data:`LARGE` bytes goes as it came: small text
on plain ground is smaller as a PNG than as a JPEG, so a close-up keeps every pixel. A larger
one becomes a JPEG with the same pixels, if that is smaller. One that is partly see-through,
that moves, or that cannot be read stays as it is, and so does the file on the disk.
"""

from __future__ import annotations

import asyncio
import io
from dataclasses import replace
from typing import Final

from .results import ToolImage, ToolResult

#: A picture with fewer bytes than this goes to the model as it came.
LARGE: Final = 200_000
#: JPEG quality of a larger one.
QUALITY: Final = 85
#: What Pillow turns into the three colours of a JPEG without changing what is seen. Not 16
#: bits of grey (it cuts them off) nor the four inks of a print.
_PLAIN_MODES: Final = frozenset({"RGB", "L", "P", "1", "RGBA", "LA"})


def compact(image: ToolImage) -> ToolImage:
    """*image* as every request will carry it.

    Blocking: a large screenshot takes about a tenth of a second.
    """
    if len(image.data) < LARGE or image.mime not in ("image/png", "image/jpeg"):
        return image
    # Imported here: most chats never see a picture.
    from PIL import Image, ImageOps

    try:
        with Image.open(io.BytesIO(image.data)) as picture:
            if picture.mode not in _PLAIN_MODES or getattr(picture, "n_frames", 1) > 1:
                return image
            # A camera stores an upright photo lying down, with a mark that says how to turn
            # it. The copy has no such mark.
            ImageOps.exif_transpose(picture, in_place=True)
            if picture.has_transparency_data:
                # A screenshot often has an alpha channel that hides nothing.
                least, _ = picture.convert("RGBA").getchannel("A").getextrema()
                if least != 255:
                    return image
            out = io.BytesIO()
            picture.convert("RGB").save(out, format="JPEG", quality=QUALITY, optimize=True)
    # A page or a program made it, and Pillow reports a bad one in many ways (OSError,
    # SyntaxError, a decompression bomb). The model's host may still read it.
    except Exception:
        return image
    small = out.getvalue()
    return ToolImage("image/jpeg", small) if len(small) < len(image.data) else image


async def with_compact_pictures(result: ToolResult) -> ToolResult:
    """*result* with its large pictures made smaller, the screenshot first as before."""
    pictures = result.images
    if result.image_png:
        pictures = (ToolImage("image/png", result.image_png), *pictures)
    if all(len(picture.data) < LARGE for picture in pictures):
        return result
    small = await asyncio.to_thread(lambda: tuple(map(compact, pictures)))
    return replace(result, image_png=None, images=small)
