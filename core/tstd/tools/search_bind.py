"""Which search block a call uses (TD-4843).

``web_search`` keeps zero-argument endpoint helpers so tests can replace
them. Those helpers ask here first. A daemon session sets the override
from ``session.config.search``; the tool registry closes over the same
block for classification. Unset means the fallback, which is
``cached_config()`` on the web_search module — the library path, and the
name those tests patch.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from contextvars import ContextVar, Token
from urllib.parse import urlsplit

from ..config import SearchConfig

_override: ContextVar[SearchConfig | None] = ContextVar("tstd_search_block", default=None)


def current_search(fallback: Callable[[], SearchConfig]) -> SearchConfig:
    """The bound block, or *fallback* when no daemon session set one."""
    bound = _override.get()
    if bound is not None:
        return bound
    return fallback()


def search_urls(search: SearchConfig) -> list[str]:
    """The chain of *search*: its address and then the fallbacks, blanks dropped."""
    urls = [search.base_url.strip(), *(u.strip() for u in search.fallback_base_urls)]
    return [u for u in urls if u]


def hosts_of(urls: Iterable[str]) -> tuple[str, ...]:
    """The hosts in *urls*, each once, in lower case.

    Here and not in ``web_search``, which needs httpx: every chat that is
    shown asks for them (TD-5572).
    """
    hosts: list[str] = []
    for url in urls:
        host = urlsplit(url).hostname
        if host and host.lower() not in hosts:
            hosts.append(host.lower())
    return tuple(hosts)


def bind_search(search: SearchConfig | None) -> Token[SearchConfig | None] | None:
    """Install *search* for the current task. ``None`` leaves the fallback."""
    if search is None:
        return None
    return _override.set(search)


def reset_search(token: Token[SearchConfig | None] | None) -> None:
    if token is not None:
        _override.reset(token)
