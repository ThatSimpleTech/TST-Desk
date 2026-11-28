"""ERR2A-01: a provider failure's code comes from its HTTP status, never 'unrecognised'."""

from __future__ import annotations

import httpx
import pytest

from tstd.provider import ProviderClient, ProviderError


def _parse(status: int, error: dict[str, str] | None = None) -> ProviderError:
    client = ProviderClient("http://127.0.0.1:9/v1", None)
    request = httpx.Request("POST", "http://127.0.0.1:9/v1/chat/completions")
    response = httpx.Response(status, json={"error": error or {}}, request=request)
    return client._parse_error(response)


@pytest.mark.parametrize(
    ("status", "error", "code", "retryable"),
    [
        (429, {"code": "rate_limit_exceeded", "message": "Slow down"}, "rate_limited", True),
        (
            429,
            {"code": "insufficient_quota", "type": "insufficient_quota"},
            "quota_exhausted",
            False,
        ),
        (429, {"message": "Your credit balance is too low"}, "quota_exhausted", False),
        (404, {"code": "model_not_found", "message": "No such model"}, "not_found", False),
        (400, {"code": "unsupported_parameter", "message": "No temperature"}, "bad_request", False),
        (529, {"type": "overloaded_error", "message": "Overloaded"}, "overloaded", True),
        (418, {"code": "teapot"}, "request_refused", False),
        (599, {"code": "weird"}, "provider_unavailable", False),
    ],
)
def test_status_names_the_code(
    status: int, error: dict[str, str], code: str, retryable: bool
) -> None:
    parsed = _parse(status, error)
    assert parsed.code == code
    assert parsed.retryable is retryable


def test_the_providers_own_code_is_kept_as_a_detail() -> None:
    parsed = _parse(429, {"code": "rate_limit_exceeded", "message": "Slow down"})
    assert parsed.provider_code == "rate_limit_exceeded"
    assert "Slow down" in parsed.message
