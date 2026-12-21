"""DeskDive as the desktop backend, end to end over a fake ``deskdive mcp``.

The fake (``fixtures/fake_deskdive.py``) speaks DeskDive's stdio wire
format and logs each call with the desktop pixel a point resolved to by
DeskDive's own rule, so these tests check what DeskDive would do with what
the driver sends, without the real binary.
"""

from __future__ import annotations

import asyncio
import base64
import json
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pydantic
import pytest

from tstd.config import ComputerUseConfig, ModelConfig
from tstd.daemon import Daemon
from tstd.desktop import DeskDiveDesktopDriver, DesktopError, McpDesktopDriver, MockDesktopDriver
from tstd.desktop.deskdive import KILLED
from tstd.desktop.deskdive_wire import chord
from tstd.desktop.factory import desktop_driver_from_config
from tstd.peer_policy import classify
from tstd.tools.desktop import desktop_click, desktop_screenshot
from tstd.ws import WebSocketServer

FAKE = Path(__file__).parent / "fixtures" / "fake_deskdive.py"
NOTE_1 = (
    "The screen was captured again just now and is the same as your last screenshot (frame 1), "
    "so the picture is not sent again. This counts as looking at the screen. To get the "
    "picture anyway, call desktop_screenshot with fresh: true."
)


class FakeDeskDive:
    def __init__(self, tmp_path: Path) -> None:
        self.state_path = tmp_path / "deskdive-state.json"
        self.log_path = tmp_path / "deskdive-log.jsonl"
        self.state: dict[str, Any] = {
            "state": "ready",
            "screen": "a",
            "bounds": {"x": 0, "y": 0, "width": 3136, "height": 1960},
            "window": {"id": "w1", "title": "Notes - todo", "app": "Notes", "bounds": None},
            "monitors": [
                {"id": "m1", "bounds": {"x": 0, "y": 0, "width": 3136, "height": 1960}},
                {"id": "m2", "bounds": {"x": 3136, "y": 0, "width": 1920, "height": 1080}},
            ],
            "pointer": None,
        }
        self.set()

    def set(self, **changes: Any) -> None:
        self.state.update(changes)
        self.state_path.write_text(json.dumps(self.state), encoding="utf-8")

    def argv(self) -> list[str]:
        return [sys.executable, str(FAKE), str(self.state_path), str(self.log_path)]

    def calls(self, tool: str) -> list[dict[str, Any]]:
        if not self.log_path.exists():
            return []
        entries = [json.loads(line) for line in self.log_path.read_text().splitlines()]
        return [entry for entry in entries if entry["tool"] == tool]


@pytest.fixture
def fake(tmp_path: Path) -> FakeDeskDive:
    return FakeDeskDive(tmp_path)


@pytest.fixture
async def driver(fake: FakeDeskDive) -> AsyncIterator[DeskDiveDesktopDriver]:
    drv = DeskDiveDesktopDriver(fake.argv(), platform="linux")
    try:
        yield drv
    finally:
        await drv.aclose()


# ── Backend selection ──────────────────────────────────────────────────


def _config(**computer_use: Any) -> ModelConfig:
    return ModelConfig(computer_use=ComputerUseConfig(**computer_use))


def test_default_backend_is_unchanged() -> None:
    cu = ComputerUseConfig()
    assert (cu.backend, cu.skip_unchanged_frames) == ("tst-cu-mcp", False)
    assert isinstance(desktop_driver_from_config(_config()), MockDesktopDriver)
    live = desktop_driver_from_config(_config(command="tst-cu-mcp --stdio"))
    assert isinstance(live, McpDesktopDriver)
    assert live._command == ["tst-cu-mcp", "--stdio"]


def test_deskdive_backend_runs_deskdive_mcp_or_the_command() -> None:
    plain = desktop_driver_from_config(_config(backend="deskdive"))
    assert isinstance(plain, DeskDiveDesktopDriver)
    assert plain._command == ["deskdive", "mcp"]
    named = desktop_driver_from_config(_config(backend="deskdive", command="/opt/dd/deskdive mcp"))
    assert isinstance(named, DeskDiveDesktopDriver)
    assert named._command == ["/opt/dd/deskdive", "mcp"]


def test_an_unknown_backend_is_a_config_error() -> None:
    with pytest.raises(pydantic.ValidationError):
        ComputerUseConfig(backend="other")  # type: ignore[arg-type]


