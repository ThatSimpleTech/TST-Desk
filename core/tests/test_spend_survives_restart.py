"""A chat's spend, and a tripped budget, survive a restart (JOURNEY1-14).

Each loop start built an empty cost tracker, so quitting and reopening the
app gave every chat its full budget again, and "this session" in the title
bar quietly meant "since the app last started". The tracker now carries
what the audit store says the chat spent before.
"""

from __future__ import annotations

import time
from pathlib import Path

from tests.test_cap_enforcement import (
    big_tool_call_sequence,
    make_echo_session,
    wait_for_state,
)
from tests.test_dispatch import make_config, start_loop
from tstd.audit import AuditStore
from tstd.audit_queries import session_spend
from tstd.boundary_config import BoundaryConfig, CapsSection
from tstd.cost import CostTracker, PriorSpend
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
