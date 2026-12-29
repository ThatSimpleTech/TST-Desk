"""Resolve the browser from config (TD-1710, TD-5471, TD-5591).

``computer_use.browser`` is ``panel`` (default), ``playwright`` (headless,
when installed) or ``mock`` (tests). ``panel`` is TST Desk's own browser in
the side panel on macOS, the only system whose app has one; on Linux and
Windows it is the person's Chrome, without a window. Playwright missing, or
an explicit mock, is the in-process stand-in, which is never offered to a model.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING

from .backend import BrowserBackend
from .chrome import ChromeBrowser
from .mock import MockBrowserDriver
from .panel import PanelBrowserDriver, socket_path
from .playwright_driver import PlaywrightBrowserDriver, playwright_available

if TYPE_CHECKING:
    from ..config import ModelConfig


def browser_profile_dir(data_dir: Path) -> Path:
    """Persistent Playwright profile. Never the workspace."""
    return data_dir / "browser-profile"


def browser_driver_from_config(config: ModelConfig, data_dir: Path) -> BrowserBackend:
    """Return the configured browser. Never listens on a socket, and starts nothing."""
    choice = config.computer_use.browser
    if choice == "panel":
        if sys.platform == "darwin":
            # The window host serves it; while no app runs, the tools are not offered.
            return PanelBrowserDriver(socket_path(data_dir))
        return _chrome(config, data_dir)
    if choice == "playwright" and playwright_available():
        return PlaywrightBrowserDriver(browser_profile_dir(data_dir))
    # CU-09: no real browser behind the tools; they say so on every call.
    return MockBrowserDriver(stands_in=True)


def checking_browser(
    config: ModelConfig, data_dir: Path, backend: BrowserBackend
) -> ChromeBrowser | None:
    """The Chrome that looks at pages for ``browser_check``; its caller closes it.

    Asked for once, when the engine is built: each new one clears away what
    an earlier one left in the data folder.

    It is *backend* itself where that is a Chrome. On macOS it is one beside
    the side panel, which has neither sizes nor the page's errors. None with a
    browser that somebody chose instead.
    """
    if isinstance(backend, ChromeBrowser):
        return backend
    return _chrome(config, data_dir) if isinstance(backend, PanelBrowserDriver) else None


def _chrome(config: ModelConfig, data_dir: Path) -> ChromeBrowser:
    # In the file only: a browser in a place where it isn't looked for.
    return ChromeBrowser(data_dir, getattr(config.computer_use, "browser_program", ""))
