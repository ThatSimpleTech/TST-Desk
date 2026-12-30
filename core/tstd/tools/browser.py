"""Browser computer-use tool handlers (TD-1710, TD-5471).

Each handler acts on the calling session's own page: its tab in TST
Desk's browser or in the agent's Chrome (the tab id is the session id), or
the one page a Playwright or test driver has. ``browser_check`` has a file
of its own. The definitions the model sees are in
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

from ..asked_about import About
from ..browser import (
    BrowserBackend,
    BrowserDriver,
    BrowserError,
    ChromeBrowser,
    ChromeTab,
    GoAction,
    PanelAndChrome,
    agents_chrome,
    backend_available,
    chrome_opens,
    forget_page,
    render_page_read,
    session_driver,
    side_panel,
)
from ..browser.address import local_address, local_file
from ..browser.candidates import candidate_from_node, select_candidate
from ..browser.logins import LoginStore
from ..browser.served import ServedPage, served_by_chrome
from ..browser.sites import SITE_ACTIONS, SiteAsks, SiteGrants, place_of_url, site_of_url
from ..cu_indicators import hide_real_display_for_screenshot
from ..no_page import say_no_page
from ..page_checks import CHECK
from ..screen.frames import persist_screen_frame, save_for_model
from .browser_check import browser_check
from .browser_defs import register_browser_tools
from .browser_reach import reached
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


def _workspace(session: object) -> str | None:
    workspace = getattr(session, "workspace_path", None)
    return workspace if isinstance(workspace, str) else None


async def _read_access(session: object, address: str, in_chrome: bool) -> str | None:
    local = local_file(address)
    if local is None:
        return None
    # Chrome looks where a link leads first: the folder alone doesn't show that it was one.
    return await asyncio.to_thread(_access_folder, local, _workspace(session), in_chrome)


def _chat(session: object) -> str:
    session_id = getattr(session, "id", "")
    return session_id if isinstance(session_id, str) else ""


async def _page(session: object, backend: BrowserBackend) -> BrowserDriver:
    """The calling session's page: its own tab when the browser has tabs."""
    chat = _chat(session)
    try:
        if isinstance(backend, PanelAndChrome) and backend.is_in_chrome(chat):
            await backend.refuse_when_stopped(chat)
        return session_driver(backend, chat)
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
    tab = await _page(session, driver)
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
    page = await _page(session, driver)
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
    if (url is None) == (go is None):
        raise HandlerRefusal("bad_request", "Give either url, or go (back, forward or reload).")
    moved = ""
    try:
        if url is None:
            page = await _page(session, driver)
            result = await page.go(go or "reload")
        else:
            address, moved = await reached(session, local_address(url))
            page, result = await _open(session, driver, address)
    except BrowserError as exc:
        raise _refuse(exc) from exc
    await _refresh_frame(session, page, tool_call_id)
    return await _answer(page, json.dumps(result) + (f"\n\n{moved}" if moved else ""))


async def _open(
    session: object, driver: BrowserBackend, address: str
) -> tuple[BrowserDriver, dict[str, object]]:
    """Open *address* in the browser that opens such ones; the page, and what came of it."""
    in_chrome = await chrome_opens(driver, address)
    folder = await _read_access(session, address, in_chrome)
    if not isinstance(driver, PanelAndChrome):
        page = await _page(session, driver)
        return page, await page.navigate(address, read_access=folder)
    chat = _chat(session)
    if not in_chrome:
        driver.goes_to(chat, chrome=False)
        page = driver.panel.tab(chat)
        return page, await page.navigate(address, read_access=folder)
    await driver.refuse_when_stopped(chat)
    page = driver.chrome.tab(chat)
    result = await page.navigate(address, read_access=folder)
    driver.goes_to(chat, chrome=True)
    # The side panel stays as it was, so the agent doesn't tell the person to look there.
    return page, {**result, "in_side_panel": False}


async def browser_click(
    session: object,
    x: float,
    y: float,
    driver: BrowserBackend,
    button: str = "left",
    tool_call_id: str = "",
) -> str:
    page = await _page(session, driver)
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
    page = await _page(session, driver)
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
    page = await _page(session, driver)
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
    page = await _page(session, driver)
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
    page = await _page(session, driver)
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


async def _none_there() -> frozenset[str]:
    return frozenset()


async def _there(driver: BrowserBackend) -> frozenset[str]:
    """The browser tools that can do something now."""
    names: set[str] = set()
    if await backend_available(driver):
        names |= set(_HANDLERS)
        if isinstance(driver, ChromeBrowser):
            # Its profile is an empty one: it is signed in nowhere and types no password.
            names -= {"browser_sign_in"}
    chrome = agents_chrome(driver)
    if chrome is not None and await chrome.available():
        names.add(CHECK)
    return frozenset(names)


async def _page_to_open(
    driver: BrowserBackend, name: str, arguments: dict[str, Any], session: object
) -> ServedPage | None:
    """The page from the disk that the call opens, and the folder it is served from."""
    if name == CHECK and agents_chrome(driver) is not None:
        asked, folder = arguments.get("open"), arguments.get("folder")
        if not isinstance(asked, str) or not asked.strip():
            return None
        within = folder if isinstance(folder, str) and folder else None
        return await asyncio.to_thread(served_by_chrome, asked, within)
    url = arguments.get("url") if name == "browser_navigate" else None
    file = local_file(url) if isinstance(url, str) else None
    if not isinstance(url, str) or file is None:
        return None
    address = local_address(url)
    in_chrome = await chrome_opens(driver, address)
    within = await _read_access(session, address, in_chrome)
    if in_chrome:
        return await asyncio.to_thread(served_by_chrome, address, within)
    return ServedPage(await asyncio.to_thread(os.path.realpath, file), within or "")


async def _site_to_ask(
    driver: BrowserBackend, asks: SiteAsks, name: str, arguments: dict[str, Any], session: object
) -> str | None:
    """The signed-in site the call acts on; the page in Chrome is signed in nowhere."""
    in_chrome = isinstance(driver, PanelAndChrome) and driver.is_in_chrome(_chat(session))
    if in_chrome and name != "browser_navigate":
        return None
    return await asks.site_to_ask(name, arguments, session)


async def _lands_on(driver: BrowserBackend, arguments: dict[str, Any], session: object) -> About:
    """The page that an act of this chat is for (TD-5593); one that opens an address says so."""
    if arguments.get("url"):
        return About()
    return About(place=place_of_url(await session_driver(driver, _chat(session)).current_url()))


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
    ``browser_check`` is offered while this computer has a Chrome (TD-5591).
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
    if dispatcher.registry.get(CHECK) is not None:
        check = _no_real_browser if stands_in else partial(browser_check, driver=driver)
        dispatcher.register_handler(CHECK, check)
    if not stands_in:
        lands_on = partial(_lands_on, driver)
        dispatcher.lands_on.update({n: lands_on for n in SITE_ACTIONS if dispatcher.has_handler(n)})
    dispatcher.browser_tools_there = _none_there if stands_in else partial(_there, driver)
    dispatcher.browser_page = partial(_page_to_open, driver)
    dispatcher.browser_page_over = partial(forget_page, driver)
    panel = side_panel(driver)
    if panel is not None and grants is not None:
        saved = logins.sites if logins is not None else _no_saved_sites
        asks = SiteAsks(panel, grants, saved)
        dispatcher.browser_site_check = partial(_site_to_ask, driver, asks)
