"""TD-5568: what one window changes in the list, every window shows.

A new chat, a new name, a star, a chat filed away or deleted, a pinned folder,
coworker mode and remote attach were told only to the window that made the
change. Another one showed the old list until it asked.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from websockets.asyncio.client import ClientConnection

from tests.machine_helpers import Fleet, ask, recv, recv_until, window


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


@pytest.mark.parametrize(
    ("frame", "key", "value"),
    [
        ({"type": "set_workspace_pin", "path": "/ws/one", "pinned": True}, None, ["/ws/one"]),
        ({"type": "set_coworker", "enabled": False}, "coworker_enabled", False),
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
