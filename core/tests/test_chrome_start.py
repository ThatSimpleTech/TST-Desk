"""How the agent's Chrome is started, and what is kept between two starts (TD-5591)."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from tstd.browser import chrome_start
from tstd.browser.chrome_start import (
    Choice,
    Choices,
    browser_env,
    clear_leftovers,
    drawn_by_card,
    flags_for,
    linux_card,
    new_run_folder,
    ways_to_draw,
)


@pytest.mark.parametrize("drawing", ["plain", "vulkan", "software"])
def test_its_protection_stays_on_and_nothing_listens(drawing: chrome_start.Drawing) -> None:
    flags = flags_for(drawing)
    assert not any("sandbox" in flag for flag in flags)
    assert not any(flag.startswith("--remote-debugging-port") for flag in flags)
    assert "--remote-debugging-pipe" in flags
    assert "--password-store=basic" in flags
    assert "--use-mock-keychain" in flags
    assert len([flag for flag in flags if flag.startswith("--enable-features=")]) == 1
    assert len([flag for flag in flags if flag.startswith("--disable-features=")]) == 1


def test_the_weaker_drawing_is_only_asked_for_without_a_card() -> None:
    weaker = "--enable-unsafe-swiftshader"
    assert weaker in flags_for("software")
    assert weaker not in flags_for("plain") + flags_for("vulkan")


@pytest.mark.parametrize(
    ("renderer", "card"),
    [
        ("", False),
        ("ANGLE (Google, Vulkan 1.3.0 (SwiftShader Device (Subzero)), SwiftShader driver)", False),
        ("ANGLE (Mesa, llvmpipe (LLVM 17.0.6, 256 bits), OpenGL 4.5)", False),
        ("ANGLE (Microsoft, Microsoft Basic Render Driver Direct3D11 vs_5_0)", False),
        ("ANGLE (Apple, ANGLE Metal Renderer: Apple M4, Unspecified Version)", True),
        ("ANGLE (Intel, Mesa Intel(R) UHD Graphics 620 (KBL GT2), OpenGL 4.6)", True),
    ],
)
def test_who_draws(renderer: str, card: bool) -> None:
    assert drawn_by_card(renderer) is card


def test_what_is_tried_on_each_system(tmp_path: Path) -> None:
    assert ways_to_draw("linux", tmp_path) == ("software",)
    (tmp_path / "dri").mkdir()
    (tmp_path / "dri" / "card0").touch()
    assert not linux_card(tmp_path)  # a screen, but nothing that draws
    (tmp_path / "dri" / "renderD128").touch()
    assert ways_to_draw("linux", tmp_path) == ("plain", "vulkan", "software")
    assert ways_to_draw("darwin") == ways_to_draw("win32") == ("plain", "software")


def test_the_apps_packaging_doesnt_reach_the_browser() -> None:
    env = {"LD_LIBRARY_PATH": "/tmp/.mount_x/usr/lib", "APPDIR": "/tmp/.mount_x", "HOME": "/h"}
    given = browser_env(env)
    assert given["HOME"] == "/h"
    assert "/tmp/.mount_x" not in given.get("LD_LIBRARY_PATH", "")
    assert env["LD_LIBRARY_PATH"] == "/tmp/.mount_x/usr/lib"  # the engine's own is left alone


def test_the_choice_is_for_one_program(tmp_path: Path) -> None:
    choices = Choices(tmp_path)
    assert choices.read("/a") is None
    choices.write(Choice("/a", "1.2", "vulkan"))
    assert choices.read("/a") == Choice("/a", "1.2", "vulkan")
    assert choices.read("/b") is None
    for damaged in ("", "[]", '{"program": "/a"}', '{"program":"/a","version":"1","drawing":"x"}'):
        choices.path.write_text(damaged)
        assert choices.read("/a") is None


def test_what_a_killed_engine_left_is_deleted(tmp_path: Path) -> None:
    left = new_run_folder(tmp_path)
    (left / "profile").mkdir()
    (left / "profile" / "Cookies").write_text("somebody's")
    clear_leftovers(tmp_path)
    until = time.monotonic() + 10
    while left.exists() and time.monotonic() < until:
        time.sleep(0.01)
    assert not left.exists()
    clear_leftovers(tmp_path / "nothing here")
