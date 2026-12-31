"""Resolve the browser from config (TD-1710, TD-5471, TD-5591).

``computer_use.browser`` is ``panel`` (default), ``playwright`` (headless,
when installed) or ``mock`` (tests). ``panel`` is TST Desk's own browser in
the side panel on macOS, the only system whose app has one, with the person's
Chrome beside it for pages from the disk; on Linux and Windows it is that
Chrome alone, without a window. Playwright missing, or an explicit mock, is the
in-process stand-in, which is never offered to a model.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING

from .backend import BrowserBackend
from .chrome import ChromeBrowser
from .mock import MockBrowserDriver
from .panel import PanelBrowserDriver, socket_path
from .panel_and_chrome import PanelAndChrome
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
            # The window host serves the panel; while no app runs, only a look at a page is offered.
            panel = PanelBrowserDriver(socket_path(data_dir))
            return PanelAndChrome(panel, _chrome(config, data_dir))
        return _chrome(config, data_dir)
    if choice == "playwright" and playwright_available():
        return PlaywrightBrowserDriver(browser_profile_dir(data_dir))
    # CU-09: no real browser behind the tools; they say so on every call.
    return MockBrowserDriver(stands_in=True)


def _chrome(config: ModelConfig, data_dir: Path) -> ChromeBrowser:
    return ChromeBrowser(data_dir, config.computer_use.browser_program)
