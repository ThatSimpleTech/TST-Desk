"""A tool's large picture gets its final form before the model sees it (TD-5595).

A picture that a later request changes makes the provider read the chat again from there on.
So each is made smaller once, when its result joins the chat, and only when it is large.
"""

from __future__ import annotations

import base64
import io
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from tests.test_delegate import _bind_runtime, _parent_dispatcher, _workspace
from tests.test_image_fit import screenshot_png
from tests.test_image_steps import _looks_at, _Wire
from tests.test_loop import wait_for_turn
from tests.test_size_recovery import _config, _run
from tstd.image_fit import image_bytes
from tstd.mock import MockProvider, Script
from tstd.protocol import ToolResult as ToolResultEvent
from tstd.session import QueuedUserMessage, Session
from tstd.tools.delegate import run_worker_child
from tstd.tools.pictures import LARGE, compact, with_compact_pictures
from tstd.tools.results import ToolImage, ToolResult

SIZE = (700, 500)


def _file(image: Image.Image, kind: str, **how: Any) -> bytes:
    out = io.BytesIO()
    image.save(out, format=kind, **how)
    return out.getvalue()


def _busy(mode: str = "RGB", size: tuple[int, int] = SIZE) -> Image.Image:
    """A picture that no format packs well, as a photo or a busy page is."""
    return Image.effect_noise(size, 60).convert(mode)


def _shot(size: tuple[int, int] = (1400, 700)) -> bytes:
    """A screenshot: as a PNG several times what a JPEG of it is."""
    return _file(Image.effect_noise(size, 2).convert("RGB"), "PNG")


def _opened(image: ToolImage) -> Image.Image:
    return Image.open(io.BytesIO(image.data))


def _padded(data: bytes, size: int) -> bytes:
    """*data*, a PNG, with bytes after its end, which every reader skips."""
    assert len(data) <= size
    return data + b"\0" * (size - len(data))


# ── One picture ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("mode", ["RGB", "L", "P", "RGBA"])
def test_a_large_picture_becomes_a_jpeg_with_every_pixel(mode: str) -> None:
    png = _file(_busy(mode), "PNG")
    if len(png) < LARGE:
        png = _padded(png, LARGE)
    small = compact(ToolImage("image/png", png))
    assert small.mime == "image/jpeg"
    assert len(small.data) < len(png)
    with _opened(small) as seen:
        assert (seen.format, seen.size) == ("JPEG", SIZE)


def test_one_under_200_kb_goes_as_it_came() -> None:
    page = _file(Image.new("RGB", (900, 600), "white"), "PNG")
    under = ToolImage("image/png", _padded(page, 199_000))
    over = ToolImage("image/png", _padded(page, 201_000))
    assert compact(under) is under
    assert compact(over).mime == "image/jpeg"


def test_a_picture_that_is_partly_see_through_stays() -> None:
    see_through = _busy("RGBA")
    see_through.putpixel((3, 3), (0, 0, 0, 254))
    image = ToolImage("image/png", _file(see_through, "PNG"))
    assert len(image.data) > LARGE
    assert compact(image) is image
    # A palette can have a see-through colour too.
    flat = _busy("L").convert("P")
    named = ToolImage("image/png", _file(flat, "PNG", transparency=flat.getpixel((0, 0))))
    assert len(named.data) > LARGE
    assert compact(named) is named


@pytest.mark.parametrize("mode", ["I;16", "CMYK"])
def test_a_picture_of_a_rare_kind_stays(mode: str) -> None:
    if mode == "CMYK":
        image = ToolImage("image/jpeg", _file(_busy("CMYK"), "JPEG", quality=100))
    else:
        noise = _busy("L").convert("I").point(lambda value: value * 257)
        image = ToolImage("image/png", _file(noise.convert("I;16"), "PNG"))
    assert len(image.data) > LARGE
    with _opened(image) as seen:
        assert seen.mode == mode
    assert compact(image) is image


def test_gif_webp_and_a_moving_png_stay() -> None:
    frames = [_busy("RGB"), _busy("RGB")]
    for mime, data in {
        "image/gif": _file(frames[0], "GIF"),
        "image/webp": _file(frames[0], "WEBP", lossless=True),
        "image/png": _file(frames[0], "PNG", save_all=True, append_images=frames[1:]),
    }.items():
        image = ToolImage(mime, data)
        assert len(data) > LARGE
        assert compact(image) is image, mime


@pytest.mark.parametrize("data", [b"\x89PNG\r\n\x1a\n" + b"x" * LARGE, _shot()[:LARGE]])
def test_a_broken_picture_stays(data: bytes) -> None:
    image = ToolImage("image/png", data)
    assert compact(image) is image


def test_a_jpeg_stays_when_a_new_one_would_be_no_smaller() -> None:
    worn = ToolImage("image/jpeg", _file(_busy(size=(1600, 1200)), "JPEG", quality=60))
    fine = ToolImage("image/jpeg", _file(_busy(), "JPEG", quality=100))
    assert min(len(worn.data), len(fine.data)) > LARGE
    assert compact(worn) is worn
    assert len(compact(fine).data) < len(fine.data)


def test_a_photo_that_lies_down_is_turned_upright() -> None:
    turned = Image.Exif()
    turned[0x0112] = 6
    photo = ToolImage("image/jpeg", _file(_busy(), "JPEG", quality=100, exif=turned))
    with _opened(compact(photo)) as seen:
        assert seen.size == (SIZE[1], SIZE[0])


