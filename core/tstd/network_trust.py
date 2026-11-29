"""The OS certificate store, a CA file and a proxy for the daemon (TD-5424, ENTERPRISE-01).

Behind a TLS-inspecting proxy, whose root CA an organisation pushes into the
OS certificate store, the daemon reached nothing: httpx trusted only
certifi's bundle, and ``SSL_CERT_FILE`` was read from an environment a
GUI-launched app does not inherit. Now:

- ``truststore`` makes Python's TLS trust the OS store (keychain on macOS,
  the Windows store, the system bundle on Linux), certifi included;
- ``network.ca_file`` adds a PEM bundle, through ``SSL_CERT_FILE``, which
  httpx reads;
- ``network.proxy`` sends outbound requests through a proxy, through
  ``HTTPS_PROXY``/``HTTP_PROXY``. A loopback URL never takes it
  (``net.direct_transport``).

Doctor makes one TLS request to each configured host and names a
certificate failure plainly (:func:`check_tls`).
"""

from __future__ import annotations

import os
import ssl
from collections.abc import Iterable
from dataclasses import dataclass

import httpx

from .logging import get_logger

log = get_logger("tstd.network_trust")

_PROXY_VARS = ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy")
#: What this module set, so a later config without the key undoes it.
_set_by_us: dict[str, str] = {}
_injected = False


def use_os_trust_store() -> bool:
    """Trust the OS certificate store for every TLS connection Python makes. Once."""
    global _injected
    if _injected:
        return True
    try:
        import truststore

        truststore.inject_into_ssl()
    except Exception as exc:  # the store is a must-have only behind an inspecting proxy
        log.warning(
            "could not use the OS certificate store",
            extra={"extra_fields": {"error": str(exc)}},
        )
        return False
    _injected = True
    return True


def _set(name: str, value: str | None) -> None:
    if value:
        if os.environ.get(name) != value:
            os.environ[name] = value
        _set_by_us[name] = value
    elif name in _set_by_us:
        # Ours, and the config no longer asks for it.
        if os.environ.get(name) == _set_by_us.pop(name):
            del os.environ[name]


def apply(ca_file: str | None, proxy: str | None) -> None:
    """Apply ``network.ca_file`` and ``network.proxy`` to this process (and its children)."""
    use_os_trust_store()
    _set("SSL_CERT_FILE", ca_file or None)
    for name in _PROXY_VARS:
        _set(name, proxy or None)


@dataclass(frozen=True)
class TlsResult:
    host: str
    ok: bool
    certificate: bool  # the failure was the certificate, not the network
    detail: str


def _certificate_error(exc: BaseException) -> ssl.SSLCertVerificationError | None:
    seen: BaseException | None = exc
    while seen is not None:
        if isinstance(seen, ssl.SSLCertVerificationError):
            return seen
        seen = seen.__cause__ or seen.__context__
    return None


async def probe(host: str, wait: float = 5.0) -> TlsResult:
    """One HTTPS request to *host* (``name`` or ``name:port``), as the daemon would make it."""
    url = f"https://{host}/"
    try:
        async with httpx.AsyncClient(timeout=wait) as client:
            await client.head(url)
    except httpx.HTTPError as exc:
        cert = _certificate_error(exc)
        if cert is not None:
            reason = cert.verify_message or str(cert)
            return TlsResult(host, False, True, f"{host}: certificate not trusted ({reason})")
        return TlsResult(host, False, False, f"{host}: could not connect ({type(exc).__name__})")
    return TlsResult(host, True, False, f"{host}: ok")


def https_hosts(base_urls: Iterable[str]) -> list[str]:
    """The distinct ``host[:port]`` of each https URL, in order, loopback left out."""
    from urllib.parse import urlsplit

    from .net import is_loopback_url

    found: list[str] = []
    for url in base_urls:
        if not url or is_loopback_url(url):
            continue
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname:
            continue
        host = parts.hostname + (f":{parts.port}" if parts.port else "")
        if host not in found:
            found.append(host)
    return found
