"""The agent's own browser on every system: the person's Chrome, without a window (TD-5591).

One browser for the whole engine, started when it is first needed and ended
with its last page; a page for each chat, with cookies of its own. Nothing of
the person's browser is used but its program: the profile is empty and thrown
away. Every call ends with an empty tab in front, so a page that is left open
costs next to nothing.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from collections.abc import AsyncIterator, Coroutine, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ..logging import get_logger
from .address import local_address
from .chrome_check import CheckRun, PageCheck, Place, Size, Step, place_of
from .chrome_files import LocalSite, host_name
from .chrome_find import Found, find_browser, version_of
from .chrome_input import key_events, text_events
from .chrome_page import SAVED, ChromePage, PageGone, ScriptFailed
from .chrome_pipe import ChromePipe, PipeClosed, Refused
from .chrome_scripts import RENDERER_FN
from .chrome_start import (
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
from .page_read import SCRIPT_LIMITS, PageRead, parse_page_read
from .page_scripts import CANDIDATES_FN, HIT_TEST_FN, READ_PAGE_FN, SCROLL_FN, SELECTOR_FN
from .protocol import BrowserError, GoAction, normalize_hit

log = get_logger("tstd.browser")

#: The window a page gets when nobody says another size.
USUAL_SIZE = Size(1280, 720)
#: How long a browser may take until it says its first word. On a computer
#: with all its processors busy it took eight seconds.
START_WITHIN_S = 60.0
#: How long the older tools wait for one thing, and for a page to load, as in
#: TST Desk's own browser (``panel``).
OP_WITHIN_S = 20.0
LOAD_WITHIN_S = 30.0
#: How long the answer to "is there a browser" is kept.
FOUND_FOR_S = 30.0
WAIT_LOOK_S = 0.15

NO_PAGE = "This chat has no page open in the browser yet. Say which address or file to open."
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
        self._routes: dict[str, ChromePage] = {}
        self._keep = browser.keep
        pipe.listen(self._on_event)

    def route(self, session: str, page: ChromePage | None) -> None:
        if page is None:
            self._routes.pop(session, None)
        else:
            self._routes[session] = page

    def keep(self, work: Coroutine[Any, Any, None]) -> None:
        self._keep(work)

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
                opener.on_popup(str(info["targetId"]), str(info.get("url") or ""))
        elif method in ("Target.targetCrashed", "Target.targetDestroyed"):
            page = by_target.get(str(info.get("targetId")))
            if page is not None:
                crashed = method == "Target.targetCrashed"
                page.on_gone("The page crashed." if crashed else "The page closed itself.")


class ChromeBrowser:
    """The engine's handle on its Chrome; :meth:`tab` gives one chat's page."""

    def __init__(self, data_dir: Path, program: str = "") -> None:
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

    async def aclose(self) -> None:
        """End the browser and throw its profile away."""
        self._closed = True
        async with self._lock:
            await self._end()
        while self._beside:
            await asyncio.gather(*self._beside, return_exceptions=True)

    def keep(self, work: Coroutine[Any, Any, None]) -> None:
        """Run *work* beside; a browser that goes meanwhile is no mistake of its."""

        async def quietly() -> None:
            with contextlib.suppress(PipeClosed, PageGone, Refused):
                await work

        task = asyncio.create_task(quietly(), name="chrome-beside")
        self._beside.add(task)
        task.add_done_callback(self._beside.discard)

    # -- for the tabs ------------------------------------------------------

    async def open_page(self, sites: dict[str, LocalSite]) -> ChromePage:
        """A new page, in the browser that runs or in one started for it.

        Raises:
            BrowserError: ``no_browser`` with the reason.
        """
        async with self._lock:
            if self._closed:
                raise BrowserError("no_browser", "TST Desk is closing.")
            if self._run is not None and not self._run.pipe.alive:
                await self._end()
            if self._run is None:
                self._run = await self._start()
            run = self._run
            try:
                return await self._new_page(run, sites)
            except BaseException:
                if not run.pages:
                    self._run = None
                    self.keep(self._put_away(run))
                raise

    async def close_page(self, page: ChromePage) -> None:
        """Close *page*, and the browser when it was the last one."""
        page.close()
        async with self._lock:
            if self._run is not None:
                self._run.pages.discard(page)
                if not self._run.pages:
                    await self._end()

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
        command = [found.program, *flags_for(drawing), f"--user-data-dir={folder / 'profile'}"]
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
        said = exc.last_words if isinstance(exc, PipeClosed) else str(exc)
        for sign, meaning in _NEVER.items():
            if sign in said:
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

    async def _put_away(self, run: _Run) -> None:
        await run.pipe.end()
        await asyncio.to_thread(delete_run_folder, run.folder)


class ChromeTab:
    """One chat's page. Implements :class:`~tstd.browser.protocol.BrowserDriver`, and ``check``."""

    def __init__(self, browser: ChromeBrowser, tab_id: str) -> None:
        self.tab_id = tab_id
        #: The size of the window; a new page gets the last one.
        self.size = USUAL_SIZE
        self._browser = browser
        self._page: ChromePage | None = None
        #: The folders this chat has opened pages from, by the name in the address.
        self._sites: dict[str, LocalSite] = {}
        #: One call at a time: they share one page.
        self._busy = asyncio.Lock()

    # -- the look at a page ------------------------------------------------

    async def check(
        self,
        address: str | None = None,
        *,
        folder: str | None = None,
        sizes: Sequence[Size] = (),
        steps: Sequence[Step] = (),
        timeout_s: float = 120.0,
    ) -> PageCheck:
        """Open a page, go through sizes and steps, and tell all that was seen.

        *address* is a web address, ``localhost:3000/shop``, or the full path
        (or ``file://`` address) of a file or of a folder with an
        ``index.html``. ``None`` goes on with the page that is open. A file
        needs no server: its page gets the address ``http://<name>.localhost/``
        and the files of *folder* (its own folder when ``None``), and nothing
        outside it. The caller decides whether that folder may be read.

        *sizes* are gone through one after the other, and all *steps* in each.
        With an *address* the page is opened anew in each size, as somebody
        with such a window would. Without *sizes* it keeps the size it has,
        at first 1280x720. Below 600 wide it is a phone: touch, and taps
        instead of clicks. Make them with ``size_from`` and ``step_from``,
        which take what the agent wrote and refuse with a sentence for it.

        A step that can't be done ends the steps of that size (the rest is
        listed as not done); an ``expect`` that isn't true does not. ``click``
        waits up to 5 seconds for its target, ``wait`` as long as there is
        time. Pictures: one for each ``picture`` step; one of each size when
        there are no steps; one at the end of a size in which something went
        wrong. The page stays open for the next call, out of sight.

        What comes back is a :class:`PageCheck`. Its ``ok`` is the ending of
        this check (``check_code`` 0 or 1): the page opened, every step was
        done, every ``expect`` was true. The page's ``errors`` are all since
        the last call; they don't change ``ok``. ``timeout_s`` is for the
        whole call; when it is up, ``broke_off`` says what was going on, and
        what was seen until then is all there.

        Stop: cancel the call. An endless script ends too, and the page closes.

        Raises:
            BrowserError: Nothing was looked at. ``bad_request`` and
                ``not_found`` for what was asked, ``no_tab`` for ``None``
                without an open page, ``no_browser`` when none starts. The
                message is for the agent.
        """
        async with self._busy:
            place = None
            if address is not None:
                place = await asyncio.to_thread(place_of, address, folder)
            loop = asyncio.get_running_loop()
            until = loop.time() + timeout_s
            run = CheckRun(self, place, tuple(sizes) or (self.size,), tuple(steps), until)
            told = self._why_new(place is not None)
            page: ChromePage | None = None
            try:
                async with asyncio.timeout_at(until):
                    page = await self._live(open_new=place is not None)
                    await run.walk(page)
            except TimeoutError:
                page = self._page
                if not await run.time_is_up(page, timeout_s):
                    self._drop()
            except PageGone as gone:
                run.broke_off(str(gone))
            except PipeClosed as gone:
                run.broke_off(f"The browser ended. {gone.last_words}".strip())
            except Refused as exc:
                run.broke_off(f"The browser refused ({exc})")
            except asyncio.CancelledError:
                self._drop()
                raise
            finally:
                if self._page is not None:
                    self._page.cover()
            result = run.result
            if page is not None:
                result.errors, result.more_errors = page.errors.take()
                result.notes = [*told, *page.notes, *result.notes]
                page.notes = []
            result.file = self._file_of(result.address)
            result.by_card = self._browser.by_card
            return result

    async def address_of(self, page: ChromePage, place: Place) -> str:
        """The address to open for *place*; its folder is made known to the page."""
        if not place.file:
            return place.address
        site = next((s for s in self._sites.values() if s.folder == place.folder), None)
        if site is None:
            name = host_name(place.folder)
            taken, number = f"{name}.localhost", 2
            while taken in self._sites:
                taken, number = f"{name}-{number}.localhost", number + 1
            site = self._sites[taken] = LocalSite(taken, place.folder)
        await page.answer_for_files()
        address = await asyncio.to_thread(site.address_of, place.file)
        return f"{address}{place.rest}"

    # -- the page behind it ------------------------------------------------

    def _why_new(self, opens: bool) -> list[str]:
        """What to tell when the page of the last call is no longer there."""
        page = self._page
        if page is None or (page.run.pipe.alive and not page.gone):
            return []
        why = page.gone if page.run.pipe.alive else "The browser had ended by itself."
        return [f"{why} A new one was started."] if opens and why else []

    async def _live(self, open_new: bool) -> ChromePage:
        """The chat's page; with *open_new* a fresh one when there is none."""
        page = self._page
        if page is not None and (page.gone or not page.run.pipe.alive):
            gone = page.gone or "The browser had ended by itself."
            self._page = None
            await self._browser.close_page(page)
            if not open_new:
                raise BrowserError("no_tab", f"{gone} {NO_PAGE}")
            page = None
        if page is None:
            if not open_new:
                raise BrowserError("no_tab", NO_PAGE)
            page = await self._browser.open_page(self._sites)
            self._page = page
            await page.resize(self.size.width, self.size.height)
        return page

    def _drop(self) -> None:
        """Close the page at once; the rest is done beside."""
        page, self._page = self._page, None
        if page is not None:
            page.close()
            self._browser.keep(self._browser.close_page(page))

    def _file_of(self, address: str) -> str:
        site = self._sites.get(urlsplit(address).netloc)
        return (site.path_of(address) or "") if site is not None else ""

    async def close(self) -> None:
        """Close this chat's page. One that isn't open is fine."""
        page, self._page = self._page, None
        if page is not None:
            await self._browser.close_page(page)

    async def aclose(self) -> None:
        """A tab owns nothing; :meth:`close` is what closes the page."""
        return None

    # -- the older tools ---------------------------------------------------

    @contextlib.asynccontextmanager
    async def _using(
        self, within_s: float = OP_WITHIN_S, open_new: bool = False
    ) -> AsyncIterator[ChromePage]:
        """The page in front for one thing, with the driver's own errors."""
        async with self._busy:
            page: ChromePage | None = None
            try:
                async with asyncio.timeout(within_s):
                    page = await self._live(open_new)
                    await page.to_front()
                    yield page
            except TimeoutError as exc:
                if page is not None:
                    page.stop_script()
                raise BrowserError("timeout", "The page did not answer in time.") from exc
            except ScriptFailed as exc:
                raise BrowserError("script_error", str(exc)) from exc
            except (PageGone, PipeClosed) as exc:
                raise BrowserError("driver_crash", f"The page is gone: {exc}") from exc
            except Refused as exc:
                raise BrowserError("failed", str(exc)) from exc
            except asyncio.CancelledError:
                self._drop()
                raise
            finally:
                if self._page is not None:
                    self._page.cover()

    async def _load(self, page: ChromePage, address: str | None) -> dict[str, Any]:
        """Open *address*, or wait for what was begun; a slow page is told as loading."""
        loading = False
        try:
            async with asyncio.timeout(LOAD_WITHIN_S):
                if address is None:
                    await page.loaded()
                elif (error := await page.goto(address)) and error != SAVED:
                    raise BrowserError("failed", f"{page.short(address)}: {error}")
        except TimeoutError:
            loading = True
        told = await self._where(page)
        result: dict[str, Any] = {**told, "loading": loading}
        return result | ({"downloads": page.downloads} if page.downloads else {})

    async def _where(self, page: ChromePage) -> dict[str, str]:
        info = (await page.run.pipe.ask("Target.getTargetInfo", {"targetId": page.target}))[
            "targetInfo"
        ]
        return {"url": str(info.get("url") or ""), "title": str(info.get("title") or "")}

    async def navigate(self, url: str, read_access: str | None = None) -> dict[str, Any]:
        place = await asyncio.to_thread(place_of, local_address(url), read_access)
        async with self._using(START_WITHIN_S + LOAD_WITHIN_S + OP_WITHIN_S, True) as page:
            return await self._load(page, await self.address_of(page, place))

    async def go(self, action: GoAction) -> dict[str, Any]:
        async with self._using(LOAD_WITHIN_S + OP_WITHIN_S) as page:
            if action == "reload":
                await page.reload()
            elif not await page.step_back(-1 if action == "back" else 1):
                raise BrowserError("failed", f"There is no page to go {action} to.")
            return await self._load(page, None)

    async def click(self, x: float, y: float, button: str = "left") -> dict[str, Any]:
        async with self._using() as page:
            await page.press(x, y, button, touch=self.size.phone)
            return {"clicked": {"x": x, "y": y}, "button": button}

    async def type_text(self, text: str) -> dict[str, Any]:
        return await self.keys(text=text)

    async def keys(
        self, text: str | None = None, key: str | None = None, modifiers: Sequence[str] = ()
    ) -> dict[str, Any]:
        async with self._using() as page:
            if text:
                await page.strike(text_events(text))
            if key:
                await page.strike(key_events(key, modifiers))
        result: dict[str, Any] = {"typed_chars": len(text or "")}
        if key:
            result["pressed"] = "+".join([*modifiers, key])
        return result

    async def scroll(self, dx: int = 0, dy: int = 0) -> dict[str, Any]:
        async with self._using() as page:
            moved = await page.call(SCROLL_FN, [dx, dy])
        went = {"dx": round(moved["dx"]), "dy": round(moved["dy"])}
        result: dict[str, Any] = {"scrolled": went}
        if went != {"dx": dx, "dy": dy}:
            result["note"] = "It moved less than asked: that edge of the page or box is reached."
        return result

    async def screenshot_png(self) -> bytes:
        async with self._using() as page:
            return await page.picture()

    async def wait(self, timeout_ms: int = 1000, selector: str | None = None) -> dict[str, Any]:
        async with self._using(timeout_ms / 1000 + OP_WITHIN_S) as page:
            if not selector:
                await page.pause(timeout_ms / 1000)
                return {"waited_ms": timeout_ms, "selector": None}
            started = time.monotonic()
            while await page.call(SELECTOR_FN, selector) is not True:
                if (time.monotonic() - started) * 1000 >= timeout_ms:
                    raise BrowserError(
                        "timeout", f"Nothing matched {selector!r} in {timeout_ms} ms."
                    )
                await page.pause(WAIT_LOOK_S)
            waited = round((time.monotonic() - started) * 1000)
            return {"waited_ms": waited, "selector": selector, "found": True}

    async def read_page(self) -> PageRead:
        async with self._using() as page:
            read = parse_page_read(await page.call(READ_PAGE_FN, SCRIPT_LIMITS))
            return read.model_copy(update={"downloads": list(page.downloads)})

    async def hit_test(self, x: float, y: float) -> dict[str, Any]:
        async with self._using() as page:
            return normalize_hit(await page.call(HIT_TEST_FN, [x, y]), x, y)

    async def extract_candidates(self) -> list[dict[str, Any]]:
        async with self._using() as page:
            raw = await page.call(CANDIDATES_FN)
        return [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []
