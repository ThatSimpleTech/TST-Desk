"""One look at a page: the walk through sizes and steps (TD-5591).

How it is called stands at :meth:`tstd.browser.chrome_tab.ChromeTab.check`,
its words are in ``chrome_words``.
"""

from __future__ import annotations

import asyncio
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from .address import local_address, local_file
from .chrome_code import ScriptFailed, Value, run_code
from .chrome_files import index_missing, leads_to_hidden, named_in
from .chrome_input import key_events, parse_key, text_events
from .chrome_page import SAVED, ChromePage, PageGone
from .chrome_pipe import PipeClosed, Refused
from .chrome_scripts import FIND_FN, FOCUSED_FN, MATCHES_FN, MEASURE_FN
from .chrome_words import PageCheck, Picture, Size, SizeResult, Step, StepResult
from .page_scripts import SCROLL_FN
from .protocol import BrowserError

if TYPE_CHECKING:
    from .chrome_tab import ChromeTab

#: How long a click waits for its target to be there, free and switched on.
TARGET_WITHIN_S = 5.0
#: How often something that is waited for is looked at.
LOOK_EVERY_S = 0.1
#: How long the last picture may take after the time was up.
LAST_PICTURE_S = 5.0

_POINT = re.compile(r"\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*")


@dataclass(frozen=True)
class Place:
    """What to open: an address, or a file with the folder its page may use."""

    address: str = ""
    file: str = ""
    folder: str = ""
    #: What follows the file's name in the address: "?level=2#top".
    rest: str = ""
    #: The hidden things of the folder that the page has all the same.
    named: tuple[str, ...] = ()


def place_of(asked: str, folder: str | None) -> Place:
    """Read *asked*, an address, a file or a folder. Blocking: call it off the loop.

    Raises:
        BrowserError: ``not_found`` when there is no such file, ``bad_request``
            when *folder* doesn't hold it, when it is a link to something
            hidden, or when the address isn't one.
    """
    asked = asked.strip()
    address = local_address(asked)
    file, rest = local_file(address), ""
    if file is None:
        if re.match(r"(localhost|127\.0\.0\.1|\[::1\])(:\d+)?(/|$)", asked):
            address = f"http://{asked}"
        if not urlsplit(address).scheme:
            raise BrowserError(
                "bad_request",
                f"{asked!r} is neither a web address nor the full path of a file or folder.",
            )
        return Place(address=address)
    if asked.startswith("file:"):
        parts = urlsplit(asked)
        rest = (f"?{parts.query}" if parts.query else "") + (
            f"#{parts.fragment}" if parts.fragment else ""
        )
    elif not os.path.exists(file) and (cut := re.search(r"[?#]", asked)):
        file, rest = local_file(asked[: cut.start()]) or file, asked[cut.start() :]
    if not os.path.exists(file):
        raise BrowserError("not_found", f"There is no file {file}.")
    real = os.path.realpath(file)
    root = os.path.realpath(os.path.expanduser(folder)) if folder else ""
    if root and real != root and not real.startswith(root.rstrip(os.sep) + os.sep):
        raise BrowserError("bad_request", f"{file} isn't in the folder {folder}.")
    if leads_to_hidden(file, real, root):
        raise BrowserError(
            "bad_request",
            f"{file} is a link to {real}, which is hidden: a name in it begins with a dot. "
            "Open it by that path if you want it.",
        )
    if os.path.isdir(real) and not os.path.isfile(os.path.join(real, "index.html")):
        raise BrowserError("not_found", index_missing(real))
    root = root or (real if os.path.isdir(real) else str(Path(real).parent))
    return Place(file=real, folder=root, rest=rest, named=named_in(root, real))


