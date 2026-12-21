"""Skip unchanged frames: a repeat screenshot of the same screen is a note.

tst-cu-mcp's side: every full screenshot's metadata carries ``frame_id``,
and ``screenshot(since_id=N)`` answers with no image and ``status:
unchanged`` when N is the last frame it returned and nothing changed. The
packaged Linux driver compares PNG bytes itself. DeskDive's own version is
in ``test_desktop_deskdive.py``.
"""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from tests.test_desktop_tools import _dispatcher
from tstd.config import ComputerUseConfig
from tstd.desktop import McpDesktopDriver, MockDesktopDriver
from tstd.desktop.inprocess import InProcessDesktopDriver
from tstd.desktop.protocol import TINY_PNG, TINY_PNG_B64, unchanged_note
from tstd.tools.desktop import desktop_screenshot
from tstd.tools.handlers import register_builtin_handlers

META = {
    "image_px": {"width": 1568, "height": 980},
    "captured_region_points": {"x": 0, "y": 0, "width": 3136, "height": 1960},
}
NOTE_1 = (
    "The screen was captured again just now and is the same as your last screenshot (frame 1), "
    "so the picture is not sent again. This counts as looking at the screen. To get the "
    "picture anyway, call desktop_screenshot with fresh: true."
)


class SinceSidecar:
    """tst-cu-mcp's ``screenshot`` with ``frame_id`` and ``since_id``.

    ``knows_since=False`` is a sidecar from before: no ``frame_id``, and the
    argument ignored. ``rejects_since`` refuses it as an unknown argument.
    """

    def __init__(self, *, knows_since: bool = True, rejects_since: bool = False) -> None:
        self.knows_since = knows_since
        self.rejects_since = rejects_since
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.screen = "a"
        self.frame = 0
        self.framed: str | None = None

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
        args = dict(arguments or {})
        self.calls.append((name, args))
        if name != "screenshot":
            return {"content": [{"type": "text", "text": "{}"}]}
        if "since_id" in args and self.rejects_since:
            text = (
                "Error executing tool screenshot: 1 validation error for screenshotArguments\n"
                "since_id\n  Extra inputs are not permitted"
            )
            return {"isError": True, "content": [{"type": "text", "text": text}]}
        meta: dict[str, Any] = dict(META)
        if self.knows_since:
            if args.get("since_id") == self.frame and self.screen == self.framed:
                unchanged = {**meta, "status": "unchanged", "frame_id": self.frame}
                return {"content": [{"type": "text", "text": json.dumps(unchanged)}]}
            self.frame += 1
            self.framed = self.screen
            meta["frame_id"] = self.frame
        image = {"type": "image", "data": TINY_PNG_B64, "mimeType": "image/png"}
        return {"content": [image, {"type": "text", "text": json.dumps(meta)}]}

    def sent_since(self) -> list[int | None]:
        return [args.get("since_id") for name, args in self.calls if name == "screenshot"]


def _mcp(client: SinceSidecar) -> McpDesktopDriver:
    return McpDesktopDriver(["tst-cu-mcp"], platform="darwin", client=client)  # type: ignore[arg-type]


# ── tst-cu-mcp ─────────────────────────────────────────────────────────


async def test_sidecar_repeat_of_the_same_screen_is_a_note() -> None:
    client = SinceSidecar()
    driver = _mcp(client)
    first = json.loads(await desktop_screenshot(object(), driver, skip_unchanged=True))
    assert first["frame"] == 1
    assert await desktop_screenshot(object(), driver, skip_unchanged=True) == NOTE_1
    client.screen = "b"
    third = json.loads(await desktop_screenshot(object(), driver, skip_unchanged=True))
    assert third["frame"] == 2
    assert client.sent_since() == [None, 1, 1]
    # The model's frame still maps its points after the note.
    await driver.click(784, 490)
    assert client.calls[-1][1]["coordinate_space"] == "image"
    assert client.calls[-1][1]["image_width"] == 1568


async def test_sidecar_without_the_toggle_always_sends_an_image() -> None:
    client = SinceSidecar()
    driver = _mcp(client)
    for _ in range(2):
        body = json.loads(await desktop_screenshot(object(), driver, skip_unchanged=False))
        assert "png_base64" in body
    assert client.sent_since() == [None, None]


async def test_sidecar_fresh_sends_the_picture_and_the_next_repeat_is_a_note() -> None:
    client = SinceSidecar()
    driver = _mcp(client)
    await desktop_screenshot(object(), driver, skip_unchanged=True)
    again = json.loads(await desktop_screenshot(object(), driver, fresh=True, skip_unchanged=True))
    assert "png_base64" in again
    assert again["frame"] == 2
    note = await desktop_screenshot(object(), driver, skip_unchanged=True)
    assert note == NOTE_1.replace("frame 1", "frame 2")
    assert client.sent_since() == [None, None, 2]


async def test_sidecar_a_capture_the_model_did_not_see_breaks_the_chain() -> None:
    client = SinceSidecar()
    driver = _mcp(client)
    await driver.screenshot(unchanged_ok=True)
    client.screen = "b"
    await driver.screenshot()  # click grounding's own capture: frame 2
    client.screen = "a"
    body = json.loads(await driver.screenshot(unchanged_ok=True))
    assert "png_base64" in body
    assert client.sent_since() == [None, None, None]


