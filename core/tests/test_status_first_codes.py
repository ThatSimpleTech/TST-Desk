"""ERR2A-01: a provider failure's code comes from its HTTP status, never 'unrecognised'.

An account with nothing left is the one reading of the body that changes the
code: providers send it as a 402, and also as a 400, a 403 or a 429.
"""

from __future__ import annotations

import json
import time
from typing import Any

import httpx
import pytest

from tstd.credit import names_quota, spent_code
from tstd.provider import ProviderClient, ProviderError
from tstd.wires import error_event

#: The sentence of the refusals that ended turns with a backup standing by.
TOO_LOW = "Balance too low for this request. Top up to continue."


def _parse(status: int, error: dict[str, str] | None = None) -> ProviderError:
    return _parse_body(status, {"error": error or {}})


def _parse_body(status: int, body: Any) -> ProviderError:
    client = ProviderClient("http://127.0.0.1:9/v1", None)
    request = httpx.Request("POST", "http://127.0.0.1:9/v1/chat/completions")
    return client._parse_error(httpx.Response(status, json=body, request=request))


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


# ── an account with nothing left ─────────────────────────────────────────


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (402, "insufficient_credits"),
        (400, "insufficient_credits"),
        (403, "insufficient_credits"),
        (429, "quota_exhausted"),
    ],
)
def test_the_recorded_sentence_is_an_empty_account_under_any_status(status: int, code: str) -> None:
    parsed = _parse(status, {"message": TOO_LOW})
    assert (parsed.code, parsed.retryable) == (code, False)
    # The card says it in the provider's own words.
    assert parsed.message == TOO_LOW


@pytest.mark.parametrize("status", [400, 403])
@pytest.mark.parametrize(
    ("error", "code"),
    [
        # By its sentence.
        ({"message": "Insufficient Balance"}, "insufficient_credits"),
        ({"message": "Sorry, your account balance is insufficient"}, "insufficient_credits"),
        (
            {
                "type": "invalid_request_error",
                "message": "Your credit balance is too low to access the API. Please go to "
                "Plans & Billing to upgrade or purchase credits.",
            },
            "insufficient_credits",
        ),
        ({"message": "This request requires more credits, or fewer max_tokens."}, None),
        ({"message": "Your team has used all available credits."}, None),
        ({"message": "You have run out of credits."}, None),
        ({"message": "Your prepayment credits are depleted."}, None),
        ({"message": "Your team doesn't have any credits yet."}, None),
        ({"message": "The request failed because your account has an overdue balance."}, None),
        ({"message": "\u4f59\u989d\u4e0d\u8db3"}, None),
        ({"message": "You exceeded your current quota."}, "quota_exhausted"),
        ({"message": "Out of call volume quota. It is replenished in 5 days."}, "quota_exhausted"),
        ({"message": "Monthly quota has been exceeded"}, "quota_exhausted"),
        ({"message": "You have reached your quota limit"}, "quota_exhausted"),
        ({"message": "There are no credits left on this account"}, None),
        # By its code or type, with a sentence that says nothing of the kind.
        ({"code": "insufficient_credits", "message": "Refused."}, None),
        ({"code": "InsufficientBalance", "message": "Refused."}, None),
        ({"code": "Arrearage", "message": "Make sure your account is in good standing."}, None),
        ({"type": "insufficient_quota", "message": "Refused."}, "quota_exhausted"),
        ({"type": "exceeded_current_quota_error", "message": "Refused."}, "quota_exhausted"),
        ({"code": "billing_hard_limit_reached", "message": "Refused."}, "quota_exhausted"),
    ],
    ids=lambda value: next(iter(reversed(value.values()))) if isinstance(value, dict) else "",
)
def test_a_400_or_403_that_says_the_account_is_empty(
    status: int, error: dict[str, str], code: str | None
) -> None:
    parsed = _parse(status, error)
    assert (parsed.code, parsed.retryable) == (code or "insufficient_credits", False)


