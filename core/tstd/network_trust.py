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

import contextlib
import os
import ssl
import sys
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from .late import httpx
from .logging import get_logger

log = get_logger("tstd.network_trust")

_PROXY_VARS = ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy")
_NO_PROXY_VARS = ("NO_PROXY", "no_proxy")
#: Never through the proxy: this computer (children that inherit the proxy,
#: such as MCP servers, hooks and the shell, read this).
_LOOPBACK = ("localhost", "127.0.0.1", "::1")
#: Each variable this module changed, and what it was before (None: unset),
#: so removing the key puts the person's own value back (review of TD-5424).
_before: dict[str, str | None] = {}
_set_by_us: dict[str, str] = {}
_problems: list[str] = []
# network.ca_file as configured, so a file that loads again is used again.
_ca_wanted: list[str] = []
# apply() runs on the event loop, recheck() in a thread (review round 12).
# Every write bumps the generation, so a recheck that parsed while anything
# else changed the state drops its stale result (round 13).
_lock = threading.Lock()
_generation = [0]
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
            extra={"extra_fields": {"error": type(exc).__name__}},
        )
        return False
    _injected = True
    return True


def _set(name: str, value: str | None) -> None:
    if value is not None:
        if name not in _before:
            _before[name] = os.environ.get(name)
        os.environ[name] = value
        _set_by_us[name] = value
        return
    if name not in _set_by_us:
        return  # never ours
    ours = _set_by_us.pop(name)
    prior = _before.pop(name, None)
    if os.environ.get(name) != ours:
        return  # changed since by someone else: leave it
    if prior is None:
        del os.environ[name]
    else:
        os.environ[name] = prior


def expand_home(path: str) -> str:
    """``~`` and ``~/...`` as the home folder; nothing else (``~user`` stays).

    The updater expands exactly these, so one ``ca_file`` means the same
    file to both (review of TD-5424).
    """
    if path == "~" or path.startswith(("~/", "~\\")):
        return str(Path.home()) + path[1:]
    return path


def usable_ca_file(path: str) -> tuple[str | None, str]:
    """*path* expanded, when it is a PEM bundle a TLS context loads; else why not."""
    full = expand_home(path)
    if not os.path.isfile(full):
        return None, f"network.ca_file {path} was not found"
    try:
        ssl.create_default_context().load_verify_locations(cafile=full)
    except (OSError, ssl.SSLError, ValueError) as exc:
        kind = type(exc).__name__
        return None, f"network.ca_file {path} is not a PEM certificate bundle ({kind})"
    return full, ""


def apply(ca_file: str | None, proxy: str | None) -> None:
    """Apply ``network.ca_file`` and ``network.proxy`` to this process (and its children).

    A CA file that cannot be loaded is not passed on: every client would
    fail to start. It is a Doctor problem instead (review of TD-5424).
    """
    use_os_trust_store()
    with _lock:
        _apply(ca_file, proxy)


def _apply(ca_file: str | None, proxy: str | None) -> None:
    _generation[0] += 1
    _ca_wanted[:] = [ca_file] if ca_file else []
    usable: str | None = None
    # One note at most: what is wrong with the CA file now (round 12).
    _problems.clear()
    if ca_file:
        usable, problem = usable_ca_file(ca_file)
        if problem:
            _problems.append(problem)
            log.warning("network.ca_file not used", extra={"extra_fields": {"reason": problem}})
    _set("SSL_CERT_FILE", with_system_roots(usable) if usable else None)
    for name in _PROXY_VARS:
        _set(name, proxy or None)
    # The person's own list from either spelling (httpx, urllib and curl
    # read the lowercase one first: review of TD-5424), then this computer.
    # An entry is copied to the other spelling only when httpx can use it:
    # httpx reads the lowercase one, so a CIDR the person put only in
    # NO_PROXY must not reach it and stop every client (review round 9).
    own = {n: _entries(_before[n] if n in _before else os.environ.get(n)) for n in _NO_PROXY_VARS}
    for name in _NO_PROXY_VARS:
        listed = list(own[name])
        for other in _NO_PROXY_VARS:
            listed += [e for e in own[other] if e not in listed and _httpx_takes(e)]
        listed += [h for h in _LOOPBACK if h not in listed]
        _set(name, ",".join(listed) if proxy else None)