async def test_sidecar_on_another_display_sends_an_image() -> None:
    client = SinceSidecar()
    driver = _mcp(client)
    await driver.screenshot(unchanged_ok=True)
    body = json.loads(await driver.screenshot(display=1, unchanged_ok=True))
    assert "png_base64" in body
    assert client.sent_since() == [None, None]


async def test_an_older_sidecar_is_never_sent_since_id() -> None:
    client = SinceSidecar(knows_since=False)
    driver = _mcp(client)
    for _ in range(3):
        body = json.loads(await driver.screenshot(unchanged_ok=True))
        assert "png_base64" in body
    assert client.sent_since() == [None, None, None]


async def test_a_sidecar_that_refuses_since_id_is_not_sent_it_again() -> None:
    client = SinceSidecar(rejects_since=True)
    driver = _mcp(client)
    await driver.screenshot(unchanged_ok=True)
    body = json.loads(await driver.screenshot(unchanged_ok=True))
    assert "png_base64" in body
    await driver.screenshot(unchanged_ok=True)
    assert client.sent_since() == [None, 1, None, None]


# ── Packaged Linux, in process ─────────────────────────────────────────


class _Capture:
    def __init__(self) -> None:
        self.png = TINY_PNG
        self.displays: list[int | None] = []

    def __call__(self, display_index: int | None = None, **_kw: Any) -> Any:
        self.displays.append(display_index)
        return types.SimpleNamespace(
            png_bytes=self.png,
            image_px_width=1,
            image_px_height=1,
            region_points=(0, 0, 1, 1),
        )


@pytest.fixture
def capture(monkeypatch: pytest.MonkeyPatch) -> _Capture:
    fake = _Capture()
    module = types.ModuleType("tst_cu_mcp.capture")
    module.capture = fake  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "tst_cu_mcp", types.ModuleType("tst_cu_mcp"))
    monkeypatch.setitem(sys.modules, "tst_cu_mcp.capture", module)
    return fake


async def test_in_process_identical_bytes_are_a_note(capture: _Capture) -> None:
    driver = InProcessDesktopDriver()
    first = json.loads(await driver.screenshot(unchanged_ok=True))
    assert first["frame"] == 1
    assert unchanged_note(await driver.screenshot(unchanged_ok=True)) == NOTE_1
    capture.png = TINY_PNG + b"changed"
    second = json.loads(await driver.screenshot(unchanged_ok=True))
    assert second["frame"] == 2


async def test_in_process_compares_against_what_the_model_saw(capture: _Capture) -> None:
    driver = InProcessDesktopDriver()
    await driver.screenshot(unchanged_ok=True)
    capture.png = TINY_PNG + b"other"
    assert "png_base64" in json.loads(await driver.screenshot())  # grounding's capture
    capture.png = TINY_PNG
    # Back to what the model last saw: still nothing new for it.
    assert unchanged_note(await driver.screenshot(unchanged_ok=True)) == NOTE_1
    assert "png_base64" in json.loads(await driver.screenshot(display=1, unchanged_ok=True))
    assert "png_base64" in json.loads(await driver.screenshot())


async def test_in_process_fresh_sends_the_picture_and_becomes_the_last_one(
    capture: _Capture,
) -> None:
    driver = InProcessDesktopDriver()
    await driver.screenshot(unchanged_ok=True)
    assert "png_base64" in json.loads(await driver.screenshot(unchanged_ok=True, fresh=True))
    capture.png = TINY_PNG + b"other"
    await driver.screenshot(unchanged_ok=True, fresh=True)
    capture.png = TINY_PNG
    # The model's last picture is the other screen, so this one is news.
    assert "png_base64" in json.loads(await driver.screenshot(unchanged_ok=True))


# ── The setting reaches the tool ───────────────────────────────────────


@pytest.mark.parametrize("skip", [True, False])
async def test_setting_decides_what_the_model_gets(tmp_path: Path, skip: bool) -> None:
    dispatcher, _ = _dispatcher(tmp_path, MockDesktopDriver())
    register_builtin_handlers(
        dispatcher, desktop_driver=_mcp(SinceSidecar()), skip_unchanged_frames=skip
    )
    first = await dispatcher.dispatch("c1", "desktop_screenshot", {})
    second = await dispatcher.dispatch("c2", "desktop_screenshot", {})
    assert first.image_png is not None
    if skip:
        assert (second.status, second.output, second.image_png) == ("success", NOTE_1, None)
    else:
        assert second.image_png is not None
    asked = await dispatcher.dispatch("c3", "desktop_screenshot", {"fresh": True})
    assert (asked.status, asked.image_png is not None) == ("success", True)


async def test_skipping_is_off_unless_turned_on(tmp_path: Path) -> None:
    assert ComputerUseConfig().skip_unchanged_frames is False
    dispatcher, _ = _dispatcher(tmp_path, MockDesktopDriver())
    register_builtin_handlers(dispatcher, desktop_driver=_mcp(SinceSidecar()))
    for call_id in ("c1", "c2"):
        result = await dispatcher.dispatch(call_id, "desktop_screenshot", {})
        assert result.image_png is not None