def _codes(status: int, sentences: str) -> dict[str, tuple[str, bool]]:
    """The code of each sentence, and whether the call is sent again."""
    said = [_parse(status, {"message": line}) for line in sentences.strip().splitlines()]
    return dict(
        zip(sentences.strip().splitlines(), [(e.code, e.retryable) for e in said], strict=True)
    )


#: This account is empty, said in the ways a balance can be.
NO_MONEY = """
Balance too low for this request. Top up to continue.
You have exhausted your credits.
You have depleted your credits.
Your account has a negative balance.
Your account has zero balance.
You have 0 credits remaining.
Your remaining balance is $0.00.
Balance: $0.00. Please top up.
Low credit balance.
Credits for this project are exhausted.
The balance of your account is too low.
The account has consumed its credits.
This request exceeds your account's balance.
This request exceeds your account\u2019s balance.
The balance of your account is $0.00.
Your balance isn't enough for this request.
You dont have any credits.
Your account balance is below the minimum required.
Your credits have expired.
Your organization has no remaining credits.
You have no credits.
No available credits.
Payment required: insufficient USD balance.
An error occurred when calling the model due to insufficient credits.
This request requires more credits, or fewer max_tokens.
You need more credits to make this request.
Current balance: -0.42 USD. Please recharge.
Your account currently has a balance of $0.00.
Your account balance (0.00) does not cover this request.
Your workspace has used its entire monthly credit allowance.
You have reached the end of your free credits.
Project credit balance has fallen below zero.
There isn't enough credit in your account to complete this request.
User is locked. Reason: Exhausted balance. Top up your balance at https://example.com/billing.
Your team has either used all available credits or reached its monthly spending limit.
You lack sufficient balance to make this request. Please purchase more credits.
You lack sufficient credits for this model.
This account lacks sufficient funds.
Your balance (0.01 USD) is lower than the cost of this request (0.04 USD).
Requests are refused until your credit balance is positive again.
After the last request your credit balance dropped below zero.
An account with no credits cannot call this model.
This request needs more credits than are left on the account.
The upstream said: "Insufficient balance".
Provider returned error: 'You have no credits left'. Please try another provider.
Upstream refused the call: {"error": {"message": "Your credit balance is too low"}}
invalid_request_error: "Your credit balance is too low to access the API."
"""

NO_QUOTA = """
You have exhausted your monthly quota.
You have hit your quota.
Your quota for this month has been used up.
The quota for this month is used up.
Quota exceeded for quota metric 'Generate requests' and limit 'per day'.
user quota is not enough, remain quota: 0.01, need quota: 0.05
token remain quota: 0
Your free quota has been used. Switch to pay-as-you-go to go on.
Users in your organization have used the whole monthly quota.
You have exhausted your monthly quota. Free accounts get 5 requests a minute.
You have exhausted your quota. Try again in 86400 seconds.
The upstream said: "You have exhausted your monthly quota."
"""


@pytest.mark.parametrize("status", [400, 403, 429])
@pytest.mark.parametrize(
    ("sentences", "code"),
    [(NO_MONEY, "insufficient_credits"), (NO_QUOTA, "quota_exhausted")],
    ids=["balance-or-credit", "quota"],
)
def test_a_sentence_that_says_this_account_is_empty(status: int, sentences: str, code: str) -> None:
    got = _codes(status, sentences)
    # A 429 has the one code for both, as it always had.
    want = ("quota_exhausted" if status == 429 else code, False)
    assert {line: read for line, read in got.items() if read != want} == {}


