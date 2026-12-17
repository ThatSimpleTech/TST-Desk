"""``browser_sign_in``: type a saved login into the page (TD-5472).

The model names at most which login (a site or a username); TST Desk
reads the password from the keychain and the host types it into the
page's form. The password never enters the tool's arguments or result,
a log, the audit log, or the model's context: the owner's fourth
guardrail.
"""

from __future__ import annotations

from ..browser import BrowserBackend, BrowserError, PanelTab, session_driver
from ..browser.logins import LoginStore, SavedLogin
from ..browser.sites import site_of, site_of_url
from ..keychain import KeychainError
from ..logging import get_logger
from .results import HandlerRefusal

log = get_logger("tstd.tools.browser")

NO_LOGINS = (
    "Saved logins are not set up here. The person can import them in Settings → "
    "Browser logins, or sign in themselves in the Browser tab."
)


def _choose(logins: list[SavedLogin], page_site: str | None, login: str | None) -> list[SavedLogin]:
    """The saved logins *login* names, or the page site's when it names none."""
    if login:
        wanted = login.strip()
        by_name = [x for x in logins if x.username == wanted]
        if by_name:
            mine = [x for x in by_name if x.site == page_site]
            return mine or by_name
        return [x for x in logins if x.site == site_of(wanted)]
    return [x for x in logins if x.site == page_site]


def _done(username: str, filled: list[str]) -> str:
    who = username or "the saved login"
    if filled == ["username"]:
        return (
            f"Typed the username {who}. This page asks for the password next: "
            "continue, then call browser_sign_in again on the password page."
        )
    if filled == ["password"]:
        return f"Typed the password for {who}, which you are not shown."
    return f"Signed in as {who}: typed the username and password, which you are not shown."


async def _page_and_login(
    session: object, driver: BrowserBackend, logins: LoginStore, login: str | None
) -> tuple[PanelTab, SavedLogin]:
    session_id = getattr(session, "id", "")
    page = session_driver(driver, session_id if isinstance(session_id, str) else "")
    if not isinstance(page, PanelTab):
        raise HandlerRefusal("unsupported", "Saved logins work in TST Desk's own browser.")
    page_site = site_of_url(await page.current_url())
    chosen = _choose(await logins.logins(), page_site, login)
    if not chosen:
        where = (login or "").strip() or page_site or "this page"
        raise HandlerRefusal(
            "no_saved_login",
            f"There is no saved login for {where}. The person can import logins in "
            "Settings → Browser logins, or sign in themselves in the Browser tab.",
        )
    if len(chosen) > 1:
        names = ", ".join(sorted(x.username or "(no username)" for x in chosen))
        raise HandlerRefusal(
            "choose_login",
            f"There are {len(chosen)} saved logins for {chosen[0].site}: {names}. "
            "Call browser_sign_in again with login set to the one to use.",
        )
    return page, chosen[0]


async def browser_sign_in(
    session: object,
    driver: BrowserBackend,
    logins: LoginStore | None = None,
    login: str | None = None,
    tool_call_id: str = "",
) -> str:
    if logins is None:
        raise HandlerRefusal("no_saved_logins", NO_LOGINS)
    try:
        page, saved = await _page_and_login(session, driver, logins, login)
    except BrowserError as exc:
        raise HandlerRefusal(exc.code, exc.message) from exc
    try:
        password = await logins.password(saved)
    except KeychainError as exc:
        log.warning("saved login not read from the keychain: %s", type(exc).__name__)
        raise HandlerRefusal(
            "keychain_error",
            f"The saved login for {saved.site} could not be read from the keychain.",
        ) from exc
    try:
        filled = await page.fill_login(saved.username, password)
    except BrowserError as exc:
        raise HandlerRefusal(exc.code, exc.message) from exc
    return _done(saved.username, filled)
