"""The daemon's one browser, and each chat's view of it (TD-5471).

The daemon builds one backend from config. TST Desk's own browser gives
every chat its own tab, named by the session id; Playwright and the test
mock have a single page that every chat shares.
"""

from __future__ import annotations

from typing import TypeAlias

from ..logging import get_logger
from .panel import PanelBrowserDriver
from .protocol import BrowserDriver, BrowserError

log = get_logger("tstd.browser")

BrowserBackend: TypeAlias = BrowserDriver | PanelBrowserDriver


def is_browser_tool(name: str) -> bool:
    """A built-in ``browser_*`` tool. An MCP tool is ``<server>__<tool>``, never one."""
    return "__" not in name and name.startswith("browser_")


def session_driver(backend: BrowserBackend, session_id: str) -> BrowserDriver:
    """The driver a session's browser tools act on: its own tab when there are tabs.

    Raises:
        BrowserError: the panel browser was given an id that cannot name a tab.
    """
    if isinstance(backend, PanelBrowserDriver):
        return backend.tab(session_id)
    return backend


async def backend_available(backend: BrowserBackend) -> bool:
    """Whether the browser tools may be offered now.

    The panel browser is there while the TST Desk app answers on its
    socket. A mock standing in for a missing browser never is (CU-09).
    """
    if isinstance(backend, PanelBrowserDriver):
        return await backend.available()
    return not getattr(backend, "stands_in", False)


async def close_session_tab(backend: BrowserBackend, session_id: str) -> None:
    """Close a deleted chat's tab. Best effort: a closed or absent app is fine."""
    if not isinstance(backend, PanelBrowserDriver):
        return
    try:
        await backend.tab(session_id).close()
    except BrowserError as exc:
        # No app means no tab to close; anything else is worth a line.
        if exc.code != "no_browser":
            log.warning("browser tab of a deleted chat not closed: %s", exc.code)
