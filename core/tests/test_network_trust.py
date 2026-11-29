"""The OS certificate store, a CA file and a proxy (TD-5424, ENTERPRISE-01).

Behind a TLS-inspecting proxy the daemon reached nothing: it trusted only
certifi's bundle, and a GUI-launched app has no SSL_CERT_FILE or proxy in
its environment. Doctor said nothing.
"""

from __future__ import annotations

import os
import ssl
from collections.abc import Iterator

import httpx
import pytest

from tstd import network_trust
from tstd.config import ConfigError, McpServerConfig, NetworkConfig
from tstd.mcp.child_env import child_env


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in ("SSL_CERT_FILE", "HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"):
        monkeypatch.delenv(name, raising=False)
    network_trust._set_by_us.clear()
    yield
    network_trust.apply(None, None)


def test_the_os_store_is_trusted() -> None:
    import truststore

    assert network_trust.use_os_trust_store()
    assert ssl.SSLContext is truststore.SSLContext


def test_ca_file_and_proxy_are_applied_and_undone() -> None:
    network_trust.apply("/etc/corp/root.pem", "http://proxy.corp:8080")
    assert os.environ["SSL_CERT_FILE"] == "/etc/corp/root.pem"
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
