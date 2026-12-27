"""An account with no credit left moves the turn to the tier's next backup.

It used to end the turn although a backup stood by: ``fallbacks`` moved a turn
only for a failure worth asking for again, and an empty account is not one.
The endpoints are those of ``test_backup_endpoints.py``: hosts on one mock
transport, reached through the real ``ProviderClient``.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.test_backup_endpoints import (
    BACKUP,
    BACKUP_TIER,
    PRIMARY,
    SECOND,
    SECOND_TIER,
    Script,
    _answer,
    _config,
    _Endpoints,
    _one_turn,
    _refused,
    _Run,
    _status,
    _tool_call,
)
from tests.test_dispatch import make_registry_and_dispatcher
from tests.test_turn_stream_errors import _DONE, _event, _litellm_error, _text
from tstd.cli import RETRACT_NOTICE, SPENT_NOTICE, fallback_notice, retract_notice
from tstd.fallback import BackupChain, backup_wanted, server_down
from tstd.protocol import (
    AssistantDelta,
    AssistantRetract,
    ContextUsage,
    ModelFallback,
    ProviderRetry,
    TierState,
)
from tstd.reply_retry import StreamResult

#: The sentence of the refusals that ended turns with a backup standing by.
TOO_LOW = "Balance too low for this request. Top up to continue."


def _empty(status: int = 402, **error: str) -> Script:
    """An account with nothing left, as one provider or another says it."""
    body = {"error": {"message": TOO_LOW, **error}}
    return lambda _: httpx.Response(status, json=body)


def _runs_dry(_: int) -> bytes:
    """The balance runs out in the middle of the reply."""
    return _text("Half an answer ") + _litellm_error(TOO_LOW, "402")


def _saved(_: int) -> bytes:
    return _answer("From the backup.")


# ── the backup answers ───────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("script", "reason"),
    [
        (_empty(402), "insufficient_credits"),
        (_empty(400), "insufficient_credits"),
        (_empty(403), "insufficient_credits"),
        (_empty(429), "quota_exhausted"),
        (_empty(429, message="Refused.", code="insufficient_quota"), "quota_exhausted"),
        (_empty(200), "insufficient_credits"),
        (lambda _: _litellm_error(TOO_LOW, "402"), "insufficient_credits"),
    ],
    ids=["402", "400", "403", "429", "429-code", "in-a-200", "in-band"],
)
async def test_an_empty_account_moves_the_turn_at_once(
    tmp_path: Path, script: Script, reason: str
) -> None:
    run, endpoints, turn = await _one_turn(
        tmp_path, {PRIMARY: script, BACKUP: _saved}, _config(BACKUP_TIER, retries=3)
    )

    assert not turn.failed
    assert run.shown() == "From the backup."
    # One refused request, and no wait before the backup is asked.
    assert endpoints.hits == [("primary.local", "own-model"), ("backup.local", "backup-model")]
    assert run.of(ProviderRetry) == []
    (moved,) = run.of(ModelFallback)
    assert (moved.tier, moved.reason, moved.fallback) == ("brain", reason, 1)
    assert (moved.from_model, moved.from_host) == ("own-model", "primary.local")
    assert (moved.to_model, moved.to_host) == ("backup-model", "backup.local")
    # The line stands above what the backup writes.
    events = run.session.event_log.all_events
    first = next(i for i, e in enumerate(events) if isinstance(e, AssistantDelta))
    assert events.index(moved) < first


@pytest.mark.parametrize("status", [400, 403, 429])
@pytest.mark.parametrize(
    "body",
    [
        {"error": {"message": "Your remaining balance is $0.00."}},
        {"error": {"message": "Credits for this project are exhausted."}},
        {"error": {"message": "Requests are refused until your credit balance is positive again."}},
        {"code": "insufficient_credits", "message": "Refused."},
        {"detail": {"code": "insufficient_credits"}},
    ],
    ids=["amount", "this-project", "until-positive", "top-level-code", "code-in-detail"],
)
async def test_an_empty_account_is_known_however_it_is_said(
    tmp_path: Path, status: int, body: dict[str, object]
) -> None:
    run, endpoints, turn = await _one_turn(
        tmp_path,
        {PRIMARY: lambda _: httpx.Response(status, json=body), BACKUP: _saved},
        _config(BACKUP_TIER, retries=3),
    )

    assert not turn.failed
    assert (endpoints.count(PRIMARY), endpoints.count(BACKUP)) == (1, 1)
    (moved,) = run.of(ModelFallback)
    assert moved.reason == ("quota_exhausted" if status == 429 else "insufficient_credits")


@pytest.mark.parametrize(
    "message",
    [
        "Too many requests. Accounts with no credits get 5 a minute.",
        "Quota exceeded for quota metric 'Generate requests' and limit "
        "'Generate requests per minute' of service 'x'.",
    ],
    ids=["advice", "minute-quota"],
)
@pytest.mark.parametrize("backups", [(), (BACKUP_TIER,)], ids=["no-backup", "backup"])
async def test_a_rate_limit_that_mentions_credits_is_waited_out(
    tmp_path: Path, backups: tuple[Any, ...], message: str
) -> None:
    """Advice about credits, or a minute's quota, is not an empty account."""
    busy = _empty(429, message=message)
    run, endpoints, turn = await _one_turn(
        tmp_path,
        {PRIMARY: lambda n: busy(n) if n < 3 else _answer("Mine."), BACKUP: _saved},
        _config(*backups, retries=3),
    )

    assert not turn.failed
    assert run.shown() == "Mine."
    assert (endpoints.count(PRIMARY), endpoints.count(BACKUP)) == (3, 0)
    assert run.of(ModelFallback) == []


