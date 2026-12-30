"""What a page does beside being looked at: dialogs, other tabs, files it saves (TD-5591).

Each is dealt with at once, because each would hold the page or cover it, and
each leaves a note for the agent.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from ..clip_text import keep_end, keep_start
from .chrome_downloads import downloads_folder, keep_download
from .chrome_errors import TEXT_CAP

if TYPE_CHECKING:
    from .chrome_page import ChromePage

#: Chrome says "no page" a moment before it says that it saves a file instead.
SAVE_BEGINS_S = 0.5
#: How often, 50 ms apart, a new tab is asked for its address before it is closed.
POPUP_ADDRESS_LOOKS = 10
#: Downloads one page lists, as TST Desk's own browser.
DOWNLOADS_KEPT = 20
#: Different notes kept between two calls; a page can show a dialog every second.
NOTES_KEPT = 20
#: Letters of a file's name in the note about hidden files. A page may ask for
#: whole sentences.
NAME_CAP = 120
#: The address of a tab that has none yet.
NOWHERE = ("", "about:blank")


class Beside:
    """The notes of one page, and the files it saved."""

    def __init__(self, page: ChromePage) -> None:
        self._page = page
        #: What there is to tell, and how often it happened.
        self._notes: dict[str, int] = {}
        self._left_out = 0
        #: The hidden files the page asked for in vain, and how many of them were told.
        self._hidden: list[str] = []
        self._hidden_told = 0
        self.downloads: list[str] = []
        #: How many files it has begun to save.
        self.begun = 0
        self._saving: dict[str, str] = {}
        self._popups: dict[str, str] = {}

    def note(self, text: str) -> None:
        """Keep *text* for the next answer; the same once more is only counted."""
        if text not in self._notes and len(self._notes) >= NOTES_KEPT:
            self._left_out += 1
        else:
            self._notes[text] = self._notes.get(text, 0) + 1

    def take_notes(self) -> list[str]:
        """What there is to tell since the last time."""
        told = [f"{text} ({n} times)" if n > 1 else text for text, n in self._notes.items()]
        if self._left_out:
            told.append(f"{self._left_out} more notes of this kind were left out.")
        self._notes, self._left_out = {}, 0
        return [*told, hidden] if (hidden := self.take_hidden()) else told

    # -- hidden files ------------------------------------------------------

    def on_hidden(self, name: str, leads_to: str = "") -> None:
        """The page asked for *name*, which is hidden or *leads_to* it, and didn't get it."""
        shown = _hidden_name(name, leads_to)
        if shown not in self._hidden and len(self._hidden) <= NOTES_KEPT:
            self._hidden.append(shown if len(self._hidden) < NOTES_KEPT else "others")

    def new_page(self) -> None:
        """Another page is opened, or the same anew: what it asks for is told again."""
        del self._hidden[: self._hidden_told]
        self._hidden_told = 0

    def take_hidden(self) -> str:
        """What the page asked for in vain since that was last told, or ""."""
        new, self._hidden_told = self._hidden[self._hidden_told :], len(self._hidden)
        if not new:
            return ""
        named = ""
        for name in new:
            if len(named) + len(name) > TEXT_CAP:
                named += ", others"
                break
            named += f", {name}" if named else name
        return (
            f"The page asked for something hidden and didn't get it: {named}. "
            "A page from the disk gets no file or folder whose name begins with a dot. What needs "
            "one doesn't work here, and that is no mistake of the page. If it can't do without, "
            "open it from the project's own server."
        )

    # -- dialogs -----------------------------------------------------------

    def on_dialog(self, params: dict[str, Any]) -> None:
        """A dialog would hold the page for good. Only what changes nothing is agreed to."""
        kind = params.get("type")
        agree = kind in ("alert", "beforeunload")
        self._page.post("Page.handleJavaScriptDialog", {"accept": agree})
        if kind != "beforeunload":
            done = "It was closed." if agree else "It was answered with Cancel."
            self.note(f"The page showed a dialog ({kind}): {_cut(params.get('message'))} {done}")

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
            self._saved(number, f"The page began to save a file and broke off: {_cut(name)}")
            return

        run = self._page.run

        async def keep() -> None:
            saved = run.folder / "downloads" / number
            try:
                folder = await asyncio.to_thread(downloads_folder)
                kept = await asyncio.to_thread(keep_download, saved, name, folder)
            except OSError as exc:
                why = f"which was not kept: {exc.strerror}"
                self._saved(number, f"The page saved {_cut(name)}, {why}")
                return
            self.downloads = [*self.downloads, str(kept)][-DOWNLOADS_KEPT:]
            self._saved(number, f"The page saved a file: {kept}")

        run.keep(keep())

    def _saved(self, number: str, note: str) -> None:
        del self._saving[number]
        self.note(note)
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
            self.note("The page opened another, empty window, which was closed.")
            return
        given = await self._page.look_up(address)
        if given is not None and given.hidden:
            # Nothing here may send the agent there.
            name = _hidden_name(given.hidden, given.leads_to)
            self.note(
                f"The page tried to open something hidden in another tab, which was closed: {name}."
            )
            return
        self.note(
            f"The page opened another tab, which was closed: {_cut(self._page.short(address))}. "
            "Open that address to look at it."
        )


def _hidden_name(name: str, leads_to: str) -> str:
    """A hidden file as a note names it. In quotation marks: the page chose the words, not we."""
    shown = []
    for path in filter(None, (name, leads_to)):
        plain = path if path.isprintable() else quote(path)
        if len(plain) > NAME_CAP:
            half = NAME_CAP // 2
            plain = f"{keep_start(plain, half + 1)}{keep_end(plain, half)}"
        shown.append(json.dumps(plain, ensure_ascii=False))
    return shown[0] + (f" (which is {shown[1]})" if leads_to else "")


def _cut(text: object) -> str:
    """What a page wrote, as much of it as a note holds."""
    whole = str(text)
    if len(whole) <= TEXT_CAP:
        return whole
    return f"{keep_start(whole, TEXT_CAP + 1)} ({len(whole)} letters)"
