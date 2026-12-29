"""What a page does beside being looked at: dialogs, other tabs, files it saves (TD-5591).

Each is dealt with at once, because each would hold the page or cover it, and
each leaves a note for the agent.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING, Any

from .chrome_downloads import downloads_folder, keep_download

if TYPE_CHECKING:
    from .chrome_page import ChromePage

#: Chrome says "no page" a moment before it says that it saves a file instead.
SAVE_BEGINS_S = 0.5
#: How often, 50 ms apart, a new tab is asked for its address before it is closed.
POPUP_ADDRESS_LOOKS = 10
#: Downloads one page lists, as TST Desk's own browser.
DOWNLOADS_KEPT = 20
#: The address of a tab that has none yet.
NOWHERE = ("", "about:blank")


class Beside:
    """The notes of one page, and the files it saved."""

    def __init__(self, page: ChromePage) -> None:
        self._page = page
        self.notes: list[str] = []
        self.downloads: list[str] = []
        #: How many files it has begun to save.
        self.begun = 0
        self._saving: dict[str, str] = {}
        self._popups: dict[str, str] = {}

    def take_notes(self) -> list[str]:
        """What there is to tell since the last time."""
        notes, self.notes = self.notes, []
        return notes

    # -- dialogs -----------------------------------------------------------

    def on_dialog(self, params: dict[str, Any]) -> None:
        """A dialog would hold the page for good. Only what changes nothing is agreed to."""
        kind = params.get("type")
        agree = kind in ("alert", "beforeunload")
        self._page.post("Page.handleJavaScriptDialog", {"accept": agree})
        if kind != "beforeunload":
            done = "It was closed." if agree else "It was answered with Cancel."
            self.notes.append(f"The page showed a dialog ({kind}): {params.get('message')} {done}")

    # -- files -------------------------------------------------------------

    def on_download_begun(self, params: dict[str, Any]) -> None:
        self._saving[params["guid"]] = str(params.get("suggestedFilename") or "")
        self.begun += 1
        self._page.changed.set()

    def on_download(self, params: dict[str, Any]) -> None:
        state, number = params.get("state"), params["guid"]
        if state not in ("completed", "canceled") or number not in self._saving:
            return
        name = self._saving[number]
        if state == "canceled":
            self._saved(number, f"The page began to save a file and broke off: {name}")
            return

        run = self._page.run

        async def keep() -> None:
            saved = run.folder / "downloads" / number
            try:
                folder = await asyncio.to_thread(downloads_folder)
                kept = await asyncio.to_thread(keep_download, saved, name, folder)
            except OSError as exc:
                self._saved(number, f"The page saved {name}, which was not kept: {exc.strerror}")
                return
            self.downloads = [*self.downloads, str(kept)][-DOWNLOADS_KEPT:]
            self._saved(number, f"The page saved a file: {kept}")

        run.keep(keep())

    def _saved(self, number: str, note: str) -> None:
        del self._saving[number]
        self.notes.append(note)
        self._page.changed.set()

    async def saves_instead(self, begun: int) -> bool:
        """Whether no page came because the address is a file to save; waits until it is."""
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(SAVE_BEGINS_S):
                while self.begun == begun:
                    await self._page.next_change()
        while self._saving:
            await self._page.next_change()
        return self.begun > begun

    # -- other tabs --------------------------------------------------------

    def on_popup(self, target: str, address: str) -> None:
        """The page opened another tab, or that tab has got its address."""
        new = target not in self._popups
        self._popups[target] = address
        if new:
            self._page.run.keep(self._close_popup(target))

    async def _close_popup(self, target: str) -> None:
        """The chat has one page: another tab is told of and closed, or it would cover the page."""
        for _ in range(POPUP_ADDRESS_LOOKS):
            if self._popups[target] not in NOWHERE:
                break
            await asyncio.sleep(0.05)
        address, pipe = self._popups[target], self._page.run.pipe
        pipe.post("Target.closeTarget", {"targetId": target})
        pipe.post("Target.activateTarget", {"targetId": self._page.front})
        if address in NOWHERE:
            self.notes.append("The page opened another, empty window, which was closed.")
            return
        self.notes.append(
            f"The page opened another tab, which was closed: {self._page.short(address)}. "
            "Open that address to look at it."
        )
