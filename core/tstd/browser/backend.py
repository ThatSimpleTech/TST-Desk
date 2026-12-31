"""The daemon's one browser, and each chat's view of it (TD-5471).

The daemon builds one backend from config. TST Desk's own browser and the
agent's Chrome (TD-5591) give every chat its own tab, named by the session
id; on macOS the two are one backend. Playwright and the test mock have a
single page that every chat shares.
"""

from __future__ import annotations

from typing import Protocol, TypeAlias, runtime_checkable

from ..logging import get_logger
from .address import local_file
from .chrome import ChromeBrowser
from .panel import PanelBrowserDriver
from .panel_and_chrome import PanelAndChrome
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


def agents_chrome(backend: BrowserBackend) -> ChromeBrowser | None:
    """The Chrome that opens pages from the disk and looks at pages for ``browser_check``.

    None with a browser that somebody chose instead.
    """
    if isinstance(backend, PanelAndChrome):
        return backend.chrome
    return backend if isinstance(backend, ChromeBrowser) else None


def side_panel(backend: BrowserBackend) -> PanelBrowserDriver | None:
    """The side panel, where there is one: the only place where a person is signed in."""
    if isinstance(backend, PanelAndChrome):
        return backend.panel
    return backend if isinstance(backend, PanelBrowserDriver) else None


async def chrome_opens(backend: BrowserBackend, address: str) -> bool:
    """Whether *address* is a page from the disk that the agent's Chrome will open."""
    if isinstance(backend, PanelAndChrome):
        return await backend.chrome_opens(address)
    return isinstance(backend, ChromeBrowser) and local_file(address) is not None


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
    await forget_page(backend, session_id)
    panel = side_panel(backend)
    if panel is None:
        return
    try:
        await panel.tab(session_id).close()
    except BrowserError as exc:
        # No app means no tab to close; anything else is worth a line.
        if exc.code != "no_browser":
            log.warning("browser tab of a deleted chat not closed: %s", exc.code)


def has_turn_tab(backend: BrowserBackend, session_id: str) -> bool:
    """Whether the turn left something for :func:`close_turn_tab`."""
    if isinstance(backend, PanelAndChrome) and backend.is_in_chrome(session_id):
        return True
    chrome = agents_chrome(backend)
    return chrome is not None and chrome.has_page(session_id)


async def close_turn_tab(backend: BrowserBackend, session_id: str) -> None:
    """Close the page a turn left open in the agent's Chrome, at the turn's end.

    Nobody sees it there, and the browser ends with its last page. The side
    panel's tab stays: the person has it in front of them.
    """
    if isinstance(backend, PanelAndChrome):
        backend.goes_to(session_id, chrome=False)
    chrome = agents_chrome(backend)
    if chrome is not None:
        await chrome.tab(session_id).close()


async def forget_page(backend: BrowserBackend, session_id: str) -> None:
    """Close the page in the agent's Chrome of a chat that never comes again."""
    if isinstance(backend, PanelAndChrome):
        backend.goes_to(session_id, chrome=False)
    chrome = agents_chrome(backend)
    if chrome is not None:
        await chrome.forget(session_id)
