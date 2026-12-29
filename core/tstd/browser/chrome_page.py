"""One chat's page in the agent's Chrome, at the level of the control protocol (TD-5591).

Each chat has a jar of its own for cookies and everything a site keeps, with
two tabs in it: the page, and an empty one. The empty one lies in front while
nobody looks, which stops the page from drawing (a 3D page kept four
processors busy in front and next to none behind). It has to be of the same
jar: one of another jar lies in another window and covers nothing.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
from collections.abc import Coroutine, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from ..logging import get_logger
from .chrome_downloads import downloads_folder, keep_download
from .chrome_errors import PageErrors, exception_text
from .chrome_files import LocalSite
from .chrome_pipe import ChromePipe, PipeClosed, Refused
from .chrome_scripts import PLAIN_FN, SETTLED_FN
from .page_scripts import call_expression

log = get_logger("tstd.browser")

#: How long letters and the first drawing may take after a page has loaded.
SETTLE_MS = 1_000
#: The empty page's answer to "what is there".
EMPTY = "about:blank"
#: A window narrower than this is taken for a phone: touch, and its way of laying out.
PHONE_BELOW = 600
#: Chrome draws no picture that is higher.
PICTURE_HEIGHT = 16_384
#: What :meth:`ChromePage.goto` answers for an address that is a file to save.
SAVED = "It is a file to save, not a page."
#: Chrome says "no page" a moment before it says that it saves a file instead.
SAVE_BEGINS_S = 0.5
#: How often, 50 ms apart, a new tab is asked for its address before it is closed.
POPUP_ADDRESS_LOOKS = 10
#: Downloads one page lists, as TST Desk's own browser.
DOWNLOADS_KEPT = 20


class ScriptFailed(Exception):
    """A line of code in the page ended with a mistake; its text is the mistake's."""


class _NotReadable(ScriptFailed):
    """The code could not even be read, so nothing of it has run."""


class PageGone(Exception):
    """The page is no longer there: it closed itself, or crashed."""


@dataclass(frozen=True)
class Value:
    """What a line of code gave back."""

    #: What JSON can carry; None for everything else.
    json: Any
    #: The value as text, also for an element or a function.
    text: str
    #: Whether JavaScript takes it for true.
    true: bool


