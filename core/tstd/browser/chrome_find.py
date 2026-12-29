"""Which Chrome the agent may use: the person's own, where it usually lies (TD-5591).

Nothing is downloaded and none is shipped. Chrome is taken before Edge,
Chromium and Brave; all four speak the same control protocol. Nothing here
starts a page: a program is only looked for, and asked for its version when
somebody wants to read it.
"""

from __future__ import annotations

import json
import os
import plistlib
import re
import subprocess
import sys
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..logging import get_logger

log = get_logger("tstd.browser")

NOT_FOUND = (
    "No Chrome, Edge, Chromium or Brave was found on this computer. The agent's browser is one "
    "of these, as installed by the person."
)
SNAP_OR_FLATPAK = (
    "The only browser found is a snap or flatpak package, which TST Desk can't drive. "
    "Chrome, Edge, Chromium or Brave from their own packages work."
)
AS_ROOT = "Chrome doesn't run for the administrator (root) with its own protection on."

_VERSION = re.compile(r"\d+(?:\.\d+){1,3}")
#: How long ``--version`` may take on a busy computer.
VERSION_WITHIN_S = 10.0


@dataclass(frozen=True)
class Kind:
    """One make of browser, and where its installer puts it on each system."""

    name: str
    linux: tuple[str, ...]
    #: Names to look for in the folders of PATH, for systems that put it elsewhere.
    commands: tuple[str, ...]
    #: The bundle under an Applications folder; the program inside has the bundle's name.
    mac: str
    #: Below Program Files or the user's own folder for programs.
    windows: str
    #: Where a company's rules for it stand: a folder, a preference name, a registry key.
    rules: tuple[str, str, str]


KINDS: tuple[Kind, ...] = (
    Kind(
        "Google Chrome",
        ("/opt/google/chrome/chrome",),
        ("google-chrome-stable", "google-chrome"),
        "Google Chrome.app",
        r"Google\Chrome\Application\chrome.exe",
        ("/etc/opt/chrome", "com.google.Chrome", r"Google\Chrome"),
    ),
    Kind(
        "Microsoft Edge",
        ("/opt/microsoft/msedge/msedge",),
        ("microsoft-edge-stable", "microsoft-edge"),
        "Microsoft Edge.app",
        r"Microsoft\Edge\Application\msedge.exe",
        ("/etc/opt/edge", "com.microsoft.Edge", r"Microsoft\Edge"),
    ),
    Kind(
        "Chromium",
        (
            "/usr/lib/chromium/chromium",
            "/usr/lib64/chromium-browser/chromium-browser",
            "/usr/lib/chromium-browser/chromium-browser",
        ),
        ("chromium", "chromium-browser"),
        "Chromium.app",
        r"Chromium\Application\chrome.exe",
        ("/etc/chromium", "org.chromium.Chromium", "Chromium"),
    ),
    Kind(
        "Brave",
        ("/opt/brave.com/brave/brave",),
        ("brave-browser-stable", "brave-browser", "brave"),
        "Brave Browser.app",
        r"BraveSoftware\Brave-Browser\Application\brave.exe",
        ("/etc/brave", "com.brave.Browser", r"BraveSoftware\Brave"),
    ),
)


@dataclass(frozen=True)
class Found:
    """The browser to use, or why there is none (``why``, a sentence for the person)."""

    name: str = ""
    program: str = ""
    why: str = ""
    kind: Kind | None = field(default=None, compare=False, repr=False)

    def __bool__(self) -> bool:
        return bool(self.program)


@dataclass(frozen=True)
class System:
    """What the search looks at; a test hands in another system's."""

    platform: str = sys.platform
    env: Mapping[str, str] = field(default_factory=lambda: os.environ)
    home: Path = field(default_factory=Path.home)
    #: Put before every fixed path, for the tests.
    root: Path = Path("/")
    is_root: Callable[[], bool] = lambda: hasattr(os, "geteuid") and os.geteuid() == 0

    def at(self, path: str) -> Path:
        return self.root / path.lstrip("/")


def _snap_or_flatpak(path: Path) -> bool:
    """Whether *path* leads into a snap or flatpak, also by a script that starts one."""
    real = os.path.realpath(path)
    if any(part in real for part in ("/snap/", "/flatpak/")) or real.endswith("/bin/snap"):
        return True
    try:
        with open(real, "rb") as file:
            head = file.read(4096)
    except OSError:
        return False
    return head.startswith(b"#!") and any(w in head for w in (b"/snap/", b"flatpak run"))


def _beside_its_script(path: Path, kind: Kind) -> Path:
    """The program itself where *path* is a start script lying beside it.

    Such a script opens descriptors of its own before it starts the browser.
    """
    real = Path(os.path.realpath(path))
    for usual in kind.linux:
        program = real.with_name(Path(usual).name)
        if program != real and os.access(program, os.X_OK) and program.is_file():
            return program
    return real


