"""Resolve the browser from config (TD-1710, TD-5471).

``computer_use.browser`` is ``panel`` (default: TST Desk's own browser in
the side panel), ``playwright`` (headless, when installed) or ``mock``
(tests). Playwright missing, or an explicit mock, is the in-process
stand-in, which is never offered to a model.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from .backend import BrowserBackend
from .mock import MockBrowserDriver
from .panel import PanelBrowserDriver, socket_path
from .playwright_driver import PlaywrightBrowserDriver, playwright_available

if TYPE_CHECKING:
    from ..config import ModelConfig


def browser_profile_dir(data_dir: Path) -> Path:
    """Persistent Playwright profile. Never the workspace."""
    return data_dir / "browser-profile"


def browser_driver_from_config(config: ModelConfig, data_dir: Path) -> BrowserBackend:
    """Return the configured browser. Never listens on a socket."""
    choice = config.computer_use.browser
    if choice == "panel":
        # The window host serves it; while no app runs, the tools are not offered.
        return PanelBrowserDriver(socket_path(data_dir))
    if choice == "playwright" and playwright_available():
        return PlaywrightBrowserDriver(browser_profile_dir(data_dir))
    # CU-09: no real browser behind the tools; they say so on every call.
    return MockBrowserDriver(stands_in=True)
