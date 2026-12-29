"""The agent's browsers: Playwright (TD-1710), the side panel (TD-5471), Chrome (TD-5591)."""

from .backend import (
    BrowserBackend,
    backend_available,
    close_session_tab,
    close_turn_tab,
    session_driver,
)
from .candidates import Candidate, candidate_from_node, render_candidates, select_candidate
from .chrome import BrowserInfo, ChromeBrowser
from .chrome_tab import ChromeTab
from .chrome_words import PageCheck, Size, Step, size_from, step_from
from .factory import browser_driver_from_config, checking_browser
from .mock import MockBrowserDriver
from .page_read import PageRead, render_page_read
from .panel import PanelBrowserDriver, PanelTab
from .playwright_driver import PlaywrightBrowserDriver, playwright_available
from .protocol import (
    KEY_NAMES,
    TINY_PNG,
    TINY_PNG_B64,
    BrowserDriver,
    BrowserError,
    GoAction,
    normalize_hit,
    png_size,
    scripted_hit_node,
)

__all__ = [
    "KEY_NAMES",
    "TINY_PNG",
    "TINY_PNG_B64",
    "BrowserBackend",
    "BrowserDriver",
    "BrowserError",
    "BrowserInfo",
    "Candidate",
    "ChromeBrowser",
    "ChromeTab",
    "GoAction",
    "MockBrowserDriver",
    "PageCheck",
    "PageRead",
    "PanelBrowserDriver",
    "PanelTab",
    "PlaywrightBrowserDriver",
    "Size",
    "Step",
    "backend_available",
    "browser_driver_from_config",
    "candidate_from_node",
    "checking_browser",
    "close_session_tab",
    "close_turn_tab",
    "normalize_hit",
    "playwright_available",
    "png_size",
    "render_candidates",
    "render_page_read",
    "scripted_hit_node",
    "select_candidate",
    "session_driver",
    "size_from",
    "step_from",
]
