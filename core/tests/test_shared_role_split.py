"""SETMODEL-02: the window sees which roles share an entry, and can split one off."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import pytest_asyncio

from tests.machine_helpers import Fleet, ask, window
from tests.test_config_write_safety import ANCHORED
from tstd.config import load_config


@pytest_asyncio.fixture
async def fleet(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Fleet]:
    made = Fleet(monkeypatch)
    yield made
    await made.close()


@pytest.mark.asyncio
async def test_a_shared_role_is_marked_and_can_be_given_its_own_entry(
    tmp_path: Path, fleet: Fleet
) -> None:
    data = tmp_path / "d"
    data.mkdir()
    (data / "config.yaml").write_text(ANCHORED, encoding="utf-8")
    before = load_config(data / "config.yaml")
    daemon = await fleet.start(data)
    async with window(daemon) as ws:
        state = await ask(ws, {"type": "get_setup_state"}, "setup_state")
        cards = state["tier_cards"]
        assert set(cards["brain"]["shared_with"]) >= {"main.worker", "main.validator"}
        state = await ask(
            ws, {"type": "split_shared_role", "preset": "main", "tier": "worker"}, "setup_state"
        )
        assert state["tier_cards"]["worker"]["shared_with"] == []
    after = load_config(data / "config.yaml")
    # Nothing the file means changed; only the sharing did.
    assert after.presets == before.presets
