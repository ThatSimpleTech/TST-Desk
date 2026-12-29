"""Browser computer-use tool handlers (TD-1710, TD-5471).

Each handler acts on the calling session's own page: its tab in TST
Desk's browser (the tab id is the session id), or the one page a
Playwright or test driver has. The definitions the model sees are in
``browser_defs``; classification comes from ``Tool.actuates`` and the
classifier's ``browser-actuation`` rule.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Awaitable, Callable
from functools import partial
from typing import TYPE_CHECKING, Any

from ..browser import (
    BrowserBackend,
    BrowserDriver,
    BrowserError,
    ChromeBrowser,
    ChromeTab,
    GoAction,
    PanelBrowserDriver,
    backend_available,
    render_page_read,
    session_driver,
)
from ..browser.address import local_address, local_file, own_port, with_port
from ..browser.candidates import candidate_from_node, select_candidate
from ..browser.logins import LoginStore
from ..browser.sites import SiteAsks, SiteGrants, site_of_url
from ..cu_indicators import hide_real_display_for_screenshot
from ..no_page import say_no_page
from ..screen.frames import persist_screen_frame, save_for_model
from ..session import Session
from .browser_defs import register_browser_tools
from .browser_sign_in import browser_sign_in
from .results import HandlerRefusal

if TYPE_CHECKING:
    from .dispatch import ToolDispatcher

__all__ = [
    "browser_click",
    "browser_navigate",
    "browser_pick",
    "browser_read",
    "browser_screenshot",
    "browser_scroll",
    "browser_sign_in",
    "browser_type",
    "browser_wait",
    "register_browser_handlers",
    "register_browser_tools",
]


def _refuse(exc: BrowserError) -> HandlerRefusal:
    return HandlerRefusal(exc.code, exc.message)


def _access_folder(local: str, workspace: str | None, own: bool) -> str | None:
    """What a local page may read: the workspace when it is in it, else its folder.

    With *own* the browser finds that folder itself, and gets None.
    """
    target = os.path.realpath(local)
    if workspace:
        root = os.path.realpath(workspace)
        if target == root or target.startswith(root + os.sep):
            return root
    return None if own else os.path.dirname(target)


async def _read_access(session: object, url: str, driver: BrowserBackend) -> str | None:
    local = local_file(url)
    if local is None:
        return None
    workspace = getattr(session, "workspace_path", None)
    return await asyncio.to_thread(
        _access_folder,
        local,
        workspace if isinstance(workspace, str) else None,
        # It looks where a link leads first: the folder alone doesn't show that it was one.
        isinstance(driver, ChromeBrowser),
    )


_MOVED = (
    "\n\nPort {inside} is taken on this computer, so the browser reaches the server in the "
    "closed-off space at port {here}."
)


async def _reached(session: object, url: str) -> str:
    """*url* as this computer reaches it: a server that a command started in the chat's
    closed-off space has a port here (TD-5592), the same one when it was free."""
    port = own_port(url)
    if port is None or not isinstance(session, Session):
        return url
    at = await session.way_to(port)
    return url if at in (None, port) else with_port(url, at)


def _page(session: object, backend: BrowserBackend) -> BrowserDriver:
    """The calling session's page: its own tab when the browser has tabs."""
    session_id = getattr(session, "id", "")
    try:
        return session_driver(backend, session_id if isinstance(session_id, str) else "")
    except BrowserError as exc:
        raise _refuse(exc) from exc


async def _answer(page: BrowserDriver, output: str) -> str:
    """*output*, and first of all that there is no page to see, when that is so."""
    why = await page.no_page() if isinstance(page, ChromeTab) else ""
    return say_no_page(why, output) if why else output


async def _refresh_frame(session: object, page: BrowserDriver, tool_call_id: str) -> None:
    """Best-effort screenshot after a successful actuation. Never fails the tool."""
    try:
        with hide_real_display_for_screenshot():
            png = await page.screenshot_png()
        await persist_screen_frame(session, png, tool_call_id=tool_call_id)
    except (BrowserError, OSError):
        return


