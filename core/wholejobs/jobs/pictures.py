"""Pictures a person gives to a model, one that has eyes and one that has none."""

import base64
import struct
import zlib

from wholejobs import Job, Request, equal, holds, job, say


def picture(side: int = 8) -> bytes:
    """A red PNG, *side* by *side* pixels."""

    def piece(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    head = struct.pack(">IIBBBBB", side, side, 8, 2, 0, 0, 0)
    rows = (b"\0" + b"\xff\0\0" * side) * side
    pieces = piece(b"IHDR", head) + piece(b"IDAT", zlib.compress(rows)) + piece(b"IEND", b"")
    return b"\x89PNG\r\n\x1a\n" + pieces


def data_url(png: bytes) -> str:
    """How a picture stands in a request."""
    return "data:image/png;base64," + base64.b64encode(png).decode()


def pictures(request: Request) -> list[str]:
    """The pictures a request shows the model."""
    parts = [
        p for m in request.messages if isinstance(m.get("content"), list) for p in m["content"]
    ]
    return [p["image_url"]["url"] for p in parts if p["type"] == "image_url"]


@job("A picture is refused for a model without eyes, and seen, also later, by one that has them.")
async def picture_needs_eyes(j: Job) -> None:
    j.model.will(say("It is red.", asked="Which colour?"), say("A square.", asked="Which shape?"))
    window = await j.open_chat()
    photo = {"red.png": picture()}
    await window.write("Which colour?", files=photo)
    told = await window.wait("error", code="attachment_no_vision")
    holds(told["message"], "red.png is an image", "what the person reads")
    equal(j.model.calls, [], "what the model was asked without the picture")
    # The person switches pictures on in the settings. A chat that is open keeps the settings
    # it began with, so it takes a new one.
    shown = await window.ask("get_config_editor", "config_editor")
    path = ["presets", "stand-in", "brain", "vision"]
    await window.ask(
        "set_config_value", "config_editor", path=path, value=True, version=shown["version"]
    )
    await window.open_project()
    await window.show(window.chat)
    await window.say("Which colour?", files=photo)
    equal(window.answer(), "It is red.", "the answer")
    await window.say("Which shape?")
    equal(window.answer(), "A square.", "the next answer")
    for request, which in zip(j.model.calls, ("first", "next"), strict=True):
        equal(pictures(request), [data_url(picture())], f"the pictures in the {which} request")
