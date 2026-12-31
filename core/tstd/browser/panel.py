"""TST Desk's own browser, reached over the window host's socket (TD-5471).

The Tauri host shows a native page view per chat in the side panel and
binds ``{data_dir}/browser.sock`` (owner-only), as computer use does with
``cu-agent.sock``. The host runs the native verbs: open, go, eval,
snapshot, click, keys, close. Everything else (scrolling, waiting,
reading the page, hit-testing) is page script sent through ``eval``.

One JSON object per line each way. Each request uses its own connection,
so two chats never wait on each other's reply. This module only connects;
it never listens.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import re
import socket
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any, TypeVar

from pydantic import ConfigDict, Field, ValidationError

from ..in_time import in_time
from ..late_model import BaseModel
from .page_read import SCRIPT_LIMITS, PageRead, parse_page_read
from .page_scripts import (
    CANDIDATES_FN,
    HIT_TEST_FN,
    READ_PAGE_FN,
    SCROLL_FN,
    SELECTOR_FN,
    call_expression,
)
from .protocol import BrowserError, GoAction, normalize_hit

SOCK_NAME = "browser.sock"
NO_BROWSER = "TST Desk's browser isn't available: the TST Desk app isn't running."
NO_TAB = (
    "This chat has no page open in TST Desk's browser yet. Open one with browser_navigate first."
)
#: Said after the host's words when the person pressed Stop (TD-5471).
DO_NOT_RETRY = "Do not try the browser again in this chat: tell the person, who can press Resume."
_UNREADABLE = "TST Desk's browser sent a reply that could not be read."

#: A screenshot comes back as base64 PNG on one line.
MAX_REPLY_BYTES = 64 * 1024 * 1024
#: How long the status check behind ``available`` may take.
STATUS_TIMEOUT_S = 1.5
#: How long a ``status`` asked for its contents may take.
STATUS_OP_TIMEOUT_S = 5.0
#: How long ``available`` trusts its last answer.
AVAILABLE_TTL_S = 2.0
#: How long any other request may take, by default.
OP_TIMEOUT_S = 20.0
#: How long ``open`` and ``go`` wait for the page before answering ``loading``.
LOAD_TIMEOUT_MS = 30_000
#: The host types character by character, so a long text needs longer.
KEYS_PER_CHAR_S = 0.05
#: How often ``wait`` looks for its selector.
WAIT_POLL_MS = 150

_TAB_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_CODES = frozenset(
    {
        "bad_request",
        "no_tab",
        "script_error",
        "timeout",
        "unsupported",
        "failed",
        # The person pressed Stop for this chat's tab (TD-5471).
        "stopped",
        # fill_login found no sign-in field on the page (TD-5472).
        "no_form",
    }
)

_M = TypeVar("_M", bound=BaseModel)


class _Reply(BaseModel):
    model_config = ConfigDict(extra="ignore")

    ok: bool
    code: str = ""
    message: str = ""


class _PageState(BaseModel):
    model_config = ConfigDict(extra="ignore")

    url: str = ""
    title: str = ""
    loading: bool = False
    # Absolute paths of the files this tab saved to Downloads, newest last.
    downloads: list[str] = Field(default_factory=list)


class TabRow(BaseModel):
    """One open tab as ``status`` reports it."""

    model_config = ConfigDict(extra="ignore")

    tab: str
    url: str = ""
    stopped: bool = False
    downloads: list[str] = Field(default_factory=list)


class HostStatus(BaseModel):
    """The host's ``status``: its tabs, and where a password was ever typed."""

    model_config = ConfigDict(extra="ignore")

    tabs: list[TabRow] = Field(default_factory=list)
    # Hostnames where a password was typed in this browser, by the person
    # or the model; the host keeps them across restarts.
    password_hosts: list[str] = Field(default_factory=list)


class _Filled(BaseModel):
    model_config = ConfigDict(extra="ignore")

    filled: list[str] = Field(default_factory=list)


class _Snapshot(BaseModel):
    model_config = ConfigDict(extra="ignore")

    png: str


class _Clicked(BaseModel):
    model_config = ConfigDict(extra="ignore")

    focused: str = ""


class _Typed(BaseModel):
    model_config = ConfigDict(extra="ignore")

    typed: int = 0


class _Moved(BaseModel):
    model_config = ConfigDict(extra="ignore")

    dx: float = 0.0
    dy: float = 0.0


def socket_path(data_dir: Path) -> Path:
    """Where the host binds the browser socket: the daemon's data dir."""
    return data_dir / SOCK_NAME


def _parse(model: type[_M], data: object) -> _M:
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise BrowserError("failed", _UNREADABLE) from exc


def _decode(line: bytes) -> dict[str, Any]:
    try:
        data = json.loads(line)
    except (UnicodeDecodeError, ValueError) as exc:
        raise BrowserError("failed", _UNREADABLE) from exc
    if not isinstance(data, dict):
        raise BrowserError("failed", _UNREADABLE)
    reply = _parse(_Reply, data)
    if not reply.ok:
        code = reply.code if reply.code in _CODES else "failed"
        raise BrowserError(code, reply.message or f"TST Desk's browser refused ({code}).")
    return data