async def browser_read(
    session: object,
    driver: BrowserBackend,
    logins: LoginStore | None = None,
    tool_call_id: str = "",
) -> str:
    tab = _page(session, driver)
    try:
        page = await tab.read_page()
    except BrowserError as exc:
        raise _refuse(exc) from exc
    text = render_page_read(page)
    site = site_of_url(page.url)
    if logins is not None and site is not None and await logins.for_site(site):
        # TD-5472: the model learns a login exists, never what it is.
        text += f"\n\nA saved login exists for {site}: browser_sign_in types it in."
    return await _answer(tab, text)


async def browser_screenshot(
    session: object,
    driver: BrowserBackend,
    tool_call_id: str = "",
) -> str:
    page = _page(session, driver)
    try:
        with hide_real_display_for_screenshot():
            png = await page.screenshot_png()
    except BrowserError as exc:
        raise _refuse(exc) from exc
    frame = await persist_screen_frame(session, png, tool_call_id=tool_call_id or None)
    path = await save_for_model(session, frame, png)
    size = {key: value for key, value in frame.items() if key != "path"}
    return await _answer(page, json.dumps(size if path is None else {"path": path, **size}))


async def browser_navigate(
    session: object,
    driver: BrowserBackend,
    url: str | None = None,
    go: GoAction | None = None,
    tool_call_id: str = "",
) -> str:
    page = _page(session, driver)
    moved = ""
    if url is not None and go is None:
        address = await _reached(session, local_address(url))
        if address != local_address(url):
            moved = _MOVED.format(inside=own_port(url), here=own_port(address))
        step = page.navigate(address, read_access=await _read_access(session, address, driver))
    elif go is not None and url is None:
        step = page.go(go)
    else:
        raise HandlerRefusal("bad_request", "Give either url, or go (back, forward or reload).")
    try:
        result = await step
    except BrowserError as exc:
        raise _refuse(exc) from exc
    await _refresh_frame(session, page, tool_call_id)
    return await _answer(page, json.dumps(result) + moved)


async def browser_click(
    session: object,
    x: float,
    y: float,
    driver: BrowserBackend,
    button: str = "left",
    tool_call_id: str = "",
) -> str:
    page = _page(session, driver)
    try:
        result = await page.click(x=x, y=y, button=button)
    except BrowserError as exc:
        raise _refuse(exc) from exc
    await _refresh_frame(session, page, tool_call_id)
    return await _answer(page, json.dumps(result))


async def browser_type(
    session: object,
    driver: BrowserBackend,
    text: str | None = None,
    key: str | None = None,
    tool_call_id: str = "",
) -> str:
    """Type and/or press a key. The text never appears in the result or a log (CU-08)."""
    if not text and key is None:
        raise HandlerRefusal("bad_request", "Give text to type, a key to press, or both.")
    page = _page(session, driver)
    try:
        if key is None:
            result = await page.type_text(text or "")
        else:
            result = await page.keys(text=text, key=key)
    except BrowserError as exc:
        raise _refuse(exc) from exc
    await _refresh_frame(session, page, tool_call_id)
    return await _answer(page, json.dumps(result))


async def browser_scroll(
    session: object,
    driver: BrowserBackend,
    dx: int = 0,
    dy: int = 0,
    tool_call_id: str = "",
) -> str:
    page = _page(session, driver)
    try:
        result = await page.scroll(dx=dx, dy=dy)
    except BrowserError as exc:
        raise _refuse(exc) from exc
    await _refresh_frame(session, page, tool_call_id)
    return await _answer(page, json.dumps(result))


async def browser_wait(
    session: object,
    driver: BrowserBackend,
    timeout_ms: int = 1000,
    selector: str | None = None,
    tool_call_id: str = "",
) -> str:
    page = _page(session, driver)
    try:
        result = await page.wait(timeout_ms=timeout_ms, selector=selector)
    except BrowserError as exc:
        raise _refuse(exc) from exc
    await _refresh_frame(session, page, tool_call_id)
    return await _answer(page, json.dumps(result))


