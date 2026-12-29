"""How the agent's Chrome is started, and what draws in it (TD-5591).

It starts without a window, with an empty profile of its own that is thrown
away afterwards, and with Chrome's protection of the computer on: there is no
``--no-sandbox`` here, whatever a page or a system may need.

What draws is tried once and kept in ``browser.json``: plainly; on Linux,
where a card is there but wasn't used, with Vulkan; otherwise by software,
without which Chrome shows no 3D at all.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sys
import tempfile
import threading
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

from ..launch_env import restore_user_environment
from ..logging import get_logger
from .chrome_files import SITES

log = get_logger("tstd.browser")

Drawing = Literal["plain", "vulkan", "software"]

#: How long a browser may take until it says its first word. On a computer
#: with all its processors busy it took eight seconds.
START_WITHIN_S = 60.0
#: Where profiles lie, and what draws, below the data folder.
RUN_FOLDER = "browser-run"
CHOICE_FILE = "browser.json"

FLAGS: tuple[str, ...] = (
    "--headless=new",
    "--remote-debugging-pipe",
    "--no-startup-window",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-search-engine-choice-screen",
    # Its passwords would go to the person's key store.
    "--password-store=basic",
    "--use-mock-keychain",
    # Nothing goes to the net but what a page asks for (measured with its net log).
    "--disable-background-networking",
    "--disable-component-update",
    "--disable-domain-reliability",
    "--disable-sync",
    "--no-pings",
    "--disable-breakpad",
    "--disable-extensions",
    "--disable-component-extensions-with-background-pages",
    "--mute-audio",
    # A page that was left is gone. Kept for the way back, it could be given what the
    # next page asked for.
    "--disable-back-forward-cache",
    # The files of a folder have an address that only the driver answers. What it
    # isn't asked about (a worker's script, a page fetched ahead) finds nobody.
    f"--host-resolver-rules=MAP *.{SITES} ~NOTFOUND",
)
#: For a browser that reaches nothing (TD-5592). All it asks for, servers of this computer
#: too, has to go by a proxy that isn't there. It isn't even looked for, since the rule for
#: names counts for its number as well. What doesn't go by a proxy (a call's sound and
#: picture, QUIC) is off.
NO_NET: tuple[str, ...] = (
    "--proxy-server=http://127.0.0.1:1",
    "--proxy-bypass-list=<-loopback>",
    "--host-resolver-rules=MAP * ~NOTFOUND",
    # Its name today, and what it was called before.
    "--webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--disable-quic",
)
#: Each of these asks Google for something at the start, page or no page.
FEATURES_OFF: tuple[str, ...] = (
    "AimEnabled",
    "MediaRouter",
    "NetworkTimeServiceQuerying",
    "OptimizationHints",
    "PreconnectToSearch",
    "PreconnectToSearchDesktop",
    "SafeBrowsingHashPrefixRealTimeLookups",
    "Translate",
)
#: Without cookies of Google's it doesn't ask which accounts are signed in.
FEATURES_ON: tuple[str, ...] = ("SkipListAccountsWithoutGaiaCookies",)

#: Names in a drawing program's own description that mean "the processor draws".
SOFTWARE_NAMES = ("swiftshader", "llvmpipe", "softpipe", "software", "basic render")


def flags_for(drawing: Drawing) -> list[str]:
    """Every flag but the profile's, for one way of drawing."""
    flags, on = list(FLAGS), list(FEATURES_ON)
    if drawing == "vulkan":
        flags += ["--use-angle=vulkan", "--disable-vulkan-surface", "--ignore-gpu-blocklist"]
        on.append("Vulkan")
    elif drawing == "software":
        flags += ["--disable-gpu", "--enable-unsafe-swiftshader"]
    off = ",".join(FEATURES_OFF)
    return [*flags, f"--enable-features={','.join(on)}", f"--disable-features={off}"]


def drawn_by_card(renderer: str) -> bool:
    """Whether *renderer*, what a page says draws its 3D, is a graphics card."""
    return bool(renderer) and not any(name in renderer.lower() for name in SOFTWARE_NAMES)


def linux_card(dev: Path = Path("/dev")) -> bool:
    """Whether this Linux has a graphics card that programs can draw with."""
    return any(dev.glob("dri/renderD*")) or any(dev.glob("nvidia[0-9]*"))


def ways_to_draw(platform: str = sys.platform, dev: Path = Path("/dev")) -> tuple[Drawing, ...]:
    """What to try, in this order; the last one is taken as it is."""
    if platform in ("darwin", "win32"):
        return ("plain", "software")
    # Without a card the plain start can only fail.
    return ("plain", "vulkan", "software") if linux_card(dev) else ("software",)


def browser_env(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment Chrome gets: the person's own, without the app's packaging."""
    env = dict(os.environ if environ is None else environ)
    restore_user_environment(env)
    return env


@dataclass(frozen=True)
class Choice:
    """What worked last time, for this very browser."""

    program: str
    version: str
    drawing: Drawing


class Choices:
    """``browser.json``. A file that is missing or damaged only means: try again."""

    def __init__(self, data_dir: Path) -> None:
        self.path = data_dir / CHOICE_FILE

    def read(self, program: str) -> Choice | None:
        """The choice kept for *program*. Blocking."""
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            choice = Choice(str(raw["program"]), str(raw["version"]), raw["drawing"])
        except (OSError, ValueError, KeyError, TypeError):
            return None
        known = choice.drawing in ("plain", "vulkan", "software")
        return choice if known and choice.program == program else None

    def write(self, choice: Choice | None) -> None:
        """Keep *choice*, or forget it. Blocking; a disk that refuses costs a second start."""
        try:
            if choice is None:
                self.path.unlink(missing_ok=True)
                return
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(asdict(choice), indent=2) + "\n", encoding="utf-8")
            tmp.chmod(0o600)  # like every file in the data folder
            os.replace(tmp, self.path)
        except OSError as exc:
            log.warning("%s not written: %s", CHOICE_FILE, exc)


def new_run_folder(data_dir: Path) -> Path:
    """An empty folder for one start: profile, downloads, last words. Blocking."""
    parent = data_dir / RUN_FOLDER
    parent.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="run-", dir=parent))
    (folder / "downloads").mkdir()
    return folder


def delete_run_folder(folder: Path) -> None:
    """Throw one away. Blocking. What a dying browser still holds goes at the next start."""
    _delete_socket(folder / "profile" / "SingletonSocket")
    shutil.rmtree(folder, ignore_errors=True)


def _delete_socket(link: Path) -> None:
    """A killed Chrome leaves a small folder in the system's temporary one; *link* leads there.

    Only that folder goes, and only when nothing but Chrome's two entries is in it.
    """
    with contextlib.suppress(OSError):
        place = Path(os.readlink(link)).parent
        entries = list(place.iterdir())
        if place.is_absolute() and {e.name for e in entries} <= {link.name, "SingletonCookie"}:
            for entry in entries:
                entry.unlink()
            place.rmdir()


def clear_leftovers(data_dir: Path) -> None:
    """Delete what an engine that was killed left behind: it may hold a site's cookies.

    Called when the engine is built, which has the data folder for itself
    (``data_dir_lock``). Looks at once and deletes beside the start.
    """
    left: list[Path] = []
    with contextlib.suppress(OSError):
        left = list((data_dir / RUN_FOLDER).iterdir())

    def delete() -> None:
        for folder in left:
            delete_run_folder(folder)

    if left:
        threading.Thread(target=delete, name="chrome-leftovers", daemon=True).start()
