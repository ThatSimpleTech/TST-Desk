"""The daemon's one browser, and each chat's view of it (TD-5471).

The daemon builds one backend from config. TST Desk's own browser and the
agent's Chrome (TD-5591) give every chat its own tab, named by the session
id; Playwright and the test mock have a single page that every chat shares.
"""

from __future__ import annotations

from typing import Protocol, TypeAlias, runtime_checkable

from ..logging import get_logger
from .chrome import ChromeBrowser
from .protocol import BrowserDriver, BrowserError

log = get_logger("tstd.browser")


class BrowserTab(BrowserDriver, Protocol):
    """One chat's own page."""

    async def close(self) -> None:
        """Close it. One that isn't open is fine."""


@runtime_checkable
class TabbedBrowser(Protocol):
    """A browser with a tab for each chat."""

    async def available(self) -> bool:
        """Whether it can be offered now."""

    def tab(self, tab_id: str) -> BrowserTab:
        """The tab of the chat with this session id."""

    async def aclose(self) -> None:
        """Let go of it, at the engine's end."""


BrowserBackend: TypeAlias = BrowserDriver | TabbedBrowser


def is_browser_tool(name: str) -> bool:
    """A built-in ``browser_*`` tool. An MCP tool is ``<server>__<tool>``, never one."""
    return "__" not in name and name.startswith("browser_")


def session_driver(backend: BrowserBackend, session_id: str) -> BrowserDriver:
    """The driver a session's browser tools act on: its own tab when there are tabs.

    Raises:
        BrowserError: the id cannot name a tab.
    """
    if isinstance(backend, TabbedBrowser):
        return backend.tab(session_id)
    return backend


async def backend_available(backend: BrowserBackend) -> bool:
    """Whether the browser tools may be offered now.

    The panel browser is there while the TST Desk app answers on its
    socket, Chrome when one is found on this computer. A mock standing in
    for a missing browser never is (CU-09).
    """
    if isinstance(backend, TabbedBrowser):
        return await backend.available()
    return not getattr(backend, "stands_in", False)


async def close_session_tab(backend: BrowserBackend, session_id: str) -> None:
    """Close a deleted chat's tab. Best effort: a closed or absent app is fine."""
    if not isinstance(backend, TabbedBrowser):
        return
    try:
        await backend.tab(session_id).close()
    except BrowserError as exc:
        # No app means no tab to close; anything else is worth a line.
        if exc.code != "no_browser":
            log.warning("browser tab of a deleted chat not closed: %s", exc.code)


async def close_turn_tab(backend: BrowserBackend, session_id: str) -> None:
    """Close the page a turn left open in the agent's Chrome, at the turn's end.

    Nobody sees it there, and the browser ends with its last page. The side
    panel's tab stays: the person has it in front of them.
    """
    if isinstance(backend, ChromeBrowser):
        await backend.tab(session_id).close()
