"""Web search and page fetch (TD-609, TD-610).

``web_search`` tries ``search.base_url``, then each fallback in order —
all from config. ``web_fetch`` takes a URL the model chose (a search hit);
that call is Class B so the user sees the address. Link-local and metadata
addresses are refused in the handler, and so is loopback unless the call
named it — that is the wall, not an internet allowlist.

The page is untrusted data (TD-5114): it comes back cleaned, wrapped and
in windows (``web_page``), or, with a ``question``, only as the worker
tier's answer (``web_extract``).

The wall is checked twice by design (TD-4814): once on the handler's own
resolution for a fast, friendly refusal, and again at connect time, where
the guarded transport resolves the host itself, validates every answer,
and dials only an address it checked. A hostile DNS answer cannot show
the guard a public address and the socket a private one — there is no
second resolution to poison.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import codecs
import ipaddress
import json
import re
import socket
import zlib
from collections.abc import Awaitable, Callable
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qsl, urljoin, urlsplit

import httpcore
import httpx

from ..config import SearchConfig, cached_config
from ..in_time import in_time
from ..logging import redact_secrets
from ..net import direct_transport
from ..net_log import REQUEST_HOOKS
from ..steady_connect import SteadyBackend
from .results import HandlerRefusal
from .search_bind import bind_search, current_search, reset_search
from .unpack import ACCEPTED, PIECE, Unpacker
from .web_extract import STOPPED_BEFORE_ANSWER, extract_answer
from .web_page import PAGE_CACHE, FetchedPage, render_page, strip_hidden, window_size

_MAX_BODY = 512_000
_MAX_RAW_HTML = 2_000_000
_SCHEMES = ("http://", "https://")
_MAX_REDIRECTS = 5
_NO_ANSWER = "could not resolve host (no answer within search.timeout_seconds)"
_BLOCKED_NAMES = frozenset({"metadata.google.internal"})
_LOOPBACK_NAMES = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "ip6-localhost",
    }
)


def _is_explicit_loopback(host: str) -> bool:
    """True when *host* explicitly names this machine (localhost / 127.0.0.1 / ::1)."""
    lowered = host.strip().lower()
    if lowered in _LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(lowered).is_loopback
    except ValueError:
        return False


def _library_search() -> SearchConfig:
    return cached_config().search


def _session_search(session: object | None) -> SearchConfig | None:
    """The search block the session opened with, if it has one."""
    config = getattr(session, "config", None)
    block = getattr(config, "search", None)
    if isinstance(block, SearchConfig):
        return block
    return None


def search_hosts(search: SearchConfig | None = None) -> tuple[str, ...]:
    """The hosts ``web_search`` may reach, from config — for the classifier.

    The search endpoints are ``search.base_url`` plus each fallback, not a
    tool argument, so the dispatcher cannot read them out of the call.
    Registered as the tool's ``host_resolver`` (TD-4808): ``network: deny``
    and the host allowlist classify the call before it runs.  Every host
    in the chain is listed — the call may reach any of them, so a
    workspace must allowlist all of them to clear Class C.  Empty when
    search is not configured or no URL has a host.

    *search* is the daemon session's block. Omitted, the library cache
    is used — callers that have no daemon, and tests that patch it.
    """
    token = bind_search(search)
    try:
        hosts: list[str] = []
        for url in _search_urls():
            host = urlsplit(url).hostname
            if host and host.lower() not in hosts:
                hosts.append(host.lower())
        return tuple(hosts)
    finally:
        reset_search(token)


class _AnchorCollector(HTMLParser):
    """Collect http(s) anchors and their link text."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._href: str | None = None
        self._parts: list[str] = []
        self.links: list[tuple[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "a":
            return
        href = dict(attrs).get("href")
        if href and href.startswith(_SCHEMES):
            self._href = href
            self._parts = []

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            self._parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag != "a" or self._href is None:
            return
        title = " ".join(part.strip() for part in self._parts if part.strip())
        self.links.append((title or self._href, self._href))
        self._href = None


class _TextExtractor(HTMLParser):
    """Visible text only — skip script/style so a page is readable."""

    _SKIP = frozenset({"script", "style", "noscript", "template"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip = 0
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._SKIP:
            self._skip += 1
        if tag in {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "tr"}:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP and self._skip:
            self._skip -= 1
        if tag in {"p", "div", "li", "h1", "h2", "h3", "h4"}:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip == 0:
            self._parts.append(data)

    def text(self) -> str:
        raw = "".join(self._parts)
        lines = [" ".join(line.split()) for line in raw.splitlines()]
        return "\n".join(line for line in lines if line)


def _endpoint() -> tuple[str, float, int, int]:
    cfg = current_search(_library_search)
    return cfg.base_url.strip(), cfg.timeout_seconds, cfg.max_results, cfg.fetch_max_bytes


def _search_urls() -> list[str]:
    """The search chain: primary plus fallbacks, blanks dropped.

    Separate from :func:`_endpoint` so the scalars keep their seam and
    the chain keeps its own.  Empty only when search is unconfigured.
    A bound session block wins over the library cache (TD-4843).
    """
    cfg = current_search(_library_search)
    urls = [cfg.base_url.strip(), *(u.strip() for u in cfg.fallback_base_urls)]
    return [u for u in urls if u]


def _describe_error(exc: BaseException) -> str:
    """Human form of a transport failure.

    Some httpx errors stringify to nothing — a bare ``ConnectError`` from
    a reset connection is ``str() == ""`` — which used to surface as the
    useless ``search request failed ()``.  Report the exception type then,
    so a reset, a timeout, and a refused lookup read differently.
    """
    message = str(exc).strip()
    if message:
        return message
    return type(exc).__name__


def _addr_refusal(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address, *, allow_loopback: bool = False
) -> str | None:
    """Why *ip* must not be dialed, or None if it may be.

    Link-local (cloud metadata 169.254.169.254), unspecified, and multicast
    addresses are always refused. Loopback is allowed only when the caller
    explicitly requested localhost/127.0.0.1/::1 (never via external redirect
    or DNS rebinding).
    """
    if ip.is_link_local or ip.is_multicast or ip.is_unspecified:
        return "that address cannot be fetched"
    if ip.is_loopback and not allow_loopback:
        return "that address cannot be fetched"
    return None


def _blocked_reason(url: str) -> str | None:
    """Why *url* must not be fetched, or None if it may.

    Metadata, link-local, unspecified, and multicast addresses are always
    refused. Explicit loopback URLs (http://localhost:..., http://127.0.0.1:...)
    are allowed for inspecting local dev servers, while external hostnames that
    resolve to loopback (DNS rebinding) are refused.
    """
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        return "only http and https URLs can be fetched"
    host = parts.hostname
    if host is None or host == "":
        return "URL has no host"
    if host.lower() in _BLOCKED_NAMES:
        return "that host cannot be fetched"
    direct_loopback = _is_explicit_loopback(host)
    candidates: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    try:
        candidates.append(ipaddress.ip_address(host))
    except ValueError:
        try:
            port = parts.port or (443 if parts.scheme == "https" else 80)
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            return f"could not resolve host ({exc})"
        for info in infos:
            addr = info[4][0]
            try:
                candidates.append(ipaddress.ip_address(addr))
            except ValueError:
                continue
    if not candidates:
        return "could not resolve host"
    for ip in candidates:
        refused = _addr_refusal(ip, allow_loopback=direct_loopback)
        if refused is not None:
            return refused
    return None


async def _check_address(url: str, limit_seconds: float) -> None:
    """Refuse *url* when :func:`_blocked_reason` does.

    That looks the name up with a call that blocks for as long as the DNS
    server likes, so it runs in a thread, and no longer than the fetch may
    take: on the event loop it stopped every session at once (TD-5505).
    """
    try:
        blocked = await in_time(asyncio.to_thread(_blocked_reason, url), limit_seconds)
    except TimeoutError as exc:
        raise _fetch_failed(_NO_ANSWER) from exc
    if blocked is not None:
        raise _fetch_failed(blocked)


async def _system_resolve(host: str, port: int) -> list[tuple[Any, ...]]:
    """The resolver the guarded backend uses by default."""
    return list(await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM))


class _GuardedBackend(SteadyBackend):
    """Connect-time half of the wall (TD-4814).

    ``web_fetch``'s pre-check resolves the host and refuses private
    answers, but httpx resolved the host a second time when it opened the
    socket — and that second answer was free to differ. A hostile DNS
    server could show the guard a public address and hand the socket
    ``127.0.0.1``, and the pre-check would never know.

    This backend closes the window by making its resolution the only one:
    it resolves *host* itself, refuses via :func:`_addr_refusal` before
    any socket exists, and pins the connection to an address it checked.
    TLS is unaffected — httpcore wraps the stream with the original
    hostname for SNI and certificate verification, so https still
    verifies against the name in the URL while dialing the pinned IP.

    *resolver* is a seam for tests; production uses :func:`_system_resolve`.
    """

    def __init__(
        self,
        resolver: Callable[[str, int], Awaitable[list[tuple[Any, ...]]]] | None = None,
    ) -> None:
        super().__init__()
        self._resolve = resolver if resolver is not None else _system_resolve

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,  # noqa: ASYNC109 - signature is httpcore's override
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.AsyncNetworkStream:
        if host.lower() in _BLOCKED_NAMES:
            raise httpcore.ConnectError("that host cannot be fetched")
        direct_loopback = _is_explicit_loopback(host)
        try:
            infos = await in_time(self._resolve(host, port), timeout)
        except TimeoutError as exc:  # before OSError, which it is a kind of
            raise httpcore.ConnectTimeout(_NO_ANSWER) from exc
        except OSError as exc:
            raise httpcore.ConnectError(f"could not resolve host ({exc})") from exc
        allowed: list[tuple[Any, ...]] = []
        for info in infos:
            try:
                ip = ipaddress.ip_address(info[4][0])
            except ValueError:
                continue
            refused = _addr_refusal(ip, allow_loopback=direct_loopback)
            if refused is not None:
                raise httpcore.ConnectError(refused)
            allowed.append(info)
        if not allowed:
            raise httpcore.ConnectError("could not resolve host")
        last: Exception | None = None
        for info in allowed:
            try:
                return await super().connect_tcp(
                    info[4][0],
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (OSError, httpcore.ConnectError) as exc:
                last = exc
        raise httpcore.ConnectError(f"could not connect to {host}: {last}")


class _PinnedTransport(httpx.AsyncHTTPTransport):
    """The default async transport, rebuilt over :class:`_GuardedBackend`.

    httpx's own constructor has no network-backend parameter, so the pool
    built by ``super().__init__`` is replaced with one wired to the
    guarded backend. Everything else — request mapping, timeouts, HTTP/1
    framing, TLS — is stock httpx/httpcore.
    """

    def __init__(
        self,
        resolver: Callable[[str, int], Awaitable[list[tuple[Any, ...]]]] | None = None,
    ) -> None:
        super().__init__()
        self._pool = httpcore.AsyncConnectionPool(network_backend=_GuardedBackend(resolver))


def _pinned_transport() -> _PinnedTransport:
    """Transport web_fetch dials through; a seam so tests can inject a resolver."""
    return _PinnedTransport()


def _html_to_text(html: str) -> str:
    parser = _TextExtractor()
    parser.feed(html)
    return parser.text()


def _hits(payload: dict[str, Any]) -> Any:
    raw = payload.get("results")
    if raw is None and isinstance(payload.get("web"), dict):
        raw = payload["web"].get("results")
    return payload.get("items") if raw is None else raw


def _from_json(payload: Any, limit: int) -> list[tuple[str, str, str]]:
    raw = _hits(payload) if isinstance(payload, dict) else None
    if not isinstance(raw, list):
        return []
    out: list[tuple[str, str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        url = item.get("url") or item.get("href") or item.get("link")
        title = item.get("title") or item.get("name") or ""
        snippet = item.get("content") or item.get("snippet") or item.get("description") or ""
        if isinstance(url, str) and url.startswith(_SCHEMES):
            out.append((str(title), url, str(snippet)))
        if len(out) >= limit:
            break
    return out


def _unwrap_redirect(url: str) -> str | None:
    """Unwrap a same-host redirect link whose target rides in a query param.

    Some backends point result anchors at a same-host redirect with the
    real destination base64-encoded in a parameter (Bing's ``/ck/a`` links
    carry it in ``u``, behind a 2-char version prefix).  Decode every
    parameter value — whole, then minus a 2-char prefix — and take the
    first one that yields an http(s) URL.  ``None`` when nothing unwraps,
    so the link stays skipped.  Only ever returns http(s) targets.
    """
    query = urlsplit(url).query
    if not query:
        return None
    for _key, value in parse_qsl(query):
        for candidate in (value, value[2:]):
            padded = candidate + "=" * (-len(candidate) % 4)
            try:
                decoded = base64.urlsafe_b64decode(padded).decode("utf-8")
            except (ValueError, binascii.Error, UnicodeDecodeError):
                continue
            if decoded.startswith(_SCHEMES):
                return decoded
    return None


def _from_html(html: str, base: str, limit: int) -> list[tuple[str, str, str]]:
    parser = _AnchorCollector()
    parser.feed(html)
    own = urlsplit(base).netloc
    seen: set[str] = set()
    out: list[tuple[str, str, str]] = []
    for title, href in parser.links:
        url = urljoin(base, href)
        host = urlsplit(url).netloc
        if not host or url in seen:
            continue
        if host == own:
            unwrapped = _unwrap_redirect(url)
            if unwrapped is None or urlsplit(unwrapped).netloc == own or unwrapped in seen:
                continue
            url = unwrapped
        seen.add(url)
        out.append((title, url, ""))
        if len(out) >= limit:
            break
    return out


#: A page's own words, or its markup, for a search without hits (TD-5581).
_NOTHING_FOUND = re.compile(
    r"\bno (?:(?:more|matching|search|web|good|exact) )*(?:results?|matches)\b"
    r"|\b(?:0|zero) results\b|\bnothing (?:was |were )?found\b|\bdid not match any\b"
    r"|\bsin resultados\b|\bno (?:hay|se (?:han )?encontr\w+) (?:ning\w+ )?resultados?\b",
    re.IGNORECASE,
)
_EMPTY_LIST = re.compile(r"""\bclass=["'][^"']*\b(?:b_no|no[-_]?results?)\b""", re.IGNORECASE)
#: A page that wants to know who asks; it may name "no results" itself (TD-5605).
_ROBOT_CHECK = re.compile(
    r"\bcaptcha|\bunusual traffic\b|\bautomated (?:queries|requests)\b|\bbots use\b"
    r"|\b(?:are|is) (?:you|this) (?:a )?(?:human|robot|bot)\b|\bnot a (?:robot|bot)\b"
    r"|\b(?:verify|confirm|prove)(?:ing)? (?:that )?you(?:'re|\u2019re| are)\b"
    r"|\b(?:solve|complete|pass) (?:the|this|a) (?:\w+ )?(?:challenge|puzzle|check)\b",
    re.IGNORECASE,
)
_NO_ANSWER_PAGE = "did not answer with results; its page may be a check for robots"
_TROUBLE = ("error", "errors", "message", "detail")
#: What a search service's answer has beside the hits it may leave out.
_SEARCHED = ("query", "queries", "searchInformation", "web", "number_of_results")


def _no_answer(payload: Any, body: str, query: str) -> str | None:
    """Why an answer without hits is no answer; None when the search ran and found nothing."""
    if isinstance(payload, dict):
        trouble = " ".join(str(payload[key]) for key in _TROUBLE if payload.get(key))
        if trouble and not _NOTHING_FOUND.search(trouble):
            return _NO_ANSWER_PAGE
        silent = payload.get("unresponsive_engines")
        if silent:  # SearXNG: the engines it asks were blocked or too slow
            many = len(silent) if isinstance(silent, list) else 1
            return f"found nothing, but {many} of its engines did not answer"
        if isinstance(_hits(payload), list) or any(key in payload for key in _SEARCHED):
            return None
        return _NO_ANSWER_PAGE
    if payload is not None:
        return None
    # The page repeats what was asked, which may be about such a check.
    text = " ".join(_html_to_text(body).split()).replace(query, " ")
    empty = _NOTHING_FOUND.search(text) is not None or _EMPTY_LIST.search(body) is not None
    return None if empty and _ROBOT_CHECK.search(text) is None else _NO_ANSWER_PAGE


def _render(rows: list[tuple[str, str, str]]) -> str:
    if not rows:
        return "No search results."
    lines: list[str] = []
    for i, (title, url, snippet) in enumerate(rows, start=1):
        lines.append(f"{i}. {title}\n   {url}")
        if snippet.strip():
            lines.append(f"   {snippet.strip()}")
    return redact_secrets("\n".join(lines))


async def web_search(
    session: object,
    query: str,
    max_results: int = 0,
    tool_call_id: str = "",
) -> str:
    """Search the public web. Destinations are config, not the query.

    Tries the primary endpoint, then each fallback in order.  A URL that
    fails the request — or answers with nothing parseable (a captcha or
    bot page is a 200 with zero rows) — yields to the next one.  The
    first URL with rows wins; every failure is named in the error when
    none do. "No search results." only when a site said so (TD-5581).
    """
    text = query.strip()
    if text == "":
        raise _search_failed("query is empty")
    token = bind_search(_session_search(session))
    try:
        urls = _search_urls()
        _base, timeout, default_limit, _cap = _endpoint()
    finally:
        reset_search(token)
    if not urls:
        raise _search_failed(
            "web search is not configured. Set search.base_url in "
            "config.yaml to a search endpoint, then restart."
        )
    limit = max_results if max_results and max_results > 0 else default_limit
    limit = max(1, min(limit, 20))
    failures: list[tuple[str, str]] = []
    transport_failed = searched = False
    for url in urls:
        try:
            # One client per URL: a search server on this computer is asked
            # directly, never through a proxy (TD-5181).
            async with httpx.AsyncClient(
                timeout=timeout,
                follow_redirects=True,
                transport=direct_transport(url),
                event_hooks=REQUEST_HOOKS,
            ) as client:
                response = await client.get(url, params={"q": text})
                response.raise_for_status()
                body = response.text[:_MAX_BODY]
                ctype = response.headers.get("content-type", "")
        except httpx.HTTPError as exc:
            transport_failed = True
            failures.append((url, _describe_error(exc)))
            continue
        rows: list[tuple[str, str, str]] = []
        payload: Any = None
        if "json" in ctype or body.lstrip().startswith(("{", "[")):
            try:
                payload = json.loads(body)
                rows = _from_json(payload, limit)
            except json.JSONDecodeError:
                rows = []
        if not rows:
            rows = _from_html(body, str(response.url), limit)
        if rows:
            return _render(rows)
        why = _no_answer(payload, body, text)
        searched = searched or why is None
        failures.append((url, why or "found nothing"))
    if searched and not transport_failed:
        return "No search results."
    if len(urls) == 1:
        note = failures[0][1]
        if not transport_failed:
            raise _search_failed(f"the search site {note}")
        raise _search_failed(f"search request failed ({note})")
    joined = "; ".join(f"{url}: {note}" for url, note in failures)
    raise _search_failed(f"search failed on {len(urls)} endpoint(s): {joined}")


def _search_failed(why: str) -> HandlerRefusal:
    """No search ran: an error result, not an answer without hits (TD-5501)."""
    return HandlerRefusal("web_search_failed", f"Error: {why}")


async def web_fetch(
    session: object,
    url: str,
    question: str = "",
    offset: int = 0,
    tool_call_id: str = "",
) -> str:
    """Fetch one page and return it as untrusted data (TD-610, TD-5114).

    With *question*, the worker tier reads the page and only its answer
    comes back. Without one, a window of the cleaned text comes back,
    wrapped and marked untrusted. *offset* starts the window further in.
    Pages are cached in memory for ``search.fetch_cache_seconds``.
    """
    target = url.strip()
    if target == "":
        raise _fetch_failed("url is empty")
    if offset < 0:
        raise _fetch_failed("offset must be 0 or more")
    token = bind_search(_session_search(session))
    try:
        _base, timeout, _limit, cap = _endpoint()
        page_chars, cache_seconds = _fetch_window()
    finally:
        reset_search(token)
    await _check_address(target, timeout)
    page = PAGE_CACHE.get(target, cache_seconds)
    if page is not None and not page.serves(cap):
        page = None
    if page is None:
        page = await _download(target, timeout, cap)
        PAGE_CACHE.put(target, page, cache_seconds)
    if offset and offset >= len(page.text):
        raise _fetch_failed(
            f"offset {offset} is past the end of the page text ({len(page.text)} characters)"
        )
    result_cap = _result_cap(session)
    if question.strip():
        answer = await extract_answer(session, page, question.strip(), offset, result_cap)
        if answer == STOPPED_BEFORE_ANSWER:
            raise HandlerRefusal("web_fetch_failed", answer)
        return answer
    return render_page(page, offset, window_size(page_chars, result_cap), result_cap)


def _fetch_failed(why: str) -> HandlerRefusal:
    """The page could not be had: an error result, not a page (TD-5501)."""
    return HandlerRefusal("web_fetch_failed", f"Error: {why}")


def _fetch_window() -> tuple[int, int]:
    """Window size and cache lifetime; apart from :func:`_endpoint`'s seam."""
    cfg = current_search(_library_search)
    return cfg.fetch_page_chars, cfg.fetch_cache_seconds


def _result_cap(session: object) -> int | None:
    """The dispatcher's cap on this call's result, when a loop bound one."""
    runtime = getattr(session, "delegate_runtime", None)
    cap = getattr(getattr(runtime, "dispatcher", None), "max_result_chars", None)
    return cap if isinstance(cap, int) else None


async def _download(target: str, limit_seconds: float, cap: int) -> FetchedPage:
    """Fetch *target* through the wall; the cleaned page."""
    current = target
    origin_loopback = _is_explicit_loopback(urlsplit(target).hostname or "")
    try:
        async with httpx.AsyncClient(
            timeout=limit_seconds,
            follow_redirects=False,
            transport=_pinned_transport(),
            event_hooks=REQUEST_HOOKS,
            headers={"accept-encoding": ACCEPTED},
        ) as client:
            for hop in range(_MAX_REDIRECTS):
                if (
                    hop > 0
                    and not origin_loopback
                    and _is_explicit_loopback(urlsplit(current).hostname or "")
                ):
                    raise _fetch_failed("that host cannot be fetched")
                await _check_address(current, limit_seconds)
                # Leaving the block hangs up, so what was not read of a
                # body, a redirect's included, never arrives (TD-5505).
                async with client.stream("GET", current) as response:
                    if response.is_redirect:
                        location = response.headers.get("location")
                        if not location:
                            raise _fetch_failed("redirect with no location")
                        current = urljoin(current, location)
                        continue
                    response.raise_for_status()
                    is_html = "html" in response.headers.get("content-type", "").lower()
                    raw, cut = await _read_body(
                        response, max(cap, _MAX_RAW_HTML) if is_html else cap
                    )
                    final = str(response.url)
                    break
            else:
                raise _fetch_failed("too many redirects")
    except httpx.HTTPError as exc:
        raise _fetch_failed(f"fetch failed ({_describe_error(exc)})") from exc

    if not origin_loopback and _is_explicit_loopback(urlsplit(final).hostname or ""):
        raise _fetch_failed("that host cannot be fetched")
    await _check_address(final, limit_seconds)
    if is_html:
        # In a thread: 2 MB of HTML takes about half a second to parse.
        extracted = await asyncio.to_thread(_html_to_text, raw)
        cut = cut or len(extracted) > cap
        raw = extracted[:cap]
    body, hidden = strip_hidden(raw)
    return FetchedPage(
        url=final, text=redact_secrets(body), hidden_removed=hidden, cut=cut, max_bytes=cap
    )


async def _read_body(response: httpx.Response, limit: int) -> tuple[str, bool]:
    """The first *limit* bytes of the body as text, and whether there was more.

    The bytes are counted unpacked, or a small compressed page could still
    fill the memory. They are counted as they arrive too: a stream of empty
    blocks unpacks to nothing for as long as the server likes to send it. Real
    compression adds a few bytes at most, so twice the limit is never a page
    that fits.
    """
    body = bytearray()
    arrived, most = 0, 2 * limit + PIECE
    unpacker = Unpacker(response.headers.get_list("content-encoding", split_commas=True))
    async for chunk in response.aiter_raw():
        arrived += len(chunk)
        try:
            for piece in unpacker.feed(chunk):
                body += piece
                if len(body) > limit:
                    break
        except zlib.error as exc:
            raise httpx.DecodingError(str(exc)) from exc
        if len(body) > limit or arrived > most:
            break
    cut = len(body) > limit or arrived > most
    decoder = codecs.getincrementaldecoder(response.encoding or "utf-8")(errors="replace")
    # Not the last of the text when it is cut: half a letter at the end is
    # held back, not turned into a replacement character.
    return decoder.decode(bytes(body[:limit]), final=not cut), cut
