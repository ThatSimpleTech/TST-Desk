"""A price change reaches chats that are already open (TD-5468).

A chat priced its calls from the catalog it started with, so prices set in
Settings during a long turn left every later call at the old price (or
unpriced at $0). Now a config reload hands each open chat's cost tracker
the new catalog for prices only: the next call, even mid-turn, takes the
new price for the model and endpoint it already used. Calls already
recorded keep their cost.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from tests.machine_helpers import Fleet, ask, window
from tstd.config import ModelConfig, Preset, TierConfig
from tstd.cost import CostTracker, current_prices
from tstd.daemon import Daemon
from tstd.provider import Usage

USAGE = Usage(prompt_tokens=1_000_000, completion_tokens=0, total_tokens=1_000_000)


def _tier(slug: str, price: float, *, host: str = "https://api.example.com/v1") -> TierConfig:
    return TierConfig(
        slug=slug,
        base_url=host,
        input_price=price,
        output_price=price,
        cache_read_price=price,
        context_window=100_000,
        max_output_tokens=1_000,
    )


def _catalog(price: float, other: float = 9.0) -> ModelConfig:
    return ModelConfig(
        presets={
            "mine": Preset(
                brain=_tier("flash", price),
                worker=_tier("flash", price),
                validator=_tier("flash", price),
            ),
            "other": Preset(
                brain=_tier("big", other),
                worker=_tier("big", other),
                validator=_tier("big", other),
            ),
        },
        active_preset="mine",
    )


# ── Matching a call to the catalog ───────────────────────────────────────


def test_a_call_takes_the_new_price_for_its_own_model_and_host() -> None:
    old = _tier("flash", 0.0)
    priced = current_prices(old, "brain", _catalog(0.04))
    assert (priced.input_price, priced.output_price, priced.cache_read_price) == (0.04,) * 3
    # Only prices move: the call already went to this model and endpoint.
    assert (priced.slug, priced.base_url, priced.max_output_tokens) == (
        old.slug,
        old.base_url,
        old.max_output_tokens,
    )


def test_the_same_model_on_another_host_keeps_its_price() -> None:
    elsewhere = _tier("flash", 0.0, host="https://other.example.com/v1")
    assert current_prices(elsewhere, "brain", _catalog(0.04)) is elsewhere


def test_a_model_the_catalog_no_longer_has_keeps_its_price() -> None:
    gone = _tier("removed", 1.5)
    assert current_prices(gone, "brain", _catalog(0.04)) is gone


def test_the_chats_own_entry_wins_when_two_price_the_same_model() -> None:
    catalog = _catalog(0.04)
    catalog.presets["other"] = Preset(
        brain=_tier("flash", 7.0), worker=_tier("flash", 7.0), validator=_tier("flash", 7.0)
    )
    assert current_prices(_tier("flash", 0.0), "brain", catalog).input_price == 0.04
    switched = catalog.model_copy(update={"active_preset": "other"})
    assert current_prices(_tier("flash", 0.0), "brain", switched).input_price == 7.0


def test_a_backup_is_found_by_its_own_model() -> None:
    catalog = _catalog(0.04)
    brain = catalog.presets["mine"].brain
    assert brain is not None
    brain.fallbacks = [_tier("backup", 2.0, host="https://backup.example.com/v1")]
    backup = _tier("backup", 0.0, host="https://backup.example.com/v1")
    assert current_prices(backup, "brain", catalog).input_price == 2.0


# ── The tracker ──────────────────────────────────────────────────────────


def test_the_next_call_is_priced_and_the_earlier_one_keeps_its_cost() -> None:
    started_with = _catalog(0.0)
    tracker = CostTracker(started_with)
    turn_tier = started_with.tier("brain")  # what the running turn keeps passing

    assert tracker.record("brain", USAGE, turn_tier) == 0.0
    assert tracker.unpriced_calls() == 1

    tracker.bind_prices(_catalog(0.04))
    assert tracker.record("brain", USAGE, turn_tier) == pytest.approx(0.04)
    # The first call stays as it was recorded: unpriced, $0.
    assert tracker.unpriced_calls() == 1
    assert tracker.session_cost() == pytest.approx(0.04)
    assert tracker.unpriced_models() == ["flash"]


def test_another_model_is_untouched() -> None:
    tracker = CostTracker(_catalog(0.0))
    tracker.bind_prices(_catalog(0.04, other=9.0))
    assert tracker.record("brain", USAGE, _tier("big", 3.0)) == pytest.approx(9.0)
    assert tracker.record("brain", USAGE, _tier("unknown", 1.0)) == pytest.approx(1.0)


# ── Through the daemon ───────────────────────────────────────────────────


@pytest.fixture
async def daemon(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Daemon]:
    fleet = Fleet(monkeypatch)
    try:
        yield await fleet.start(tmp_path / "a")
    finally:
        await fleet.close()


async def test_a_price_set_in_settings_reaches_an_open_chat_mid_turn(
    daemon: Daemon, tmp_path: Path
) -> None:
    name = daemon.config.active_preset
    others = [p for p in daemon.config.presets if p != name]
    assert others, "the test catalog needs a second entry"
    other = others[0]
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()

    # Two open chats, each mid-turn with the tier it started on.
    mine = await daemon.session_registry.create(str(ws_dir))
    mine.preset = name
    mine_tracker = CostTracker(daemon.config)
    mine.cost_tracker = mine_tracker
    mine_tier = daemon.config.tier("brain")

    theirs = await daemon.session_registry.create(str(ws_dir))
    theirs.preset = other
    theirs_catalog = daemon.config.model_copy(update={"active_preset": other})
    theirs_tracker = CostTracker(theirs_catalog)
    theirs.cost_tracker = theirs_tracker
    theirs_tier = theirs_catalog.tier("brain")
    assert theirs_tier.slug != mine_tier.slug or theirs_tier.base_url != mine_tier.base_url

    before = mine_tracker.record("brain", USAGE, mine_tier)
    theirs_before = theirs_tracker.record("brain", USAGE, theirs_tier)

    async with window(daemon) as ws:
        for field in ("input_price", "output_price", "cache_read_price"):
            edit = {
                "type": "set_config_value",
                "path": ["presets", name, "brain", field],
                "value": 0.04,
            }
            await ask(ws, edit, "config_editor")

    # The running turn still passes its old tier; the price is the new one.
    assert mine_tracker.record("brain", USAGE, mine_tier) == pytest.approx(0.04)
    assert mine_tracker.session_cost() == pytest.approx(before + 0.04)
    # The other chat's model was not changed, so neither is its price.
    assert theirs_tracker.record("brain", USAGE, theirs_tier) == pytest.approx(theirs_before)
