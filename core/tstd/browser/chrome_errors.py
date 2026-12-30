"""What went wrong inside a page, collected as it happens (TD-5591).

Mistakes of the page's scripts, what it wrote as an error itself, and what it
could not load. The same mistake twice is one entry with a number. Nothing
here judges a page: it is told, and the agent decides.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, Literal, TypeVar

from ..clip_text import keep_start

_Kept = TypeVar("_Kept")
ErrorKind = Literal["script", "console", "missing", "load", "other"]

#: How many different ones are kept between two calls; a page that writes the
#: time into each would fill the engine's memory otherwise.
KEPT = 200
#: How long one entry may be.
TEXT_CAP = 1_000
#: Of how many requests the address is known, and of how many addresses why
#: nothing came. The browser's own message may come after a call has ended.
REMEMBERED = 1_000
#: An address longer than this is not kept: some carry a whole file in them.
ADDRESS_CAP = 8_000

_STATUS = re.compile(r"status of (\d{3})\s*(?:\((.*?)\))?")
_FORMAT = re.compile(r"%[sdifoOc%]")


@dataclass
class PageError:
    """One thing that went wrong, and how often.

    ``kind`` is ``script`` (a mistake in the page's own script), ``console``
    (the page wrote it with ``console.error``), ``missing`` (a file that isn't
    there), ``load`` (anything else that couldn't be loaded) or ``other``
    (the browser refused something, a rule of the page's own for instance).
    """

    kind: ErrorKind
    text: str
    #: The place in the page's files, "js/app.js:12:5", or "".
    where: str = ""
    count: int = 1
    #: The window sizes it was seen at, "390x844", in the order of the call.
    sizes: list[str] = field(default_factory=list)


class PageErrors:
    """The errors since they were last taken."""

    def __init__(self, short: Callable[[str], str]) -> None:
        #: Makes an address readable, "js/app.js" for a file of the page's folder.
        self._short = short
        self._seen: dict[tuple[str, str, str], PageError] = {}
        #: Why the driver had nothing, by the address; None when a note tells it.
        self._why: dict[str, str | None] = {}
        #: What was asked for, by the browser's number for the request.
        self._asked: dict[str, str] = {}
        #: By the browser's own number, for a promise somebody waits for after all.
        self._thrown: dict[int, PageError] = {}
        self.dropped = 0
        #: The first mistake of a script since the page was asked for, or "". Not taken with
        #: the others: it says why a page stays blank.
        self.broke = ""
        #: The window size the page has now, for the entries to come.
        self.size = ""
        #: The address the page itself was asked for last. Where none came, Chrome
        #: shows a page of its own and gives that one's address instead.
        self.document = ""

    def take(self) -> tuple[list[PageError], int]:
        """All since the last time, and how many more different ones there were."""
        taken = [error for error in self._seen.values() if error.count > 0]
        dropped = self.dropped
        self._seen, self._thrown, self.dropped = {}, {}, 0
        return taken, dropped

    def so_far(self) -> tuple[dict[tuple[str, str, str], PageError], int]:
        """All that is kept now, for :meth:`back_to`."""
        return deepcopy(self._seen), self.dropped

    def back_to(self, before: tuple[dict[tuple[str, str, str], PageError], int]) -> None:
        """Forget what came since *before* was taken."""
        (self._seen, self.dropped), self._thrown = before, {}

    def add(self, kind: ErrorKind, text: str, where: str = "") -> PageError | None:
        """Count one more; its entry, or None when there are too many different ones."""
        text = keep_start(text.strip(), TEXT_CAP, "")
        key = (kind, text, where)
        known = self._seen.get(key)
        if known is None:
            if len(self._seen) >= KEPT:
                self.dropped += 1
                return None
            known = self._seen[key] = PageError(kind, text, where, count=0)
        known.count += 1
        if self.size and self.size not in known.sizes:
            known.sizes.append(self.size)
        return known

    def forget(self, text: str) -> None:
        """Leave out what the agent's own line of code did: its step tells it."""
        for key in [key for key in self._seen if key[1].startswith(text) and not key[2]]:
            del self._seen[key]

    def explain(self, address: str, why: str) -> None:
        """Why the driver had no file for *address*; Chrome's own message follows later."""
        _remember(self._why, _file_in(address), why)

    def leave_out(self, address: str) -> None:
        """A note tells why nothing came for *address*: Chrome's own message isn't told too."""
        _remember(self._why, _file_in(address), None)

    def asked(self, number: str, address: str) -> None:
        """The page asked for *address*; *number* is the browser's own for that request."""
        if len(address) <= ADDRESS_CAP:
            _remember(self._asked, number, address)

    # -- the browser's events ----------------------------------------------

    def on_event(self, method: str, params: dict[str, Any]) -> None:
        if method == "Runtime.exceptionThrown":
            details = params.get("exceptionDetails") or {}
            said, place = exception_text(details), self._place(details)
            self.broke = self.broke or keep_start(
                f"{said} at {place}" if place else said, TEXT_CAP, ""
            )
            error = self.add("script", said, place)
            if error is not None:
                self._thrown[int(details.get("exceptionId") or 0)] = error
        elif method == "Runtime.exceptionRevoked":
            taken_back = self._thrown.pop(int(params.get("exceptionId") or 0), None)
            if taken_back is not None:
                taken_back.count -= 1
        elif method == "Runtime.consoleAPICalled" and params.get("type") in ("error", "assert"):
            frames = (params.get("stackTrace") or {}).get("callFrames") or [{}]
            text = console_text(params.get("args") or [])
            if params["type"] == "assert":
                text = f"Assertion failed: {text}"
            self.add("console", text, self._place(frames[0]))
        elif method == "Log.entryAdded":
            self._on_log(params.get("entry") or {})

    def _on_log(self, entry: dict[str, Any]) -> None:
        if entry.get("level") != "error":
            return
        address, text = str(entry.get("url") or ""), str(entry.get("text") or "")
        # For a request that a script waits for on the spot, Chrome names the page instead.
        address = self._asked.get(str(entry.get("networkRequestId") or ""), address)
        if entry.get("source") != "network":
            self.add("other", text, self._place(entry))
            return
        if address.startswith("chrome-error:"):
            address = self.document or address
        if address.split("?")[0].endswith("/favicon.ico"):
            return  # Chrome asks for it by itself; no page needs one
        why = self._why.get(_file_in(address), "")
        if why is None:
            return
        status = _STATUS.search(text)
        if status is None:
            self.add("load", f"{self._short(address)}: {why or text}")
            return
        said = why or " ".join(part for part in status.groups() if part)
        kind: ErrorKind = "missing" if status.group(1) in ("404", "410") else "load"
        self.add(kind, f"{self._short(address)}: {said}")

    def _place(self, at: dict[str, Any]) -> str:
        address = str(at.get("url") or "")
        frames = (at.get("stackTrace") or {}).get("callFrames") or []
        if not address and frames:
            at, address = frames[0], str(frames[0].get("url") or "")
        if not address:
            return ""
        place = f"{self._short(address)}:{int(at.get('lineNumber') or 0) + 1}"
        column = at.get("columnNumber")
        return place if column is None else f"{place}:{int(column) + 1}"


def _file_in(address: str) -> str:
    """*address* without what doesn't choose the file: "?v=2" and "#top"."""
    return address.split("#")[0].split("?")[0]


def _remember(book: dict[str, _Kept], key: str, value: _Kept) -> None:
    """Keep *value*; when there are too many, the oldest goes."""
    book.pop(key, None)
    book[key] = value
    if len(book) > REMEMBERED:
        del book[next(iter(book))]


def exception_text(details: dict[str, Any]) -> str:
    """The first line of a mistake: "TypeError: x is not a function"."""
    thrown = details.get("exception") or {}
    said = thrown.get("description") or thrown.get("value")
    if not said and thrown.get("type") in ("undefined", "object", "string"):
        # What was thrown is all there is to tell: it carries no message.
        what = {"undefined": "undefined", "object": "null", "string": "an empty text"}
        said = f"{what[thrown['type']]} was thrown"
    text = str(said if said is not None else details.get("text") or "an error").split("\n")[0]
    # "Uncaught (in promise)" says that nobody waited for it, which is news.
    return f"{text} (in a promise)" if "in promise" in str(details.get("text")) else text


def console_text(args: list[dict[str, Any]]) -> str:
    """What ``console.error`` was given, as the console would write it."""
    shown = [_shown(arg) for arg in args]
    if args and args[0].get("type") == "string" and "%" in shown[0] and len(shown) > 1:
        rest = shown[1:]

        def put(match: re.Match[str]) -> str:
            if match.group() == "%%":
                return "%"
            if not rest:
                return match.group()
            value = rest.pop(0)
            return "" if match.group() == "%c" else value

        return " ".join([_FORMAT.sub(put, shown[0]), *rest])
    return " ".join(shown)


def _shown(arg: dict[str, Any]) -> str:
    if "value" in arg:
        return str(arg["value"]) if arg["value"] is not None else "null"
    if arg.get("subtype") == "error":
        return str(arg.get("description") or "").split("\n")[0]
    preview = arg.get("preview") or {}
    fields = preview.get("properties")
    if fields and preview.get("subtype") in (None, "array"):
        listed = preview.get("subtype") == "array"
        inside = ", ".join(
            str(f.get("value")) if listed else f"{f.get('name')}: {f.get('value')}" for f in fields
        )
        more = ", …" if preview.get("overflow") else ""
        return f"[{inside}{more}]" if listed else f"{{{inside}{more}}}"
    return str(arg.get("unserializableValue") or arg.get("description") or arg.get("type") or "")
