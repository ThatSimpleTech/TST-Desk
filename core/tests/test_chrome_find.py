"""Which browser is taken on each system, and when none is (TD-5591)."""

from __future__ import annotations

import json
import plistlib
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tstd.browser import chrome_find
from tstd.browser.chrome_find import (
    AS_ROOT,
    NOT_FOUND,
    SNAP_OR_FLATPAK,
    System,
    find_browser,
    version_of,
)


def system(tmp_path: Path, platform: str = "linux", *, root: bool = False, **env: str) -> System:
    home = tmp_path / "home"
    return System(platform=platform, env=env, home=home, root=tmp_path, is_root=lambda: root)


def program(path: Path, text: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)
    return path


def test_chrome_is_taken_before_the_others(tmp_path: Path) -> None:
    here = system(tmp_path)
    assert find_browser(system=here).why == NOT_FOUND
    edge = program(tmp_path / "opt/microsoft/msedge/msedge")
    assert find_browser(system=here).program == str(edge)
    chrome = program(tmp_path / "opt/google/chrome/chrome")
    found = find_browser(system=here)
    assert (found.name, found.program) == ("Google Chrome", str(chrome))


def test_the_program_beside_the_start_script(tmp_path: Path) -> None:
    script = program(tmp_path / "lib/chromium/chromium-start", "#!/bin/sh")
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin/chromium").symlink_to(script)
    here = system(tmp_path, PATH=str(tmp_path / "bin"))
    assert find_browser(system=here).program == str(script)
    binary = program(tmp_path / "lib/chromium/chromium")
    assert find_browser(system=here).program == str(binary)


def test_a_snap_or_a_flatpak_is_left_out_and_said(tmp_path: Path) -> None:
    program(tmp_path / "snap/bin/chromium")
    here = system(tmp_path, PATH=str(tmp_path / "snap/bin"))
    assert find_browser(system=here).why == SNAP_OR_FLATPAK
    program(tmp_path / "opt/brave.com/brave/brave")
    assert find_browser(system=here).name == "Brave"


def test_macos_looks_in_both_applications_folders(tmp_path: Path) -> None:
    here = system(tmp_path, "darwin")
    inside = "Google Chrome.app/Contents/MacOS/Google Chrome"
    mine = program(here.home / "Applications" / inside)
    assert find_browser(system=here).program == str(mine)
    everyones = program(tmp_path / "Applications" / inside)
    found = find_browser(system=here)
    assert found.program == str(everyones)
    info = everyones.parent.parent / "Info.plist"
    info.write_bytes(plistlib.dumps({"CFBundleShortVersionString": "159.0.1.2"}))
    assert version_of(found, here) == "159.0.1.2"


@pytest.mark.skipif(sys.platform == "win32", reason="builds a Windows path out of this system's")
def test_windows_looks_below_program_files(tmp_path: Path) -> None:
    folder = tmp_path / "Program Files" / "Microsoft" / "Edge" / "Application"
    edge = program(folder / "msedge.exe")
    for version in ("99.0.1.1", "159.0.2.3", "SetupMetrics"):
        (folder / version).mkdir()
    here = system(tmp_path, "win32", ProgramFiles=str(tmp_path / "Program Files"))
    found = find_browser(system=here)
    assert (found.name, found.program) == ("Microsoft Edge", str(edge))
    assert version_of(found, here) == "159.0.2.3"


def test_a_browser_in_an_odd_place(tmp_path: Path) -> None:
    program(tmp_path / "opt/google/chrome/chrome")
    odd = program(tmp_path / "tools/brave")
    here = system(tmp_path)
    found = find_browser(str(odd), here)
    assert (found.name, found.program) == ("Brave", str(odd))
    gone = find_browser(str(tmp_path / "gone"), here)
    assert not gone
    assert "config.yaml" in gone.why


def test_chrome_doesnt_run_for_root(tmp_path: Path) -> None:
    program(tmp_path / "opt/google/chrome/chrome")
    assert find_browser(system=system(tmp_path, root=True)).why == AS_ROOT


def test_a_companys_rule_against_it(tmp_path: Path) -> None:
    program(tmp_path / "opt/google/chrome/chrome")
    here = system(tmp_path)
    rules = tmp_path / "etc/opt/chrome/policies/managed"
    rules.mkdir(parents=True)
    (rules / "a.json").write_text("{ damaged")
    (rules / "b.json").write_text(json.dumps({"RemoteDebuggingAllowed": True}))
    assert find_browser(system=here)
    (rules / "c.json").write_text(json.dumps({"RemoteDebuggingAllowed": False}))
    found = find_browser(system=here)
    assert not found
    assert "administrator doesn't allow Google Chrome" in found.why
    program(tmp_path / "opt/microsoft/msedge/msedge")
    assert find_browser(system=here).name == "Microsoft Edge"


def test_a_companys_rule_on_macos(tmp_path: Path) -> None:
    program(tmp_path / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    rules = tmp_path / "Library/Managed Preferences/ana/com.google.Chrome.plist"
    rules.parent.mkdir(parents=True)
    rules.write_bytes(plistlib.dumps({"RemoteDebuggingAllowed": False}))
    assert "administrator" in find_browser(system=system(tmp_path, "darwin")).why


def test_a_companys_rule_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    class Key:
        def __init__(self, _hive: object, path: str) -> None:
            if path != r"SOFTWARE\Policies\Google\Chrome":
                raise FileNotFoundError(path)

        def __enter__(self) -> Key:
            return self

        def __exit__(self, *_: object) -> None:
            return None

    registry: Any = SimpleNamespace(
        HKEY_LOCAL_MACHINE=1,
        HKEY_CURRENT_USER=2,
        OpenKey=Key,
        QueryValueEx=lambda _key, name: (0, 4) if name == "RemoteDebuggingAllowed" else None,
    )
    monkeypatch.setitem(sys.modules, "winreg", registry)
    chrome, edge = chrome_find.KINDS[:2]
    here = System(platform="win32")
    assert chrome_find.remote_control_forbidden(chrome, here)
    assert not chrome_find.remote_control_forbidden(edge, here)


@pytest.mark.skipif(sys.platform == "win32", reason="runs a shell script")
def test_the_version_on_linux(tmp_path: Path) -> None:
    here = system(tmp_path)
    program(
        tmp_path / "opt/google/chrome/chrome", "#!/bin/sh\necho 'Google Chrome 159.0.8154.112 '"
    )
    assert version_of(find_browser(system=here), here) == "159.0.8154.112"
    program(tmp_path / "opt/google/chrome/chrome", "#!/bin/sh\nexit 1")
    assert version_of(find_browser(system=here), here) == ""