def _entries(value: str | None) -> list[str]:
    return [p.strip() for p in (value or "").split(",") if p.strip()]


def _httpx_takes(entry: str) -> bool:
    """Whether httpx can build its no-proxy rule for *entry* (as it maps them)."""
    from httpx._utils import URLPattern, is_ipv4_hostname, is_ipv6_hostname

    if entry == "*":
        return True
    if "://" in entry:
        pattern = entry
    elif is_ipv4_hostname(entry):
        pattern = f"all://{entry}"
    elif is_ipv6_hostname(entry):
        pattern = f"all://[{entry}]"
    elif entry.lower() == "localhost":
        pattern = f"all://{entry}"
    else:
        # httpx's suffix rule: the host is the person's own NO_PROXY entry
        # with a wildcard, a pattern to match against, not a destination.
        suffix = "*" + entry
        pattern = f"all://{suffix}"
    try:
        URLPattern(pattern)
    except Exception:  # whatever httpx raises for it, the entry is not usable
        return False
    return True


# Where distributions keep the system's CA bundle, after OpenSSL's own.
_SYSTEM_BUNDLES = (
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/pki/tls/certs/ca-bundle.crt",
    "/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem",
    "/etc/ssl/ca-bundle.pem",
    "/etc/ssl/cert.pem",
)


def _system_roots() -> bytes:
    """The system's CA bundle; certifi's when there is none.

    On Windows no Unix path is tried: C:\\etc can be made by any local
    user, who could plant a root there (review round 18). Bytes, not text:
    a PEM file may carry text in another encoding outside its blocks.
    """
    candidates: tuple[str | None, ...] = ()
    if sys.platform != "win32":
        candidates = (ssl.get_default_verify_paths().openssl_cafile, *_SYSTEM_BUNDLES)
    for candidate in candidates:
        if candidate and os.path.isfile(candidate):
            try:
                return Path(candidate).read_bytes()
            except OSError:
                continue
    import certifi

    return Path(certifi.where()).read_bytes()


def bundle_dir() -> Path:
    """A private per-user cache folder for the merged bundle (tests move it)."""
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        return base / "TST Desk" / "Cache"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "TST Desk"
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "tst-desk"


def with_system_roots(ca_file: str) -> str:
    """A bundle of the system's roots and *ca_file*, for ``SSL_CERT_FILE``.

    ``SSL_CERT_FILE`` replaces the roots an OpenSSL client loads (httpx
    with truststore on Linux, and children such as curl), so the file alone
    would leave only the organisation's root (review round 17). The bundle
    holds public certificates only. It lives in a private cache folder, not
    the data folder, which a newer version's data keeps unchanged. If it
    cannot be written, the file itself is passed, as before.
    """
    try:
        data = _system_roots().rstrip(b"\n") + b"\n" + Path(ca_file).read_bytes()
        folder = bundle_dir()
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        # One bundle per CA file, so two daemons on two data folders with
        # different files never overwrite each other's.
        import hashlib
        import tempfile

        tag = hashlib.sha256(os.path.abspath(ca_file).encode()).hexdigest()[:12]
        target = folder / f"ca-bundle-{tag}.pem"
        if not target.is_file() or target.read_bytes() != data:
            # A partial file of its own, so two writers never collide and no
            # reader sees half a bundle (review round 18).
            handle, partial = tempfile.mkstemp(dir=folder, prefix=target.name, suffix=".partial")
            try:
                with os.fdopen(handle, "wb") as out:
                    out.write(data)
                os.replace(partial, target)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(partial)
                raise
        return str(target)
    except (OSError, ValueError) as exc:
        log.warning(
            "could not write the CA bundle; network.ca_file is passed alone",
            extra={"extra_fields": {"error": type(exc).__name__}},
        )
        return ca_file


