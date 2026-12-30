"""One chat's page in the agent's Chrome (TD-5591)."""

from __future__ import annotations

import asyncio
import contextlib
import secrets
import time
from collections.abc import AsyncIterator, Sequence
from http import HTTPStatus
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from .address import local_address
from .chrome_check import LOOK_EVERY_S, CheckRun, Place, place_of, status_text
from .chrome_code import ScriptFailed
from .chrome_errors import PageError
from .chrome_files import SITES, LocalSite, host_name
from .chrome_input import key_events, text_events
from .chrome_page import SAVED, ChromePage, PageGone
from .chrome_pipe import PipeClosed, Refused
from .chrome_scripts import SHOWS_FN
from .chrome_start import START_WITHIN_S
from .chrome_words import PageCheck, Size, Step
from .page_read import SCRIPT_LIMITS, PageRead, parse_page_read
from .page_scripts import CANDIDATES_FN, HIT_TEST_FN, READ_PAGE_FN, SCROLL_FN, SELECTOR_FN
from .protocol import BrowserError, GoAction, normalize_hit

if TYPE_CHECKING:
    from .chrome import ChromeBrowser

#: The window a page gets when nobody says another size.
USUAL_SIZE = Size(1280, 720)
#: How long the older tools wait for one thing, and for a page to load, as in
#: TST Desk's own browser (``panel``).
OP_WITHIN_S = 20.0
LOAD_WITHIN_S = 30.0
#: How many different mistakes of a page the answer to opening it lists; the rest by number.
ERRORS_TOLD = 10

NO_PAGE = "This chat has no page open in the browser yet. Say which address or file to open."
#: It had one: a page is closed when its turn ends, and when it no longer answers.
PAGE_CLOSED = (
    "This chat has no page open in the browser any more: it is closed when a turn ends. "
    "Open it again."
)


def _told(error: PageError) -> str:
    """One mistake of the page: "script: TypeError: x is null (app.js:3:5), 4 times"."""
    place = f" ({error.where})" if error.where else ""
    times = f", {error.count} times" if error.count > 1 else ""
    return f"{error.kind}: {error.text}{place}{times}"


