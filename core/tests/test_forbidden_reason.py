"""ERR2A-02: a 403 shows the provider's reason; a web page says a proxy answered."""

from __future__ import annotations

import httpx

from tstd.provider import ProviderClient, ProviderError

BASE = "http://gateway.example.test/v1"


def _parse(response: httpx.Response) -> ProviderError:
    return ProviderClient(BASE, None)._parse_error(response)


def _request() -> httpx.Request:
    return httpx.Request("POST", f"{BASE}/chat/completions")


def test_a_region_refusal_keeps_the_providers_words() -> None:
    body = {"error": {"message": "Country, region, or territory not supported"}}
    parsed = _parse(httpx.Response(403, json=body, request=_request()))
    assert parsed.code == "forbidden"
    assert parsed.message == "Country, region, or territory not supported"
    assert "API key" not in parsed.message


def test_a_block_page_says_something_else_answered() -> None:
    page = "<!DOCTYPE html><html><body><h1>Sorry, this website is not allowed</h1></body></html>"
    parsed = _parse(
        httpx.Response(403, text=page, headers={"content-type": "text/html"}, request=_request())
    )
    assert parsed.code == "forbidden"
    assert "<" not in parsed.message
    assert "gateway.example.test" in parsed.message
    assert "proxy, firewall or gateway" in parsed.message


def test_html_without_a_content_type_is_still_a_page() -> None:
    parsed = _parse(
        httpx.Response(502, text="<html><body>Bad gateway</body></html>", request=_request())
    )
    assert "<" not in parsed.message
    assert "answered instead of the provider" in parsed.message