async def _round_trip(path: Path, request: dict[str, Any]) -> dict[str, Any]:
    try:
        reader, writer = await asyncio.open_unix_connection(str(path), limit=MAX_REPLY_BYTES)
    except OSError as exc:
        # Missing file, refused, or a path too long for a Unix socket.
        raise BrowserError("no_browser", NO_BROWSER) from exc
    try:
        writer.write(json.dumps(request).encode("utf-8") + b"\n")
        await writer.drain()
        line = await reader.readuntil(b"\n")
    except asyncio.IncompleteReadError as exc:
        # The host closed the connection before a whole reply: it quit.
        raise BrowserError("no_browser", NO_BROWSER) from exc
    except asyncio.LimitOverrunError as exc:
        raise BrowserError("failed", "TST Desk's browser sent a reply that was too large.") from exc
    except OSError as exc:
        raise BrowserError("no_browser", NO_BROWSER) from exc
    finally:
        writer.close()
    return _decode(line)


async def exchange(path: Path, request: dict[str, Any], within_s: float) -> dict[str, Any]:
    """Send *request* to the host at *path* and return its ``ok`` reply.

    Raises:
        BrowserError: ``no_browser`` when the host cannot be reached,
            ``timeout`` when it does not answer within *within_s* seconds,
            the host's own code when it refuses, ``failed`` on a reply
            that cannot be read.
    """
    if not hasattr(socket, "AF_UNIX"):
        # Windows: the host serves no socket there yet (TD-5474).
        raise BrowserError("no_browser", NO_BROWSER)
    try:
        return await in_time(_round_trip(path, request), within_s)
    except TimeoutError as exc:
        raise BrowserError("timeout", "TST Desk's browser did not answer in time.") from exc


class PanelBrowserDriver:
    """The daemon's handle on TST Desk's browser; :meth:`tab` gives one chat's tab."""

    def __init__(self, sock_path: Path, *, op_timeout_s: float = OP_TIMEOUT_S) -> None:
        self.sock_path = sock_path
        self.op_timeout_s = op_timeout_s
        # (when, answer) of the last check, so a turn does not wait on the
        # socket every time it asks.
        self._last_check: tuple[float, bool] | None = None

    async def request(
        self, op: str, *, within_s: float | None = None, **fields: Any
    ) -> dict[str, Any]:
        """One request to the host. Nothing here logs a request: ``keys`` carries typed text."""
        wait = within_s if within_s is not None else self.op_timeout_s
        try:
            reply = await exchange(self.sock_path, {"op": op, **fields}, wait)
        except BrowserError as exc:
            if exc.code == "no_browser":
                self._last_check = (time.monotonic(), False)
            raise
        self._last_check = (time.monotonic(), True)
        return reply

    async def status(self) -> HostStatus:
        """The host's tabs and password hosts. A local summary, so it answers fast."""
        return _parse(HostStatus, await self.request("status", within_s=STATUS_OP_TIMEOUT_S))

    async def available(self) -> bool:
        """Whether the host answers ``status``; the answer is kept ~2 s."""
        last = self._last_check
        if last is not None and time.monotonic() - last[0] < AVAILABLE_TTL_S:
            return last[1]
        try:
            await self.request("status", within_s=STATUS_TIMEOUT_S)
        except BrowserError:
            self._last_check = (time.monotonic(), False)
            return False
        return True

    def tab(self, tab_id: str) -> PanelTab:
        """The tab of the chat *tab_id* (its session id)."""
        if not _TAB_ID.fullmatch(tab_id):
            raise BrowserError("bad_request", "This chat has no browser tab id.")
        return PanelTab(self, tab_id)

    async def aclose(self) -> None:
        """Nothing to release: the tabs are the host's and outlive the daemon."""
        return None