class ChromeTab:
    """One chat's page. Implements :class:`~tstd.browser.protocol.BrowserDriver`, and ``check``."""

    def __init__(self, browser: ChromeBrowser, tab_id: str) -> None:
        self.tab_id = tab_id
        #: The size of the window; a new page gets the last one.
        self.size = USUAL_SIZE
        self._browser = browser
        self._page: ChromePage | None = None
        self._had_one = False
        #: The folders this chat has opened pages from, by the name in the address.
        self._sites: dict[str, LocalSite] = {}
        #: Why the last page went, once a call has said so.
        self._told = ""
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
        needs no server: its page gets an address, the one in the result, and
        the files of *folder* (its own folder when ``None``), and nothing
        outside it. A part of that address is random, so it can't be worked
        out, only used as it was given; it stays the same in a chat. The page
        may talk to servers on this computer, as the project's own page may.

        The caller decides whether that folder may be read, and that means by
        whatever scripts the page has, and nothing keeps a script from sending
        away what it reads. With ``None`` that is all that lies beside the file
        and below. No file or folder in it whose name begins with a dot is
        handed out, ``.env`` and ``.git`` for instance, and a note names what the
        page asked for in vain. When *address* itself lies in a hidden folder of
        *folder*, the page also has what is beside it and below, but no further
        hidden things in there. What needs a hidden thing doesn't work then,
        often without an error: the note is all there is to see of it.

        *sizes* are gone through one after the other, and all *steps* in each.
        With an *address* the page is opened anew in each size, as somebody
        with such a window would. Without *sizes* it keeps the size it has,
        at first 1280x720. Below 600 wide it is a phone: touch, and taps
        instead of clicks. Make them with ``size_from`` and ``step_from``,
        which take what the agent wrote and refuse with a sentence for it.

        A page is waited for until it has loaded. When a part of it never comes
        (a picture, a script, a frame), it is gone on with after 10 seconds
        without news, or when half of the time is used up, and a note names
        what is missing. The page itself is waited for as long as there is time.

        A step that can't be done ends the steps of that size (the rest is
        listed as not done); an ``expect`` that isn't true does not. ``click``
        waits up to 5 seconds for its target, ``wait`` as long as there is
        time. Pictures: one for each ``picture`` step; one of each size when
        there are no steps; one at the end of a size in which something went
        wrong. The page stays open for the next call, out of sight.

        What comes back is a :class:`PageCheck`. Its ``ok`` is the ending of
        this check (``check_code`` 0 or 1): the page opened, every step was
        done, every ``expect`` was true. The page's ``errors`` are all since
        the last call, or since it was opened when this call opens one; they
        don't change ``ok``. ``timeout_s`` is for the whole call; when it is
        up, ``broke_off`` says what was going on, and what was seen until then
        is all there. A last look follows, which takes up to 5 seconds more
        when the page doesn't answer; then it is closed.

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
                if page is not None:
                    self._browser.doubt(page.run)
                if not await run.time_is_up(page, timeout_s):
                    self._drop()
            except (PageGone, PipeClosed) as gone:
                run.broke_off(str(gone))
                self._told = str(gone)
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
                result.notes = [*told, *page.beside.take_notes(), *result.notes]
            result.file = self._file_of(result.address)
            result.by_card = self._browser.by_card
            return result

    async def address_of(self, page: ChromePage, place: Place) -> str:
        """The address to open for *place*; its folder is made known to the page."""
        if not place.file:
            return place.address
        site = self._site(place.folder, place.named)
        await page.answer_for_files()
        await page.allow_local_servers()
        address = await asyncio.to_thread(site.address_of, place.file)
        return f"{address}{place.rest}"

    def _site(self, folder: str, named: tuple[str, ...] = ()) -> LocalSite:
        """The address of *folder* in this chat: the same as last time, or a new one.

        No page can guess the address of another one: a part of it is random.
        """
        for site in self._sites.values():
            if (site.folder, site.named) == (folder, named):
                return site
        plain = self._site(folder) if named else None
        host = f"{host_name(folder)}-{secrets.token_hex(8)}.{SITES}"
        self._sites[host] = LocalSite(host, folder, named, plain)
        return self._sites[host]

    # -- the page behind it ------------------------------------------------

    def _why_new(self, opens: bool) -> list[str]:
        """What to tell when the page of the last call is no longer there."""
        page = self._page
        if page is None or not page.gone:
            return []
        return [f"{self._went(page)} A new one was started."] if opens else []

    def _went(self, page: ChromePage) -> str:
        """Why *page* is gone, in full only the first time."""
        ended = "The browser ended."
        if not page.gone.startswith(ended):
            return page.gone
        details = "" if page.gone == self._told else page.gone.removeprefix(ended)
        return f"The browser had ended by itself.{details}"

    async def _live(self, open_new: bool) -> ChromePage:
        """The chat's page; with *open_new* a fresh one when there is none."""
        page = self._page
        if page is not None and page.gone:
            gone = self._went(page)
            self._page = None
            await self._browser.close_page(page)
            if not open_new:
                raise BrowserError("no_tab", f"{gone} {NO_PAGE}")
            page = None
        if page is None:
            if not open_new:
                raise BrowserError("no_tab", PAGE_CLOSED if self._had_one else NO_PAGE)
            page = await self._browser.open_page(self._sites)
            self._page, self._told, self._had_one = page, "", True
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

    @property
    def is_open(self) -> bool:
        """Whether there is a page, also one that has gone since."""
        return self._page is not None

    async def close(self) -> None:
        """Close this chat's page; the next one has the usual size. One that isn't open is fine."""
        page, self._page = self._page, None
        self.size = USUAL_SIZE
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
                    if open_new:
                        await page.leave()
                    await page.to_front()
                    yield page
            except TimeoutError as exc:
                if page is not None:
                    page.stop_script()
                    self._browser.doubt(page.run)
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
        if address is not None:
            page.errors.take()  # the last page's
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
        if saved := page.beside.downloads:
            result["downloads"] = saved
        if hidden := page.beside.take_hidden():
            result["note"] = hidden
        errors, more = page.errors.take()
        if errors:
            result["errors"] = [_told(error) for error in errors[:ERRORS_TOLD]]
        if more := more + len(errors[ERRORS_TOLD:]):
            result["more_errors"] = more
        return result

    async def no_page(self) -> str:
        """Why the open page is none to judge the work by, or "" (TD-5591): the server
        answered with an error, or a script broke and nothing is to be seen."""
        page = self._page
        if page is None or page.gone:
            return ""
        if page.status >= HTTPStatus.BAD_REQUEST:
            return f"The server answered {status_text(page.status)}."
        shows = True
        if page.errors.broke:
            with contextlib.suppress(BrowserError):
                async with self._using() as page:
                    shows = bool(await page.call(SHOWS_FN))
        return "" if shows else f"The page is blank. A script in it failed: {page.errors.broke}."

    async def _where(self, page: ChromePage) -> dict[str, str]:
        info = (await page.run.pipe.ask("Target.getTargetInfo", {"targetId": page.target}))[
            "targetInfo"
        ]
        return {"url": str(info.get("url") or ""), "title": str(info.get("title") or "")}

    async def current_url(self) -> str:
        page = self._page
        return "" if page is None or page.gone else (await self._where(page))["url"]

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
                await page.pause(LOOK_EVERY_S)
            waited = round((time.monotonic() - started) * 1000)
            return {"waited_ms": waited, "selector": selector, "found": True}

    async def read_page(self) -> PageRead:
        async with self._using() as page:
            read = parse_page_read(await page.call(READ_PAGE_FN, SCRIPT_LIMITS))
            beside = page.beside
            more = {"downloads": list(beside.downloads), "note": beside.take_hidden()}
            return read.model_copy(update=more)

    async def hit_test(self, x: float, y: float) -> dict[str, Any]:
        async with self._using() as page:
            return normalize_hit(await page.call(HIT_TEST_FN, [x, y]), x, y)

    async def extract_candidates(self) -> list[dict[str, Any]]:
        async with self._using() as page:
            raw = await page.call(CANDIDATES_FN)
        return [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []
