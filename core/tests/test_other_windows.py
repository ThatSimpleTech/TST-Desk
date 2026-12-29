"""TD-5568: what one window changes in the list, every window shows.

A new chat, a new name, a star, a chat filed away or deleted, a pinned folder,
coworker mode and remote attach were told only to the window that made the
change. Another one showed the old list until it asked.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from websockets.asyncio.client import ClientConnection

from tests.machine_helpers import Fleet, ask, eventually, recv, recv_until, window
from tstd import store_recovery
from tstd.hub import frame_type
from tstd.protocol import SessionList, scrub_wire_json


@pytest.fixture
async def fleet(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Fleet]:
    made = Fleet(monkeypatch)
    try:
        yield made
    finally:
        await made.close()


async def _told(ws: ClientConnection, kind: str) -> dict[str, Any]:
    """The next frame of *kind* the window did not ask for."""
    async with asyncio.timeout(5):
        return await recv_until(ws, lambda frame: frame.get("type") == kind)


async def _last(
    ws: ClientConnection, kind: str, had: dict[str, Any] | None = None
) -> dict[str, Any]:
    """What the window ends on: its last frame of *kind* once nothing more comes."""
    last = had or await _told(ws, kind)
    with pytest.raises(TimeoutError):
        while True:
            frame = await recv(ws, 0.3)
            last = frame if frame["type"] == kind else last
    return last


async def _quiet(ws: ClientConnection) -> None:
    """Nothing more of a list or a setting comes: the reply was all of it."""
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.3):
            while (await recv(ws))["type"] not in ("session_list", "setup_state"):
                pass


async def test_a_changed_list_reaches_the_other_window(tmp_path: Path, fleet: Fleet) -> None:
    daemon = await fleet.start(tmp_path / "d")
    work = tmp_path / "ws"
    work.mkdir()
    async with window(daemon, ["machines"]) as one, window(daemon, ["machines"]) as two:
        opened = await ask(one, {"type": "open_workspace", "path": str(work)}, "session_state")
        first = str(opened["session_id"])
        rows = (await _told(two, "session_list"))["sessions"]
        assert [row["session_id"] for row in rows] == [first]

        opened = await ask(one, {"type": "new_session", "session_id": first}, "session_state")
        second = str(opened["session_id"])
        rows = (await _told(two, "session_list"))["sessions"]
        assert {row["session_id"] for row in rows} == {first, second}

        for frame, key, value in (
            ({"type": "rename_session", "title": "Taxes"}, "title", "Taxes"),
            ({"type": "set_session_star", "starred": True}, "starred", True),
            ({"type": "archive_session", "archived": True}, "archived", True),
        ):
            await ask(one, {**frame, "session_id": second}, "session_list")
            rows = (await _told(two, "session_list"))["sessions"]
            [row] = [row for row in rows if row["session_id"] == second]
            assert row[key] == value, frame

        await ask(one, {"type": "delete_session", "session_id": second}, "session_list")
        rows = (await _told(two, "session_list"))["sessions"]
        assert [row["session_id"] for row in rows] == [first]
        await _quiet(one)  # its reply said it; it gets no second list


async def test_a_changed_list_is_built_and_scrubbed_once(
    tmp_path: Path, fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TD-5569: once for the answer and the other windows together; twice took twice as long."""
    daemon = await fleet.start(tmp_path / "d")
    (work := tmp_path / "ws").mkdir()
    async with window(daemon, ["machines"]) as one, window(daemon, ["machines"]) as two:
        opened = await ask(one, {"type": "open_workspace", "path": str(work)}, "session_state")
        await _told(two, "session_list")
        built: list[str] = []
        scrubbed: list[str] = []
        key = "sk-" + "a1B2c3D4" * 6

        class Counted(SessionList):
            def model_dump_json(self, **kwargs: Any) -> str:
                built.append("one more")
                return super().model_dump_json(**kwargs).replace("Secret", key)

        def scrub(payload: str) -> str:
            if frame_type(payload) == "session_list":
                scrubbed.append(payload)
            return scrub_wire_json(payload)

        monkeypatch.setattr("tstd.daemon.SessionList", Counted)
        for module in ("tstd.daemon", "tstd.hub"):
            monkeypatch.setattr(f"{module}.scrub_wire_json", scrub)
        frame = {"type": "rename_session", "session_id": opened["session_id"], "title": "Secret"}
        answer = await ask(one, frame, "session_list")
        told = await _told(two, "session_list")
        assert (len(built), len(scrubbed)) == (1, 1)
        assert answer["sessions"] == told["sessions"]
        assert key in scrubbed[0] and key not in json.dumps([answer, told])


