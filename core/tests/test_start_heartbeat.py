"""The daemon beats while it starts, and stops once the port is open."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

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


async def test_the_daemon_beats_until_every_chat_is_revived(tmp_path: Path) -> None:
    import asyncio

    from tstd.daemon import Daemon

    daemon = Daemon(data_dir=tmp_path)
    beat = StartHeartbeat(tmp_path).start()
    daemon.start_heartbeat = beat
    gate = asyncio.Event()
    real = daemon._restore_sessions

    async def slow_revive() -> None:
        await gate.wait()
        await real()

    daemon._restore_sessions = slow_revive  # type: ignore[method-assign]
    task = asyncio.create_task(daemon.run())
    try:
        for _ in range(100):
            if daemon.ws_server.port:
                break
            await asyncio.sleep(0.05)
        before = beat.progress
        await asyncio.sleep(2.5)
        assert (tmp_path / FILE_NAME).exists(), "listening is not the end of starting"
        assert beat.progress >= before + 2, "the loop ticks while chats revive"
        gate.set()
        await asyncio.wait_for(daemon._restore_done.wait(), 10)
        await asyncio.sleep(0.1)
        assert not (tmp_path / FILE_NAME).exists()
    finally:
        daemon._shutdown_event.set()
        await asyncio.gather(task, return_exceptions=True)