async def test_a_missing_deskdive_says_how_to_fix_it(tmp_path: Path) -> None:
    drv = DeskDiveDesktopDriver([str(tmp_path / "no-such-deskdive"), "mcp"])
    try:
        with pytest.raises(DesktopError) as exc:
            await drv.screenshot()
        assert "computer_use.command" in exc.value.message
    finally:
        await drv.aclose()


# ── Screenshots and points ─────────────────────────────────────────────


async def test_screenshot_is_a_png_at_the_capped_size(
    fake: FakeDeskDive, driver: DeskDiveDesktopDriver
) -> None:
    body = json.loads(await driver.screenshot())
    png = base64.b64decode(body["png_base64"])
    assert png.startswith(b"\x89PNG")
    assert (body["width"], body["height"]) == (1568, 980)
    (call,) = fake.calls("desktop_observe")
    assert call["args"] == {"max_size": [1568, 1568]}


async def test_points_are_fractions_of_the_frame_on_a_desktop_left_of_the_origin(
    fake: FakeDeskDive, driver: DeskDiveDesktopDriver
) -> None:
    fake.set(bounds={"x": -1920, "y": -200, "width": 3841, "height": 1081})
    body = json.loads(await driver.screenshot())
    assert (body["width"], body["height"]) == (1568, 441)
    await driver.click(783.5, 220)
    await driver.click(1568, 441)  # the far edge of the image is the last pixel
    first, edge = fake.calls("desktop_act")
    assert first["args"] == {
        "action": {
            "click": {"target": {"point": {"x": 0.5, "y": 0.5}}, "button": "left", "count": 1}
        },
        "post_action": "client_managed",
    }
    assert first["pixel"] == [0, 340]
    assert edge["pixel"] == [1920, 880]


async def test_a_point_off_the_image_or_before_a_screenshot_is_refused(
    fake: FakeDeskDive, driver: DeskDiveDesktopDriver
) -> None:
    with pytest.raises(DesktopError) as early:
        await driver.click(10, 10)
    assert early.value.code == "bad_point"
    await driver.screenshot()
    with pytest.raises(DesktopError) as off:
        await driver.click(1569, 10)
    assert off.value.code == "bad_point"
    assert fake.calls("desktop_act") == []


async def test_display_index_picks_deskdive_monitor_in_its_order(
    fake: FakeDeskDive, driver: DeskDiveDesktopDriver
) -> None:
    body = json.loads(await driver.screenshot(display=1))
    assert (body["width"], body["height"]) == (1568, 882)
    learn, shot = fake.calls("desktop_observe")
    assert "monitor_id" not in learn["args"]
    assert shot["args"]["monitor_id"] == "m2"
    with pytest.raises(DesktopError) as exc:
        await driver.screenshot(display=5)
    assert exc.value.code == "bad_display"


async def test_scroll_is_vertical_wheel_steps_at_a_point(
    fake: FakeDeskDive, driver: DeskDiveDesktopDriver
) -> None:
    fake.set(pointer={"x": 0.25, "y": 0.75})
    await driver.screenshot()
    await driver.scroll(dy=-3)  # at the pointer the capture saw
    await driver.scroll(dy=2, x=0, y=0)
    with pytest.raises(DesktopError) as sideways:
        await driver.scroll(dx=4)
    assert sideways.value.code == "unsupported"
    at_pointer, at_point = fake.calls("desktop_act")
    assert at_pointer["args"]["action"]["scroll"] == {
        "target": {"point": {"x": 0.25, "y": 0.75}},
        "delta": -3,
    }
    assert at_point["args"]["action"]["scroll"]["delta"] == 2
    assert at_point["pixel"] == [0, 0]


# ── Keys ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("combo", "platform", "names"),
    [
        ("ctrl+s", "linux", ["Ctrl", "s"]),
        ("return", "win32", ["Enter"]),
        ("alt+tab", "linux", ["Alt", "Tab"]),
        ("cmd+c", "darwin", ["Cmd", "c"]),
        ("cmd+c", "win32", ["Ctrl", "c"]),
        ("option+left", "darwin", ["Alt", "Left"]),
        ("delete", "darwin", ["Backspace"]),
        ("forward_delete", "linux", ["Delete"]),
        ("ctrl+shift+leftbracket", "linux", ["Ctrl", "Shift", "["]),
        ("F5", "linux", ["F5"]),
        ("escape", "linux", ["Escape"]),
        ("pagedown", "linux", ["PageDown"]),
        ("ArrowUp", "linux", ["arrowup"]),
    ],
)
def test_key_combos_become_deskdive_chords(combo: str, platform: str, names: list[str]) -> None:
    assert chord(combo, platform) == names


