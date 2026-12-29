"""The browser on macOS: the side panel, and the agent's Chrome for pages from the disk (TD-5591).

A page from the disk can read the whole folder it is served from. The agent's Chrome keeps
the hidden files of that folder back, the side panel can't. So where this computer has a
Chrome, such a page opens there, out of sight, and web pages stay in the panel. The tools of
a chat act on the page it opened last. Without a Chrome the panel opens everything, as before.
"""

from __future__ import annotations

from .address import local_file
from .chrome import ChromeBrowser
from .chrome_tab import ChromeTab
from .panel import DO_NOT_RETRY, PanelBrowserDriver, PanelTab
from .protocol import BrowserError

#: The host's own words for it (``shell/src/browser/mac/requests.rs``).
STOPPED = "The person stopped the browser for this chat."


class PanelAndChrome:
    """Both browsers as one, with a tab for each chat in either."""

    def __init__(self, panel: PanelBrowserDriver, chrome: ChromeBrowser) -> None:
        self.panel = panel
        self.chrome = chrome
        #: The chats whose last page is Chrome's.
        self._in_chrome: set[str] = set()

    async def available(self) -> bool:
        """Whether the panel is there: pages of the web open nowhere else."""
        return await self.panel.available()

    def is_in_chrome(self, tab_id: str) -> bool:
        """Whether the page this chat opened last is Chrome's."""
        return tab_id in self._in_chrome

    def tab(self, tab_id: str) -> PanelTab | ChromeTab:
        """The chat's page: the one it opened last."""
        browser = self.chrome if self.is_in_chrome(tab_id) else self.panel
        return browser.tab(tab_id)

    async def chrome_opens(self, address: str) -> bool:
        """Whether *address* is a page from the disk and there is a Chrome to open it."""
        return local_file(address) is not None and await self.chrome.available()

    def goes_to(self, tab_id: str, chrome: bool) -> None:
        """From now on the chat's page is the one in Chrome, or the one in the panel."""
        (self._in_chrome.add if chrome else self._in_chrome.discard)(tab_id)

    async def refuse_when_stopped(self, tab_id: str) -> None:
        """The panel's Stop holds for the chat's page in Chrome too.

        Raises:
            BrowserError: ``stopped``.
        """
        try:
            tabs = (await self.panel.status()).tabs
        except BrowserError:
            return  # no app, so nobody has pressed it
        if any(tab.tab == tab_id and tab.stopped for tab in tabs):
            raise BrowserError("stopped", f"{STOPPED} {DO_NOT_RETRY}")

    async def aclose(self) -> None:
        await self.panel.aclose()
        await self.chrome.aclose()
