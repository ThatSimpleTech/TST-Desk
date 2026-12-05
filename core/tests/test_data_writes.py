"""Writes into the data folder that the stop waits out (data_writes)."""

from __future__ import annotations

import asyncio
import threading

import pytest

from tstd.data_writes import settle_data_writes, write_off_loop


async def test_a_cancelled_caller_does_not_stop_the_write_and_settle_waits_it_out() -> None:
    started, release, finished = threading.Event(), threading.Event(), threading.Event()

    def write() -> str:
        started.set()
        release.wait(10)
        finished.set()
        return "landed"

    caller = asyncio.create_task(write_off_loop(write))
    assert await asyncio.to_thread(started.wait, 10)
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    settle = asyncio.create_task(settle_data_writes())
    await asyncio.sleep(0)
    assert not settle.done()
    release.set()
    await asyncio.wait_for(settle, 10)
    assert finished.is_set()


async def test_the_caller_gets_the_result_and_the_error() -> None:
    assert await write_off_loop(lambda: 7) == 7

    def broken() -> None:
        raise OSError("disk full")

    with pytest.raises(OSError, match="disk full"):
        await write_off_loop(broken)
