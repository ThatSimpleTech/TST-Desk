"""An unattended run is at work between two of its turns, too (TD-5603).

After each turn the run checks its goal, which can be a whole test suite, and
then begins the next turn by itself. No turn is open meanwhile. The window's
host quits after "Keep working" once nothing is ``busy``, and an update waits
for ``drain``: both took the run for done and ended it there.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from websockets.asyncio.client import ClientConnection

from tests.machine_helpers import Fleet, ask, eventually, recv_until, window
from tests.test_autonomy_loop import make_charter
from tests.test_two_daemons import VIEWER
from tstd.autonomy.dod import DodPoll
from tstd.daemon import Daemon
from tstd.mock import MockProvider, Script
from tstd.protocol import TurnComplete
from tstd.session import Session


@pytest.fixture
async def fleet(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Fleet]:
    made = Fleet(monkeypatch)
    try:
        yield made
    finally:
        await made.close()


class Check:
    """The run's own goal check, for as long as the test wants."""

    def __init__(self) -> None:
        self.began = 0
        self.over = asyncio.Event()

    async def __call__(self) -> DodPoll:
        self.began += 1
        await self.over.wait()
        return DodPoll(results=())


async def _run(daemon: Daemon, folder: Path, check: Check, turns: int) -> Session:
    sid = await daemon._launch_autonomy_run(folder, make_charter(max_iterations=turns))
    session = daemon.session_registry.get(sid)
    assert session is not None
    session.dod_poller = check
    return session


def _turns(session: Session) -> int:
    return sum(isinstance(e, TurnComplete) for e in session.event_log.all_events)


async def _busy(ws: ClientConnection) -> list[bool]:
    listed = await ask(ws, {"type": "list_sessions"}, "session_list")
    return [row["busy"] for row in listed["sessions"]]


def _drain(timeout_s: int) -> dict[str, Any]:
    return {"type": "drain", "timeout_s": timeout_s, "hold_s": 0}


def _says_ok() -> MockProvider:
    return MockProvider(default=Script(kind="stream", content="Done."))


async def test_the_run_is_busy_while_it_checks_its_goal(tmp_path: Path, fleet: Fleet) -> None:
    daemon = await fleet.start(tmp_path / "d", provider=_says_ok())
    check = Check()
    async with window(daemon) as ws:
        (folder := tmp_path / "ws").mkdir()
        session = await _run(daemon, folder, check, turns=1)
        await eventually(lambda: check.began == 1, within=20)
        assert _turns(session) == 1
        assert not session.turn_in_flight

        assert await _busy(ws) == [True]
        said = await ask(ws, _drain(1), "drain_result")
        assert (said["drained"], said["running"]) == (False, [session.id])

        check.over.set()
        await eventually(lambda: session.state == "complete", within=20)
        assert await _busy(ws) == [False]
        assert (await ask(ws, _drain(1), "drain_result"))["running"] == []


async def test_a_run_that_a_person_stopped_waits_and_every_window_hears_it(
    tmp_path: Path, fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stopped in a check, so no event says that it rests: the turn was over before."""
    daemon = await fleet.start(tmp_path / "d", provider=_says_ok())
    check, drift = Check(), asyncio.Event()

    async def looks_for_drift(_session: Session) -> None:
        drift.set()
        await asyncio.sleep(60)

    monkeypatch.setattr("tstd.autonomy.runner.maybe_check_drift", looks_for_drift)
    check.over.set()
    async with window(daemon, VIEWER) as ws:
        (folder := tmp_path / "ws").mkdir()
        session = await _run(daemon, folder, check, turns=3)
        await asyncio.wait_for(drift.wait(), 20)
        assert await _busy(ws) == [True]
        await session.stop_turn()
        heard = await recv_until(
            ws, lambda f: f.get("type") == "session_list" and not f["sessions"][0]["busy"]
        )
        assert heard["sessions"][0]["state"] == "running"
        assert (await ask(ws, _drain(1), "drain_result"))["running"] == []
        assert _turns(session) == 1
