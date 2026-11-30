"""The OS certificate store, a CA file and a proxy (TD-5424, ENTERPRISE-01).

Behind a TLS-inspecting proxy the daemon reached nothing: it trusted only
certifi's bundle, and a GUI-launched app has no SSL_CERT_FILE or proxy in
its environment. Doctor said nothing.
"""

from __future__ import annotations

import os
import ssl
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from tstd import network_trust
from tstd.config import ConfigError, McpServerConfig, NetworkConfig
from tstd.mcp.child_env import child_env


@pytest.fixture(autouse=True)
def _clean_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[None]:
    names = ("SSL_CERT_FILE", "HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy")
    for name in (*names, "NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    network_trust._set_by_us.clear()
    network_trust._before.clear()
    network_trust._ca_wanted.clear()
    cache = tmp_path_factory.mktemp("ca-cache")
    monkeypatch.setattr(network_trust, "bundle_dir", lambda: cache)
    yield
    network_trust.apply(None, None)


def test_the_os_store_is_trusted() -> None:
    import truststore

    assert network_trust.use_os_trust_store()
    assert ssl.SSLContext is truststore.SSLContext


def _bundles(passed: str, ca_file: str) -> bool:
    """*passed* is a bundle holding *ca_file*'s certificates and the system's."""
    if not passed or not Path(passed).is_file():
        return False
    text = Path(passed).read_text(encoding="utf-8")
    return Path(ca_file).read_text(encoding="utf-8").strip() in text and text.count(
        "BEGIN CERTIFICATE"
    ) > Path(ca_file).read_text(encoding="utf-8").count("BEGIN CERTIFICATE")


def _ca(tmp_path: Path) -> str:
    """A real PEM bundle: this Python's own CA file."""
    import certifi

    # One certificate, as an organisation's root would be.
    bundle = Path(certifi.where()).read_text(encoding="utf-8")
    start = bundle.index("-----BEGIN CERTIFICATE-----")
    end = bundle.index("-----END CERTIFICATE-----", start) + len("-----END CERTIFICATE-----")
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = tmp_path / "root.pem"
    path.write_text(bundle[start:end] + "\n", encoding="utf-8")
    return str(path)


def test_ca_file_and_proxy_are_applied_and_undone(tmp_path: Path) -> None:
    ca = _ca(tmp_path)
    network_trust.apply(ca, "http://proxy.corp:8080")
    assert _bundles(os.environ["SSL_CERT_FILE"], ca)
    assert os.environ["HTTPS_PROXY"] == "http://proxy.corp:8080"
    network_trust.apply(None, None)
    assert "SSL_CERT_FILE" not in os.environ and "HTTPS_PROXY" not in os.environ


def test_a_proxy_the_person_set_themselves_is_left_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://their.proxy:3128")
    network_trust.apply(None, None)
    assert os.environ["HTTPS_PROXY"] == "http://their.proxy:3128"


def test_hosts_are_the_hosted_https_ones() -> None:
    urls = [
        "https://api.example.com/v1",
        "http://127.0.0.1:11434/v1",
        "https://api.example.com/v2",
        "https://models.corp:8443/v1",
        "http://plain.example/v1",
        "",
    ]
    assert network_trust.https_hosts(urls) == ["api.example.com", "models.corp:8443"]
    # An IPv6 host keeps its brackets, so the probe's URL parses (round 7).
    v6 = network_trust.https_hosts(["https://[2001:db8::1]:8443/v1", "https://[2001:db8::2]/v1"])
    assert v6 == ["[2001:db8::1]:8443", "[2001:db8::2]"]
    for host in v6:
        httpx.URL(f"https://{host}/")
    # A malformed URL is left out, never raised into Doctor (round 8).
    bad = ["https://[2001:db8::1/v1", "https://models.corp:99999/v1", "https://host:abc/v1"]
    assert network_trust.https_hosts([*bad, "https://ok.example/v1"]) == ["ok.example"]


class _Failing(httpx.AsyncBaseTransport):
    def __init__(self, error: Exception) -> None:
        self.error = error

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        raise self.error


def _with_transport(monkeypatch: pytest.MonkeyPatch, transport: httpx.AsyncBaseTransport) -> None:
    real = httpx.AsyncClient

    def make(*args: object, **kwargs: object) -> httpx.AsyncClient:
        return real(transport=transport, timeout=1.0)

    monkeypatch.setattr(network_trust.httpx, "AsyncClient", make)


async def test_a_certificate_failure_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    cause = ssl.SSLCertVerificationError(1, "certificate verify failed")
    cause.verify_message = "unable to get local issuer certificate"
    error = httpx.ConnectError("boom")
    error.__cause__ = cause
    _with_transport(monkeypatch, _Failing(error))
    result = await network_trust.probe("api.example.com")
    assert not result.ok and result.certificate
    assert "certificate not trusted (unable to get local issuer certificate)" in result.detail


async def test_a_network_failure_is_not_called_a_certificate_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _with_transport(monkeypatch, _Failing(httpx.ConnectTimeout("slow")))
    result = await network_trust.probe("api.example.com")
    assert not result.ok and not result.certificate


async def test_a_trusted_host_is_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    _with_transport(monkeypatch, httpx.MockTransport(lambda r: httpx.Response(200)))
    assert (await network_trust.probe("api.example.com")).ok


def test_doctor_row() -> None:
    from tstd.daemon import _tls_row

    ok = network_trust.TlsResult("a.example", True, False, "a.example: ok")
    cert = network_trust.TlsResult("b.example", False, True, "b.example: not trusted (x)")
    down = network_trust.TlsResult("c.example", False, False, "c.example: could not connect (X)")
    assert _tls_row([]).status == "skip"
    assert _tls_row([ok]).status == "ok"
    row = _tls_row([ok, cert, down])
    assert row.status == "fail" and "b.example" in row.detail
    assert "network.ca_file" in (row.fix or "")
    assert _tls_row([ok, down]).status == "warn"


def test_config() -> None:
    assert (
        NetworkConfig(ca_file="/etc/corp/root.pem", proxy="http://p:8080").proxy == "http://p:8080"
    )
    with pytest.raises(ValueError):
        NetworkConfig(proxy="proxy.corp:8080")
    with pytest.raises(ValueError):
        NetworkConfig.model_validate({"proxy_url": "http://p"})
    assert McpServerConfig(transport="stdio", command=["x"]).use_proxy is True
    _ = ConfigError  # the loader wraps the same errors


def test_a_stdio_server_can_run_without_the_proxy() -> None:
    env = {"PATH": "/usr/bin", "HTTPS_PROXY": "http://p:8080", "NO_PROXY": "localhost"}
    assert "HTTPS_PROXY" in child_env(environ=env, windows=False)
    assert "HTTPS_PROXY" not in child_env(environ=env, windows=False, use_proxy=False)


def test_a_hosted_http_server_takes_the_proxy_unless_it_opts_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tstd.mcp.http import HttpMcpClient

    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.corp:8080")
    proxied = HttpMcpClient("https://mcp.example/mcp", allow_remote=True)
    proxied._open()
    direct = HttpMcpClient("https://mcp.example/mcp", allow_remote=True, use_proxy=False)
    direct._open()
    local = HttpMcpClient("http://127.0.0.1:9000/mcp")
    local._open()
    assert proxied._http is not None and proxied._http._mounts
    assert direct._http is not None and not direct._http._mounts
    assert local._http is not None and not local._http._mounts


# ── Review of TD-5424 ────────────────────────────────────────────────────


def test_a_bad_ca_file_is_not_used_and_doctor_says_why(tmp_path: Path) -> None:
    bad = tmp_path / "root.der"
    bad.write_bytes(b"\x30\x82\x01\x0a")
    network_trust.apply(str(bad), None)
    assert "SSL_CERT_FILE" not in os.environ, "every client would fail to start"
    assert "is not a PEM certificate bundle" in network_trust.problems()[0]
    network_trust.apply(str(tmp_path / "missing.pem"), None)
    assert "was not found" in network_trust.problems()[0]
    # Every client still starts.
    httpx.AsyncClient()


async def test_the_probe_never_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    _with_transport(monkeypatch, _Failing(FileNotFoundError("ca")))
    result = await network_trust.probe("api.example.com")
    assert not result.ok and not result.certificate


def test_this_computer_is_never_proxied_for_children() -> None:
    network_trust.apply(None, "http://proxy.corp:8080")
    for host in ("localhost", "127.0.0.1", "::1"):
        assert host in os.environ["NO_PROXY"].split(",")


def test_the_persons_own_settings_come_back(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://their.proxy:3128")
    monkeypatch.setenv("NO_PROXY", "intranet.corp")
    network_trust.apply(None, "http://proxy.corp:8080")
    assert os.environ["HTTPS_PROXY"] == "http://proxy.corp:8080"
    # Both spellings carry the person's list: httpx and curl read the
    # lowercase one first (review round 2).
    for name in ("NO_PROXY", "no_proxy"):
        assert os.environ[name].split(",")[0] == "intranet.corp", name
    proxies = httpx._utils.get_environment_proxies()
    assert "all://*intranet.corp" in proxies and proxies["all://*intranet.corp"] is None
    network_trust.apply(None, None)
    assert os.environ["HTTPS_PROXY"] == "http://their.proxy:3128"
    assert os.environ["NO_PROXY"] == "intranet.corp"


def test_a_proxy_named_any_valid_way_is_accepted() -> None:
    for good in (
        "http://xn--bcher-kva.de:3128",
        "http://bücher.de:3128",
        "http://[::1]:3128",
        "https://Proxy.Corp",
        "http://proxy_1.corp:8080/path",
    ):
        assert NetworkConfig(proxy=good).proxy == good


def test_a_proxy_is_http_and_holds_no_password() -> None:
    for bad in (
        "socks5://p:1080",
        "http://user:secret@proxy.corp:8080",
        "http://user@proxy.corp",
        "http://proxy.corp:abc",
        "http://",
        "http://proxy.corp:99999",
        "http://proxy.corp:-1",
        "http://proxy.corp:0",
        "http://proxy corp:80",
        "http://u:12/34@proxy.corp:8080",
        "http://proxy.corp:8080/#a@b",
        "http://[fe80::1%25eth0]:3128",
    ):
        with pytest.raises(ValueError):
            NetworkConfig(proxy=bad)


async def test_a_paired_computer_is_never_proxied(monkeypatch: pytest.MonkeyPatch) -> None:
    from tstd import machine_pairing

    seen: dict[str, object] = {}

    async def fake_connect(url: str, **kwargs: object) -> object:
        seen.update(kwargs)
        return object()

    monkeypatch.setattr(machine_pairing, "connect", fake_connect)
    policy = machine_pairing.DialPolicy(allowed=lambda host: True)
    await machine_pairing.dial("100.64.0.1", 7777, policy)
    assert "proxy" in seen and seen["proxy"] is None


def test_doctor_names_a_problem_and_what_it_left_out() -> None:
    from tstd.daemon import _tls_row

    ok = network_trust.TlsResult("a.example", True, False, "a.example: ok")
    row = _tls_row([ok], ["network.ca_file x was not found"])
    assert row.status == "fail" and "was not found" in row.detail
    assert "(2 more not checked)" in _tls_row([ok], [], 2).detail


async def test_doctor_asks_only_the_models_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    import types

    import yaml

    from tstd.config import ModelConfig, Preset, TierConfig, default_config_yaml
    from tstd.daemon import Daemon

    asked: list[str] = []

    async def record(host: str, wait: float = 5.0) -> network_trust.TlsResult:
        asked.append(host)
        return network_trust.TlsResult(host, True, False, f"{host}: ok")

    monkeypatch.setattr(network_trust, "probe", record)
    shipped = ModelConfig.model_validate(yaml.safe_load(default_config_yaml()))
    tier = TierConfig(
        base_url="https://models.corp/v1",
        slug="m",
        input_price=0.0,
        output_price=0.0,
        cache_read_price=0.0,
        context_window=8192,
        max_output_tokens=1024,
    )
    presets = {"corp": Preset(label="Corp", brain=tier, worker=tier, validator=tier)}
    fake = types.SimpleNamespace(config=shipped.model_copy(update={"presets": presets}))
    row = await Daemon._check_tls(fake)  # type: ignore[arg-type]
    assert asked == ["models.corp"], asked
    assert row.status == "ok"
    # A key's own host replaces the tier's: that is the host probed (round 15).
    from tstd.config import CredentialConfig

    asked.clear()
    keyed = tier.model_copy(update={"credential": "gw"})
    gateway = {"gw": CredentialConfig(name="Gateway", base_url="https://gw.corp/v1")}
    presets = {"corp": Preset(label="Corp", brain=keyed, worker=keyed, validator=keyed)}
    fake.config = shipped.model_copy(update={"presets": presets, "credentials": gateway})
    await Daemon._check_tls(fake)  # type: ignore[arg-type]
    assert asked == ["gw.corp"], asked
    # A malformed URL on any tier is skipped, never raised into Doctor (round 16).
    asked.clear()
    broken = tier.model_copy(update={"base_url": "https://bk.corp:70000/v1"})
    presets = {"corp": Preset(label="Corp", brain=broken, worker=tier, validator=tier)}
    fake.config = shipped.model_copy(update={"presets": presets})
    row = await Daemon._check_tls(fake)  # type: ignore[arg-type]
    assert asked == ["models.corp"] and row.status == "ok"


class _Servers:
    """Stands in for the MCP loader: records what was restarted."""

    def __init__(self, started: bool) -> None:
        self.started = started
        self.reloads: list[object] = []

    async def reload(self, config: object) -> list[object]:
        self.reloads.append(config)
        return []


async def test_a_network_change_on_reload_restarts_running_mcp_servers(
    tmp_path: Path,
) -> None:
    import asyncio

    import yaml

    from tstd.daemon import Daemon

    daemon = Daemon(data_dir=tmp_path)
    servers = _Servers(started=True)
    daemon._mcp = servers  # type: ignore[assignment]

    async def settle() -> None:
        await asyncio.gather(*[t for t in daemon._tasks if t.get_name() == "mcp-network"])

    data = yaml.safe_load(daemon.config_path.read_text(encoding="utf-8"))
    daemon._reload_user_config()
    await settle()
    assert servers.reloads == [], "nothing changed"
    data["network"] = {"proxy": "http://proxy.corp:8080"}
    daemon.config_path.write_text(yaml.safe_dump(data), encoding="utf-8")
    daemon._reload_user_config()
    await settle()
    assert servers.reloads == [daemon.config.mcp]
    assert os.environ["HTTPS_PROXY"] == "http://proxy.corp:8080"
    # A caller that reloads MCP itself (an MCP save) is not doubled.
    data["network"] = {"proxy": "http://other.corp:8080"}
    daemon.config_path.write_text(yaml.safe_dump(data), encoding="utf-8")
    daemon._reload_user_config(reconnect_mcp=False)
    await settle()
    assert len(servers.reloads) == 1


async def test_servers_never_started_are_not_started_by_a_network_change(
    tmp_path: Path,
) -> None:
    import yaml

    from tstd.daemon import Daemon

    daemon = Daemon(data_dir=tmp_path)
    servers = _Servers(started=False)
    daemon._mcp = servers  # type: ignore[assignment]
    data = yaml.safe_load(daemon.config_path.read_text(encoding="utf-8"))
    data["network"] = {"proxy": "http://proxy.corp:8080"}
    daemon.config_path.write_text(yaml.safe_dump(data), encoding="utf-8")
    daemon._reload_user_config()
    assert servers.reloads == []
    assert not [t for t in daemon._tasks if t.get_name() == "mcp-network"]


async def test_servers_still_starting_count_as_started() -> None:
    """A network change while the first servers connect restarts them (round 3)."""
    import asyncio
    import contextlib

    from tstd.config import McpConfig
    from tstd.mcp.loader import McpSupervisor

    loader = McpSupervisor(McpConfig())
    gate = asyncio.Event()

    async def slow_connect_all() -> None:
        await gate.wait()

    loader._connect_all = slow_connect_all  # type: ignore[method-assign]
    assert not loader.started
    first = asyncio.create_task(loader.ensure_loaded())
    await asyncio.sleep(0)
    assert loader.started, "still connecting: a reload must follow"
    gate.set()
    await first
    assert loader.started
    await loader.aclose()
    assert not loader.started
    # A start that is cancelled started nothing (round 4), and cancelling
    # one of two callers leaves the other counted (round 5).
    gate.clear()
    second = asyncio.create_task(loader.ensure_loaded())
    third = asyncio.create_task(loader.ensure_loaded())
    await asyncio.sleep(0)
    assert loader.started
    second.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await second
    assert loader.started, "the other caller is still connecting"
    third.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await third
    assert not loader.started


def test_home_is_expanded_the_same_way_as_the_updater() -> None:
    assert network_trust.expand_home("~/corp/root.pem") == str(Path.home() / "corp/root.pem")
    assert network_trust.expand_home("~name/root.pem") == "~name/root.pem"
    assert network_trust.expand_home("/etc/corp/root.pem") == "/etc/corp/root.pem"


def test_a_cidr_only_in_one_spelling_does_not_stop_every_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """httpx reads no_proxy; a CIDR it cannot use stays in NO_PROXY only (round 9)."""
    monkeypatch.setenv("NO_PROXY", "fd00::/8,intranet.corp")
    monkeypatch.setenv("no_proxy", "a.example")
    network_trust.apply(None, "http://proxy.corp:8080")
    assert "fd00::/8" not in os.environ["no_proxy"].split(",")
    assert "intranet.corp" in os.environ["no_proxy"].split(",")
    assert "fd00::/8" in os.environ["NO_PROXY"].split(","), "the person's own entry stays"
    httpx.AsyncClient()


def test_a_ca_file_removed_while_running_is_dropped(tmp_path: Path) -> None:
    ca = _ca(tmp_path)
    network_trust.apply(ca, None)
    assert _bundles(os.environ["SSL_CERT_FILE"], ca)
    Path(ca).unlink()
    network_trust.recheck()
    assert "SSL_CERT_FILE" not in os.environ
    assert "was not found" in network_trust.problems()[0]
    assert "changed while TST Desk was running" in network_trust.problems()[0]
    network_trust.recheck()  # again, as Doctor and every client build do (round 14)
    assert network_trust.problems() == [network_trust.problems()[0]]
    assert "changed while TST Desk was running" in network_trust.problems()[0]
    httpx.AsyncClient()


def test_a_ca_file_rewritten_empty_while_running_is_dropped(tmp_path: Path) -> None:
    ca = _ca(tmp_path)
    network_trust.apply(ca, None)
    Path(ca).write_text("", encoding="utf-8")
    network_trust.recheck()
    assert "SSL_CERT_FILE" not in os.environ
    assert "not a PEM certificate bundle" in network_trust.problems()[0]
    httpx.AsyncClient()
    # Good again: used again, and Doctor no longer names it (round 11).
    import certifi

    Path(ca).write_text(Path(certifi.where()).read_text(encoding="utf-8"), encoding="utf-8")
    network_trust.recheck()
    assert _bundles(os.environ["SSL_CERT_FILE"], ca)
    assert network_trust.problems() == []


def test_a_ca_file_that_appears_later_is_used_and_doctor_stops_naming_it(
    tmp_path: Path,
) -> None:
    """Round 12: no stale note, and only the latest one."""
    import certifi

    later = tmp_path / "later.pem"
    network_trust.apply(str(later), None)
    assert "was not found" in network_trust.problems()[0]
    network_trust.recheck()
    assert "changed while" not in network_trust.problems()[0], "missing since start (round 13)"
    later.write_text("not a certificate", encoding="utf-8")
    network_trust.recheck()
    assert len(network_trust.problems()) == 1
    later.write_text(Path(certifi.where()).read_text(encoding="utf-8"), encoding="utf-8")
    network_trust.recheck()
    assert _bundles(os.environ["SSL_CERT_FILE"], str(later))
    assert network_trust.problems() == []


def test_a_recheck_that_loses_the_race_to_a_reload_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ca = _ca(tmp_path)
    network_trust.apply(ca, None)
    real = network_trust.usable_ca_file

    def reload_meanwhile(path: str) -> tuple[str | None, str]:
        network_trust.apply(None, None)  # the person removed ca_file
        return real(path)

    def same_path_reload(path: str) -> tuple[str | None, str]:
        # The same path is applied again while this recheck parses, and the
        # recheck's own (older) result says the file is bad.
        monkeypatch.setattr(network_trust, "usable_ca_file", real)
        network_trust.apply(ca, None)
        return None, "stale"

    monkeypatch.setattr(network_trust, "usable_ca_file", reload_meanwhile)
    network_trust.recheck()
    assert "SSL_CERT_FILE" not in os.environ, "the newer settings stand"
    assert network_trust.problems() == []
    monkeypatch.setattr(network_trust, "usable_ca_file", real)
    network_trust.apply(ca, None)
    monkeypatch.setattr(network_trust, "usable_ca_file", same_path_reload)
    network_trust.recheck()
    assert _bundles(os.environ.get("SSL_CERT_FILE", ""), ca), "the reload's own state stands"
    assert network_trust.problems() == []


def test_a_ca_file_adds_to_the_system_roots_it_does_not_replace_them(tmp_path: Path) -> None:
    """Round 17: SSL_CERT_FILE replaces an OpenSSL client's roots, so the file
    alone left one CA where the system has many."""
    ca = _ca(tmp_path)
    network_trust.apply(ca, None)
    passed = os.environ["SSL_CERT_FILE"]
    assert passed != ca and _bundles(passed, ca)
    text = Path(passed).read_text(encoding="utf-8")
    assert network_trust._system_roots().decode("utf-8", "replace").strip() in text, "all kept"
    assert text.count("BEGIN CERTIFICATE") > 1
    # A second CA file gets its own bundle, so two daemons never share one.
    other = _ca(tmp_path / "other")
    assert network_trust.with_system_roots(other) != passed


def test_a_ca_file_with_text_in_another_encoding_still_starts(tmp_path: Path) -> None:
    """Round 18: a Latin-1 line outside the PEM block crashed apply()."""
    ca = Path(_ca(tmp_path))
    ca.write_bytes(b"Subject: Soci\xe9t\xe9 Example\n" + ca.read_bytes())
    network_trust.apply(str(ca), None)
    passed = Path(os.environ["SSL_CERT_FILE"]).read_bytes()
    assert ca.read_bytes() in passed and passed.count(b"BEGIN CERTIFICATE") > 1


def test_writers_of_one_bundle_never_fall_back(tmp_path: Path) -> None:
    """Round 18: a shared partial-file name made overlapping writes lose roots."""
    import threading

    ca = _ca(tmp_path)
    results: list[str] = []

    def write() -> None:
        for _ in range(50):
            results.append(network_trust.with_system_roots(ca))

    threads = [threading.Thread(target=write) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert ca not in results, "no writer fell back to the file alone"
    assert len(set(results)) == 1
    leftovers = [p for p in network_trust.bundle_dir().iterdir() if p.suffix == ".partial"]
    assert leftovers == []


def test_windows_never_reads_a_unix_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """Round 18: C:\\etc can be made by any local user."""
    import certifi

    monkeypatch.setattr(network_trust.sys, "platform", "win32")
    monkeypatch.setattr(network_trust.os.path, "isfile", lambda p: True)
    assert network_trust._system_roots() == Path(certifi.where()).read_bytes()
