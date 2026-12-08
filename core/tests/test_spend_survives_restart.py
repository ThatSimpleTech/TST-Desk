"""A chat's spend, and a tripped budget, survive a restart (JOURNEY1-14).

Each loop start built an empty cost tracker, so quitting and reopening the
app gave every chat its full budget again, and "this session" in the title
bar quietly meant "since the app last started". The tracker now carries
what the audit store says the chat spent before.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest

from tests.test_cap_enforcement import (
    big_tool_call_sequence,
    make_echo_session,
    wait_for_state,
)
from tests.test_dispatch import make_config, start_loop
from tstd.audit import AuditStore
from tstd.audit_queries import session_spend
from tstd.boundary_config import BoundaryConfig, CapsSection
from tstd.cost import CallRecord, CostTracker, PriorSpend
from tstd.daemon import Daemon
from tstd.mock import MockProvider
from tstd.protocol import SessionState as SessionStateEvent
from tstd.router import TierRouter


def test_a_tracker_carries_what_the_chat_spent_before() -> None:
    tracker = CostTracker(make_config())
    tracker.carry(
        PriorSpend(
            by_tier={"brain": 0.08, "worker": 0.02},
            tokens=9000,
            today_cost=0.03,
            today_tokens=1200,
            classifier_cost=0.001,
        )
    )
    assert tracker.session_cost() == 0.1
    assert tracker.cost_by_tier() == {"brain": 0.08, "worker": 0.02}
    assert tracker.session_tokens() == 9000
    assert tracker.day_cost() == 0.03
    assert tracker.classifier_cost() == 0.001


def _call(
    store: AuditStore, sid: str, tier: str, cost: float, *, ts: float, cls: bool = False
) -> None:
    store.append_session(sid, "/w", 1.0)
    store.append_model_call(sid, None, tier, "m", 100, 0, 10, cost, is_classifier=cls, ts=ts)


def test_the_audit_store_gives_a_chats_spend_by_tier_and_today(tmp_path: Path) -> None:
    store = AuditStore(tmp_path / "audit.db")
    now = time.time()
    _call(store, "s1", "brain", 0.05, ts=now)
    _call(store, "s1", "worker", 0.01, ts=now - 3 * 86400)  # three days ago
    _call(store, "s1", "worker", 0.004, ts=now, cls=True)  # a classifier call
    _call(store, "s2", "brain", 9.0, ts=now)  # another chat
    prior = session_spend(store, "s1")
    store.close()
    assert prior.by_tier == {"brain": 0.05, "worker": 0.01}
    assert round(prior.total, 6) == 0.06
    assert round(prior.today_cost, 6) == 0.05  # the call three days ago is not today's
    assert round(prior.classifier_cost, 6) == 0.004
    assert prior.tokens == 220


async def test_a_chat_over_its_budget_stays_paused_after_a_restart(tmp_path: Path) -> None:
    session, dispatcher = make_echo_session(
        tmp_path, BoundaryConfig(caps=CapsSection(spend_usd=0.10))
    )

    async def spent_before() -> PriorSpend:
        return PriorSpend(by_tier={"brain": 0.1014})

    session.prior_spend_loader = spent_before
    mock = MockProvider(sequences=big_tool_call_sequence())
    runner = await start_loop(
        session, TierRouter(lead_turns=3), mock, make_config(), None, dispatcher
    )
    try:
        await session.add_user_message("one more")
        await wait_for_state(session, "paused")
        reasons = [
            e.reason or ""
            for e in session.event_log.all_events
            if isinstance(e, SessionStateEvent) and e.state == "paused"
        ]
        assert reasons and "spend cap exceeded: $0.1014" in reasons[0]
        assert mock.calls == [], "nothing was sent to the model"
    finally:
        await runner.cancel()


async def test_the_daemon_reads_a_chats_earlier_spend(tmp_path: Path) -> None:
    data = tmp_path / "data"
    daemon = Daemon(data_dir=data)
    try:
        from tstd.audit import audit_db_path

        store = AuditStore(audit_db_path(data))
        _call(store, "sid-x", "brain", 0.07, ts=time.time())
        store.close()
        prior = await daemon._prior_spend("sid-x")
        assert prior.by_tier == {"brain": 0.07}
    finally:
        await daemon._shutdown()


# ── Review of TD-5394 ─────────────────────────────────────────────────


def _record(tier: str, cost: float) -> CallRecord:
    return CallRecord(
        tier=tier,
        model="m",
        prompt_tokens=100,
        cached_prompt_tokens=0,
        completion_tokens=10,
        uncached_prompt_tokens=100,
        prompt_cost=cost,
        cached_cost=0.0,
        completion_cost=0.0,
        cost=cost,
    )


async def test_a_memory_only_audit_still_counts_this_runs_calls() -> None:
    # A loop that restarts within one run reads what this run spent, through
    # the writer's own store, buffered turn calls and classifier calls too.
    from tstd.audit_open import MEMORY
    from tstd.audit_writer import AuditWriter

    store = AuditStore(MEMORY)
    store.append_session("s1", "/w", 1.0)
    writer = AuditWriter(store)
    writer.start()
    try:
        writer.record_model_call("s1", _record("brain", 0.04), is_classifier=False)  # buffered
        writer.record_model_call("s1", _record("worker", 0.002), is_classifier=True)
        prior = await writer.read_spend("s1")
        assert prior.by_tier == {"brain": 0.04}
        assert round(prior.classifier_cost, 6) == 0.002
    finally:
        await writer.close()


async def test_a_spend_that_cannot_be_read_pauses_instead_of_starting_at_zero(
    tmp_path: Path,
) -> None:
    from tstd.loop import SPEND_UNKNOWN

    session, dispatcher = make_echo_session(
        tmp_path, BoundaryConfig(caps=CapsSection(spend_usd=0.10))
    )

    async def unreadable() -> PriorSpend:
        raise OSError("audit.db is locked")

    session.prior_spend_loader = unreadable
    mock = MockProvider(sequences=big_tool_call_sequence())
    runner = await start_loop(
        session, TierRouter(lead_turns=3), mock, make_config(), None, dispatcher
    )
    try:
        await session.add_user_message("hi")
        await wait_for_state(session, "paused")
        reasons = [
            e.reason
            for e in session.event_log.all_events
            if isinstance(e, SessionStateEvent) and e.state == "paused"
        ]
        assert reasons == [SPEND_UNKNOWN]
        assert mock.calls == []
        await session.resume()  # the person goes on without it
        for _ in range(250):
            if mock.calls:
                break
            await asyncio.sleep(0.02)
        assert mock.calls, "after Resume the turn runs"
    finally:
        await runner.cancel()


async def test_the_pause_names_the_unreadable_file_and_the_way_out(tmp_path: Path) -> None:
    """TD-5420, review round 5: the person can act from the chat, as the docs say."""
    from tstd.audit_spend import SpendUnreadable

    session, dispatcher = make_echo_session(
        tmp_path, BoundaryConfig(caps=CapsSection(spend_usd=0.10))
    )

    async def unreadable() -> PriorSpend:
        raise SpendUnreadable([("audit.db.damaged-20260101T000000Z", "file is not a database")])

    session.prior_spend_loader = unreadable
    mock = MockProvider(sequences=big_tool_call_sequence())
    runner = await start_loop(
        session, TierRouter(lead_turns=3), mock, make_config(), None, dispatcher
    )
    try:
        await session.add_user_message("hi")
        await wait_for_state(session, "paused")
        (reason,) = [
            e.reason
            for e in session.event_log.all_events
            if isinstance(e, SessionStateEvent) and e.state == "paused"
        ]
        assert reason is not None
        assert "audit.db.damaged-20260101T000000Z" in reason
        assert "Move that file out of the data folder" in reason
        assert "Resume to go on without the earlier spend" in reason
        assert mock.calls == []
        await session.resume()
        for _ in range(250):
            if mock.calls:
                break
            await asyncio.sleep(0.02)
        assert mock.calls, "after Resume the turn runs"
    finally:
        await runner.cancel()


def test_yesterdays_carried_spend_is_not_todays_after_midnight() -> None:
    from datetime import date, timedelta

    tracker = CostTracker(make_config())
    tracker.carry(
        PriorSpend(
            by_tier={"brain": 0.05},
            today_cost=0.05,
            today_tokens=500,
            day=date.today() - timedelta(days=1),
        )
    )
    assert tracker.session_cost() == 0.05
    assert tracker.day_cost() == 0.0 and tracker.day_tokens() == 0


async def test_reading_spend_never_creates_the_audit_log(tmp_path: Path) -> None:
    # A chat started before the daemon runs (no audit writer yet) read its
    # spend by creating audit.db; a shutdown mid-migration left a log the
    # next start set aside as damaged.
    import json

    from tstd.audit import audit_db_path
    from tstd.audit_open import open_audit_store

    data = tmp_path / "data"
    work = tmp_path / "ws"
    work.mkdir()
    daemon = Daemon(data_dir=data)
    try:
        raw = await daemon._start_session(str(work))
        assert raw is not None and json.loads(raw)["session_id"]
        assert await daemon._prior_spend("anything") == PriorSpend()
    finally:
        await daemon._shutdown()
    assert not audit_db_path(data).exists()
    store, recovery = open_audit_store(data)
    store.close()
    assert recovery is None


def test_two_openers_of_a_new_audit_log_both_succeed(tmp_path: Path) -> None:
    # Review of TD-5403: both read version 0, both ran the first step, and
    # the loser's "table sessions already exists" set the whole log aside.
    import threading

    for n in range(20):
        path = tmp_path / f"a{n}" / "audit.db"
        errors: list[str] = []

        def open_it(p: Path = path, errs: list[str] = errors) -> None:
            try:
                AuditStore(p).close()
            except Exception as exc:
                errs.append(repr(exc))

        threads = [threading.Thread(target=open_it) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert errors == [], errors


def test_a_log_held_locked_is_not_set_aside_as_damaged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sqlite3

    from tstd import audit_open
    from tstd.audit import audit_db_path

    data = tmp_path / "data"
    AuditStore(audit_db_path(data)).close()
    real = audit_open.AuditStore

    def locked(path: Path) -> AuditStore:
        if str(path) == str(audit_db_path(data)):
            raise sqlite3.OperationalError("database is locked")
        return real(path)

    monkeypatch.setattr(audit_open, "AuditStore", locked)
    store, recovery = audit_open.open_audit_store(data)
    store.close()
    assert recovery is not None and recovery.memory_only and recovery.kept_as == ""
    assert audit_db_path(data).exists(), "the log is left where it is"


async def test_a_memory_only_run_does_not_read_spend_as_zero(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from tstd.audit import audit_db_path
    from tstd.store_recovery import Recovery

    data = tmp_path / "data"
    store = AuditStore(audit_db_path(data))
    _call(store, "sid-x", "brain", 0.07, ts=time.time())
    store.close()
    daemon = Daemon(data_dir=data)
    daemon._audit_recovery = Recovery(
        store="audit",
        kept_as="",
        from_backup=0,
        rebuilt=0,
        error="database is locked",
        memory_only=True,
    )
    try:
        # Read from the file, read-only: not $0, and no pause for it.
        prior = await daemon._prior_spend("sid-x")
        assert prior.by_tier == {"brain": 0.07}
        # A file that cannot be read at all warns and falls back rather than pausing chats.
        audit_db_path(data).write_bytes(b"not a database")
        with caplog.at_level("WARNING", logger="tstd.audit_spend"):
            fallback = await daemon._prior_spend("sid-x")
        assert fallback.total == 0
        assert any("audit.db" in str(getattr(r, "extra_fields", "")) for r in caplog.records)
    finally:
        await daemon._shutdown()


async def test_the_window_is_told_the_carried_spend_when_the_loop_starts(
    tmp_path: Path,
) -> None:
    # TD-5404 (packaged check of 0.5.12): the title bar showed $0.00 for a
    # chat paused over its budget, until a model call sent a cost update.
    from tstd.protocol import CostUpdate

    session, dispatcher = make_echo_session(
        tmp_path, BoundaryConfig(caps=CapsSection(spend_usd=0.10))
    )

    async def spent_before() -> PriorSpend:
        return PriorSpend(by_tier={"brain": 0.2})

    session.prior_spend_loader = spent_before
    mock = MockProvider(sequences=big_tool_call_sequence())
    runner = await start_loop(
        session, TierRouter(lead_turns=3), mock, make_config(), None, dispatcher
    )
    try:
        for _ in range(100):
            updates = [e for e in session.event_log.all_events if isinstance(e, CostUpdate)]
            if updates:
                break
            await asyncio.sleep(0.02)
        assert updates, "a cost update before any message"
        assert round(updates[0].session_cost, 4) == 0.2
        assert updates[0].turn_cost == 0 and updates[0].cost_by_tier == {"brain": 0.2}
        assert mock.calls == []
    finally:
        await runner.cancel()