async def test_press_keys_sends_a_chord_without_post_action(
    fake: FakeDeskDive, driver: DeskDiveDesktopDriver
) -> None:
    out = json.loads(await driver.press_keys("ctrl+s"))
    assert out["pressed"] == "ctrl+s"
    (call,) = fake.calls("desktop_act")
    assert call["args"] == {"action": {"key": {"chord": ["Ctrl", "s"]}}}
    with pytest.raises(DesktopError):
        await driver.press_keys(" + ")


async def test_typed_text_is_sent_and_not_echoed(
    fake: FakeDeskDive, driver: DeskDiveDesktopDriver
) -> None:
    out = await driver.type_text("hunter2")
    assert "hunter2" not in out
    assert json.loads(out)["typed_chars"] == 7
    (call,) = fake.calls("desktop_act")
    assert call["args"] == {"action": {"text": "hunter2"}}


# ── Focus guard and kill-switch ────────────────────────────────────────


async def test_expect_window_reads_a_fresh_capture(
    fake: FakeDeskDive, driver: DeskDiveDesktopDriver
) -> None:
    await driver.screenshot()
    await driver.click(10, 10, expect_window="notes")
    fake.set(window={"id": "w2", "title": "Inbox", "app": "Mail", "bounds": None})
    with pytest.raises(DesktopError) as exc:
        await driver.click(10, 10, expect_window="notes")
    assert exc.value.code == "focus_mismatch"
    assert "Inbox" in exc.value.message
    await driver.click(10, 10, expect_window="Dock")  # a system surface: no check
    assert len(fake.calls("desktop_act")) == 2


async def test_kill_switch_refuses_actions_but_not_screenshots(
    fake: FakeDeskDive, driver: DeskDiveDesktopDriver
) -> None:
    driver.set_killed(True)
    await driver.screenshot()
    with pytest.raises(DesktopError) as exc:
        await driver.click(1, 1)
    assert exc.value.code == "cu_killed"
    assert fake.calls("desktop_act") == []


async def test_foreground_window_comes_from_deskdive(driver: DeskDiveDesktopDriver) -> None:
    assert await driver.foreground_window() == {"app": "Notes", "title": "Notes - todo"}


# ── TST Desk's Stop stops DeskDive too; Resume starts a fresh one ──────


async def _stopped(driver: DeskDiveDesktopDriver) -> None:
    """Wait for the session_stop that set_killed(True) sent."""
    assert driver._stop_task is not None
    await driver._stop_task


async def test_stop_sends_session_stop_once(fake: FakeDeskDive, tmp_path: Path) -> None:
    daemon = Daemon(data_dir=tmp_path / "data")
    drv = DeskDiveDesktopDriver(fake.argv(), platform="linux")
    daemon.desktop_driver = drv
    try:
        await drv.screenshot()
        daemon.set_computer_use_killed(True, write_file=False)
        await _stopped(drv)
        first = drv._stop_task
        daemon.set_computer_use_killed(True, write_file=False)
        drv.set_killed(True)
        assert drv._stop_task is first
        for attempt in (drv.click(5, 5), drv.screenshot()):
            with pytest.raises(DesktopError) as exc:
                await attempt
            # DeskDive refuses the capture as stopped; the model hears TST Desk's Stop.
            assert (exc.value.code, exc.value.message) == ("cu_killed", KILLED)
        assert len(fake.calls("session_stop")) == 1
    finally:
        await drv.aclose()


async def test_stop_before_deskdive_started_starts_nothing(
    fake: FakeDeskDive, driver: DeskDiveDesktopDriver
) -> None:
    driver.set_killed(True)
    assert driver._stop_task is None
    driver.set_killed(False)
    await driver.screenshot()
    assert fake.calls("session_stop") == []


async def test_a_failed_session_stop_still_refuses(
    fake: FakeDeskDive, driver: DeskDiveDesktopDriver, caplog: pytest.LogCaptureFixture
) -> None:
    fake.set(stop_fails=True)
    await driver.screenshot()
    driver.set_killed(True)
    await _stopped(driver)
    assert "session_stop failed" in caplog.text
    assert len(fake.calls("session_stop")) == 1
    with pytest.raises(DesktopError) as exc:
        await driver.click(5, 5)
    assert exc.value.code == "cu_killed"
    assert fake.calls("desktop_act") == []


