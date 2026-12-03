"""TD-5440: another computer's Code feed through the hub (TD-5015).

A real :class:`Bridge` dials a scripted other computer
(:mod:`tests.fake_remote`) over 127.0.0.1, as in ``test_bridge_lanes``.
The control link asks for the feed on connect and every refresh tick; the
viewer gets it under that computer's name.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from tests.fake_remote import FakeRemote
from tests.machine_helpers import LOCAL, FakeKeychain, eventually
from tstd.bridge import Bridge
from tstd.bridge_machine import Timings
from tstd.machines import MachineRecord, MachineRegistry

MCH = "mch_0123456789ab"
KEY = "k" * 64
FAST = Timings(
    linger_seconds=0.3,
    queue_seconds=0.3,
    queue_limit=3,
    debounce_seconds=0.05,
    refresh_seconds=0.1,
)
FEED: dict[str, Any] = {
    "folder": "/feed",
    "available": True,
    "cards": [{"id": "api-speed", "title": "API speed", "needs_you": "Pick a day."}],
    "events": [{"ts": "2026-12-02T13:04:42Z", "card": "api-speed", "text": "done"}],
}


async def _fast_sleep(seconds: float) -> None:
    await asyncio.sleep(min(seconds, 0.05))


class _Viewer:
    def __init__(self) -> None:
        self.frames: list[dict[str, Any]] = []

    def feeds(self) -> list[dict[str, Any]]:
        return [f for f in self.frames if f.get("type") == "code_feed"]


@pytest.fixture
async def remote(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[FakeRemote]:
    FakeKeychain().install(monkeypatch).keys[MCH] = KEY
    srv = FakeRemote(KEY)
    await srv.start()
    try:
        yield srv
    finally:
        await srv.stop()


@pytest.fixture
async def bridge(tmp_path: Path, remote: FakeRemote) -> AsyncIterator[Bridge]:
    registry = MachineRegistry(tmp_path)
    registry.load()
    registry.put(
        MachineRecord(
            id=MCH,
            name="tower",
            host="127.0.0.1",
            port=remote.port,
            device_id="dev_000000000001",
            paired_at="2026-10-14T00:00:00Z",
            machine_id=remote.machine_id,
        )
    )

    async def deliver(viewer: _Viewer, payload: str) -> None:
        viewer.frames.append(json.loads(payload))

    async def nothing(*_args: Any) -> None:
        return None

    made = Bridge(
        registry,
        machine_id=lambda: "mid_ffffffffffffffff",
        deliver=deliver,
        on_rows=nothing,
        on_machines=nothing,
        policy=LOCAL,
        link_sleep=_fast_sleep,
        timings=FAST,
    )
    try:
        yield made
    finally:
        await made.stop()


async def test_a_viewer_gets_the_other_computers_feed_under_its_name(
    bridge: Bridge, remote: FakeRemote
) -> None:
    remote.feed = FEED
    viewer = _Viewer()
    bridge.viewer_connected(viewer)
    await eventually(lambda: bool(viewer.feeds()))
    (feed,) = viewer.feeds()
    assert feed["machine"] == MCH and feed["machine_name"] == "tower"
    assert feed["cards"][0]["needs_you"] == "Pick a day."
    assert feed["seq"] == 1 and feed["unsupported"] is False
    # Even a computer that sends its absolute folder path keeps it to itself.
    assert feed["folder"] == ""
    # A viewer that connects later asks the daemon, which hands it the cache.
    (cached,) = bridge.cached_feeds()
    assert json.loads(cached)["machine"] == MCH


async def test_an_unchanged_feed_is_not_sent_again_and_a_change_is(
    bridge: Bridge, remote: FakeRemote
) -> None:
    remote.feed = FEED
    viewer = _Viewer()
    bridge.viewer_connected(viewer)
    await eventually(lambda: len(remote.got("get_code_feed")) >= 3)
    assert len(viewer.feeds()) == 1
    remote.feed = {**FEED, "cards": [{"id": "api-speed", "title": "API speed"}]}
    await eventually(lambda: len(viewer.feeds()) == 2)
    assert viewer.feeds()[-1]["cards"][0]["needs_you"] == ""


async def test_an_older_computer_reads_as_unsupported_and_approvals_still_route(
    bridge: Bridge, remote: FakeRemote
) -> None:
    remote.feed_unsupported = True
    remote.approve_error = True
    viewer = _Viewer()
    bridge.viewer_connected(viewer)
    await eventually(lambda: bool(viewer.feeds()))
    (feed,) = viewer.feeds()
    assert feed["unsupported"] is True and feed["machine_name"] == "tower"
    # The feed's refusal never takes the place of an approval's answer.
    assert (
        bridge.forward(
            viewer, {"type": "approve", "session_id": f"s1:{MCH}", "tool_call_id": "tc-1"}
        )
        is None
    )
    await eventually(lambda: any(f.get("code") == "no_pending_approval" for f in viewer.frames))
    (error,) = [f for f in viewer.frames if f.get("type") == "error"]
    assert error["session_id"] == f"s1:{MCH}"


async def test_another_refusal_keeps_the_last_feed_and_is_not_read_as_older(
    bridge: Bridge, remote: FakeRemote
) -> None:
    remote.feed_error = "internal"
    viewer = _Viewer()
    bridge.viewer_connected(viewer)
    await eventually(lambda: len(remote.got("get_code_feed")) >= 1)
    await eventually(lambda: len(remote.got("list_sessions")) >= 2)
    assert viewer.feeds() == []


async def test_one_request_in_flight_when_the_computer_never_answers(
    bridge: Bridge, remote: FakeRemote
) -> None:
    viewer = _Viewer()
    bridge.viewer_connected(viewer)
    await eventually(lambda: len(remote.got("list_sessions")) >= 3)
    assert len(remote.got("get_code_feed")) == 1
    assert viewer.feeds() == []


@pytest.mark.parametrize("kind", ["pem_escaped", "pem", "api_key", "bearer"])
async def test_the_hub_frame_shows_no_value_from_a_problem(
    bridge: Bridge, remote: FakeRemote, tmp_path: Path, kind: str
) -> None:
    # TD-5445: the other computer's problems (made by this same read_feed) reach this
    # computer's viewers as they are; the hub adds nothing from the folder.
    from tests.test_code_feed import MARKERS, SECRETS, secret_folder
    from tstd.code_feed import read_feed

    folder = tmp_path / "other-computer-feed"
    count = secret_folder(folder, SECRETS[kind])
    remote.feed = read_feed(folder).model_dump(mode="json")
    viewer = _Viewer()
    bridge.viewer_connected(viewer)
    await eventually(lambda: bool(viewer.feeds()))
    (feed,) = viewer.feeds()
    assert len(feed["problems"]) == count
    shown = json.dumps(feed)
    assert not any(m in shown for m in MARKERS) and "[REDACTED]" not in shown