async def test_the_answer_is_not_older_than_a_list_built_meanwhile(
    tmp_path: Path, fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TD-5569: another window's star goes out while this one's new name does."""
    daemon = await fleet.start(tmp_path / "d")
    (work := tmp_path / "ws").mkdir()
    async with window(daemon, ["machines"]) as one, window(daemon, ["machines"]) as two:
        opened = await ask(one, {"type": "open_workspace", "path": str(work)}, "session_state")
        chat, push = opened["session_id"], daemon.hub.push_rows

        async def and_then_a_star(*args: Any, **kwargs: Any) -> Any:
            monkeypatch.setattr(daemon.hub, "push_rows", push)
            sent = await push(*args, **kwargs)
            star = {"type": "set_session_star", "session_id": chat, "starred": True}
            await daemon._handle_message(json.dumps(star), None)
            return sent

        monkeypatch.setattr(daemon.hub, "push_rows", and_then_a_star)
        await one.send(json.dumps({"type": "rename_session", "session_id": chat, "title": "New"}))
        for ws in (one, two):
            [row] = (await _last(ws, "session_list"))["sessions"]
            assert (row["title"], row["starred"]) == ("New", True)


@pytest.mark.parametrize(
    ("frame", "key", "value"),
    [
        ({"type": "set_workspace_pin", "path": "/ws/one", "pinned": True}, None, ["/ws/one"]),
        ({"type": "set_coworker", "enabled": False}, "coworker_enabled", False),
        ({"type": "set_awake_on_battery", "enabled": True}, "awake_on_battery", True),
        ({"type": "set_remote_attach", "enabled": True}, "remote_attach_enabled", True),
    ],
)
async def test_a_changed_switch_reaches_the_other_window(
    tmp_path: Path, fleet: Fleet, frame: dict[str, Any], key: str | None, value: object
) -> None:
    daemon = await fleet.start(tmp_path / "d")
    async with window(daemon, ["machines"]) as one, window(daemon, ["machines"]) as two:
        asked = await ask(one, frame, "setup_state")
        told = await _told(two, "setup_state")
        key = key or "pinned_workspaces"
        assert (asked[key], told[key]) == (value, value)
        await _quiet(one)


async def test_a_refused_change_tells_nobody(tmp_path: Path, fleet: Fleet) -> None:
    daemon = await fleet.start(tmp_path / "d")
    async with window(daemon, ["machines"]) as one, window(daemon, ["machines"]) as two:
        for kind in ("rename_session", "delete_session", "archive_session"):
            extra = {"title": "x"} if kind == "rename_session" else {}
            extra |= {"archived": True} if kind == "archive_session" else {}
            refused = await ask(one, {"type": kind, "session_id": "gone", **extra}, "session_list")
            assert refused["code"] == "session_not_found", refused
        await _quiet(two)


@pytest.mark.parametrize("late", [0, 1])
@pytest.mark.parametrize("kind", ["set_skip_all_approvals", "set_remote_attach"])
async def test_windows_that_change_settings_at_the_same_moment_end_alike(
    tmp_path: Path, fleet: Fleet, monkeypatch: pytest.MonkeyPatch, kind: str, late: int
) -> None:
    """TD-5569: a state read for the first change that comes out after the second one's.

    A change reads the state twice, for the other windows and for its answer;
    either of the two can be the *late* one.
    """
    daemon = await fleet.start(tmp_path / "d")
    read, go_on, begun = daemon._google_connector_state, asyncio.Event(), 0

    async def slow() -> Any:
        nonlocal begun
        begun += 1
        if begun == late + 1:
            await go_on.wait()
        return await read()

    async with (
        window(daemon, ["machines"]) as one,
        window(daemon, ["machines"]) as two,
        window(daemon, ["machines"]) as three,
    ):
        monkeypatch.setattr(daemon, "_google_connector_state", slow)
        await one.send(f'{{"type": "{kind}", "enabled": true}}')
        await eventually(lambda: begun == late + 1)
        # The second change is answered while the first one's state is held up.
        answer = await ask(two, {"type": "set_coworker", "enabled": False}, "setup_state")
        go_on.set()
        for ws, had in ((one, None), (two, answer), (three, None)):
            assert (await _last(ws, "setup_state", had))["coworker_enabled"] is False


@pytest.mark.parametrize(
    ("does", "frame"),
    [
        (
            "_note_phone_change",
            {
                "type": "add_model",
                "label": "Local",
                "description": "one",
                "base_url": "http://127.0.0.1:9/v1",
                "slug": "one",
            },
        ),
        ("send_to_device", {"type": "set_device_trust", "full_trust": True}),
        ("_tell_kept_files", {"type": "get_setup_state"}),
    ],
)
async def test_an_answer_is_not_older_than_what_went_out_before_it(
    tmp_path: Path, fleet: Fleet, monkeypatch: pytest.MonkeyPatch, does: str, frame: dict[str, Any]
) -> None:
    """TD-5569: a verb that sends something else first, and just then another setting changes."""
    monkeypatch.setattr(store_recovery, "_KEPT", [])
    daemon = await fleet.start(tmp_path / "d")
    owner = daemon.ws_server if does == "send_to_device" else daemon
    first = getattr(owner, does)

    async def and_then_a_change(*args: Any, **kwargs: Any) -> None:
        await first(*args, **kwargs)
        daemon.coworker_enabled = False
        await daemon._tell_windows_the_setup(exclude=None)

    if does == "send_to_device":
        device, _key = daemon.remote_devices.add("Tablet", kind="phone")
        frame = {**frame, "device_id": device.id}
    async with window(daemon, ["machines"]) as one, window(daemon, ["machines"]) as two:
        monkeypatch.setattr(owner, does, and_then_a_change)
        if does == "_tell_kept_files":
            (tmp_path / "d" / "pins.yaml").write_text("{")
            store_recovery.keep_damaged(tmp_path / "d" / "pins.yaml", "pins")
        await one.send(json.dumps(frame))
        for ws in (one, two):
            assert (await _last(ws, "setup_state"))["coworker_enabled"] is False


async def test_a_switch_turned_in_one_window_shows_in_the_others(
    tmp_path: Path, fleet: Fleet
) -> None:
    """TD-5574: about 25 of them answered only the window that turned them."""
    daemon = await fleet.start(tmp_path / "d")
    glow = {"glow": False, "agent_cursor": True, "show_on_real_display": True}
    policy = {"enabled": False, "mode": "background", "unhide_on_finish": True}
    async with window(daemon) as one, window(daemon) as two:
        for frame, key in (
            ({"type": "set_load_global_memory", "enabled": True}, "load_global_memory"),
            ({"type": "set_cu_indicators", **glow}, "cu_glow"),
            ({"type": "set_cu_policy", **policy}, "cu_enabled"),
            ({"type": "set_coworker", "enabled": False}, "coworker_enabled"),
        ):
            before = await ask(one, {"type": "get_setup_state"}, "setup_state")
            answer = await ask(one, frame, "setup_state")
            assert answer[key] != before[key], frame
            assert (await _told(two, "setup_state"))[key] == answer[key]
            await _quiet(one)
            await _quiet(two)  # once, and not at all for the question before it


async def test_a_phone_gets_its_cut_down_form_of_a_switch(tmp_path: Path, fleet: Fleet) -> None:
    daemon = await fleet.start(tmp_path / "d")
    key = daemon.remote_devices.add("Pixel")[1]
    async with window(daemon) as one, window(daemon, token=key, path="/phone") as phone:
        full = await ask(one, {"type": "set_load_global_memory", "enabled": True}, "setup_state")
        cut = await _told(phone, "setup_state")
    assert cut["load_global_memory"] is True
    assert "remote_devices" in full and "remote_devices" not in cut


async def test_computer_use_stopped_in_one_window_shows_in_the_others(
    tmp_path: Path, fleet: Fleet
) -> None:
    """TD-5574: the watch of the stop file sees no change, so nobody told them."""
    daemon = await fleet.start(tmp_path / "d")
    async with window(daemon) as one, window(daemon) as two:
        for killed in (True, False):
            answer = await ask(one, {"type": "set_cu_kill", "killed": killed}, "cu_kill_state")
            told = await _told(two, "cu_kill_state")
            assert (answer["killed"], told["killed"]) == (killed, killed)
        # Both at once: whatever each is told last is how it is.
        await asyncio.gather(
            one.send(json.dumps({"type": "set_cu_kill", "killed": True})),
            two.send(json.dumps({"type": "set_cu_kill", "killed": False})),
        )
        ends = [(await _last(ws, "cu_kill_state"))["killed"] for ws in (one, two)]
        assert ends == [daemon._cu_killed] * 2