def recheck() -> None:
    """Follow ``network.ca_file`` as it is now: drop it while it does not load,
    use it again once it does.

    Every client reads ``SSL_CERT_FILE`` when it is built; a file removed or
    rewritten while the daemon runs would make each one fail (review rounds
    9 to 11). Blocking: callers on the event loop run it in a thread.
    """
    with _lock:
        wanted, seen = list(_ca_wanted), _generation[0]
    if not wanted:
        return
    usable, why = usable_ca_file(wanted[0])
    merged = with_system_roots(usable) if usable else None
    with _lock:
        if _generation[0] != seen:
            return  # a reload or another recheck changed things meanwhile
        _generation[0] += 1
        ours = _set_by_us.get("SSL_CERT_FILE")
        if merged:
            if ours != merged:
                _set("SSL_CERT_FILE", merged)
            _problems.clear()
            return
        if ours is None:
            # Not in use now: keep a note that already gives this reason
            # (with when it changed, round 14); else the plain reason.
            if not (_problems and _problems[0].startswith(why)):
                _problems[:] = [why]
            return
        if os.environ.get("SSL_CERT_FILE") == ours:
            _set("SSL_CERT_FILE", None)
        _problems[:] = [f"{why} (it changed while TST Desk was running)"]


def proxy_problem(value: str) -> str:
    """Why *value* cannot be ``network.proxy``; "" when it can.

    Parsed as the clients will parse it: a URL httpx cannot use, or one it
    parses but fails on every request, would stop every client (review of
    TD-5424).
    """
    import re
    from urllib.parse import urlsplit

    if not value.startswith(("http://", "https://")):
        return "network.proxy must be an http:// or https:// URL"
    # AGENTS §2.2: no secret in a config file. A proxy that needs a password
    # takes it from HTTPS_PROXY or the system. Any "@" may hide one
    # (http://u:12/34@proxy parses as host u, port 12): review round 5.
    if "@" in value or urlsplit(value).username or urlsplit(value).password:
        return (
            "network.proxy may not hold a user name or password; "
            "set a proxy that needs one in HTTPS_PROXY instead"
        )
    # The raw host is ASCII: an IDN host as punycode (round 4). An IPv6
    # zone is refused: neither resolver can use one in a proxy URL (round 5).
    try:
        host = httpx.URL(value).raw_host.decode("ascii")
        port = urlsplit(value).port
    except (httpx.InvalidURL, ValueError):
        host, port = "", None
    name = r"[A-Za-z0-9._-]+"
    ipv6 = r"[0-9A-Fa-f:.]*:[0-9A-Fa-f:.]*"
    if not re.fullmatch(f"{name}|{ipv6}", host) or port == 0:
        return "network.proxy needs a host name and, if given, a port from 1 to 65535"
    return ""


def problems() -> list[str]:
    """What of ``network:`` could not be used, for Doctor."""
    return list(_problems)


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
    except Exception as exc:  # Doctor reports; one host never ends the report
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
        try:
            parts = urlsplit(url)
            port = parts.port
        except ValueError:
            # A malformed URL (an unclosed bracket, a port out of range) is
            # not probed; it must not stop the whole report (review round 8).
            continue
        if parts.scheme != "https" or not parts.hostname:
            continue
        # A bracketed host keeps its brackets, or the probe's URL is invalid
        # (review round 7).
        bracketed = parts.netloc.rsplit("@", 1)[-1].startswith("[")
        name = f"[{parts.hostname}]" if bracketed else parts.hostname
        host = name + (f":{port}" if port else "")
        if host not in found:
            found.append(host)
    return found
