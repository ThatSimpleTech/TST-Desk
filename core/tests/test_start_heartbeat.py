"""The daemon beats while it starts, and stops once the port is open."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from tstd.start_heartbeat import FILE_NAME, StartHeartbeat


def test_it_beats_with_the_pid_and_stops_with_the_port(tmp_path: Path) -> None:
    beat = StartHeartbeat(tmp_path).start()
    try:
        body = json.loads((tmp_path / FILE_NAME).read_text(encoding="utf-8"))
        assert body["pid"] == os.getpid()
        assert abs(body["at"] - time.time()) < 5
    finally:
        beat.stop()
    assert not (tmp_path / FILE_NAME).exists()


def test_the_beat_carries_a_count_the_work_advances(tmp_path: Path) -> None:
    # The audit of 0.5.8: a beat from its own thread proved only that the
    # process existed. The count moves only when the daemon does work.
    beat = StartHeartbeat(tmp_path).start()
    try:
        first = json.loads((tmp_path / FILE_NAME).read_text(encoding="utf-8"))["progress"]
        time.sleep(2.2)
        held = json.loads((tmp_path / FILE_NAME).read_text(encoding="utf-8"))
        assert held["progress"] == first, "the thread alone must not move the count"
        beat.advance("reviving 1/3")
        time.sleep(1.2)
        moved = json.loads((tmp_path / FILE_NAME).read_text(encoding="utf-8"))
        assert moved["progress"] == first + 1
        assert moved["phase"] == "reviving 1/3"
    finally:
        beat.stop()


async def _chats(data: Path, count: int, state: str = "idle") -> None:
    from tstd.session_store import SessionStore

    store = SessionStore(data)
    for n in range(count):
        await store.upsert(f"s{n}", str(data / "ws"), state)


async def _listening(daemon: object) -> None:
    import asyncio

    for _ in range(200):
        if daemon.ws_server.port:  # type: ignore[attr-defined]
            return
        await asyncio.sleep(0.05)
    raise AssertionError("never listened")


async def test_the_count_moves_once_per_revived_chat_and_never_on_a_clock(
    tmp_path: Path,
) -> None:
    # TD-5396 (audit of 0.5.10): the count was a once-a-second tick, so a
    # start stuck on an await kept "progressing". It now moves only when a
    # start step ends; a revive that hangs holds it still.
    import asyncio

    from tstd.daemon import Daemon

    # Cut off mid-work, so the background revives them (PERF-02).
    await _chats(tmp_path, 3, "running")
    beat = StartHeartbeat(tmp_path).start()
    daemon = Daemon(data_dir=tmp_path, start_heartbeat=beat)
    assert beat.progress >= 5, "each store the constructor opens is a step"
    hang = asyncio.Event()
    revived: list[str] = []

    async def revive(record: object) -> None:
        revived.append(record.session_id)  # type: ignore[attr-defined]
        if len(revived) == 2:
            await hang.wait()  # the second chat never finishes

    daemon._restore_record = revive  # type: ignore[method-assign]
    task = asyncio.create_task(daemon.run())
    try:
        await _listening(daemon)
        for _ in range(100):
            if len(revived) == 2:
                break
            await asyncio.sleep(0.05)
        held = beat.progress
        assert beat.phase == "reviving 1/3"
        await asyncio.sleep(2.5)  # the loop is free all along
        assert beat.progress == held, "a hung revive is a stall, not progress"
        assert (tmp_path / FILE_NAME).exists()
        body = json.loads((tmp_path / FILE_NAME).read_text(encoding="utf-8"))
        assert body["progress"] == held
        hang.set()
        await asyncio.wait_for(daemon._restore_done.wait(), 10)
        assert beat.progress == held + 2, "one step for each chat after it"
        await asyncio.sleep(0.1)
        assert not (tmp_path / FILE_NAME).exists(), "every chat revived: no beat"
    finally:
        daemon._shutdown_event.set()
        await asyncio.gather(task, return_exceptions=True)
        beat.stop()


async def test_a_step_with_its_own_deadline_moves_until_that_deadline(tmp_path: Path) -> None:
    # Review of TD-5396: a worktree checkout or an MCP handshake may rightly
    # outlast the host's stall window, but each has its own timeout.
    import asyncio

    beat = StartHeartbeat(tmp_path).start()
    try:
        release = asyncio.Event()

        async def step() -> None:
            async with beat.within("checking out a worktree", limit=2.0):
                await release.wait()

        task = asyncio.create_task(step())
        start = beat.progress
        await asyncio.sleep(1.5)
        assert beat.progress > start, "inside its deadline the step is working"
        await asyncio.sleep(1.0)
        held = beat.progress
        await asyncio.sleep(2.0)
        assert beat.progress == held, "past its deadline a step still running is a stall"
        release.set()
        await task
        assert beat.progress == held + 1, "its end is a step"
    finally:
        beat.stop()


async def test_a_resumed_checkout_keeps_the_count_moving(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    from tstd import daemon as daemon_mod
    from tstd.daemon import Daemon

    await _chats(tmp_path, 1)
    beat = StartHeartbeat(tmp_path).start()
    daemon = Daemon(data_dir=tmp_path, start_heartbeat=beat)
    moved: list[int] = []

    class Unfilled:
        filled = False

        def to_record(self) -> dict[str, object]:
            return {}

    async def slow_checkout(worktree: object) -> None:
        start = beat.progress
        await asyncio.sleep(2.5)  # a large repo, still within git's own timeout
        moved.append(beat.progress - start)
        raise _Done

    real_root = daemon_mod.record_root
    monkeypatch.setattr(daemon_mod, "record_root", lambda p, w: (real_root(p, None)[0], Unfilled()))
    monkeypatch.setattr(daemon_mod, "finish_checkout", slow_checkout)
    (record,) = daemon._session_store.records()
    daemon._restore_pending = {record.session_id: record}
    try:
        with pytest.raises(_Done):
            await daemon._restore_one(record)
    finally:
        beat.stop()
        await daemon._shutdown()
    assert moved and moved[0] >= 2, "the checkout ticked while it worked"


class _Done(Exception):
    """The checkout under test ran; the rest of the revive is not this test's."""


async def test_each_mcp_handshake_is_a_step_bounded_by_its_own_timeout() -> None:
    import contextlib
    from collections.abc import AsyncIterator

    from tstd.config import McpConfig, McpServerConfig
    from tstd.mcp.loader import McpSupervisor

    sup = McpSupervisor(
        McpConfig(
            servers={
                "a": McpServerConfig(
                    transport="stdio",
                    command=["sh", "-c", "exec sleep 30"],
                    startup_timeout_seconds=0.5,
                ),
                "off": McpServerConfig(transport="stdio", command=["x"], enabled=False),
            }
        )
    )
    steps: list[tuple[str, float]] = []

    @contextlib.asynccontextmanager
    async def step(phase: str, limit: float) -> AsyncIterator[None]:
        steps.append((phase, limit))
        yield

    sup.start_step = step
    try:
        await sup.ensure_loaded()
    finally:
        await sup.aclose()
    assert steps == [("starting a", 1.5)], "a disabled server starts nothing"
