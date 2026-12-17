"""Browser computer-use (TD-1710) and TST Desk's own browser (TD-5471)."""

from .backend import BrowserBackend, backend_available, close_session_tab, session_driver
from .candidates import Candidate, candidate_from_node, render_candidates, select_candidate
from .factory import browser_driver_from_config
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
    "Candidate",
    "GoAction",
    "MockBrowserDriver",
    "PageRead",
    "PanelBrowserDriver",
    "PanelTab",
    "PlaywrightBrowserDriver",
    "backend_available",
    "browser_driver_from_config",
    "candidate_from_node",
    "close_session_tab",
    "normalize_hit",
    "playwright_available",
    "png_size",
    "render_candidates",
    "render_page_read",
    "scripted_hit_node",
    "select_candidate",
    "session_driver",
]
