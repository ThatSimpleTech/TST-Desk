"""The agent's own browser on every system: the person's Chrome, without a window (TD-5591).

One browser for the whole engine, started when it is first needed and ended
with its last page; a page for each chat, with cookies of its own. Nothing of
the person's browser is used but its program: the profile is empty and thrown
away. Every call ends with an empty tab in front, so a page that is left open
draws nothing. Its scripts and workers go on until it is closed: one in an
endless loop keeps a processor busy that long.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from collections.abc import Coroutine
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..logging import get_logger
from . import chrome_pipe
from .chrome_code import ScriptFailed
from .chrome_files import LocalSite
from .chrome_find import Found, find_browser, version_of
from .chrome_page import ChromePage, PageGone, Running
from .chrome_pipe import ChromePipe, PipeClosed, Refused, reason_in
from .chrome_scripts import RENDERER_FN
from .chrome_start import (
    NO_NET,
    START_WITHIN_S,
    Choice,
    Choices,
    Drawing,
    browser_env,
    clear_leftovers,
    delete_run_folder,
    drawn_by_card,
    flags_for,
    new_run_folder,
    ways_to_draw,
)
from .chrome_tab import ChromeTab
from .protocol import BrowserError

log = get_logger("tstd.browser")

#: How long the answer to "is there a browser" is kept.
FOUND_FOR_S = 30.0
#: How long a browser may take to say its version, asked when the time of a call
#: is up. One that doesn't hangs as a whole, and is ended.
ANSWERS_WITHIN_S = 10.0

#: What a browser says that can't start here at all, now or later.
_NEVER = {
    "disallowed by the system admin": "This computer's administrator doesn't allow it.",
    "No usable sandbox": (
        "This system doesn't let it set up its own protection, and it isn't started without."
    ),
    "without --no-sandbox is not supported": "It doesn't run for the administrator (root).",
}
_TAB_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


@dataclass(frozen=True)
class BrowserInfo:
    """For the settings page: "Google Chrome", "159.0.8154.112", or why there is none."""

    name: str = ""
    version: str = ""
    why: str = ""


class _Run:
    """One started browser."""

    def __init__(self, pipe: ChromePipe, folder: Path, browser: ChromeBrowser) -> None:
        self.pipe = pipe
        self.folder = folder
        self.version = ""
        #: Whether a graphics card draws; None until it was asked.
        self.by_card: bool | None = None
        self.pages: set[ChromePage] = set()
        #: Going on while it is asked whether it still answers.
        self.doubt: asyncio.Task[None] | None = None
        self._routes: dict[str, ChromePage] = {}
        self._browser = browser
        pipe.listen(self._on_event, lambda gone: browser.lose(self, str(gone)))

    def route(self, session: str, page: ChromePage | None) -> None:
        if page is None:
            self._routes.pop(session, None)
        else:
            self._routes[session] = page

    def keep(self, work: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        return self._browser.keep(work)

    def _on_event(self, session: str | None, method: str, params: dict[str, Any]) -> None:
        if session is not None:
            page = self._routes.get(session)
            if page is not None:
                page.on_event(session, method, params)
            return
        info = params.get("targetInfo") or params
        by_target = {page.target: page for page in self.pages}
        if method in ("Target.targetCreated", "Target.targetInfoChanged"):
            opener = by_target.get(str(info.get("openerId")))
            if opener is not None and info.get("type") == "page":
                opener.beside.on_popup(str(info["targetId"]), str(info.get("url") or ""))
            elif info.get("type") == "shared_worker" and method == "Target.targetCreated":
                for page in self.pages:
                    if page.context == info.get("browserContextId"):
                        page.on_shared_worker(str(info["targetId"]), str(info.get("url") or ""))
        elif method in ("Target.targetCrashed", "Target.targetDestroyed"):
            page = by_target.get(str(info.get("targetId")))
            if page is not None:
                crashed = method == "Target.targetCrashed"
                page.on_gone("The page crashed." if crashed else "The page closed itself.")


class ChromeBrowser:
    """The engine's handle on its Chrome; :meth:`tab` gives one chat's page."""

    def __init__(self, data_dir: Path, program: str = "", *, net: bool = True) -> None:
        self._data_dir = data_dir
        self._program = program
        self._choices = Choices(data_dir)
        self._tabs: dict[str, ChromeTab] = {}
        self._run: _Run | None = None
        #: Held while a browser starts or ends and while a page opens or closes.
        self._lock = asyncio.Lock()
        self._found: tuple[float, Found] | None = None
        self._never = ""
        self._closed = False
        self._beside: set[asyncio.Task[None]] = set()
        self._more = () if net else NO_NET
        self._without_net: ChromeBrowser | None = None
        if net:  # the other one begins while this one's folder is in use
            clear_leftovers(data_dir)

    # -- what the engine asks ----------------------------------------------

    async def available(self) -> bool:
        """Whether there is a browser to offer. Looks for it, starts nothing."""
        return not self._never and bool(await self._find())

    async def describe(self) -> BrowserInfo:
        """Name and version of the browser, or why there is none. Opens no page."""
        found = await self._find()
        if not found or self._never:
            return BrowserInfo(name=found.name, why=self._never or found.why)
        return BrowserInfo(found.name, await asyncio.to_thread(version_of, found))

    def tab(self, tab_id: str) -> ChromeTab:
        """The page of the chat *tab_id* (its session id)."""
        if not _TAB_ID.fullmatch(tab_id):
            raise BrowserError("bad_request", "This chat has no browser tab id.")
        return self._tabs.setdefault(tab_id, ChromeTab(self, tab_id))

    def without_net(self) -> ChromeBrowser:
        """Another one beside it, whose pages reach nothing: no website, no name, no server
        of this computer (TD-5592). They get the files of their folder, which the driver
        answers itself. It ends with this one."""
        if self._without_net is None:
            self._without_net = ChromeBrowser(self._data_dir, self._program, net=False)
            self._without_net._closed = self._closed
        return self._without_net

    def has_page(self, tab_id: str) -> bool:
        """Whether the chat has a page open."""
        tab = self._tabs.get(tab_id)
        return tab is not None and tab.is_open

    @property
    def is_running(self) -> bool:
        """Whether the browser has been started, for whatever chat."""
        return self._run is not None

    async def forget(self, tab_id: str) -> None:
        """Close the page of *tab_id*, which never comes again: a helper that has ended."""
        if tab := self._tabs.pop(tab_id, None):
            await tab.close()
        if self._without_net is not None:
            await self._without_net.forget(tab_id)

    async def aclose(self) -> None:
        """End the browser and throw its profile away.

        What is still being done beside gets as long as a browser gets to end;
        a disk that doesn't answer never holds up the end of the engine.
        """
        self._closed = True
        async with self._lock:
            await self._end()
        if self._without_net is not None:
            await self._without_net.aclose()
        loop = asyncio.get_running_loop()
        until = loop.time() + chrome_pipe.END_WITHIN_S
        while self._beside and loop.time() < until:
            await asyncio.wait(self._beside, timeout=until - loop.time())
        late = list(self._beside)
        for task in late:
            task.cancel()
        await asyncio.gather(*late, return_exceptions=True)

    def keep(self, work: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        """Run *work* beside; a browser that goes meanwhile is no mistake of its."""

        async def quietly() -> None:
            with contextlib.suppress(PipeClosed, PageGone, Refused):
                await work

        task = asyncio.create_task(quietly(), name="chrome-beside")
        self._beside.add(task)
        task.add_done_callback(self._beside.discard)
        # Cancelled before its first step, it never came to await *work*.
        task.add_done_callback(lambda _: work.close())
        return task

    # -- for the tabs ------------------------------------------------------

    async def open_page(self, sites: dict[str, LocalSite]) -> ChromePage:
        """A new page, in the browser that runs or in one started for it.

        Raises:
            BrowserError: ``no_browser`` with the reason.
        """
        async with self._lock:
            if self._closed:
                raise BrowserError("no_browser", "TST Desk is closing.")
            if self._run is not None and self._run.doubt is not None:
                await asyncio.wait({self._run.doubt})
            if self._run is None:
                self._run = await self._start()
            run = self._run
            try:
                return await self._new_page(run, sites)
            except BaseException:
                if run.pages:
                    self.doubt(run)
                elif self._run is run:
                    self._run = None
                    self.keep(self._put_away(run))
                raise

    async def close_page(self, page: ChromePage) -> None:
        """Close *page*, and the browser when it was the last one."""
        page.close()
        async with self._lock:
            run = self._run
            if run is not None and page in run.pages:
                run.pages.discard(page)
                if not run.pages:
                    await self._end()

    def doubt(self, run: Running) -> None:
        """Something in *run* didn't end in time: find out beside whether the browser still answers.

        One that hangs as a whole is ended, and with it the pages of the other
        chats; the next call starts a new one. It would answer none of them.
        """
        if not isinstance(run, _Run) or run is not self._run or run.doubt is not None:
            return

        async def ask() -> None:
            try:
                async with asyncio.timeout(ANSWERS_WITHIN_S):
                    await run.pipe.ask("Browser.getVersion")
            except TimeoutError:
                self.lose(run, "The browser no longer answered and was ended.", hangs=True)
            finally:
                run.doubt = None

        run.doubt = self.keep(ask())

    def lose(self, run: _Run, why: str, hangs: bool = False) -> None:
        """*run* is gone, or hangs: its pages are told at once, and it is cleared away beside."""
        if run is self._run:
            self._run = None
            for page in run.pages:
                page.on_gone(why)
            self.keep(self._put_away(run, 0 if hangs else None))

    @property
    def by_card(self) -> bool | None:
        return self._run.by_card if self._run is not None else None

    # -- starting and ending -----------------------------------------------

    async def _find(self) -> Found:
        now = time.monotonic()
        if self._found is None or now - self._found[0] > FOUND_FOR_S:
            self._found = (now, await asyncio.to_thread(find_browser, self._program))
        return self._found[1]

    async def _start(self) -> _Run:
        """Start it the way that worked last time, else try the ways to draw in turn."""
        found = await self._find()
        if not found or self._never:
            raise BrowserError("no_browser", self._never or found.why)
        kept = await asyncio.to_thread(self._choices.read, found.program)
        if kept is not None and (run := await self._try(found, kept.drawing)) is not None:
            if run.version == kept.version:
                return run
            await self._put_away(run)  # it was updated: what draws may be different now
        *better, last = ways_to_draw()
        for drawing in better:
            if (run := await self._try(found, drawing)) is not None:
                await self._remember(found, run, drawing)
                return run
        run = await self._launch(found, last)
        run.by_card = False
        await self._remember(found, run, last)
        return run

    async def _try(self, found: Found, drawing: Drawing) -> _Run | None:
        """Start it with *drawing*; None when that doesn't start, or no card draws then."""
        try:
            run = await self._launch(found, drawing)
        except BrowserError:
            if self._never:
                raise
            return None
        if drawing == "software":
            run.by_card = False
            return run
        try:
            page = await self._new_page(run, {})
            run.by_card = drawn_by_card(str(await page.call(RENDERER_FN)))
            page.close()
            run.pages.discard(page)
        except (PipeClosed, PageGone, Refused, ScriptFailed):
            run.by_card = False
        except BaseException:
            self.keep(self._put_away(run))
            raise
        if run.by_card:
            return run
        await self._put_away(run)
        return None

    async def _remember(self, found: Found, run: _Run, drawing: Drawing) -> None:
        choice = Choice(found.program, run.version, drawing)
        await asyncio.to_thread(self._choices.write, choice)
        log.info("the agent's browser: %s %s, drawing: %s", found.name, run.version, drawing)

    async def _launch(self, found: Found, drawing: Drawing) -> _Run:
        folder = await asyncio.to_thread(new_run_folder, self._data_dir)
        words = folder / "said.txt"
        flags = [*flags_for(drawing), *self._more]
        command = [found.program, *flags, f"--user-data-dir={folder / 'profile'}"]
        run: _Run | None = None
        try:
            pipe = await ChromePipe.start(command, browser_env(), words)
            run = _Run(pipe, folder, self)
            async with asyncio.timeout(START_WITHIN_S):
                product = str((await pipe.ask("Browser.getVersion")).get("product") or "")
                run.version = product.rpartition("/")[2]  # "Chrome/159.0.8154.112"
                await pipe.ask("Target.setDiscoverTargets", {"discover": True})
        except BaseException as exc:
            if run is not None:
                self.keep(self._put_away(run))
            else:
                await asyncio.to_thread(delete_run_folder, folder)
            if isinstance(exc, (OSError, PipeClosed, Refused, TimeoutError)):
                raise self._not_started(found, exc) from exc
            raise
        return run

    def _not_started(self, found: Found, exc: BaseException) -> BrowserError:
        all_said = exc.said if isinstance(exc, PipeClosed) else str(exc)
        said = reason_in(all_said, errors=True) if isinstance(exc, PipeClosed) else all_said
        for sign, meaning in _NEVER.items():
            if sign in all_said:
                self._never = f"{found.name} can't be used here. {meaning}"
                log.warning("%s", self._never)
                return BrowserError("no_browser", self._never)
        if isinstance(exc, TimeoutError):
            said = f"it didn't answer within {START_WITHIN_S:.0f} seconds"
        log.warning("%s did not start: %s", found.name, said)
        return BrowserError("no_browser", f"{found.name} did not start: {said or 'it ended'}")

    async def _new_page(self, run: _Run, sites: dict[str, LocalSite]) -> ChromePage:
        page = await ChromePage.open(run, sites)
        run.pages.add(page)
        return page

    async def _end(self) -> None:
        run, self._run = self._run, None
        if run is not None:
            for page in run.pages:
                page.on_gone("The browser was closed.")
            await self._put_away(run)

    async def _put_away(self, run: _Run, within_s: float | None = None) -> None:
        await run.pipe.end(within_s)
        await asyncio.to_thread(delete_run_folder, run.folder)