class CheckRun:
    """One walk through the sizes and steps. The tab holds the page and the lock."""

    def __init__(
        self,
        tab: ChromeTab,
        place: Place | None,
        sizes: Sequence[Size],
        steps: Sequence[Step],
        until: float,
    ) -> None:
        self.tab = tab
        self.place = place
        self.sizes = sizes
        self.steps = steps
        self.until = until
        self.result = PageCheck()
        #: What is being done now, for the message when the time is up.
        self.doing = "getting the browser ready"
        self._at: StepResult | None = None
        #: How many pages it had asked for before.
        self._documents = 0

    async def walk(self, page: ChromePage) -> None:
        """All of it. What was seen is in ``result`` even when this is cut off."""
        self._documents = page.documents
        for size in self.sizes:
            if self.place is not None:
                page.cover()
                await page.leave()
                if not self.result.sizes:
                    page.errors.take()  # the last page's, come after its call had ended
            await page.to_front()
            await page.resize(size.width, size.height)
            self.tab.size = size
            seen = SizeResult(size)
            if self.place is not None and not await self._open(page, self.place, size):
                return
            self.result.sizes.append(seen)
            await self._go_through(page, seen)
            self.doing = f"measuring the page at {size}"
            await self._measure(page, seen)

    async def _open(self, page: ChromePage, place: Place, size: Size) -> bool:
        self.doing = f"opening the page at {size}"
        address = await self.tab.address_of(page, place)
        if error := await page.goto(address, self.until):
            self.result.address = address
            self.result.not_opened = _plain(error, page)
        elif page.status >= HTTPStatus.BAD_REQUEST:
            # Its page is there to be looked at, but it isn't the one that was asked for.
            self.result.not_opened = f"The server answered {status_text(page.status)}."
        return not error

    async def _go_through(self, page: ChromePage, seen: SizeResult) -> None:
        for number, step in enumerate(self.steps, start=1):
            self._at = result = StepResult(number, step)
            self.doing = f"step {number} ({step.kind}) at {seen.size}"
            seen.steps.append(result)
            try:
                await self._do(page, seen, result)
            except ScriptFailed as exc:
                result.ok, result.message = False, str(exc)
                page.errors.forget(str(exc))
            except BrowserError as exc:
                result.ok, result.message = False, exc.message
            self._at = None
            if not result.ok and step.kind != "expect":
                # What follows was meant for a page on which this had worked.
                for later, left in enumerate(self.steps[number:], start=number + 1):
                    seen.steps.append(
                        StepResult(later, left, ok=False, message=f"not done after step {number}")
                    )
                break
        # One picture ends a size that has none, and one that went wrong since its last.
        wrong = max((s.number for s in seen.steps if not s.ok), default=0)
        last = max((p.step or 0 for p in seen.pictures), default=0)
        if not self.steps or wrong > last:
            self.doing = f"taking the picture at {seen.size}"
            try:
                seen.pictures.append(Picture(await page.picture(), seen.size))
            except BrowserError as exc:
                page.beside.note(exc.message)

    async def _do(self, page: ChromePage, seen: SizeResult, result: StepResult) -> None:
        kind, value = result.step.kind, result.step.value
        if kind == "click":
            result.message = await self._click(page, value, seen.size.phone)
            await page.loaded(self.until)
        elif kind == "type":
            if not await page.call(FOCUSED_FN):
                result.message = "no field had the focus (click it first); the page got the keys"
            await page.strike(text_events(value))
        elif kind == "key":
            key, held = parse_key(value)
            await page.strike(key_events(key, held))
            await page.loaded(self.until)
        elif kind == "scroll":
            await self._scroll(page, value, result)
        elif kind == "wait":
            await self._wait(page, value)
        elif kind == "picture":
            whole = value == "page"
            png, left_out = await page.whole_picture() if whole else (await page.picture(), 0)
            seen.pictures.append(Picture(png, seen.size, result.number, whole, left_out))
            if left_out:
                result.message = (
                    f"the page is higher than Chrome can draw: {left_out} pixels at its lower end "
                    "are missing (scroll there and take a picture of the window)"
                )
        else:
            given = await self._run(page, value)
            result.value, result.text = given.json, given.text
            if kind == "expect":
                result.ok = given.true
            else:
                await page.loaded_again(self.until)

    async def _run(self, page: ChromePage, code: str) -> Value:
        try:
            return await run_code(page, code)
        except Refused as exc:
            if "navigated" in exc.message or "context" in exc.message:
                # The code sent the page on to another address: it has done its work.
                return Value(None, "(the page went on to another address)", True)
            raise

    async def _click(self, page: ChromePage, target: str, phone: bool) -> str:
        if point := _POINT.fullmatch(target):
            await page.press(float(point.group(1)), float(point.group(2)), touch=phone)
            return ""
        until = min(asyncio.get_running_loop().time() + TARGET_WITHIN_S, self.until)
        before: tuple[float, float] | None = None
        while True:
            spot = await page.call(FIND_FN, target)
            why = _not_clickable(spot, target)
            if not why:
                here = (float(spot["x"]), float(spot["y"]))
                # Twice at the same place, so that nothing is hit while it flies in.
                if here == before:
                    await page.press(here[0], here[1], touch=phone)
                    more = spot["found"] - 1
                    return f"{more} more would fit {target!r}; the first was taken" if more else ""
                before = here
            if asyncio.get_running_loop().time() >= until:
                raise BrowserError("not_found", why or f"{target!r} doesn't stand still.")
            await page.pause(LOOK_EVERY_S)

    async def _scroll(self, page: ChromePage, value: float | str, result: StepResult) -> None:
        if isinstance(value, str):
            spot = await page.call(FIND_FN, value)
            if not spot["found"] or spot.get("hidden"):
                raise BrowserError("not_found", _not_clickable(spot, value))
            return
        moved = await page.call(SCROLL_FN, [0, value])
        if round(moved["dy"]) != round(value):
            result.message = f"moved {round(moved['dy'])}: the end of the page is reached"

    async def _wait(self, page: ChromePage, value: float | str) -> None:
        if not isinstance(value, str):
            await page.pause(value / 1000)
            return
        problem = ""
        while True:
            try:
                if await page.call(MATCHES_FN, value) or (await run_code(page, value)).true:
                    return
                problem = ""
            except ScriptFailed as exc:
                problem = f" As code it says: {exc}"
            except Refused:
                await page.loaded(self.until)  # it went on to another page meanwhile
            self.doing = (
                f"waiting for {value!r}: nothing matches it as a selector and it isn't true "
                f"as code.{problem}"
            )
            await page.pause(LOOK_EVERY_S)

    async def _measure(self, page: ChromePage, seen: SizeResult) -> None:
        told = await page.call(MEASURE_FN)
        seen.content_width, seen.content_height = int(told["width"]), int(told["height"])
        self.result.address, self.result.title = str(told["url"]), str(told["title"])
        if self.result.address.startswith("chrome-error:"):
            # Chrome's own page about it; which one was asked for is known here only.
            self.result.address = page.errors.document or self.result.address
            short = page.short(self.result.address)
            if page.documents == self._documents:
                self.result.not_opened = (
                    f"The page of the last call had not opened ({short}); nothing else was opened."
                )
            elif not self.result.not_opened:
                why = page.failure or "net::ERR_HTTP_RESPONSE_CODE_FAILURE"
                self.result.not_opened = f"The page went on to {short}. {_plain(why, page)}"

    # -- when it doesn't end by itself -------------------------------------

    async def time_is_up(self, page: ChromePage | None, seconds: float) -> bool:
        """Say what it was busy with and look once more; whether the page still answers."""
        missing = f" (still missing: {page.missing})" if page is not None and page.missing else ""
        self.broke_off(f"The time was up ({seconds:g} s) while {self.doing}{missing}")
        if page is None:
            return True
        page.stop_script()
        if not self.result.sizes:
            self.result.sizes.append(SizeResult(self.tab.size))
        seen = self.result.sizes[-1]
        try:
            async with asyncio.timeout(LAST_PICTURE_S):
                await page.to_front()
                seen.pictures.append(Picture(await page.picture(), seen.size))
                await self._measure(page, seen)
        except BrowserError as exc:
            page.beside.note(exc.message)
        except (TimeoutError, ScriptFailed, Refused, PageGone, PipeClosed):
            self.result.notes.append("The page no longer answered and was closed.")
            return False
        return True

    def broke_off(self, why: str) -> None:
        self.result.broke_off = why if why.endswith(".") else f"{why}."
        if self._at is not None:
            self._at.ok, self._at.message = False, "not finished"
            seen = self.result.sizes[-1]
            for later, left in enumerate(self.steps[self._at.number :], self._at.number + 1):
                seen.steps.append(StepResult(later, left, ok=False, message="not begun"))
        looked = {seen.size for seen in self.result.sizes}
        if missing := [str(size) for size in self.sizes if size not in looked]:
            self.result.notes.append(f"Not looked at: {', '.join(missing)}.")


