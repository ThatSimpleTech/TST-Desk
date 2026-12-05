"""PERF-02: a revive does not write the whole session store once per chat."""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path

import pytest

from tstd import session_store
from tstd.session_store import SessionStore


def _count_writes(store: SessionStore, monkeypatch: pytest.MonkeyPatch) -> list[int]:
    writes: list[int] = []
    real = store._persist_sync

    def counting(payload: list[dict[str, object]]) -> None:
        writes.append(len(payload))
        real(payload)

    monkeypatch.setattr(store, "_persist_sync", counting)
    return writes


def _states(tmp_path: Path) -> dict[str, str]:
    rows = json.loads((tmp_path / "sessions.json").read_text())
    return {row["session_id"]: row["state"] for row in rows}


@pytest.mark.asyncio
async def test_every_chat_starting_its_loop_shares_a_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = SessionStore(tmp_path)
    for n in range(300):
        await store.upsert(f"s{n}", str(tmp_path), "idle")
    writes = _count_writes(store, monkeypatch)

    async def runner(n: int) -> None:
        await store.update_state(f"s{n}", "running", touch=False)

    # Each revived chat's runner logs "running" from its own task.
    for n in range(300):
        await asyncio.create_task(runner(n))
    assert writes == []
    await asyncio.sleep(0.4)
    assert writes == [300]
    assert set(_states(tmp_path).values()) == {"running"}


@pytest.mark.asyncio
async def test_a_stop_is_written_at_once_and_carries_waiting_liveness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = SessionStore(tmp_path)
    await store.upsert("a", str(tmp_path), "idle")
    await store.upsert("b", str(tmp_path), "idle")
    writes = _count_writes(store, monkeypatch)
    await store.update_state("a", "running", touch=False)
    await store.update_state("b", "interrupted", touch=False)
    assert len(writes) == 1
    assert _states(tmp_path) == {"a": "running", "b": "interrupted"}


@pytest.mark.asyncio
async def test_a_cancelled_queued_write_does_not_stop_later_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = SessionStore(tmp_path)
    await store.upsert("a", str(tmp_path), "idle")
    writes = _count_writes(store, monkeypatch)
    async with store._write_lock:
        waiting = asyncio.create_task(store.set_title("a", "first"))
        await asyncio.sleep(0)
        queued = store._queued
        assert queued is not None
        queued.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
    await store.set_title("a", "second")
    assert writes, "nothing was written after the cancelled write"
    rows = json.loads((tmp_path / "sessions.json").read_text())
    assert rows[0]["title"] == "second"


@pytest.mark.asyncio
async def test_concurrent_changes_join_a_write_still_waiting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = SessionStore(tmp_path)
    for n in range(20):
        await store.upsert(f"s{n}", str(tmp_path), "idle")
    writes = _count_writes(store, monkeypatch)
    await asyncio.gather(*(store.set_title(f"s{n}", f"chat {n}") for n in range(20)))
    # One write runs; the others queue behind it and share the next.
    assert len(writes) <= 2
    rows = {r["session_id"]: r for r in json.loads((tmp_path / "sessions.json").read_text())}
    assert all(rows[f"s{n}"]["title"] == f"chat {n}" for n in range(20))


def _left_running() -> list[object]:
    return [
        t.get_coro()
        for t in asyncio.all_tasks()
        if t is not asyncio.current_task() and not t.done()
    ]


@pytest.mark.asyncio
async def test_flush_writes_a_waiting_loop_start_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The daemon's stop flushes: a loop start is not left to land after it."""
    store = SessionStore(tmp_path)
    await store.upsert("a", str(tmp_path), "idle")
    writes = _count_writes(store, monkeypatch)
    await store.update_state("a", "running", touch=False)
    assert writes == []
    await store.flush()
    assert writes == [1]
    assert _states(tmp_path) == {"a": "running"}
    assert _left_running() == []


@pytest.mark.asyncio
async def test_flush_waits_out_a_write_whose_caller_was_cancelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = SessionStore(tmp_path)
    await store.upsert("a", str(tmp_path), "idle")
    started, release = threading.Event(), threading.Event()
    real = store._persist_sync

    def held(payload: list[dict[str, object]]) -> None:
        started.set()
        release.wait(10)
        real(payload)

    monkeypatch.setattr(store, "_persist_sync", held)
    caller = asyncio.create_task(store.set_title("a", "kept"))
    assert await asyncio.to_thread(started.wait, 10)
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    flush = asyncio.create_task(store.flush())
    await asyncio.sleep(0)
    assert not flush.done()
    release.set()
    await asyncio.wait_for(flush, 10)
    rows = json.loads((tmp_path / "sessions.json").read_text())
    assert rows[0]["title"] == "kept"
    assert _left_running() == []


@pytest.mark.asyncio
async def test_flush_waits_out_a_meta_write_whose_caller_was_cancelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A chat folder's meta.json (ERR2B-04) is a store write too."""
    store = SessionStore(tmp_path)
    await store.upsert("a", str(tmp_path), "idle")
    (tmp_path / "sessions" / "a").mkdir(parents=True, exist_ok=True)
    started, release, written = threading.Event(), threading.Event(), threading.Event()
    real = session_store.write_meta

    def held(*args: object) -> bool:
        started.set()
        release.wait(10)
        landed = real(*args)  # type: ignore[arg-type]
        written.set()
        return landed

    monkeypatch.setattr(session_store, "write_meta", held)
    caller = asyncio.create_task(store.set_title("a", "kept"))
    assert await asyncio.to_thread(started.wait, 10)
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    flush = asyncio.create_task(store.flush())
    await asyncio.sleep(0)
    assert not flush.done()
    release.set()
    await asyncio.wait_for(flush, 10)
    assert written.is_set()
    assert _left_running() == []