async def test_a_reply_the_balance_cut_off_is_withdrawn_first(tmp_path: Path) -> None:
    run, endpoints, turn = await _one_turn(
        tmp_path, {PRIMARY: _runs_dry, BACKUP: _saved}, _config(BACKUP_TIER, retries=3)
    )

    assert not turn.failed
    assert run.shown() == "From the backup."
    # Not asked again first, as a reply the server cut off is.
    assert (endpoints.count(PRIMARY), endpoints.count(BACKUP)) == (1, 1)
    (gone,) = run.of(AssistantRetract)
    (moved,) = run.of(ModelFallback)
    assert gone.reason == moved.reason == "insufficient_credits"
    events = run.session.event_log.all_events
    assert events.index(gone) < events.index(moved)
    # Neither did the half reply enter the conversation.
    assert [str(m.content) for m in run.session.conversation if m.role == "assistant"] == [
        "From the backup."
    ]


async def test_a_backup_out_of_credit_gives_way_to_the_next(tmp_path: Path) -> None:
    run, endpoints, turn = await _one_turn(
        tmp_path,
        {PRIMARY: _status(503), BACKUP: _empty(), SECOND: lambda _: _answer("From the second.")},
        _config(BACKUP_TIER, SECOND_TIER, retries=1),
    )

    assert not turn.failed
    assert run.shown() == "From the second."
    # The down server had its tries; the empty account had one.
    assert [endpoints.count(url) for url in (PRIMARY, BACKUP, SECOND)] == [2, 1, 1]
    assert [(m.from_model, m.to_model, m.reason) for m in run.of(ModelFallback)] == [
        ("own-model", "backup-model", "service_unavailable"),
        ("backup-model", "second-model", "insufficient_credits"),
    ]