def _not_clickable(spot: Mapping[str, Any], target: str) -> str:
    """Why *target* can't be clicked, or ""."""
    if not spot.get("found"):
        known = ", ".join(repr(name) for name in spot.get("known") or [])
        return f"Nothing on the page fits {target!r}. " + (
            f"What can be clicked: {known}." if known else "Nothing on it can be clicked."
        )
    if spot.get("hidden"):
        return f"{target!r} is there ({spot['what']}) but can't be seen."
    if spot.get("off"):
        return f"{target!r} is there ({spot['what']}) but switched off (disabled)."
    if spot.get("cover"):
        return f"{target!r} is there ({spot['what']}) but {spot['cover']} lies over it."
    return ""


def status_text(code: int) -> str:
    try:
        return f"{code} {HTTPStatus(code).phrase}"
    except ValueError:
        return str(code)


def _plain(error: str, page: ChromePage) -> str:
    """Chrome's own word for why a page didn't open, with what it means."""
    if error == SAVED:
        return SAVED
    if "HTTP_RESPONSE_CODE_FAILURE" in error:
        return f"The server answered {status_text(page.status)} and sent no page."
    known = {
        "net::ERR_CONNECTION_REFUSED": "nothing answers there. Is its server running?",
        "net::ERR_NAME_NOT_RESOLVED": "there is no such name on the net.",
        "net::ERR_INTERNET_DISCONNECTED": "this computer has no connection to the net.",
        "net::ERR_CONNECTION_TIMED_OUT": "nobody answered in time.",
        "net::ERR_INVALID_AUTH_CREDENTIALS": "its server wants a name and a password.",
        "net::ERR_ACCESS_DENIED": "the browser may not read it.",
        "net::ERR_UNSAFE_PORT": "Chrome never opens this port. Give the server another one.",
        "net::ERR_ABORTED": "no page came back, or the browser doesn't open such addresses.",
    }
    return f"The page didn't open: {known.get(error, 'the browser says')} ({error})"