def _places(kind: Kind, system: System) -> Iterator[Path]:
    if system.platform == "darwin":
        for folder in (system.at("/Applications"), system.home / "Applications"):
            yield folder / kind.mac / "Contents" / "MacOS" / kind.mac.removesuffix(".app")
    elif system.platform == "win32":
        below = kind.windows.split("\\")
        for name in ("PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "LOCALAPPDATA"):
            programs = next((v for k, v in system.env.items() if k.upper() == name), "")
            if programs:
                yield Path(programs, *below)
    else:
        yield from (system.at(path) for path in kind.linux)
        for name in kind.commands:
            for part in system.env.get("PATH", "").split(os.pathsep):
                if part:
                    yield Path(part) / name


def _usable(path: Path) -> bool:
    try:
        return path.is_file() and os.access(path, os.X_OK)
    except OSError:
        return False


def find_browser(program: str = "", system: System | None = None) -> Found:
    """The browser the agent drives. Blocking: call it off the loop.

    *program* is ``computer_use.browser_program``: a browser in an odd place,
    taken as it is. Empty looks at the usual places.
    """
    system = system or System()
    if system.platform not in ("darwin", "win32") and system.is_root():
        return Found(why=AS_ROOT)
    if program:
        path = Path(program).expanduser()
        if not _usable(path):
            return Found(why=f"The browser named in config.yaml isn't there: {program}")
        kind = next((k for k in KINDS if _is_kind(path, k)), None)
        return _unless_forbidden(kind.name if kind else path.stem, path, kind, system)
    refused = ""
    for kind in KINDS:
        for path in _places(kind, system):
            if not _usable(path):
                continue
            if system.platform not in ("darwin", "win32"):
                if _snap_or_flatpak(path):
                    refused = refused or SNAP_OR_FLATPAK
                    continue
                path = _beside_its_script(path, kind)
            found = _unless_forbidden(kind.name, path, kind, system)
            if found:
                return found
            refused = found.why
            break  # this make is forbidden; another one may not be
    return Found(why=refused or NOT_FOUND)


def _is_kind(path: Path, kind: Kind) -> bool:
    names = {Path(p).name for p in kind.linux} | set(kind.commands)
    names |= {kind.mac.removesuffix(".app")}
    # chrome.exe is Chromium's name too, so its folder decides on Windows.
    windows = str(path).replace("/", "\\").lower().endswith(kind.windows.lower())
    return path.name in names or windows


def _unless_forbidden(name: str, path: Path, kind: Kind | None, system: System) -> Found:
    if kind is not None and remote_control_forbidden(kind, system):
        return Found(why=f"This computer's administrator doesn't allow {name} to be driven.")
    return Found(name=name, program=str(path), kind=kind)


# -- a company's rule against it (RemoteDebuggingAllowed) -------------------


def remote_control_forbidden(kind: Kind, system: System) -> bool:
    """Whether a rule of this computer says ``RemoteDebuggingAllowed: false``."""
    folder, preferences, key = kind.rules
    if system.platform == "darwin":
        name = f"{preferences}.plist"
        managed = system.at("/Library/Managed Preferences")
        rules: Iterable[Any] = (_plist(p) for p in (managed / name, *managed.glob(f"*/{name}")))
    elif system.platform == "win32":
        return _registry_says_no(key)
    else:
        rules = (
            _json(path) for path in sorted(system.at(f"{folder}/policies/managed").glob("*.json"))
        )
    return any(isinstance(r, dict) and r.get("RemoteDebuggingAllowed") is False for r in rules)


def _json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _plist(path: Path) -> Any:
    try:
        return plistlib.loads(path.read_bytes())
    except (OSError, ValueError, plistlib.InvalidFileException):
        return None


def _registry_says_no(key: str) -> bool:
    try:
        import winreg
    except ImportError:
        return False
    registry: Any = winreg
    for hive in (registry.HKEY_LOCAL_MACHINE, registry.HKEY_CURRENT_USER):
        try:
            with registry.OpenKey(hive, rf"SOFTWARE\Policies\{key}") as opened:
                if registry.QueryValueEx(opened, "RemoteDebuggingAllowed")[0] == 0:
                    return True
        except OSError:
            continue
    return False


# -- its version ------------------------------------------------------------


def version_of(found: Found, system: System | None = None) -> str:
    """The browser's version ("159.0.8154.112"), or "" when it can't be told. Blocking."""
    system = system or System()
    path = Path(found.program)
    if system.platform == "win32":
        # chrome.exe --version opens a window there. Its folder is named after it.
        try:
            names = [p.name for p in path.parent.iterdir() if p.is_dir()]
        except OSError:
            return ""
        versions = [n for n in names if _VERSION.fullmatch(n)]
        return max(versions, key=lambda v: [int(n) for n in v.split(".")], default="")
    if system.platform == "darwin":
        info = _plist(path.parent.parent / "Info.plist")
        return str(info.get("CFBundleShortVersionString", "")) if isinstance(info, dict) else ""
    try:
        said = subprocess.run(
            [found.program, "--version"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=VERSION_WITHIN_S,
        ).stdout.decode("utf-8", "replace")
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning("the browser didn't tell its version: %s", type(exc).__name__)
        return ""
    match = _VERSION.search(said)
    return match.group() if match else ""
