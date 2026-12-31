"""One chat's page in the agent's Chrome, at the level of the control protocol (TD-5591).

Each chat has a jar of its own for cookies and everything a site keeps, with
two tabs in it: the page, and an empty one. The empty one lies in front while
nobody looks, which stops the page from drawing (a 3D page kept four
processors busy in front and next to none behind). It has to be of the same
jar: one of another jar lies in another window and covers nothing.

What it stops is the drawing, not the scripts. A worker in an endless loop,
or a script that begins one when no call is going on, keeps a processor busy
until the page is closed.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import math
from collections.abc import Coroutine, Iterable
from pathlib import Path
from typing import Any, Protocol

from ..logging import get_logger
from .chrome_beside import Beside
from .chrome_code import ScriptFailed
from .chrome_errors import PageErrors, exception_text
from .chrome_files import Answer, LocalSite
from .chrome_pipe import ChromePipe, Refused
from .chrome_scripts import SETTLED_FN
from .chrome_words import PHONE_BELOW
from .page_scripts import call_expression
from .protocol import BrowserError

log = get_logger("tstd.browser")

#: How long letters and the first drawing may take after a page has loaded.
SETTLE_MS = 1_000
#: The empty page's answer to "what is there".
EMPTY = "about:blank"
#: Chrome draws no picture that is higher.
PICTURE_HEIGHT = 16_384
#: What :meth:`ChromePage.goto` answers for an address that is a file to save.
SAVED = "It is a file to save, not a page."
#: A page that still loads, and to which nothing has come for so long, is gone on
#: with without the parts that are missing.
QUIET_S = 10.0
#: What a page waits for before it has loaded, in the browser's words.
PARTS = ("Document", "Stylesheet", "Script", "Image", "Font", "Media", "TextTrack")
#: How many missing parts are named.
PARTS_NAMED = 3
#: Files handed to one page at the same time: each may be open, and a computer
#: lets a program have some hundred open at once.
FILES_AT_ONCE = 32
#: What Chrome calls the permission to talk to servers on this computer; the
#: second is the older word. It asks nobody without a window and only refuses.
LOCAL_SERVERS = ("loopback-network", "local-network-access")
#: How Chrome says that a page was not let through to one.
NOT_LET = "LocalNetworkAccessPermissionDenied"


class PageGone(Exception):
    """The page is no longer there: it closed itself, or crashed."""


class Running(Protocol):
    """The browser a page lives in."""

    pipe: ChromePipe
    folder: Path

    def route(self, session: str, page: ChromePage | None) -> None:
        """Send the events of *session* to *page*, or nowhere."""

    def keep(self, work: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        """Run *work* beside, and hold on to it."""


class ChromePage:
    """The page itself. Made by :meth:`open`."""

    def __init__(self, run: Running, sites: dict[str, LocalSite]) -> None:
        self.run = run
        self.sites = sites
        self.context = ""
        self.target = ""
        self.empty_tab = ""
        self.session = ""
        self.errors = PageErrors(self.short)
        #: What it did beside being a page: a dialog, a second tab, a saved file.
        self.beside = Beside(self)
        self.gone = ""
        self._sessions: set[str] = set()
        #: The frames from other sites: each has a session, and scripts, of its own.
        self._frames: set[str] = set()
        #: The addresses that may talk to servers on this computer.
        self._local: set[str] = set()
        #: What is being done for the page's files, and how much of it at once.
        self._handing: set[asyncio.Task[None]] = set()
        self._at_once = asyncio.Semaphore(FILES_AT_ONCE)
        #: Shared workers that are being got hold of.
        self._shared: set[asyncio.Task[None]] = set()
        #: How the server answered the page itself: 200, 404; 0 when there was no answer.
        self.status = 0
        self._loading = False
        #: It asked for another address; whether one is loaded is not known yet.
        self._leaving = False
        #: It never finished loading, and is gone on with all the same.
        self._unfinished = False
        #: It wasn't let through to a server on this computer.
        self._not_let = False
        #: The parts of the page that were asked for and have not come, by the
        #: browser's number: whose session asked, and the address. A frame of
        #: another site is asked for in one session and may come in another.
        self._missing: dict[str, tuple[str, str]] = {}
        #: When something of the page came last, and when it began to load.
        self._news = self._began = 0.0
        #: How many times the page itself was asked for, and why the last one didn't come.
        self.documents = 0
        self.failure = ""
        self._document = ""
        #: The address of the page that is there, and of one that is on its way.
        self._there = self._coming = ""
        #: The workers that belong to no page, by session: the address of each.
        self._workers: dict[str, str] = {}
        self._empty = True
        self._size = (0, 0)
        #: The tab that is to be in front: the page's while it is looked at, else the empty one.
        self.front = ""
        self.changed = asyncio.Event()

    @classmethod
    async def open(cls, run: Running, sites: dict[str, LocalSite]) -> ChromePage:
        """A new jar with its two empty tabs."""
        page = cls(run, sites)
        ask = run.pipe.ask
        page.context = (await ask("Target.createBrowserContext"))["browserContextId"]
        try:
            where = {"url": EMPTY, "browserContextId": page.context}
            page.empty_tab = (await ask("Target.createTarget", where))["targetId"]
            page.target = (await ask("Target.createTarget", where))["targetId"]
            to = {"targetId": page.target, "flatten": True}
            page.session = (await ask("Target.attachToTarget", to))["sessionId"]
            page._sessions.add(page.session)
            run.route(page.session, page)
            await asyncio.gather(
                page.ask("Page.enable"),
                page.ask("Runtime.enable"),
                page.ask("Log.enable"),
                page.ask("Network.enable"),
                page.ask("Inspector.enable"),
                # The agent has just changed a file; an old copy would hide it.
                page.ask("Network.setCacheDisabled", {"cacheDisabled": True}),
                # So would the copy a service worker keeps: it may be there, but isn't asked.
                page.ask("Network.setBypassServiceWorker", {"bypass": True}),
                page.ask("Target.setAutoAttach", _AUTO_ATTACH),
                page.answer_for_files(),
                ask(
                    "Browser.setDownloadBehavior",
                    {
                        "behavior": "allowAndName",
                        "browserContextId": page.context,
                        "downloadPath": str(run.folder / "downloads"),
                        "eventsEnabled": True,
                    },
                ),
            )
        except BaseException:
            page.close()
            raise
        return page

    async def ask(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """A request to this page.

        Raises:
            PageGone: The page isn't there any more.
            PipeClosed: The whole browser isn't.
            Refused: Chrome answered with an error.
        """
        if self.gone:
            raise PageGone(self.gone)
        try:
            return await self.run.pipe.ask(method, params, self.session)
        except Refused as exc:
            if self.gone or "Session with given id not found" in exc.message:
                raise PageGone(self.gone or "The page was closed.") from exc
            raise

    def post(self, method: str, params: dict[str, Any] | None = None) -> None:
        self.run.pipe.post(method, params, self.session)

    def short(self, address: str) -> str:
        """*address* as the agent knows it: a file of the folder by its path there."""
        for site in self.sites.values():
            if address.startswith(site.origin):
                return site.short(address)
        return address

    # -- in front, at a size, away -----------------------------------------

    async def to_front(self) -> None:
        if self.gone:
            raise PageGone(self.gone)
        self.front = self.target
        try:
            await self.run.pipe.ask("Target.activateTarget", {"targetId": self.target})
        except Refused as exc:
            if self.gone:
                raise PageGone(self.gone) from exc
            raise

    def cover(self) -> None:
        """Put the empty tab in front, which ends the page's drawing but not its scripts.

        Sent, not waited for: it never holds a call up.
        """
        self.front = self.empty_tab
        self.run.pipe.post("Target.activateTarget", {"targetId": self.empty_tab})

    async def resize(self, width: int, height: int) -> None:
        """The window's inside. Phones also get touch and lay a page out their own way."""
        if self._size == (width, height):
            return
        phone = width < PHONE_BELOW
        size = {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": phone}
        await self.ask("Emulation.setDeviceMetricsOverride", size)
        touch: dict[str, Any] = {"enabled": phone}
        if phone:
            touch["maxTouchPoints"] = 5
        await self.ask("Emulation.setTouchEmulationEnabled", touch)
        self._size = (width, height)
        self.errors.size = f"{width}x{height}"

    def stop_script(self) -> None:
        """End the script that runs now, an endless one too, in the page and in its frames.

        Not in its workers: one of them may be in the middle of its proper work.
        """
        for session in (self.session, *self._frames):
            self.run.pipe.post("Runtime.terminateExecution", None, session)

    def close(self) -> None:
        """Throw the jar away, with whatever runs in it. Sent, not waited for; twice is fine."""
        self.on_gone("The page was closed.")
        for session in self._sessions:
            self.run.route(session, None)
        jar, self.context = self.context, ""
        if jar:
            self.run.pipe.post("Target.disposeBrowserContext", {"browserContextId": jar})

    # -- opening and loading -----------------------------------------------

    async def leave(self) -> None:
        """Go to the empty page, best while covered.

        A page that is about to be replaced would otherwise come to the front
        once more: a heavy one made the next one wait ten seconds, one in an
        endless script for good.
        """
        if self._empty:
            return
        self.stop_script()
        self._loading_begins()
        await self.ask("Page.navigate", {"url": EMPTY})
        while self._loading:
            await self.next_change()
        self._empty = True

    async def goto(self, address: str, until: float | None = None) -> str:
        """Open *address* anew and wait until it has loaded; "" or why it didn't open.

        *until* as for :meth:`loaded`. A page of this chat's folders that Chrome didn't let
        through to a server on this computer is loaded once more: it was allowed to, and Chrome
        (159) says no all the same about once in a hundred times.
        """
        before = self.errors.so_far()
        self._loading_begins()
        self.status, self.errors.broke, begun = 0, "", self.beside.begun
        self._empty = False
        answer = await self.ask("Page.navigate", {"url": address})
        if error := answer.get("errorText"):
            self._loading = False
            if "ERR_ABORTED" in error and await self.beside.saves_instead(begun):
                return SAVED
            return str(error)
        if not answer.get("loaderId"):
            # The same page with another #place: Chrome only jumps there.
            await self.ask("Page.reload")
        await self.loaded(until)
        if self._not_let and self._site_of(address):
            self.errors.back_to(before)
            await self.reload()
            await self.loaded(until)
        return ""

    def _loading_begins(self) -> None:
        self._loading, self._unfinished, self._not_let = True, False, False
        self._missing.clear()
        self._news = self._began = asyncio.get_running_loop().time()

    async def next_change(self) -> None:
        """Wait until something about the page has changed.

        Raises:
            PageGone: That was its end.
        """
        if self.gone:
            raise PageGone(self.gone)
        self.changed.clear()
        await self.changed.wait()
        if self.gone:
            raise PageGone(self.gone)

    async def pause(self, seconds: float) -> None:
        """Let the page go on for a while; ends early only with the page."""
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(seconds):
                while True:
                    await self.next_change()

    async def reload(self) -> None:
        """Begin to load the page again."""
        self._loading_begins()
        await self.ask("Page.reload")

    async def step_back(self, by: int) -> bool:
        """Begin to go *by* pages through the history; False when there is none there."""
        history = await self.ask("Page.getNavigationHistory")
        to, entries = history["currentIndex"] + by, history["entries"]
        while 0 <= to < len(entries) and entries[to]["url"] == EMPTY:
            to += by  # one of ours, between two pages
        if not 0 <= to < len(entries):
            return False
        await self.ask("Page.navigateToHistoryEntry", {"entryId": entries[to]["id"]})
        return True

    async def loaded_again(self, until: float) -> None:
        """After a line of code: wait only when it sent the page to another address."""
        if (self._loading and not self._unfinished) or self._leaving:
            await self.loaded(until)

    async def loaded(self, until: float | None = None) -> None:
        """Wait until the page has loaded, its letters are there and it was drawn.

        A part that never comes (a picture, a script, a frame) would hold this up
        for good. With *until*, the time the call has, the page is gone on with
        when nothing has come for ``QUIET_S``, or when half of the time that was
        left is used up, and a note names what is missing. Without it the wait
        has no end of its own.
        """
        self._leaving = False
        now = asyncio.get_running_loop().time()
        half = now if until is None else now + (until - now) / 2
        without = ""
        while True:
            while self._loading and not self._unfinished:
                if until is None:
                    await self.next_change()
                else:
                    without = await self._more_comes(half)
            try:
                await self.call(SETTLED_FN, SETTLE_MS)
            except ScriptFailed:
                pass  # the page has replaced what this asks with
            except Refused:
                # The page went on to another one while it was asked.
                await asyncio.sleep(0.05)
                continue
            if not self._loading or self._unfinished:
                if self._loading and without:
                    self.beside.note(without)
                return

    async def _more_comes(self, half: float) -> str:
        """Wait for a change while the page loads, or find that nothing more comes.

        Then the page is ``_unfinished``, and what to tell about it comes back.
        """
        time = asyncio.get_running_loop().time
        enough = min(half, self._news + QUIET_S)
        if time() < enough or not self._missing:
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout_at(max(enough, time() + 1)):
                    await self.next_change()
            return ""
        # One that is busy with a script answers only after it, and isn't given up.
        with contextlib.suppress(Refused, ScriptFailed):
            await self.call("() => true")
        if self._loading and self._missing and time() >= min(half, self._news + QUIET_S):
            self._unfinished = True
            return (
                f"The page had not finished loading after {time() - self._began:.0f} s and was "
                f"gone on with. Still missing: {self.missing}."
            )
        return ""

    @property
    def missing(self) -> str:
        """The parts a page that still loads waits for, or ""."""
        if not self._loading:
            return ""
        named = list(dict.fromkeys(self.short(address) for _, address in self._missing.values()))
        more = len(named) - PARTS_NAMED
        return ", ".join(named[:PARTS_NAMED]) + (f" and {more} more" if more > 0 else "")

    # -- code in the page --------------------------------------------------

    async def call(self, function: str, arg: object = None) -> Any:
        """Run one of our own page scripts and return its value.

        Raises:
            ScriptFailed: The page has changed what the script relies on.
        """
        answer = await self.ask(
            "Runtime.evaluate",
            {
                "expression": call_expression(function, arg),
                "returnByValue": True,
                "awaitPromise": True,
            },
        )
        if "exceptionDetails" in answer:
            raise ScriptFailed(exception_text(answer["exceptionDetails"]))
        return answer["result"].get("value")

    # -- hands and eyes ----------------------------------------------------

    async def press(self, x: float, y: float, button: str = "left", touch: bool = False) -> None:
        """A click, or a tap with a finger."""
        if touch and button == "left":
            finger = {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]}
            await self.ask("Input.dispatchTouchEvent", finger)
            await self.ask("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
            return
        at: dict[str, Any] = {"x": x, "y": y}
        await self.ask("Input.dispatchMouseEvent", {**at, "type": "mouseMoved"})
        at |= {"button": button, "clickCount": 1}
        await self.ask("Input.dispatchMouseEvent", {**at, "type": "mousePressed"})
        await self.ask("Input.dispatchMouseEvent", {**at, "type": "mouseReleased"})

    async def strike(self, events: Iterable[dict[str, Any]]) -> None:
        """Send keys; waits for the last one, which comes after all the others."""
        waiting: dict[str, Any] | None = None
        for event in events:
            if waiting is not None:
                self.post("Input.dispatchKeyEvent", waiting)
            waiting = event
        if waiting is not None:
            await self.ask("Input.dispatchKeyEvent", waiting)

    async def picture(self) -> bytes:
        """The window as PNG.

        Raises:
            BrowserError: ``failed``: Chrome can't draw one, of a very big window for instance.
        """
        return await self._picture({}, *self._size)

    async def whole_picture(self) -> tuple[bytes, int]:
        """The page from top to bottom as PNG, and how much of its lower end is missing.

        Raises:
            BrowserError: As for :meth:`picture`.
        """
        size = (await self.ask("Page.getLayoutMetrics"))["cssContentSize"]
        width, height = size["width"], min(size["height"], PICTURE_HEIGHT)
        clip = {"x": 0, "y": 0, "width": width, "height": height, "scale": 1}
        png = await self._picture({"captureBeyondViewport": True, "clip": clip}, width, height)
        return png, math.ceil(size["height"] - height)

    async def _picture(self, more: dict[str, Any], width: float, height: float) -> bytes:
        try:
            answer = await self.ask("Page.captureScreenshot", {"format": "png", **more})
        except Refused as exc:
            if "Unable to capture" not in exc.message:
                raise
            why = f"Chrome could not draw a picture of {width:.0f}x{height:.0f}."
            raise BrowserError("failed", why) from exc
        data = answer["data"]  # a long one was unpacked beside the loop
        return data if isinstance(data, bytes) else base64.b64decode(data)

    # -- files for the page ------------------------------------------------

    async def answer_for_files(self, session: str = "") -> None:
        """Have Chrome ask the driver for this chat's folders, and for every ``file:``."""
        patterns = [{"urlPattern": f"{site.origin}/*"} for site in self.sites.values()]
        asked = {"patterns": [*patterns, {"urlPattern": "file:*"}]}
        await self.run.pipe.ask("Fetch.enable", asked, session or self.session)

    async def allow_local_servers(self) -> None:
        """Let the pages of this chat's folders talk to servers on this computer.

        A page the project's own server hands out may do so anyway; one from the
        disk is a stranger to Chrome, which then asks the person. Nobody sees that
        question here.
        """
        for origin in {site.origin for site in self.sites.values()} - self._local:
            self._local.add(origin)
            for name in LOCAL_SERVERS:
                asked = {
                    "permission": {"name": name},
                    "setting": "granted",
                    "origin": origin,
                    "browserContextId": self.context,
                }
                with contextlib.suppress(Refused):  # an older Chrome doesn't know the word
                    await self.run.pipe.ask("Browser.setPermission", asked)
                    break

    def _site_of(self, address: str) -> LocalSite | None:
        """The folder behind *address*, if it is one of this chat's.

        A page that such a page has written itself (``blob:``) is its own too.
        """
        address = address.removeprefix("blob:")
        return next((s for s in self.sites.values() if s.path_of(address) is not None), None)

    async def _site_asking(self, session: str, site: LocalSite) -> LocalSite | None:
        """The folder of the page that asks for something of *site*, if it has one.

        That is the page that is open. One that is on its way may ask for its parts
        before Chrome says that it is there, so its arrival is waited for. Setting
        out is not enough: a page can start for another address, save a file from
        it or stop, and all the while ask as if it were there.
        """
        if session in self._workers:
            return self._site_of(self._workers[session])
        while (page := self._site_of(self._there)) is not site:
            if self._site_of(self._coming) is not site:
                break
            await self.next_change()
        return page

    async def look_up(self, address: str) -> Answer | None:
        """What the open page would get for *address*; None when that is no file of a folder."""
        site = self._site_of(address)
        if site is None:
            return None
        if (page := self._site_of(self._there)) is not site:
            return await asyncio.to_thread(site.refuse, address, page)
        return await asyncio.to_thread(site.answer, "HEAD", address, {"Range": "bytes=0-0"})

    async def _answer(self, session: str, params: dict[str, Any]) -> None:
        number, request = params["requestId"], params["request"]
        address = str(request["url"])
        pipe = self.run.pipe
        site = self._site_of(address)
        if site is None:
            # Only what a page is given may be read, and this wasn't given to it.
            self.errors.explain(address, "a page can't read files of the computer by file://")
            pipe.post(
                "Fetch.failRequest",
                {"requestId": number, "errorReason": "AccessDenied"},
                session,
            )
            return
        itself = params.get("resourceType") == "Document" and params.get("frameId") == self.target
        page = site if itself else await self._site_asking(session, site)
        async with self._at_once:
            if page is site:
                headers = request.get("headers") or {}
                given = await asyncio.to_thread(
                    site.answer, request["method"], address, headers, itself
                )
            else:
                given = await asyncio.to_thread(site.refuse, address, page)
            if given.hidden:
                self.beside.on_hidden(given.hidden, given.leads_to)
                self.errors.leave_out(address)
            elif given.why:
                self.errors.explain(address, given.why)
            # What a shared worker loads is asked for in its own session, once there is one.
            if self._shared:
                await asyncio.wait(self._shared)
            answer = await asyncio.to_thread(given.params, number)
            if given.file is None:
                pipe.post("Fetch.fulfillRequest", answer, session)
            else:  # open until it is sent
                await pipe.ask("Fetch.fulfillRequest", answer, session, given.file)

    # -- events ------------------------------------------------------------

    def on_event(self, session: str, method: str, params: dict[str, Any]) -> None:
        """What the browser says about this page, its frames and its workers."""
        if method.startswith("Network."):
            self._on_network(session, method, params)
        elif method == "Fetch.requestPaused":
            handing = self.run.keep(self._answer(session, params))
            self._handing.add(handing)
            handing.add_done_callback(self._handing.discard)
        elif method == "Target.attachedToTarget":
            info = params["targetInfo"]
            self.run.keep(self._on_child(params["sessionId"], info["type"], str(info["url"])))
        elif method == "Target.detachedFromTarget":
            self._on_child_gone(params["sessionId"])
        elif method == "Inspector.targetCrashed" and session == self.session:
            self.on_gone("The page crashed.")
        elif method == "Page.javascriptDialogOpening":
            self.beside.on_dialog(params)
        elif method == "Page.downloadWillBegin":
            self.beside.on_download_begun(params)
        elif method == "Page.downloadProgress":
            self.beside.on_download(params)
        elif method == "Page.frameNavigated":
            if params["frame"]["id"] == self.target:
                self._there = str(params["frame"]["url"])
                if params["frame"].get("loaderId") == self._document:
                    self._coming = ""
                self.beside.new_page()
                self.changed.set()
        elif session == self.session and params.get("frameId") == self.target:
            if method in ("Page.frameStartedLoading", "Page.frameStoppedLoading"):
                begins = method == "Page.frameStartedLoading"
                if begins and not self._loading:
                    self._news = self._began = asyncio.get_running_loop().time()
                self._loading, self._unfinished = begins, False
                self.changed.set()
            elif method == "Page.frameRequestedNavigation":
                self._leaving = True
        else:
            self.errors.on_event(method, params)

    def _on_network(self, session: str, method: str, params: dict[str, Any]) -> None:
        """What was asked for and what has come: the page itself, and the parts it waits for."""
        kind, part = params.get("type"), str(params.get("requestId"))
        itself = kind == "Document" and params.get("frameId") == self.target
        if method == "Network.requestWillBeSent":
            address = str(params["request"]["url"])
            self.errors.asked(part, address)
        if method == "Network.requestWillBeSent" and kind in PARTS:
            self._missing[part] = (session, address)
            if itself:
                self.errors.document, self._document = address, part
                self.errors.broke = ""
                self.status, self.failure = 0, ""
                self.documents += 1
                self.beside.new_page()
                self._coming = address
        elif method == "Network.responseReceived" and itself:
            self.status = int(params["response"]["status"])
        elif method == "Network.loadingFailed" and part == self._document:
            self.failure = str(params.get("errorText") or "")
            self._coming = ""  # or it was a file to save, and the page stays
            self.changed.set()
        elif method == "Network.loadingFailed" and session == self.session:
            refused = params.get("corsErrorStatus") or {}
            self._not_let = self._not_let or refused.get("corsError") == NOT_LET
        if part in self._missing:
            self._news = asyncio.get_running_loop().time()
            if method in ("Network.loadingFinished", "Network.loadingFailed"):
                del self._missing[part]

    def _on_child(self, child: str, kind: str, address: str) -> Coroutine[Any, Any, None]:
        """A frame from another site, or a worker: it is held until it is told to go on."""
        self._sessions.add(child)
        self.run.route(child, self)
        if kind == "iframe":
            self._frames.add(child)
        elif kind in ("service_worker", "shared_worker"):
            self._workers[child] = address
        return self._begin(child, kind)

    async def _begin(self, child: str, kind: str) -> None:
        with contextlib.suppress(Refused):
            await self.answer_for_files(child)
        post = self.run.pipe.post
        # Only sent: a service worker answers none of it before it goes on.
        post("Runtime.enable", None, child)
        post("Target.setAutoAttach", _AUTO_ATTACH, child)
        post("Log.enable", None, child)
        if kind == "iframe":
            post("Network.enable", None, child)
        post("Runtime.runIfWaitingForDebugger", None, child)

    def _on_child_gone(self, child: str) -> None:
        for part in [part for part, (whose, _) in self._missing.items() if whose == child]:
            del self._missing[part]
        self._sessions.discard(child)
        self._frames.discard(child)
        self._workers.pop(child, None)
        self.run.route(child, None)
        self.run.pipe.give_up(child, "It is gone.")

    def on_shared_worker(self, target: str, address: str) -> None:
        """A worker for several pages belongs to none, so Chrome doesn't hand it over by itself."""

        async def begin() -> None:
            to = {"targetId": target, "flatten": True}
            answer = await self.run.pipe.ask("Target.attachToTarget", to)
            await self._on_child(answer["sessionId"], "shared_worker", address)

        started = self.run.keep(begin())
        self._shared.add(started)
        started.add_done_callback(self._shared.discard)

    def on_gone(self, why: str) -> None:
        """The page crashed or closed itself, or its browser went."""
        self.gone = self.gone or why
        self.run.pipe.give_up(self.session, self.gone)
        for handing in self._handing:
            handing.cancel()
        self.changed.set()


_AUTO_ATTACH = {"autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True}