class PanelTab:
    """One chat's tab. Implements :class:`~tstd.browser.protocol.BrowserDriver`."""

    def __init__(self, driver: PanelBrowserDriver, tab_id: str) -> None:
        self._driver = driver
        self.tab_id = tab_id

    async def _call(
        self, op: str, *, within_s: float | None = None, **fields: Any
    ) -> dict[str, Any]:
        try:
            return await self._driver.request(op, within_s=within_s, tab=self.tab_id, **fields)
        except BrowserError as exc:
            # The host only knows tabs; the model needs to hear what to do.
            if exc.code == "no_tab":
                raise BrowserError("no_tab", NO_TAB) from exc
            if exc.code == "stopped":
                raise BrowserError("stopped", f"{exc.message} {DO_NOT_RETRY}") from exc
            raise

    async def _eval(self, function: str, arg: object = None) -> Any:
        reply = await self._call("eval", script=call_expression(function, arg))
        return reply.get("value")

    async def _load(self, op: str, **fields: Any) -> dict[str, Any]:
        # The host answers by LOAD_TIMEOUT_MS with ``loading: true``; the
        # margin covers the round trip.
        reply = await self._call(
            op, within_s=LOAD_TIMEOUT_MS / 1000 + 10, timeout_ms=LOAD_TIMEOUT_MS, **fields
        )
        state = _parse(_PageState, reply)
        # Downloads are named only once there are some, to keep results short.
        return state.model_dump(exclude={"downloads"} if not state.downloads else None)

    async def navigate(self, url: str, read_access: str | None = None) -> dict[str, Any]:
        # A local page may read only *read_access* (TD-5471): the host's
        # default is the file's own folder.
        fields = {"read_access": read_access} if read_access else {}
        return await self._load("open", url=url, **fields)

    async def go(self, action: GoAction) -> dict[str, Any]:
        return await self._load("go", action=action)

    async def click(self, x: float, y: float, button: str = "left") -> dict[str, Any]:
        reply = await self._call("click", x=x, y=y, button=button, count=1)
        focused = _parse(_Clicked, reply).focused
        return {"clicked": {"x": x, "y": y}, "button": button, "focused": focused}

    async def type_text(self, text: str) -> dict[str, Any]:
        return await self.keys(text=text)

    async def keys(
        self, text: str | None = None, key: str | None = None, modifiers: Sequence[str] = ()
    ) -> dict[str, Any]:
        fields: dict[str, Any] = {}
        if text:
            fields["text"] = text
        if key:
            fields["key"] = key
        if modifiers:
            fields["modifiers"] = list(modifiers)
        within_s = self._driver.op_timeout_s + KEYS_PER_CHAR_S * len(text or "")
        reply = await self._call("keys", within_s=within_s, **fields)
        result: dict[str, Any] = {"typed_chars": _parse(_Typed, reply).typed}
        if key:
            result["pressed"] = "+".join([*modifiers, key])
        return result

    async def scroll(self, dx: int = 0, dy: int = 0) -> dict[str, Any]:
        moved = _parse(_Moved, await self._eval(SCROLL_FN, [dx, dy]))
        result: dict[str, Any] = {"scrolled": {"dx": round(moved.dx), "dy": round(moved.dy)}}
        if (round(moved.dx), round(moved.dy)) != (dx, dy):
            result["note"] = "It moved less than asked: that edge of the page or box is reached."
        return result

    async def screenshot_png(self) -> bytes:
        shot = _parse(_Snapshot, await self._call("snapshot"))
        try:
            return base64.b64decode(shot.png, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise BrowserError("failed", _UNREADABLE) from exc

    async def wait(self, timeout_ms: int = 1000, selector: str | None = None) -> dict[str, Any]:
        if not selector:
            await asyncio.sleep(timeout_ms / 1000)
            return {"waited_ms": timeout_ms, "selector": None}
        started = time.monotonic()
        deadline = started + timeout_ms / 1000
        while await self._eval(SELECTOR_FN, selector) is not True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise BrowserError("timeout", f"Nothing matched {selector!r} in {timeout_ms} ms.")
            await asyncio.sleep(min(WAIT_POLL_MS / 1000, left))
        waited = round((time.monotonic() - started) * 1000)
        return {"waited_ms": waited, "selector": selector, "found": True}

    async def hit_test(self, x: float, y: float) -> dict[str, Any]:
        return normalize_hit(await self._eval(HIT_TEST_FN, [x, y]), x, y)

    async def extract_candidates(self) -> list[dict[str, Any]]:
        raw = await self._eval(CANDIDATES_FN)
        return [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []

    async def read_page(self) -> PageRead:
        page = parse_page_read(await self._eval(READ_PAGE_FN, SCRIPT_LIMITS))
        # The page cannot see what it downloaded; the host lists it per tab.
        status = await self._driver.status()
        mine = [row.downloads for row in status.tabs if row.tab == self.tab_id]
        return page.model_copy(update={"downloads": mine[0] if mine else []})

    async def current_url(self) -> str:
        """The address the tab shows, or "" when it is not open."""
        status = await self._driver.status()
        return next((row.url for row in status.tabs if row.tab == self.tab_id), "")

    async def fill_login(self, username: str, password: str) -> list[str]:
        """Have the host type a login into the page's sign-in form (TD-5472).

        Returns which fields it filled. The password goes to the host only;
        nothing here logs a request, and the reply never echoes it.
        """
        reply = await self._call(
            "fill_login",
            within_s=self._driver.op_timeout_s + KEYS_PER_CHAR_S * (len(username) + len(password)),
            username=username,
            password=password,
        )
        return _parse(_Filled, reply).filled

    async def close(self) -> None:
        """Close this chat's tab. A tab that is not open is fine."""
        await self._call("close")

    async def aclose(self) -> None:
        """A tab view owns nothing; :meth:`close` is what closes the tab."""
        return None