# ── In a result ─────────────────────────────────────────────────────────


async def test_a_screenshot_stays_before_a_files_pictures() -> None:
    small, large = ToolImage("image/png", _file(_busy(size=(20, 20)), "PNG")), _shot()
    result = ToolResult("c1", "look", "success", "Seen.", image_png=large, images=(small,))
    given = await with_compact_pictures(result)
    assert given.image_png is None
    assert [image.mime for image in given.images] == ["image/jpeg", "image/png"]
    assert given.images[1] is small
    assert (given.output, given.tool_call_id) == ("Seen.", "c1")
    # Nothing large: not even a copy.
    plain = ToolResult("c2", "look", "success", "Seen.", images=(small,))
    assert await with_compact_pictures(plain) is plain


# ── In a chat ───────────────────────────────────────────────────────────


async def test_thirty_screenshots_never_change_once_sent(tmp_path: Path) -> None:
    """Whole, thirty of them are more than a host takes; each has its final form at once."""
    shots = {f"shot{index}.png": _shot() for index in range(30)}
    for name, data in shots.items():
        (tmp_path / name).write_bytes(data)
    looks = [_looks_at([name]) for name in shots]
    ends = [Script(kind="stream", content=text) for text in ("All look right.", "Goal: met")]
    mock = _Wire([*looks, *ends])
    session = Session(str(tmp_path))
    runner = await _run(session, mock, _config(), tmp_path)
    try:
        await session.add_user_message("Look at each page")
        turn = await wait_for_turn(session, 1, 60.0)
    finally:
        await runner.cancel()

    assert turn.failed is False
    assert len(mock.sent) == 32
    # What a request carries of the chat is what the one before it sent, and more.
    assert mock.rewritten() == []
    whole = sum(map(len, shots.values())) * 4 // 3
    assert mock.sizes[-1] < whole // 5
    # The files are what they were.
    assert all((tmp_path / name).read_bytes() == data for name, data in shots.items())
    # The window is told of the call as before, without the picture.
    told = [e for e in session.event_log.all_events if isinstance(e, ToolResultEvent)]
    assert len(told) == 30
    assert all("Image: " in event.output and len(event.output) < 500 for event in told)


async def test_the_log_has_the_result_before_the_picture_is_made_smaller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A restart in that moment finds a call that ran, and doesn't run it again (TD-5587)."""
    (tmp_path / "shot.png").write_bytes(_shot())
    ends = [Script(kind="stream", content=text) for text in ("It looks right.", "Goal: met")]
    mock = _Wire([_looks_at(["shot.png"]), *ends])
    session = Session(str(tmp_path))
    in_log: list[int] = []

    async def seen(result: ToolResult) -> ToolResult:
        events = session.event_log.all_events
        in_log.append(sum(isinstance(event, ToolResultEvent) for event in events))
        return await with_compact_pictures(result)

    monkeypatch.setattr("tstd.loop.with_compact_pictures", seen)
    runner = await _run(session, mock, _config(), tmp_path)
    try:
        await session.add_user_message("Look at the page")
        turn = await wait_for_turn(session, 1, 60.0)
    finally:
        await runner.cancel()

    assert turn.failed is False
    assert in_log == [1]


async def test_a_picture_the_person_attaches_goes_as_it_is(tmp_path: Path) -> None:
    photo = screenshot_png()
    url = "data:image/png;base64," + base64.b64encode(photo).decode()
    mock = _Wire([Script(kind="stream", content="A photo.")])
    session = Session(str(tmp_path))
    runner = await _run(session, mock, _config(), tmp_path)
    try:
        await session.add_user_message(
            QueuedUserMessage(
                display="What is it?",
                provider=[
                    {"type": "text", "text": "What is it?"},
                    {"type": "image_url", "image_url": {"url": url}},
                ],
            )
        )
        await wait_for_turn(session, 1, 15.0)
    finally:
        await runner.cancel()
    assert len(photo) > LARGE
    assert mock.sizes == [len(url)]


async def test_a_helper_gets_a_large_picture_in_its_final_form(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _workspace(tmp_path)
    shot = _shot()
    (ws / "shot.png").write_bytes(shot)
    parent = Session(str(ws))
    dispatcher = _parent_dispatcher(ws)
    mock = MockProvider(
        sequences={
            "test-worker": [_looks_at(["shot.png"]), Script(kind="text", content="It is grey.")]
        }
    )
    runtime = _bind_runtime(parent, dispatcher, mock)
    seeing = runtime.config.presets[runtime.config.active_preset].worker
    assert seeing is not None
    monkeypatch.setattr(seeing, "vision", True)

    await run_worker_child(parent=parent, task="Look at shot.png")

    last = [call for call in mock.calls if call.model == "test-worker"][-1]
    expected = compact(ToolImage("image/png", shot))
    assert expected.mime == "image/jpeg"
    urls = [
        part["image_url"]["url"]
        for message in last.messages
        if isinstance(message.content, list)
        for part in message.content
        if part["type"] == "image_url"
    ]
    assert urls == ["data:image/jpeg;base64," + base64.b64encode(expected.data).decode()]
    assert image_bytes(last.messages) == len(urls[0])