async def test_resume_starts_a_fresh_deskdive(
    fake: FakeDeskDive, driver: DeskDiveDesktopDriver
) -> None:
    await driver.screenshot()
    driver.set_killed(True)
    await _stopped(driver)
    driver.set_killed(False)
    with pytest.raises(DesktopError) as early:
        await driver.click(5, 5)  # the frame from before Stop no longer places points
    assert early.value.code == "bad_point"
    await driver.screenshot()
    out = json.loads(await driver.click(783.5, 490))
    assert out["deskdive"]["status"] == "executed"
    before, after = (call["pid"] for call in fake.calls("desktop_observe"))
    assert before != after
    assert fake.calls("desktop_act")[0]["pid"] == after


async def test_resume_with_a_resident_deskdive_says_resume_it_there(
    fake: FakeDeskDive, driver: DeskDiveDesktopDriver
) -> None:
    fake.set(resident=True)
    await driver.screenshot()
    driver.set_killed(True)
    await _stopped(driver)
    driver.set_killed(False)
    with pytest.raises(DesktopError) as exc:
        await driver.screenshot()
    assert exc.value.code == "deskdive_terminated"
    assert "press Resume in DeskDive" in exc.value.message


async def test_other_drivers_send_nothing_on_stop() -> None:
    sent: list[str] = []

    class _Client:
        running = True

        async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
            sent.append(name)
            return {}

    mcp = McpDesktopDriver(["tst-cu-mcp"], platform="linux", client=_Client())  # type: ignore[arg-type]
    mock = MockDesktopDriver()
    for drv in (mcp, mock):
        drv.set_killed(True)
        drv.set_killed(False)
        drv.set_killed(True)
    await asyncio.sleep(0)
    assert sent == []
    assert mock.calls == []


# ── DeskDive's states reach the model as plain refusals ────────────────


@pytest.mark.parametrize("state", ["paused", "terminated", "editing", "reviewing"])
async def test_blocked_states_say_what_happened_and_not_to_retry(
    fake: FakeDeskDive, driver: DeskDiveDesktopDriver, state: str
) -> None:
    await driver.screenshot()
    fake.set(state=state)
    for attempt in (driver.click(5, 5), driver.screenshot()):
        with pytest.raises(DesktopError) as exc:
            await attempt
        assert exc.value.code == f"deskdive_{state}"
        assert exc.value.message.startswith("Nothing was done: ")
        assert "Do not try again" in exc.value.message
        assert "Action rejected" not in exc.value.message


async def test_busy_says_another_controller_has_it(
    fake: FakeDeskDive, driver: DeskDiveDesktopDriver
) -> None:
    await driver.screenshot()
    fake.set(busy=True)
    with pytest.raises(DesktopError) as exc:
        await driver.click(5, 5)
    assert exc.value.code == "deskdive_busy"
    assert "another controller" in exc.value.message
    assert "Do not keep trying" in exc.value.message


async def test_an_action_held_for_confirm_has_not_run(
    fake: FakeDeskDive, driver: DeskDiveDesktopDriver
) -> None:
    await driver.screenshot()
    fake.set(act_status="reviewing")
    out = json.loads(await driver.click(5, 5))
    held = out["deskdive"]
    assert (held["status"], held["ran"]) == ("awaiting_confirmation", False)
    assert "press Confirm" in held["message"]
    assert "Do not send it again" in held["message"]
    assert "phone" not in held["message"]


async def test_confirm_text_says_when_nobody_is_at_this_computer(fake: FakeDeskDive) -> None:
    away = [True]
    drv = DeskDiveDesktopDriver(fake.argv(), platform="linux", person_away=lambda: away[0])
    try:
        await drv.screenshot()
        fake.set(act_status="reviewing")
        held = json.loads(await drv.click(5, 5))["deskdive"]
        assert "connected from a phone or another computer" in held["message"]
        fake.set(state="reviewing")
        with pytest.raises(DesktopError) as exc:
            await drv.click(5, 5)
        assert "connected from a phone or another computer" in exc.value.message
    finally:
        await drv.aclose()


async def test_stale_and_failed_actions_say_nothing_ran(
    fake: FakeDeskDive, driver: DeskDiveDesktopDriver
) -> None:
    await driver.screenshot()
    fake.set(act_status="nack", reason="Stale observation")
    with pytest.raises(DesktopError) as stale:
        await driver.click(5, 5)
    assert stale.value.code == "deskdive_stale"
    assert "Take a new screenshot" in stale.value.message
    fake.set(act_status="failed", reason="Focused window is no longer a browser")
    with pytest.raises(DesktopError) as failed:
        await driver.press_keys("ctrl+l")
    assert "no longer a browser" in failed.value.message