#: Balance, credit or quota in a sentence about something else: advice, the
#: accounts of others, a permission, a tool, a field.
SOMETHING_ELSE = """
Too many requests. Accounts with no credits get 5 a minute.
Too many concurrent requests. If you need more credits, contact sales.
Rate limit exceeded: free-models-per-day. Add 10 credits to unlock 1000 free model requests per day
Rate limit reached. Upgrade: accounts with a balance of $5 get more.
Your limit is reached. Free accounts have no credit and wait 20 seconds.
Rate limit reached. You need more credits for a higher limit.
Rate limit reached. Need more quota? Upgrade at https://example.com/settings/billing.
Your load balance is insufficient.
Insufficient permissions: no credits scope.
No credit scope on this key.
You do not have enough permissions for the credits API.
No quota is configured for this model in your region.
No quota information is available for this model.
There is no balance tool in this request.
No funds_transfer tool was declared.
Unknown field: credits exceeded maximum length of 20.
Invalid value for 'credit': exceeded maximum length.
This model needs more credit_card fields.
The field balance is empty.
Balance must not be negative.
Your credits are not exhausted.
This request used 0 credits.
Your balance is $0.50.
This key has reached its credit limit.
Rate limited. Unused credits remain available after the limit resets.
Too many requests in one minute. Your credit balance is not affected.
Too fast. Higher limits are available with a paid credit balance.
Billing scope required: your token lacks the credits:read scope.
This key does not have permission to read the credit balance.
Function check_quota returned an invalid schema.
The parameter quota_project is empty.
Your request needs more credits than the limit set on this key.
This request needs more credits than your key's limit.
Rate limited. Try again after your quota resets.
"""

#: A statement about credit inside quotes, in a complaint about a value, a
#: name, a prompt, the content of a message or arguments.
ONLY_QUOTED = """
Invalid value: 'credits_low'. Supported values are: 'low', 'medium' and 'high'.
Tool names may not contain spaces: 'low balance'.
messages.4.content: the text 'You have no credits left' is not allowed here.
messages.4.content: the text \u201cYou have no credits left\u201d is not allowed here.
messages.4.content: the text 'It's empty: you have no credits left' is not allowed here.
Invalid prompt: your prompt says "the customer has insufficient funds" which our filter blocks.
Invalid prompt: your prompt says "you have exhausted your quota" which our filter blocks.
Failed to parse tool call arguments as JSON: {"message": "Insufficient balance"}
{"detail": "Invalid value: 'credits_low'"}
"""

#: A quota that is back within a minute or so is a rate limit.
CLEARS_SOON = (
    "Quota exceeded for quota metric 'Generate requests' and limit "
    "'Generate requests per minute' of service 'x'."
    """
Too many requests. Your quota resets in 12 seconds.
You have hit the per-minute limit. This does not use up your quota.
Requests per minute exceeded: 60. Quota: 60 per minute.
You exceeded your current quota, please check your plan. Please retry in 36.2s.
You have exhausted your quota. Try again in 2 min.
Quota exceeded for online_prediction_requests_per_minute_per_base_model.
"""
)


@pytest.mark.parametrize(
    ("status", "want"),
    [(400, ("bad_request", False)), (403, ("forbidden", False)), (429, ("rate_limited", True))],
)
@pytest.mark.parametrize(
    "sentences",
    [SOMETHING_ELSE, ONLY_QUOTED, CLEARS_SOON],
    ids=["something-else", "only-quoted", "clears-soon"],
)
def test_a_sentence_that_only_names_credit_keeps_its_code(
    status: int, want: tuple[str, bool], sentences: str
) -> None:
    got = _codes(status, sentences)
    assert {line: read for line, read in got.items() if read != want} == {}


def test_a_body_without_an_error_object_is_read_too() -> None:
    body = {"code": 30001, "message": "Sorry, your account balance is insufficient", "data": None}
    assert _parse_body(403, body).code == "insufficient_credits"


@pytest.mark.parametrize(
    ("status", "body", "code"),
    [
        (400, {"code": "Arrearage", "message": "Access denied."}, "insufficient_credits"),
        (403, {"code": "insufficient_credits", "message": "Refused."}, "insufficient_credits"),
        (403, {"type": "insufficient_quota", "message": "Refused."}, "quota_exhausted"),
        (403, {"detail": {"code": "insufficient_credits", "msg": "no"}}, "insufficient_credits"),
        (403, {"detail": {"type": "insufficient_quota"}}, "quota_exhausted"),
        (429, {"detail": {"code": "insufficient_credits"}}, "quota_exhausted"),
        (403, {"error": "Refused", "code": "insufficient_credits"}, "insufficient_credits"),
        # Only a code that says so, and never the request's own field.
        (403, {"code": "not_allowed", "message": "Refused."}, "forbidden"),
        (400, {"detail": [{"type": "missing", "loc": ["body", "credits"]}]}, "bad_request"),
        (429, {"code": "slow_down", "message": "Refused."}, "rate_limited"),
    ],
)
def test_a_code_outside_an_error_object_is_read_too(
    status: int, body: dict[str, Any], code: str
) -> None:
    assert _parse_body(status, body).code == code