async def test_an_account_that_runs_dry_at_work_moves_the_turn_from_there(tmp_path: Path) -> None:
    """The tool that ran is not run again; the backup goes on after it."""
    registry, dispatcher = make_registry_and_dispatcher()
    own = iter([_tool_call("hi")])
    said: list[list[str]] = []

    class _Seen(_Endpoints):
        def handler(self, request: httpx.Request) -> httpx.Response:
            said.append([m["role"] for m in json.loads(request.content)["messages"]])
            return super().handler(request)

    endpoints = _Seen({PRIMARY: lambda n: next(own, _empty()(n)), BACKUP: _saved})
    run = _Run(
        tmp_path,
        endpoints,
        _config(BACKUP_TIER, retries=3),
        registry=registry,
        dispatcher=dispatcher,
    )
    try:
        turn = await run.send("fix it")
    finally:
        await run.close()

    assert not turn.failed
    assert run.shown() == "From the backup."
    assert (endpoints.count(PRIMARY), endpoints.count(BACKUP)) == (2, 1)
    # The backup got the very request the empty account refused.
    assert said[-1] == said[-2]
    assert said[-1][-1] == "tool"


# ── the rest of the turn, and the next one ───────────────────────────────


async def test_the_turn_stays_on_the_backup_and_the_next_asks_its_own_model_once(
    tmp_path: Path,
) -> None:
    registry, dispatcher = make_registry_and_dispatcher()
    replies = iter([_tool_call("hi"), _answer("Done."), _answer("Turn two."), _answer("Three.")])
    topped_up = [False]
    endpoints = _Endpoints(
        {
            PRIMARY: lambda n: _answer("Mine again.") if topped_up[0] else _empty()(n),
            BACKUP: lambda _: next(replies),
        }
    )
    run = _Run(
        tmp_path,
        endpoints,
        _config(BACKUP_TIER, retries=3),
        registry=registry,
        dispatcher=dispatcher,
    )
    try:
        assert not (await run.send("fix it")).failed
        # The call after the tool went straight to the backup.
        assert (endpoints.count(PRIMARY), endpoints.count(BACKUP)) == (1, 2)
        state = run.of(TierState)[-1]
        assert (state.fallbacks, state.model_slugs["brain"]) == ({"brain": 1}, "backup-model")

        assert not (await run.send("and again")).failed
        # One refused request for the turn, not one per call.
        assert (endpoints.count(PRIMARY), endpoints.count(BACKUP)) == (2, 3)

        topped_up[0] = True
        assert not (await run.send("once more")).failed
        assert (endpoints.count(PRIMARY), endpoints.count(BACKUP)) == (3, 3)
    finally:
        await run.close()

    assert len(run.of(ModelFallback)) == 2
    assert run.shown().endswith("Mine again.")


async def test_window_and_price_are_the_backups(tmp_path: Path) -> None:
    run, _, turn = await _one_turn(
        tmp_path,
        {PRIMARY: _empty(), BACKUP: lambda _: _answer("From the backup.", 4_000)},
        _config(BACKUP_TIER),
    )

    assert not turn.failed
    usage = run.of(ContextUsage)[-1]
    assert (usage.model, usage.context_window, usage.fallback) == ("backup-model", 32_768, 1)
    tracker = run.session.cost_tracker
    assert tracker is not None
    # The refused call cost nothing; the backup's has the backup's price.
    (call,) = tracker.calls
    assert call.model == "backup-model"
    assert call.cost == pytest.approx((4_000 * 3.0 + 10 * 15.0) / 1_000_000)


# ── no one is left to ask ────────────────────────────────────────────────


async def test_every_account_empty_ends_the_turn_with_the_card(tmp_path: Path) -> None:
    run, endpoints, turn = await _one_turn(
        tmp_path,
        {PRIMARY: _empty(), BACKUP: _empty(403)},
        _config(BACKUP_TIER, retries=3),
    )

    assert (turn.failed, turn.error_code) == (True, "insufficient_credits")
    assert (endpoints.count(PRIMARY), endpoints.count(BACKUP)) == (1, 1)
    assert len(run.of(ModelFallback)) == 1
    # The card is about the account asked last.
    assert turn.failure is not None
    assert (turn.failure.model, turn.failure.host) == ("backup-model", "backup.local")
    assert TOO_LOW.rstrip(".") in turn.failure.detail


