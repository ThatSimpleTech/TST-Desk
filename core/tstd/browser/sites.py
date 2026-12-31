"""Ask once per signed-in site (TD-5471, the owner's third guardrail).

The model's first action on a site where the person is signed in asks.
Allow covers that site for the rest of the chat; Always allow covers it
from then on, in ``{data_dir}/browser-sites.json`` (sites only). Logins
are shared by every workspace, so this list is not a workspace policy.

A site counts as signed in when the host saw a password typed on one of
its hosts (``password_hosts`` in ``status``) or a saved login is for it.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ..logging import get_logger
from .panel import PanelBrowserDriver
from .protocol import BrowserError

log = get_logger("tstd.browser")

SITES_FILE = "browser-sites.json"

#: The model's acts that ask on a signed-in site. Reading, screenshots,
#: scrolling and waiting never ask.
SITE_ACTIONS = frozenset(
    {"browser_navigate", "browser_click", "browser_type", "browser_pick", "browser_sign_in"}
)

# Common two-part public suffixes, so ``bbc.co.uk`` is the site and not
# ``co.uk``. A full public suffix list is more than this rule needs.
_SECOND_LEVEL: dict[str, tuple[str, ...]] = {
    "uk": ("co", "org", "ac", "gov", "me", "ltd", "plc", "nhs"),
    "au": ("com", "net", "org", "edu", "gov"),
    "nz": ("co", "org", "govt"),
    "jp": ("co", "ne", "or", "ac", "go"),
    "kr": ("co", "or"),
    "in": ("co", "net", "org", "gov"),
    "za": ("co", "org"),
    "br": ("com", "net", "org", "gov"),
    "cn": ("com", "net", "org", "gov"),
    "mx": ("com", "org", "gob"),
    "il": ("co",),
    "id": ("co",),
    "th": ("co",),
    "at": ("co",),
    "ar": ("com",),
    "tr": ("com",),
    "tw": ("com",),
    "hk": ("com",),
    "sg": ("com",),
    "my": ("com",),
    "ph": ("com",),
    "ua": ("com",),
    "pl": ("com",),
}
_TWO_PART = frozenset(f"{label}.{tld}" for tld, labels in _SECOND_LEVEL.items() for label in labels)


def site_of(host: str) -> str:
    """The registrable domain of *host*: ``mail.google.com`` → ``google.com``.

    An IP address or a single-label name (``localhost``) is its own site.
    """
    name = host.strip().lower().rstrip(".")
    try:
        ipaddress.ip_address(name.strip("[]"))
    except ValueError:
        pass
    else:
        return name
    labels = [part for part in name.split(".") if part]
    if len(labels) <= 2:
        return ".".join(labels)
    keep = 3 if ".".join(labels[-2:]) in _TWO_PART else 2
    return ".".join(labels[-keep:])


def site_of_url(url: str) -> str | None:
    """The site of a web address; a local file or ``about:`` page has none."""
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    return site_of(parts.hostname)


def place_of_url(url: str) -> str:
    """What a click on this page is for: its site, with the port when the address has one, or
    the address itself of a page that is on none; "" when there is no page."""
    parts = urlsplit(url.strip())
    site = site_of_url(url)
    if site is None:
        return parts._replace(query="", fragment="").geturl()
    return f"{site}:{parts.port}" if parts.port is not None else site


class SiteGrants:
    """The sites the person always allows, kept in the data dir."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._sites: set[str] | None = None

    async def _loaded(self) -> set[str]:
        if self._sites is None:
            self._sites = await asyncio.to_thread(_read_sites, self.path)
        return self._sites

    async def allowed_always(self, site: str) -> bool:
        return site in await self._loaded()

    async def allow_always(self, site: str) -> None:
        """Add *site* for good.

        Raises:
            OSError: The file could not be written; the chat still allows it.
        """
        sites = await self._loaded()
        sites.add(site)
        await asyncio.to_thread(_write_sites, self.path, sorted(sites))


def _read_sites(path: Path) -> set[str]:
    try:
        raw: Any = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return set()
    except (OSError, ValueError) as exc:
        # An unreadable list asks again rather than allowing anything.
        log.warning("browser-sites.json not read, so its sites will ask: %s", exc)
        return set()
    sites = raw.get("sites") if isinstance(raw, dict) else None
    return {s for s in sites if isinstance(s, str)} if isinstance(sites, list) else set()


def _write_sites(path: Path, sites: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"sites": sites}, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def chat_sites(session: object) -> set[str]:
    """The sites the person allowed in this chat; a child shares its parent's.

    A stand-in session without the set gets a fresh one, so nothing sticks.
    """
    sites = getattr(session, "browser_sites", None)
    return sites if isinstance(sites, set) else set()


def site_cards(session: object) -> dict[str, str]:
    """The site of each open approval card that asks about one, by tool call id.

    Always allow reads it to save the site rather than a workspace rule.
    """
    cards = getattr(session, "browser_site_cards", None)
    return cards if isinstance(cards, dict) else {}


class SiteAsks:
    """Works out whether a browser action is on a signed-in site not yet allowed."""

    def __init__(
        self,
        backend: PanelBrowserDriver,
        grants: SiteGrants,
        saved_sites: Callable[[], Awaitable[set[str]]],
    ) -> None:
        self._backend = backend
        self._grants = grants
        self._saved_sites = saved_sites

    async def site_to_ask(
        self, tool_name: str, arguments: dict[str, Any], session: object
    ) -> str | None:
        """The site this call must ask about, or None when it may run as it would."""
        if tool_name not in SITE_ACTIONS:
            return None
        try:
            status = await self._backend.status()
        except BrowserError:
            # No answer: there is no tab to act on, and the call says why.
            return None
        saved = await self._saved_sites()
        named, site = self._target_site(tool_name, arguments)
        if not named:
            tab_id = getattr(session, "id", None)
            url = next((t.url for t in status.tabs if t.tab == tab_id), "")
            site = site_of_url(url)
        if site is None:
            return None
        signed_in = {site_of(host) for host in status.password_hosts} | saved
        if site not in signed_in or site in chat_sites(session):
            return None
        return None if await self._grants.allowed_always(site) else site

    @staticmethod
    def _target_site(tool_name: str, arguments: dict[str, Any]) -> tuple[bool, str | None]:
        """Whether the call names where it acts, and that place's site.

        Opening an address acts on where it goes (a local file is no site).
        Every other call, signing in included, acts on the page the tab shows.
        """
        url = arguments.get("url")
        if tool_name == "browser_navigate" and isinstance(url, str):
            return True, site_of_url(url)
        return False, None


def site_reason(site: str) -> str:
    """The approval card's reason for a signed-in site."""
    return f"The model wants to act on {site}, where you are signed in."