@pytest.mark.parametrize(
    ("status", "message", "code"),
    [
        (403, "You do not have access to this model.", "forbidden"),
        (403, "Insufficient permissions to view the credit balance.", "forbidden"),
        (403, "This API requires a quota project, which is not set.", "forbidden"),
        (403, "Billing is not enabled for this project.", "forbidden"),
        (403, "No credit card is on file.", "forbidden"),
        (403, "There is no quota project for this key.", "forbidden"),
        (403, "The credentials are insufficient.", "forbidden"),
        (400, "Unsupported parameter: temperature", "bad_request"),
        (400, "The credit_balance parameter is not supported.", "bad_request"),
        (400, "max_tokens is too low for this request.", "bad_request"),
        (400, "Tool get_credit_balance: the schema is insufficient.", "bad_request"),
        (404, "No model named out-of-credits.", "not_found"),
        (429, "Slow down", "rate_limited"),
        (500, "Insufficient Balance", "server_error"),
    ],
)
def test_a_refusal_that_says_something_else_keeps_its_code(
    status: int, message: str, code: str
) -> None:
    assert _parse(status, {"message": message}).code == code


def test_the_chats_own_text_in_a_refusal_is_not_read() -> None:
    """A gateway quotes the part of the request that did not pass its check."""
    quoted = json.dumps({"message": "Field required", "input": "balance too low, says the bank"})
    assert _parse(400, {"message": f"Invalid request: {quoted}"}).code == "bad_request"


def test_a_window_refusal_is_still_one() -> None:
    parsed = _parse(
        400,
        {
            "code": "context_length_exceeded",
            "message": "maximum context length is 100 tokens; the token quota is exceeded",
        },
    )
    assert parsed.code == "context_overflow"


@pytest.mark.parametrize(
    "error",
    [
        {"code": "insufficient_credits", "message": "Refused."},
        {"message": TOO_LOW},
        {"code": 402, "message": TOO_LOW},
    ],
    ids=["code", "sentence", "number"],
)
def test_an_error_inside_a_200_that_says_so_is_a_402(error: dict[str, Any]) -> None:
    """With no status to go by it was a 502, and asked for again."""
    assert ProviderClient._error_envelope_status({"error": error}) == 402
    assert error_event(error)[1] == 402


def test_a_minutes_quota_inside_a_200_is_a_rate_limit() -> None:
    """With no status to go by it was an empty account, and not asked for again."""
    error = {"message": "Quota exceeded: 60 requests per minute."}
    assert ProviderClient._error_envelope_status({"error": error}) == 429
    assert error_event(error)[1] == 429
    parsed = _parse(429, error)
    assert (parsed.code, parsed.retryable) == ("rate_limited", True)


@pytest.mark.parametrize(
    "piece",
    [
        "insufficient account ",
        "exceeded a ",
        "balance is ",
        "your account ",
        "no_credits",
        "a_",
        "(",
        "www.",
        "if ",
        "until ",
        "after your ",
        "key ",
        "users in ",
        "an account with no credits ",
        "more credits than ",
        " 'a",
        ' "',
        "\\'",
        "invalid value 'a' ",
        "1 ",
        "per ",
        "quota 12 ",
    ],
)
def test_a_very_long_text_is_read_in_no_time(piece: str) -> None:
    """A server's text can be any length, and the engine waits for this."""
    text = piece * (50_000 // len(piece))
    start = time.process_time()
    spent_code(400, "", "", text)
    names_quota("", "", text)
    assert time.process_time() - start < 2