@pytest.mark.parametrize(
    ("script", "code"),
    [
        (_empty(402), "insufficient_credits"),
        (_empty(400), "insufficient_credits"),
        (_empty(403), "insufficient_credits"),
        (_empty(429), "quota_exhausted"),
        (_runs_dry, "stream_interrupted"),
    ],
    ids=["402", "400", "403", "429", "partway"],
)
async def test_with_no_backup_the_turn_ends_with_its_card(
    tmp_path: Path, script: Script, code: str
) -> None:
    run, endpoints, turn = await _one_turn(tmp_path, {PRIMARY: script}, _config(retries=3))

    assert (turn.failed, turn.error_code) == (True, code)
    assert endpoints.count(PRIMARY) == 1
    assert run.of(ModelFallback) == run.of(AssistantRetract) == []


@pytest.mark.parametrize(
    ("status", "message", "code"),
    [
        (401, "Invalid API key.", "auth_failed"),
        (403, "You do not have access to this model.", "forbidden"),
        (403, "Insufficient permissions to view the credit balance.", "forbidden"),
        (404, "No such model.", "not_found"),
        (400, "Unsupported parameter: temperature", "bad_request"),
    ],
)
async def test_any_other_refusal_still_ends_the_turn(
    tmp_path: Path, status: int, message: str, code: str
) -> None:
    run, endpoints, turn = await _one_turn(
        tmp_path,
        {PRIMARY: _empty(status, message=message), BACKUP: _saved},
        _config(BACKUP_TIER, retries=3),
    )

    assert (turn.failed, turn.error_code) == (True, code)
    assert endpoints.count(BACKUP) == 0
    assert run.of(ModelFallback) == []


# ── a larger reply limit the balance does not cover ──────────────────────


def _thinks_to_cap(_: int = 0) -> bytes:
    """The whole output limit went on thinking."""
    delta = {"reasoning_content": "Let me see."}
    return (
        _event({"id": "c1", "choices": [{"index": 0, "delta": delta}]})
        + _text("", finish="length")
        + _DONE
    )


async def test_a_larger_reply_the_balance_does_not_cover_is_the_backups(tmp_path: Path) -> None:
    scripts: dict[str, Script] = {
        PRIMARY: lambda n: _thinks_to_cap() if n == 1 else _empty()(n),
        BACKUP: _saved,
    }
    run, endpoints, turn = await _one_turn(tmp_path, scripts, _config(BACKUP_TIER))

    assert not turn.failed
    assert (endpoints.count(PRIMARY), endpoints.count(BACKUP)) == (2, 1)
    assert [m.reason for m in run.of(ModelFallback)] == ["insufficient_credits"]


@pytest.mark.parametrize("backup", [None, _empty()], ids=["no-backup", "backup-spent"])
async def test_a_larger_reply_no_account_covers(
    tmp_path: Path, backup: Script | None, caplog: pytest.LogCaptureFixture
) -> None:
    """With no backup it is the reply limit's failure, as before."""
    scripts: dict[str, Script] = {PRIMARY: lambda n: _thinks_to_cap() if n == 1 else _empty()(n)}
    config = _config()
    if backup is not None:
        scripts[BACKUP] = backup
        config = _config(BACKUP_TIER)
    with caplog.at_level(logging.WARNING, logger="tstd.reply_retry"):
        run, _, turn = await _one_turn(tmp_path, scripts, config)

    assert turn.failed
    assert turn.error_code == ("output_cap_thinking" if backup is None else "insufficient_credits")
    assert len(run.of(ModelFallback)) == (0 if backup is None else 1)