async def test_typing_after_a_click_catches_up_with_the_screen(
    fake: FakeDeskDive, driver: DeskDiveDesktopDriver
) -> None:
    fake.set(stale_after_act=True)
    await driver.screenshot(unchanged_ok=True)
    await driver.click(10, 10)
    typed = json.loads(await driver.type_text("hello"))
    assert typed["deskdive"]["status"] == "executed"
    acts = fake.calls("desktop_act")
    assert [("nack" in a, next(iter(a["args"]["action"]))) for a in acts] == [
        (False, "click"),
        (True, "text"),
        (False, "text"),
    ]
    # The catch-up capture is never passed off as the model's frame.
    assert json.loads(await driver.screenshot(unchanged_ok=True)).get("png_base64")
    keys = json.loads(await driver.press_keys("return"))
    assert keys["deskdive"]["status"] == "executed"


async def test_a_click_on_a_screen_that_moved_on_is_still_refused(
    fake: FakeDeskDive, driver: DeskDiveDesktopDriver
) -> None:
    fake.set(stale_after_act=True)
    await driver.screenshot()
    await driver.click(10, 10)
    with pytest.raises(DesktopError) as stale:
        await driver.click(20, 20)
    assert stale.value.code == "deskdive_stale"
    assert "Take a new screenshot" in stale.value.message
    assert len(fake.calls("desktop_act")) == 2


def test_everyone_elsewhere_is_only_phones_and_other_computers(tmp_path: Path) -> None:
    server = WebSocketServer(tmp_path)
    assert server.everyone_elsewhere() is False  # nobody connected
    server._peers[object()] = classify(True, "phone", ["viewer"])  # type: ignore[index]
    assert server.everyone_elsewhere() is True
    server._peers[object()] = classify(False, None, ["viewer", "local_card"])  # type: ignore[index]
    assert server.everyone_elsewhere() is False


# ── Unchanged frames ───────────────────────────────────────────────────


async def test_an_unchanged_screen_is_a_note_not_an_image(
    fake: FakeDeskDive, driver: DeskDiveDesktopDriver
) -> None:
    first = json.loads(await desktop_screenshot(object(), driver, skip_unchanged=True))
    assert first["frame"] == 1
    assert await desktop_screenshot(object(), driver, skip_unchanged=True) == NOTE_1
    fake.set(screen="b")
    third = json.loads(await desktop_screenshot(object(), driver, skip_unchanged=True))
    assert "png_base64" in third
    sent = [call["args"].get("since_observation_id") for call in fake.calls("desktop_observe")]
    assert sent == [None, 1, 2]
    # The frame the model holds still places its points.
    await desktop_click(object(), 783.5, 490, driver)
    assert fake.calls("desktop_act")[0]["args"]["action"]["click"]["target"]["point"]["x"] == 0.5


async def test_fresh_sends_the_image_of_an_unchanged_screen(
    fake: FakeDeskDive, driver: DeskDiveDesktopDriver
) -> None:
    await desktop_screenshot(object(), driver, skip_unchanged=True)
    body = json.loads(await desktop_screenshot(object(), driver, fresh=True, skip_unchanged=True))
    assert "png_base64" in body
    note = await desktop_screenshot(object(), driver, skip_unchanged=True)
    assert note == NOTE_1.replace("frame 1", f"frame {body['frame']}")
    assert ["since_observation_id" in call["args"] for call in fake.calls("desktop_observe")] == [
        False,
        False,
        True,
    ]


async def test_turned_off_every_screenshot_is_an_image(
    fake: FakeDeskDive, driver: DeskDiveDesktopDriver
) -> None:
    for _ in range(2):
        body = json.loads(await desktop_screenshot(object(), driver, skip_unchanged=False))
        assert "png_base64" in body
    sent = [call["args"].get("since_observation_id") for call in fake.calls("desktop_observe")]
    assert sent == [None, None]


async def test_a_change_only_a_window_check_saw_still_sends_an_image(
    fake: FakeDeskDive, driver: DeskDiveDesktopDriver
) -> None:
    await desktop_screenshot(object(), driver, skip_unchanged=True)
    fake.set(screen="b")
    await driver.foreground_window()  # captures the new screen; the model never sees it
    body = json.loads(await desktop_screenshot(object(), driver, skip_unchanged=True))
    assert "png_base64" in body