async def browser_pick(
    session: object,
    target: str,
    driver: BrowserBackend,
    tool_call_id: str = "",
) -> str:
    """Act-by-description (TD-711): extract candidates, judge, click the box.

    Every non-assertion — no backend, no candidates, no confident pick —
    refuses with fallback guidance, so the model recovers with
    screenshot + coordinate click. Never a hard block.
    """
    backend = getattr(session, "judgment_backend", None)
    if backend is None:
        raise HandlerRefusal(
            "no_backend",
            "browser_pick needs judgments.candidate_selection on; "
            "use browser_screenshot + browser_click",
        )
    page = _page(session, driver)
    try:
        nodes = await page.extract_candidates()
    except BrowserError as exc:
        raise _refuse(exc) from exc
    candidates = [
        candidate
        for index, node in enumerate(nodes)
        if (candidate := candidate_from_node(node, index)) is not None
    ]
    if not candidates:
        raise HandlerRefusal(
            "no_candidates",
            "no interactive elements on the page; use browser_screenshot + browser_click",
        )
    threshold = getattr(session, "judgment_threshold", 0.6)
    picked = await select_candidate(backend, target, candidates, threshold=threshold)
    if picked is None:
        raise HandlerRefusal(
            "no_match",
            f"no confident match for {target!r}; use browser_screenshot + browser_click",
        )
    chosen = {c.index: c for c in candidates}[picked]
    cx = chosen.box[0] + chosen.box[2] / 2
    cy = chosen.box[1] + chosen.box[3] / 2
    try:
        result = await page.click(x=cx, y=cy)
    except BrowserError as exc:
        raise _refuse(exc) from exc
    await _refresh_frame(session, page, tool_call_id)
    did = {
        "picked": {"index": picked, "name": chosen.name, "role": chosen.role},
        "clicked": {"x": cx, "y": cy},
        "sidecar": result,
    }
    return await _answer(page, json.dumps(did))


NO_REAL_BROWSER = (
    "No real browser is behind the browser tools here (computer_use.browser is "
    "mock, or Playwright is not installed), so nothing was opened, clicked or "
    "read. Tell the person; do not report a page as visited."
)

_HANDLERS: dict[str, Callable[..., Awaitable[str]]] = {
    "browser_read": browser_read,
    "browser_screenshot": browser_screenshot,
    "browser_navigate": browser_navigate,
    "browser_click": browser_click,
    "browser_type": browser_type,
    "browser_scroll": browser_scroll,
    "browser_wait": browser_wait,
    "browser_pick": browser_pick,
    "browser_sign_in": browser_sign_in,
}


async def _no_real_browser(*_args: Any, **_kwargs: Any) -> str:
    raise HandlerRefusal("no_real_browser", NO_REAL_BROWSER)


async def _never() -> bool:
    return False


async def _no_saved_sites() -> set[str]:
    return set()


def register_browser_handlers(
    dispatcher: ToolDispatcher,
    driver: BrowserBackend,
    *,
    logins: LoginStore | None = None,
    grants: SiteGrants | None = None,
) -> None:
    """Bind the browser tools to *driver*, the daemon's one browser.

    CU-09: a mock standing in for a missing browser answers every call with
    ``no_real_browser`` instead of pretending a page was visited, and is
    never offered (TD-5471). TST Desk's own browser is offered while the
    app answers; a call that comes while it does not is refused with why.
    With *grants*, its actions on a signed-in site ask once (TD-5471);
    *logins* are the saved logins ``browser_sign_in`` types (TD-5472).
    """
    stands_in = bool(getattr(driver, "stands_in", False))
    with_logins = {"browser_read", "browser_sign_in"}
    for name, handler in _HANDLERS.items():
        if dispatcher.registry.get(name) is None:
            continue
        if stands_in:
            dispatcher.register_handler(name, _no_real_browser)
        elif name in with_logins:
            dispatcher.register_handler(name, partial(handler, driver=driver, logins=logins))
        else:
            dispatcher.register_handler(name, partial(handler, driver=driver))
    dispatcher.browser_available = _never if stands_in else partial(backend_available, driver)
    if isinstance(driver, PanelBrowserDriver) and grants is not None:
        saved = logins.sites if logins is not None else _no_saved_sites
        dispatcher.browser_site_check = SiteAsks(driver, grants, saved).site_to_ask
