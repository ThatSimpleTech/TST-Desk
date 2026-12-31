"""One log line per outgoing HTTP request: the method and where it went, by kind (LIVE2-01).

httpx logged every request with its full URL, so the daemon log held the
words of every web search, every fetched address with its share-link
parameters, and the addresses of the user's model servers. Its own logger
is capped at WARNING (``setup_logging``); a client that wants its requests
in the log adds ``REQUEST_HOOKS`` and gets this line instead.

The audit of 0.5.8: the line still held host, port and full path, which is
the address of a LAN or tailnet model server and any token carried in a
path. It names a host class only now: ``local``, ``lan``, ``tailnet``, the
name of the configured key whose host it is (``OpenRouter``), or
``internet``. The names come from the user's own configuration, never a
table of providers in code (AGENTS.md §2.7).
"""

from __future__ import annotations

import ipaddress
from typing import Any

from .late import httpx
from .logging import get_logger

log = get_logger("tstd.http")

# Host (lower case) -> the configured key's display name. The daemon sets it
# from config.yaml's credentials whenever the config loads.
_named_hosts: dict[str, str] = {}

_TAILNET = ipaddress.ip_network("100.64.0.0/10")
# Tailscale's addresses sit in fd7a:115c:a1e0::/48; the wider /32 is taken
# as tailnet too (the audit of 0.5.11 found fd7a:115c::1 logged as lan).
_TAILNET_V6 = ipaddress.ip_network("fd7a:115c::/32")


def name_hosts(hosts: dict[str, str]) -> None:
    """Which hosts the log may name, and by what (the configured keys' names)."""
    global _named_hosts
    _named_hosts = {host.lower(): name for host, name in hosts.items() if host and name}


def named_host_labels() -> frozenset[str]:
    """The configured keys' names a host class may be."""
    return frozenset(_named_hosts.values())


def host_class(host: str) -> str:
    """``local``, ``lan``, ``tailnet``, a configured name, or ``internet``."""
    name = host.lower().rstrip(".").strip("[]")
    if name in ("localhost",) or name.endswith(".localhost"):
        return "local"
    if name.endswith(".ts.net"):
        return "tailnet"
    if name.endswith((".local", ".lan", ".home.arpa", ".internal")):
        return "lan"
    try:
        address = ipaddress.ip_address(name)
    except ValueError:
        if name and "." not in name:
            # A single-label name (`gpu-box`) only resolves on a local network.
            return _named_hosts.get(name, "lan")
        return _named_hosts.get(name, "internet")
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    if address.is_loopback or address.is_unspecified:
        return "local"
    if (address.version == 4 and address in _TAILNET) or (
        address.version == 6 and address in _TAILNET_V6
    ):
        return "tailnet"
    if address.is_private or address.is_link_local:
        return "lan"
    return _named_hosts.get(name, "internet")


def request_line(url: httpx.URL) -> str:
    """Where a request went, by kind: never its host, port, path or query."""
    return host_class(url.host)


async def log_request(request: httpx.Request) -> None:
    log.info(
        "http request",
        extra={"extra_fields": {"method": request.method, "to": request_line(request.url)}},
    )


REQUEST_HOOKS: dict[str, list[Any]] = {"request": [log_request]}