async def test_a_raised_limit_is_asked_once_more_at_the_usual_one(tmp_path: Path) -> None:
    """The balance may cover the tier's own limit: the one request more on an empty account."""

    def own(n: int) -> bytes | httpx.Response:
        if n == 1:
            return _thinks_to_cap()
        # The second message starts at the limit that worked for the first.
        return _answer("Mine.") if n == 2 else httpx.Response(402, json={"error": {}})

    endpoints = _Endpoints({PRIMARY: own, BACKUP: _saved})
    run = _Run(tmp_path, endpoints, _config(BACKUP_TIER))
    try:
        await run.send("fix it")
        assert endpoints.count(PRIMARY) == 2
        turn = await run.send("and this")
    finally:
        await run.close()

    assert not turn.failed
    assert (endpoints.count(PRIMARY), endpoints.count(BACKUP)) == (4, 1)
    assert [m.reason for m in run.of(ModelFallback)] == ["insufficient_credits"]


# ── the line that says so ────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("reason", "why"),
    [
        ("insufficient_credits", "the account for own-model is out of credit"),
        ("quota_exhausted", "the account for own-model is out of quota or credit"),
    ],
)
def test_the_terminals_line_names_both_models_and_the_account(reason: str, why: str) -> None:
    moved = ModelFallback(
        session_id="s1",
        tier="brain",
        from_model="own-model",
        from_host="primary.local",
        to_model="backup-model",
        to_host="backup.local",
        fallback=1,
        reason=reason,
        seq=1,
    )
    assert fallback_notice(moved.model_dump()) == (
        f"({why}; asking backup 1, backup-model on backup.local)"
    )


def test_the_terminal_says_why_a_half_reply_starts_over() -> None:
    assert retract_notice({"reason": "insufficient_credits"}) == SPENT_NOTICE
    assert retract_notice({"reason": "stream_stalled"}) == RETRACT_NOTICE


def test_the_terminals_line_for_a_down_server_is_unchanged() -> None:
    event = {"tier": "brain", "reason": "connection_error", "to_model": "b", "fallback": 2}
    assert fallback_notice(event) == (
        "(brain endpoint failed: connection_error; asking backup 2, b)"
    )


# ── one account empty and another server down ─────────────────────────────


def _failed(code: str, *, retryable: bool = False, cause: str = "") -> StreamResult:
    return StreamResult(
        "", {}, True, "no", code, "", None, None, bool(cause), retryable, cause=cause
    )


def test_a_down_server_and_an_empty_account_are_told_apart() -> None:
    down = _failed("service_unavailable", retryable=True)
    spent = _failed("insufficient_credits")
    partway = _failed("stream_interrupted", cause="insufficient_credits")
    refused = _failed("auth_failed")
    failures = (down, spent, partway, refused)
    assert [backup_wanted(r) for r in failures] == [True, True, True, False]
    assert [server_down(r) for r in failures] == [True, False, False, False]


def test_the_chain_keeps_the_model_whose_server_was_down() -> None:
    """It may come back while the accounts of the others stay empty."""
    down = _failed("service_unavailable", retryable=True)
    spent = _failed("insufficient_credits")
    own = _config(BACKUP_TIER, SECOND_TIER).presets["test"].brain
    assert own is not None

    chain = BackupChain("brain", [own, BACKUP_TIER, SECOND_TIER])
    chain.advance(down)
    chain.advance(spent)
    assert chain.worth_waiting_for(spent) == (own, down)
    # A server that is down now is the one to wait for, and a refused key is
    # nothing to wait for at all.
    assert chain.worth_waiting_for(down) == (SECOND_TIER, down)
    refused = _failed("auth_failed")
    assert chain.worth_waiting_for(refused) == (SECOND_TIER, refused)

    empty = BackupChain("brain", [own, BACKUP_TIER])
    empty.advance(spent)
    assert empty.worth_waiting_for(spent) == (BACKUP_TIER, spent)


async def test_a_down_server_still_moves_as_before(tmp_path: Path) -> None:
    run, endpoints, turn = await _one_turn(
        tmp_path, {PRIMARY: _refused, BACKUP: _saved}, _config(BACKUP_TIER, retries=1)
    )
    assert not turn.failed
    assert (endpoints.count(PRIMARY), endpoints.count(BACKUP)) == (2, 1)
    assert [m.reason for m in run.of(ModelFallback)] == ["connection_error"]