class Running(Protocol):
    """The browser a page lives in."""

    pipe: ChromePipe
    folder: Path

    def route(self, session: str, page: ChromePage | None) -> None:
        """Send the events of *session* to *page*, or nowhere."""

    def keep(self, work: Coroutine[Any, Any, None]) -> None:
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
        #: What happened beside the errors: a dialog, a second tab, a saved file.
        self.notes: list[str] = []
        self.downloads: list[str] = []
        self.gone = ""
        self._sessions: set[str] = set()
        self._saving: dict[str, str] = {}
        self._popups: dict[str, str] = {}
        #: How the server answered the page itself: 200, 404; 0 when there was no answer.
        self.status = 0
        self._begun = 0
        self._loading = False
        self._changed = asyncio.Event()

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
                # The agent has just changed a file; an old copy would hide it.
                page.ask("Network.setCacheDisabled", {"cacheDisabled": True}),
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
        await self.run.pipe.ask("Target.activateTarget", {"targetId": self.target})

    def cover(self) -> None:
        """Put the empty tab in front. Sent, not waited for: it never holds a call up."""
        self.run.pipe.post("Target.activateTarget", {"targetId": self.empty_tab})

    async def resize(self, width: int, height: int) -> None:
        """The window's inside. Phones also get touch and lay a page out their own way."""
        phone = width < PHONE_BELOW
        size = {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": phone}
        await self.ask("Emulation.setDeviceMetricsOverride", size)
        touch: dict[str, Any] = {"enabled": phone}
        if phone:
            touch["maxTouchPoints"] = 5
        await self.ask("Emulation.setTouchEmulationEnabled", touch)
        self.errors.size = f"{width}x{height}"

    def stop_script(self) -> None:
        """End the script that runs now, an endless one too."""
        self.post("Runtime.terminateExecution")

    def close(self) -> None:
        """Throw the jar away, with whatever runs in it. Sent, not waited for; twice is fine."""
        self.on_gone("The page was closed.")
        for session in self._sessions:
            self.run.route(session, None)
        jar, self.context = self.context, ""
        if jar:
            self.run.pipe.post("Target.disposeBrowserContext", {"browserContextId": jar})

    # -- opening and loading -----------------------------------------------

    async def goto(self, address: str) -> str:
        """Open *address* anew and wait until it has loaded; "" or why it didn't open."""
        self._loading, self.status, begun = True, 0, self._begun
        answer = await self.ask("Page.navigate", {"url": address})
        if error := answer.get("errorText"):
            self._loading = False
            if "ERR_ABORTED" in error and await self._saves_instead(begun):
                return SAVED
            return str(error)
        if not answer.get("loaderId"):
            # The same page with another #place: Chrome only jumps there.
            await self.ask("Page.reload")
        await self.loaded()
        return ""

    async def _saves_instead(self, begun: int) -> bool:
        """Whether no page came because the address is a file to save; waits until it is."""
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(SAVE_BEGINS_S):
                while self._begun == begun:
                    await self._next_change()
        while self._saving:
            await self._next_change()
        return self._begun > begun

    async def _next_change(self) -> None:
        self._changed.clear()
        await self._changed.wait()
        if self.gone:
            raise PageGone(self.gone)

    async def pause(self, seconds: float) -> None:
        """Let the page go on for a while; ends early only with the page."""
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(seconds):
                while True:
                    await self._next_change()

    async def reload(self) -> None:
        """Begin to load the page again."""
        self._loading = True
        await self.ask("Page.reload")

    async def step_back(self, by: int) -> bool:
        """Begin to go *by* pages through the history; False when there is none there."""
        history = await self.ask("Page.getNavigationHistory")
        to = history["currentIndex"] + by
        if not 0 <= to < len(history["entries"]):
            return False
        await self.ask("Page.navigateToHistoryEntry", {"entryId": history["entries"][to]["id"]})
        return True

    async def loaded(self) -> None:
        """Wait until the page has loaded, its letters are there and it was drawn."""
        while True:
            while self._loading:
                await self._next_change()
            try:
                await self.call(SETTLED_FN, SETTLE_MS)
            except ScriptFailed:
                return  # the page has replaced what this asks with; it has loaded
            except Refused:
                # The page went on to another one while it was asked.
                await asyncio.sleep(0.05)
                continue
            if not self._loading:
                return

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

    async def run_code(self, code: str) -> Value:
        """Run the agent's own code, as the browser's console would.

        ``await`` works at the top, a promise is waited for, a function is
        called, and ``return`` may stand there as in a function's body.

        Raises:
            ScriptFailed: The code has a mistake or threw one.
        """
        try:
            result = await self._evaluate(code)
            if result.get("type") == "function":
                result = await self._of(result, "function () { return this(); }")
            if result.get("subtype") == "promise":
                awaited = {"promiseObjectId": result["objectId"]}
                result = _result(await self.ask("Runtime.awaitPromise", awaited))
            return await self._value(result)
        finally:
            self.post("Runtime.releaseObjectGroup", {"objectGroup": _GROUP})

    async def _evaluate(self, code: str) -> dict[str, Any]:
        bare = code.strip()
        if bare.startswith("{") and bare.endswith("}"):
            # An object, as in the browser's console; a block when it can't be read as one.
            with contextlib.suppress(_NotReadable):
                return await self._try(f"({bare})")
        try:
            return await self._try(code)
        except _NotReadable as exc:
            if "Illegal return" not in str(exc):
                raise
        return await self._try(f"(async () => {{ {code}\n}})()")

    async def _try(self, code: str) -> dict[str, Any]:
        asked = {"expression": code, "objectGroup": _GROUP, "awaitPromise": True}
        answer = await self.ask(
            "Runtime.evaluate", {**asked, "replMode": True, "userGesture": True}
        )
        return _result(answer)

    async def _of(self, thing: dict[str, Any], function: str) -> dict[str, Any]:
        asked = {
            "objectId": thing["objectId"],
            "functionDeclaration": function,
            "objectGroup": _GROUP,
            "userGesture": True,
        }
        return _result(await self.ask("Runtime.callFunctionOn", asked))

    async def _value(self, result: dict[str, Any]) -> Value:
        kind, special = result.get("type"), result.get("unserializableValue")
        if kind == "undefined":
            return Value(None, "undefined", False)
        if special is not None:  # NaN, Infinity, -0, 10n
            return Value(None, str(special), special not in ("NaN", "-0", "0n"))
        if "value" in result:
            value = result["value"]
            text = value if isinstance(value, str) else json.dumps(value)
            return Value(value, text, bool(value))
        described = str(result.get("description") or kind)
        try:
            plain = (await self._of(result, PLAIN_FN)).get("value")
        except ScriptFailed:
            plain = None  # it holds itself, or something the page may not read
        if not isinstance(plain, str):
            return Value(None, described, True)
        return Value(json.loads(plain), plain, True)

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

    async def picture(self, whole: bool = False) -> bytes:
        """The window as PNG, or the *whole* page as high as Chrome can draw one."""
        asked: dict[str, Any] = {"format": "png"}
        if whole:
            size = (await self.ask("Page.getLayoutMetrics"))["cssContentSize"]
            height = min(size["height"], PICTURE_HEIGHT)
            clip = {"x": 0, "y": 0, "width": size["width"], "height": height, "scale": 1}
            asked |= {"captureBeyondViewport": True, "clip": clip}
        return base64.b64decode((await self.ask("Page.captureScreenshot", asked))["data"])

    # -- files for the page ------------------------------------------------

    async def answer_for_files(self, session: str = "") -> None:
        """Have Chrome ask the driver for this chat's folders, and for every ``file:``."""
        patterns = [{"urlPattern": f"{site.origin}/*"} for site in self.sites.values()]
        asked = {"patterns": [*patterns, {"urlPattern": "file:*"}]}
        await self.run.pipe.ask("Fetch.enable", asked, session or self.session)

    async def _answer(self, session: str, params: dict[str, Any]) -> None:
        number, request = params["requestId"], params["request"]
        address = str(request["url"])
        pipe = self.run.pipe
        site = next((s for s in self.sites.values() if s.path_of(address) is not None), None)
        if site is None:
            # Only what a page is given may be read, and this wasn't given to it.
            self.errors.explain(address, "a page can't read files of the computer by file://")
            pipe.post(
                "Fetch.failRequest",
                {"requestId": number, "errorReason": "AccessDenied"},
                session,
            )
            return
        given = await asyncio.to_thread(
            site.answer, request["method"], address, request.get("headers") or {}
        )
        if given.why:
            self.errors.explain(address, given.why)
        pipe.post("Fetch.fulfillRequest", await asyncio.to_thread(given.params, number), session)

    # -- events ------------------------------------------------------------

    def on_event(self, session: str, method: str, params: dict[str, Any]) -> None:
        """What the browser says about this page, its frames and its workers."""
        if method == "Fetch.requestPaused":
            self.run.keep(self._answer(session, params))
        elif method == "Target.attachedToTarget":
            self._on_child(params)
        elif method == "Page.javascriptDialogOpening":
            self._on_dialog(params)
        elif method == "Page.downloadWillBegin":
            self._saving[params["guid"]] = str(params.get("suggestedFilename") or "")
            self._begun += 1
            self._changed.set()
        elif method == "Page.downloadProgress":
            self._on_download(params)
        elif session == self.session and params.get("frameId") == self.target:
            if method in ("Page.frameStartedLoading", "Page.frameStoppedLoading"):
                self._loading = method == "Page.frameStartedLoading"
                self._changed.set()
            elif method == "Network.responseReceived" and params.get("type") == "Document":
                self.status = int(params["response"]["status"])
        else:
            self.errors.on_event(method, params)

    def _on_child(self, params: dict[str, Any]) -> None:
        """A frame from another site, or a worker: it is held until it is told to go on."""
        child = params["sessionId"]
        self._sessions.add(child)
        self.run.route(child, self)

        async def begin() -> None:
            ask = self.run.pipe.ask
            with contextlib.suppress(Refused, PipeClosed):
                await asyncio.gather(
                    self.answer_for_files(child),
                    ask("Runtime.enable", None, child),
                    ask("Target.setAutoAttach", _AUTO_ATTACH, child),
                    ask("Log.enable", None, child),
                    return_exceptions=True,
                )
            self.run.pipe.post("Runtime.runIfWaitingForDebugger", None, child)

        self.run.keep(begin())

    def _on_dialog(self, params: dict[str, Any]) -> None:
        """A dialog would hold the page for good. Only what changes nothing is agreed to."""
        kind = params.get("type")
        agree = kind in ("alert", "beforeunload")
        self.post("Page.handleJavaScriptDialog", {"accept": agree})
        if kind != "beforeunload":
            done = "It was closed." if agree else "It was answered with Cancel."
            self.notes.append(f"The page showed a dialog ({kind}): {params.get('message')} {done}")

    def _on_download(self, params: dict[str, Any]) -> None:
        state, number = params.get("state"), params["guid"]
        if state not in ("completed", "canceled") or number not in self._saving:
            return
        name = self._saving[number]
        if state == "canceled":
            self._saved(number, f"The page began to save a file and broke off: {name}")
            return

        async def keep() -> None:
            saved = self.run.folder / "downloads" / number
            try:
                folder = await asyncio.to_thread(downloads_folder)
                kept = await asyncio.to_thread(keep_download, saved, name, folder)
            except OSError as exc:
                self._saved(number, f"The page saved {name}, which was not kept: {exc.strerror}")
                return
            self.downloads = [*self.downloads, str(kept)][-DOWNLOADS_KEPT:]
            self._saved(number, f"The page saved a file: {kept}")

        self.run.keep(keep())

    def _saved(self, number: str, note: str) -> None:
        del self._saving[number]
        self.notes.append(note)
        self._changed.set()

    def on_popup(self, target: str, address: str) -> None:
        """The page opened another tab, or that tab has got its address."""
        new = target not in self._popups
        self._popups[target] = address
        if new:
            self.run.keep(self._close_popup(target))

    async def _close_popup(self, target: str) -> None:
        """The chat has one page: another tab is told of and closed, or it would cover the page."""
        for _ in range(POPUP_ADDRESS_LOOKS):
            if self._popups[target] not in ("", EMPTY):
                break
            await asyncio.sleep(0.05)
        address = self._popups[target]
        self.run.pipe.post("Target.closeTarget", {"targetId": target})
        self.run.pipe.post("Target.activateTarget", {"targetId": self.target})
        if address in ("", EMPTY):
            self.notes.append("The page opened another, empty window, which was closed.")
            return
        self.notes.append(
            f"The page opened another tab, which was closed: {self.short(address)}. "
            "Open that address to look at it."
        )

    def on_gone(self, why: str) -> None:
        """The page crashed or closed itself."""
        self.gone = self.gone or why
        self.run.pipe.give_up(self.session, self.gone)
        self._changed.set()


#: Names the values one line of code leaves in the page, so that they can be let go.
_GROUP = "tst-check"
_AUTO_ATTACH = {"autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True}


def _result(answer: dict[str, Any]) -> dict[str, Any]:
    if details := answer.get("exceptionDetails"):
        text = exception_text(details).removesuffix(" (in a promise)")
        raise (_NotReadable if text.startswith("SyntaxError") else ScriptFailed)(text)
    result = answer.get("result")
    return result if isinstance(result, dict) else {}
