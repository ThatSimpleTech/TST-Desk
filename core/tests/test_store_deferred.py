"""PERF-02: a revive pass writes the session store once, not once per chat."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from tstd.session_store import SessionStore


def _count_writes(store: SessionStore, monkeypatch: pytest.MonkeyPatch) -> list[int]:
    writes: list[int] = []
    real = store._persist_sync

    def counting(payload: list[dict[str, object]]) -> None:
        writes.append(len(payload))
        real(payload)

    monkeypatch.setattr(store, "_persist_sync", counting)
    return writes


@pytest.mark.asyncio
async def test_a_deferred_pass_writes_once_at_the_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = SessionStore(tmp_path)
    for n in range(50):
        await store.upsert(f"s{n}", str(tmp_path), "idle")
    writes = _count_writes(store, monkeypatch)
    async with store.deferred():
        for n in range(50):
            await store.update_state(f"s{n}", "running", touch=False)
        assert writes == []
    assert writes == [50]
    rows = json.loads((tmp_path / "sessions.json").read_text())
    assert {row["state"] for row in rows} == {"running"}


@pytest.mark.asyncio
async def test_a_change_from_another_task_is_written_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = SessionStore(tmp_path)
    await store.upsert("a", str(tmp_path), "idle")
    await store.upsert("b", str(tmp_path), "idle")
    writes = _count_writes(store, monkeypatch)
    hold = asyncio.Event()

    async def revive() -> None:
        async with store.deferred():
            await store.update_state("a", "running", touch=False)
            await hold.wait()

    task = asyncio.create_task(revive())
    await asyncio.sleep(0)
    await store.set_title("b", "Named in the window")
    assert len(writes) == 1, "the window's change did not wait for the pass"
    rows = {r["session_id"]: r for r in json.loads((tmp_path / "sessions.json").read_text())}
    assert rows["b"]["title"] == "Named in the window"
    hold.set()
    await task
    assert len(writes) == 2
