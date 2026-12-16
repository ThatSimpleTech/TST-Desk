"""A session's cost is never silently $0 (TD-5458).

A host's own figure (``usage.cost``) wins over prices; a remote model with no
prices and no reported cost is counted as unpriced, so the meter is a floor
and says why; a turn a restart cut off reports what it had already spent.
"""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from tstd.audit import AuditStore
from tstd.audit_queries import session_spend
from tstd.audit_spend import cut_turn_spend
from tstd.config import ModelConfig, Preset, TierConfig
from tstd.cost import CostTracker, PriorSpend, compute_call_cost, tier_unpriced
from tstd.provider import Usage


def _tier(
    slug: str = "remote-model",
    base_url: str = "https://api.example.com/v1",
    price: float = 0.0,
    free: bool = False,
) -> TierConfig:
    return TierConfig(
        slug=slug,
        base_url=base_url,
        input_price=price,
        output_price=price,
        cache_read_price=0.0,
        context_window=128_000,
        max_output_tokens=4096,
        free=free,
    )


def _config(tier: TierConfig) -> ModelConfig:
    return ModelConfig(
        presets={"p": Preset(brain=tier, worker=tier, validator=tier)}, active_preset="p"
    )


# ── Reported cost ────────────────────────────────────────────────────────


def test_a_reported_cost_is_read_from_usage() -> None:
    usage = Usage.from_api_dict({"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.0012})
    assert usage.reported_cost == 0.0012


@pytest.mark.parametrize("value", ["0.1", -1.0, True, math.nan, math.inf, None])
def test_a_cost_that_is_not_an_amount_is_ignored(value: object) -> None:
    usage = Usage.from_api_dict({"prompt_tokens": 10, "completion_tokens": 5, "cost": value})
    assert usage.reported_cost is None


def test_a_reported_cost_wins_over_prices() -> None:
    usage = Usage(prompt_tokens=1_000_000, completion_tokens=0, reported_cost=0.25)
    assert compute_call_cost(usage, _tier(price=1.0)) == 0.25


def test_prices_price_a_call_with_no_reported_cost() -> None:
    usage = Usage(prompt_tokens=1_000_000, completion_tokens=0)
    assert compute_call_cost(usage, _tier(price=1.0)) == 1.0


# ── Unpriced ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("tier", "unpriced"),
    [
        (_tier(), True),
        (_tier(price=0.12), False),
        (_tier(free=True), False),
        (_tier(base_url="http://127.0.0.1:8015/v1"), False),
        (_tier(base_url="http://10.0.0.5:8000/v1"), False),
        (_tier(base_url="https://home.tail1234.ts.net/v1"), False),
    ],
)
def test_which_tiers_cannot_price_their_calls(tier: TierConfig, unpriced: bool) -> None:
    assert tier_unpriced(tier) is unpriced


def test_an_unpriced_call_is_counted_and_named() -> None:
    tier = _tier()
    tracker = CostTracker(_config(tier))
    tracker.record("brain", Usage(prompt_tokens=100, completion_tokens=10), tier)
    update = tracker.emit_cost_update("s1")
    assert update.session_cost == 0
    assert update.unpriced_calls == 1
    assert update.unpriced_models == ["remote-model"]


def test_a_reported_cost_makes_a_call_priced() -> None:
    tier = _tier()
    tracker = CostTracker(_config(tier))
    tracker.record(
        "brain", Usage(prompt_tokens=100, completion_tokens=10, reported_cost=0.03), tier
    )
    update = tracker.emit_cost_update("s1")
    assert update.session_cost == 0.03
    assert update.unpriced_calls == 0


def test_a_free_or_local_model_is_never_unpriced() -> None:
    for tier in (_tier(free=True), _tier(base_url="http://127.0.0.1:11434/v1")):
        tracker = CostTracker(_config(tier))
        tracker.record("brain", Usage(prompt_tokens=100, completion_tokens=10), tier)
        assert tracker.unpriced_calls() == 0


def test_earlier_zero_cost_calls_count_when_the_model_has_no_prices() -> None:
    tracker = CostTracker(_config(_tier()))
    tracker.carry(PriorSpend(zero_cost_by_model={"remote-model": 3, "elsewhere": 2}))
    assert tracker.unpriced_calls() == 3
    assert tracker.unpriced_models() == ["remote-model"]


def test_earlier_zero_cost_calls_are_free_once_the_model_says_so() -> None:
    tracker = CostTracker(_config(_tier(free=True)))
    tracker.carry(PriorSpend(zero_cost_by_model={"remote-model": 3}))
    assert tracker.unpriced_calls() == 0


# ── Audit ────────────────────────────────────────────────────────────────


def _call(
    store: AuditStore, model: str, cost: float, ts: float, turn_id: int | None = None
) -> None:
    store.append_model_call("s1", turn_id, "brain", model, 100, 0, 10, cost, ts=ts)


def test_past_spend_counts_zero_cost_calls_per_model(tmp_path: Path) -> None:
    store = AuditStore(tmp_path / "audit.db")
    store.append_session("s1", "/ws", started_at=900.0)
    try:
        _call(store, "remote-model", 0.0, 1000.0)
        _call(store, "remote-model", 0.0, 1001.0)
        _call(store, "priced-model", 0.5, 1002.0)
        spend = session_spend(store, "s1")
    finally:
        store.close()
    assert spend.zero_cost_by_model == {"remote-model": 2}
    assert spend.total == 0.5


def test_a_cut_turn_reports_what_it_spent(tmp_path: Path) -> None:
    store = AuditStore(tmp_path / "audit.db")
    store.append_session("s1", "/ws", started_at=900.0)
    try:
        turn = store.append_turn("s1", 1, "brain", tokens=110, cost=0.2, duration=1.0, ts=2000.0)
        _call(store, "priced-model", 0.2, 1999.0, turn_id=turn)
        _call(store, "priced-model", 0.75, 1500.0)  # before the last turn: not the cut one
        _call(store, "priced-model", 1.25, 2100.0)  # the cut turn
        _call(store, "priced-model", 0.5, 2200.0)  # the cut turn
        cost, tokens = cut_turn_spend(store, "s1")
    finally:
        store.close()
    assert cost == 1.75
    assert tokens == 220
