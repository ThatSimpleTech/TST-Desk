"""CU-01 and CU-02 at the policy layer, the code every driver goes through.

CU-01: the policy file is read on every call, so a server (or the packaged
in-process driver) that started while computer use was on stops acting the
moment Settings turns it Off, and a damaged file reads as Off.

CU-02: the denied apps list covers the pointer, keyboard and screenshot.
A click on a denied window is refused whether or not it is in front; keys
are refused while a denied window is in front; a screenshot blacks out what
shows of denied windows and nothing else.
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
import yaml
from PIL import Image

from tst_cu_mcp import capture, denied, input_control, safety
from tst_cu_mcp.config import policy_path
from tst_cu_mcp.displays import DisplayInfo
from tst_cu_mcp.focus import WindowInfo

DISPLAY = DisplayInfo(
    display_id=1, index=0, x=0, y=0, width=200, height=100, scale=1.0, is_main=True
)


def _window(process: str, x: int, y: int, w: int, h: int, title: str = "") -> WindowInfo:
    return WindowInfo(title=title, process=process, pid=7, x=x, y=y, width=w, height=h)


VAULT = _window("1password", 0, 0, 100, 100, "Vault")
EDITOR = _window("gedit", 50, 0, 150, 100, "notes.txt")


class FakeBackend:
    def __init__(self, windows: list[WindowInfo] | None, front: WindowInfo, scale: int = 1):
        self.windows = windows
        self.front = front
        self.scale = scale
        self.acts: list[str] = []
        self.cursor = (10, 10)

    def list_displays(self) -> list[DisplayInfo]:
        return [DISPLAY]

    def visible_windows(self) -> list[WindowInfo] | None:
        return self.windows

    def foreground_window(self) -> WindowInfo:
        return self.front

    def cursor_position(self) -> tuple[int, int]:
        return self.cursor

    def capture_png(self, rect: tuple[int, int, int, int]) -> bytes:
        img = Image.new("RGB", (rect[2] * self.scale, rect[3] * self.scale), (255, 255, 255))
        out = BytesIO()
        img.save(out, format="PNG")
        return out.getvalue()

    def __getattr__(self, name: str) -> Any:
        def act(*_args: Any, **_kwargs: Any) -> None:
            if name != "parse_key_combo":  # validation, not an action
                self.acts.append(name)

        return act


@pytest.fixture
def backend(monkeypatch: pytest.MonkeyPatch) -> FakeBackend:
    # The editor is in front; the vault is behind it, its left half showing.
    made = FakeBackend([EDITOR, VAULT], front=EDITOR)
    monkeypatch.setattr("tst_cu_mcp.backends.get_backend", lambda platform=None: made)
    monkeypatch.setattr(input_control, "get_backend", lambda platform=None: made)
    monkeypatch.setattr(input_control, "list_displays", lambda: [DISPLAY])
    monkeypatch.setattr(capture, "list_displays", lambda: [DISPLAY])
    monkeypatch.setattr("tst_cu_mcp.focus.foreground_window", lambda: made.front)
    return made


def _policy(**fields: Any) -> None:
    body: dict[str, Any] = {
        "actuation": {"enabled": fields.get("enabled", True)},
        "mode": "full_control",
        "scoping": {"denied_apps": fields.get("denied", [])},
    }
    policy_path().write_text(yaml.safe_dump(body), encoding="utf-8")


def _pixels(png: bytes) -> Image.Image:
    return Image.open(BytesIO(png)).convert("RGB")


def test_turning_computer_use_off_stops_a_running_server(backend: FakeBackend) -> None:
    _policy(enabled=True)
    input_control.click(120, 50)
    assert backend.acts == ["click"]
    _policy(enabled=False)  # Settings writes Off while the server runs
    with pytest.raises(safety.KillSwitchEngaged):
        input_control.click(120, 50)
    with pytest.raises(safety.KillSwitchEngaged):
        capture.capture()
    assert backend.acts == ["click"]


def test_a_damaged_policy_file_reads_as_off(backend: FakeBackend) -> None:
    policy_path().write_text("actuation: [not, a, mapping\n", encoding="utf-8")
    with pytest.raises(safety.KillSwitchEngaged):
        input_control.type_text("hello")
    assert backend.acts == []


def test_a_click_on_a_denied_window_behind_the_front_one_is_refused(
    backend: FakeBackend,
) -> None:
    _policy(denied=["1Password"])
    with pytest.raises(denied.DeniedAppError, match="1password"):
        input_control.click(20, 50)  # the vault's visible left half
    input_control.click(120, 50)  # the editor, in front of the vault
    assert backend.acts == ["click"]


def test_a_click_on_a_denied_window_in_front_is_refused(backend: FakeBackend) -> None:
    _policy(denied=["gedit"])
    with pytest.raises(denied.DeniedAppError):
        input_control.click(120, 50)
    with pytest.raises(denied.DeniedAppError):
        input_control.move_mouse(120, 50)
    assert backend.acts == []


def test_keys_and_scroll_follow_their_own_target(backend: FakeBackend) -> None:
    _policy(denied=["notes.txt"])  # matched on the title
    with pytest.raises(denied.DeniedAppError):
        input_control.type_text("secret")
    with pytest.raises(denied.DeniedAppError):
        input_control.press_keys("ctrl+a")
    # The wheel goes to the window under the pointer: the vault, not denied.
    backend.cursor = (20, 50)
    input_control.scroll(0, -3)
    backend.cursor = (120, 50)
    with pytest.raises(denied.DeniedAppError):
        input_control.scroll(0, -3)
    assert backend.acts == ["scroll"]


def test_an_unlistable_desktop_refuses_while_the_list_is_not_empty(
    backend: FakeBackend,
) -> None:
    backend.windows = None  # Wayland
    _policy(denied=[])
    input_control.click(20, 50)
    _policy(denied=["1password"])
    with pytest.raises(denied.DeniedAppError, match="cannot say"):
        input_control.click(20, 50)
    with pytest.raises(denied.DeniedAppError):
        capture.capture()
    assert backend.acts == ["click"]


@pytest.mark.parametrize("scale", [1, 2])
def test_a_screenshot_blacks_out_only_what_shows_of_a_denied_app(
    backend: FakeBackend, scale: int
) -> None:
    backend.scale = scale
    _policy(denied=["1password"])
    shot = _pixels(capture.capture(max_long_edge=10_000).png_bytes)
    assert shot.size == (200 * scale, 100 * scale)
    assert shot.getpixel((10 * scale, 50 * scale)) == (0, 0, 0)  # vault, showing
    assert shot.getpixel((49 * scale, 99 * scale)) == (0, 0, 0)
    assert shot.getpixel((60 * scale, 50 * scale)) == (255, 255, 255)  # editor over vault
    assert shot.getpixel((190 * scale, 50 * scale)) == (255, 255, 255)


def test_no_denied_window_on_screen_leaves_the_capture_untouched(
    backend: FakeBackend,
) -> None:
    _policy(denied=["keepass"])
    raw = backend.capture_png((0, 0, 200, 100))
    assert denied.redact(raw, (0, 0, 200, 100)) == raw


def test_the_file_is_not_parsed_again_when_it_has_not_changed(
    backend: FakeBackend, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _policy(enabled=True)
    parsed: list[Path | None] = []
    from tst_cu_mcp import config

    real = config.load_config

    def counting(path: Path | None = None) -> Any:
        parsed.append(path)
        return real(path)

    monkeypatch.setattr(config, "load_config", counting)
    for _ in range(5):
        input_control.move_mouse(120, 50)
    assert len(parsed) == 1


def test_the_macos_list_keeps_input_windows_in_order_and_drops_the_ring() -> None:
    from tst_cu_mcp.backends.darwin import on_screen_windows

    def entry(owner: str, layer: int, alpha: float = 1.0, size: int = 300) -> dict[str, Any]:
        return {
            "kCGWindowOwnerName": owner,
            "kCGWindowOwnerPID": 1,
            "kCGWindowLayer": layer,
            "kCGWindowAlpha": alpha,
            "kCGWindowBounds": {"X": 0, "Y": 0, "Width": size, "Height": size},
        }

    listing = [
        entry("TST Desk ring", 1000),  # full-screen session ring, screen-saver level
        entry("Control Center", 25),
        entry("Finder", 0, alpha=0.0),
        entry("Safari", 0),
        entry("Holder", 0, size=1),
        entry("1Password", 3),
    ]
    assert [w.process for w in on_screen_windows(listing)] == ["Safari", "1Password"]
