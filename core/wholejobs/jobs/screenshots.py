"""The model looks at its own work, again and again."""

import random
import struct
import zlib
from itertools import pairwise

from wholejobs import Job, call, equal, job, lacks, say, true
from wholejobs.jobs.pictures import pictures

LOOKS = 30


def screenshot(number: int, wide: int = 1400, high: int = 700) -> bytes:
    """A PNG as large as a page's screenshot is, about a megabyte, and never the same twice."""

    def piece(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    # Colours that hardly differ, as on paper: a PNG keeps each, a JPEG needs little for them.
    paper = bytes(240 + value % 8 for value in range(256))
    dots = random.Random(number).randbytes(wide * high * 3).translate(paper)
    rows = b"".join(b"\0" + dots[at : at + wide * 3] for at in range(0, len(dots), wide * 3))
    head = struct.pack(">IIBBBBB", wide, high, 8, 2, 0, 0, 0)
    pieces = piece(b"IHDR", head) + piece(b"IDAT", zlib.compress(rows, 1)) + piece(b"IEND", b"")
    return b"\x89PNG\r\n\x1a\n" + pieces


@job(
    "Thirty screenshots fit in one chat, and what the model has been sent of them never changes.",
    long=True,
)
async def thirty_screenshots(j: Job) -> None:
    names = [f"look{n}.png" for n in range(1, LOOKS + 1)]
    files = {name: screenshot(n) for n, name in enumerate(names)}
    whole = sum(map(len, files.values()))
    true(whole > 25_000_000, f"the files are {whole} bytes, less than thirty screenshots are")
    for name, data in files.items():
        (j.work / name).write_bytes(data)
    j.model.models[0]["vision"] = True
    j.model.will(
        *(call("fs_read", path=name) for name in names),
        say("All thirty pages look right."),
        say("Goal: met"),
    )
    window = await j.open_chat()
    path = ["presets", "stand-in", "brain", "vision"]
    shown = await window.ask("get_config_editor", "config_editor")
    await window.ask(
        "set_config_value", "config_editor", path=path, value=True, version=shown["version"]
    )
    await window.open_project()
    await window.show(window.chat)
    end = await window.say("Look at every page.")
    equal(end["failed"], False, "whether the turn failed")

    calls = j.model.calls
    equal(len(pictures(calls[-1])), LOOKS, "how many screenshots the last request shows")
    # Whole they would be 40 megabytes of text, more than a server takes in one request.
    size = len(calls[-1].raw)
    j.tell(f"the last request has {size} bytes, for {whole} bytes of files")
    true(size < whole // 4, f"the last request has {size} bytes")
    # A server finds what it has kept of a chat by the letters it begins with.
    for number, (before, after) in enumerate(pairwise(calls), 1):
        start = after.messages[: len(before.messages)]
        equal(start == before.messages, True, f"whether request {number + 1} begins as {number}")
    for name, data in files.items():
        equal((j.work / name).read_bytes() == data, True, f"whether {name} is as it was")
    lacks(str(window.messages), "base64", "what the window is sent")
