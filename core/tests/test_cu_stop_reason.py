"""Why computer use is stopped, shown beside Stopped in the window.

tst-cu-mcp's takeover writes one known line into the stop-file: the person
used the mouse or keyboard, or pressed Escape twice. The daemon maps only
those two lines to a reason code on ``cu_kill_state``; anything else (an
empty file from Stop, the shortcut or ``touch``, or any other text) is a
plain stop, and the file's own text never reaches the window. Every stop-file
here is the default one under the autouse throwaway HOME.
"""

from __future__ import annotations

import ast
import asyncio
import json
import os
import sys
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from tests.machine_helpers import Fleet, recv_until, window
from tstd import cu_stopfile
from tstd.daemon import Daemon
from tstd.desktop import MockDesktopDriver
from tstd.protocol import CuKillState, parse_daemon_event

SAFETY = (
    Path(__file__).resolve().parents[2] / "mcp" / "tst-cu-mcp" / "src" / "tst_cu_mcp" / "safety.py"
)


def _write(text: str) -> Path:
    """Write the stop-file as an outside tool would."""
    path = cu_stopfile.stop_file_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _replace(text: str) -> None:
    """Swap the file whole, as takeover does when a pause becomes a stop."""
    path = cu_stopfile.stop_file_path()
    tmp = path.with_name(".STOP.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


class TestReadReason:
    def test_the_two_takeover_lines_map(self) -> None:
        _write(f"{cu_stopfile.PAUSED_REASON}\n")
        assert cu_stopfile.stop_reason() == "paused"
        _write(f"{cu_stopfile.STOPPED_REASON}\n")
        assert cu_stopfile.stop_reason() == "stopped"

    def test_absent_and_empty_are_a_plain_stop(self) -> None:
        assert cu_stopfile.stop_reason() is None
        _write("")
        assert cu_stopfile.stop_reason() is None

    @pytest.mark.parametrize(
        "text",
        [
            "hello",
            "paused",
            "paused: the person used the mouse",
            cu_stopfile.PAUSED_REASON.upper(),
            f"note\n{cu_stopfile.PAUSED_REASON}\n",
        ],
    )
    def test_any_other_text_is_a_plain_stop(self, text: str) -> None:
        _write(text)
        assert cu_stopfile.stop_reason() is None

    def test_only_the_first_line_counts(self) -> None:
        _write(f"  {cu_stopfile.STOPPED_REASON}  \nanything else\n")
        assert cu_stopfile.stop_reason() == "stopped"

    def test_a_folder_in_its_place_is_a_plain_stop(self) -> None:
        cu_stopfile.stop_file_path().mkdir(parents=True)
        assert cu_stopfile.stop_engaged() is True
        assert cu_stopfile.stop_reason() is None

    @pytest.mark.skipif(
        sys.platform == "win32" or os.geteuid() == 0, reason="needs POSIX modes as a user"
    )
    def test_an_unreadable_file_is_a_plain_stop(self) -> None:
        path = _write(f"{cu_stopfile.PAUSED_REASON}\n")
        path.chmod(0)
        try:
            assert cu_stopfile.stop_reason() is None
        finally:
            path.chmod(0o644)

    def test_state_has_no_reason_while_not_stopped(self) -> None:
        assert cu_stopfile.stop_state() == (False, None)
        _write(f"{cu_stopfile.PAUSED_REASON}\n")
        assert cu_stopfile.stop_state() == (True, "paused")


def _safety_strings() -> dict[str, str]:
    if not SAFETY.is_file():
        pytest.skip("tst-cu-mcp is not checked out beside core")
    found: dict[str, str] = {}
    for node in ast.parse(SAFETY.read_text(encoding="utf-8")).body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            found[node.targets[0].id] = node.value.value
    return found


def test_reasons_match_tst_cu_mcp() -> None:
    """The daemon does not import tst_cu_mcp; the strings are the contract."""
    strings = _safety_strings()
    assert strings["PAUSED_REASON"] == cu_stopfile.PAUSED_REASON
    assert strings["STOPPED_REASON"] == cu_stopfile.STOPPED_REASON


class _Server:
    """Records broadcasts instead of sending them; the rest is the real server."""

    def __init__(self, real: Any) -> None:
        self.real = real
        self.sent: list[str] = []

    async def broadcast(self, payload: str, **_: Any) -> int:
        self.sent.append(payload)
        return 1

    def __getattr__(self, name: str) -> Any:
        return getattr(self.real, name)


def _daemon(tmp_path: Path) -> tuple[Daemon, MockDesktopDriver, _Server]:
    daemon = Daemon(data_dir=tmp_path / "data")
    mock = MockDesktopDriver()
    daemon.desktop_driver = mock
    server = _Server(daemon.ws_server)
    daemon.ws_server = server  # type: ignore[assignment]
    return daemon, mock, server


async def _nth(server: _Server, n: int) -> CuKillState:
    for _ in range(300):
        if len(server.sent) >= n:
            break
        await asyncio.sleep(0.01)
    assert len(server.sent) >= n, server.sent
    event = parse_daemon_event(server.sent[n - 1])
    assert isinstance(event, CuKillState)
    return event


class TestWatcher:
    async def test_a_pause_reaches_the_window_and_becomes_a_stop(self, tmp_path: Path) -> None:
        daemon, mock, server = _daemon(tmp_path)
        watch = asyncio.create_task(daemon._cu_stop_watch(interval=0.01))
        try:
            _write(f"{cu_stopfile.PAUSED_REASON}\n")
            first = await _nth(server, 1)
            assert (first.killed, first.reason) == (True, "paused")
            assert mock.killed is True

            _replace(f"{cu_stopfile.STOPPED_REASON}\n")
            second = await _nth(server, 2)
            assert (second.killed, second.reason) == (True, "stopped")
            assert mock.killed is True

            cu_stopfile.stop_file_path().unlink()
            third = await _nth(server, 3)
            assert (third.killed, third.reason) == (False, None)
        finally:
            watch.cancel()

    async def test_a_line_that_lands_after_the_file_still_reaches_the_window(
        self, tmp_path: Path
    ) -> None:
        daemon, _, server = _daemon(tmp_path)
        watch = asyncio.create_task(daemon._cu_stop_watch(interval=0.01))
        try:
            path = _write("")
            assert (await _nth(server, 1)).reason is None
            path.write_text(f"{cu_stopfile.PAUSED_REASON}\n", encoding="utf-8")
            assert (await _nth(server, 2)).reason == "paused"
        finally:
            watch.cancel()

    @pytest.mark.parametrize("text", ["", "rm -rf / and other words\n"])
    async def test_other_content_is_a_plain_stop_and_never_sent(
        self, tmp_path: Path, text: str
    ) -> None:
        daemon, _, server = _daemon(tmp_path)
        watch = asyncio.create_task(daemon._cu_stop_watch(interval=0.01))
        try:
            _write(text)
            event = await _nth(server, 1)
            await asyncio.sleep(0.05)  # more passes: nothing else is sent
        finally:
            watch.cancel()
        assert (event.killed, event.reason) == (True, None)
        assert len(server.sent) == 1
        assert json.loads(server.sent[0])["reason"] is None
        if text:
            assert "words" not in server.sent[0]


class _Conn:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, payload: str) -> None:
        self.sent.append(payload)


async def _handshake_states(daemon: Daemon) -> list[CuKillState]:
    conn = _Conn()
    await daemon._on_handshake(conn)
    events = [parse_daemon_event(p) for p in conn.sent if '"cu_kill_state"' in p]
    return [e for e in events if isinstance(e, CuKillState)]


async def _set_kill(daemon: Daemon, killed: bool) -> CuKillState:
    raw = await daemon._handle_message(json.dumps({"type": "set_cu_kill", "killed": killed}), None)
    assert raw is not None
    event = parse_daemon_event(raw)
    assert isinstance(event, CuKillState)
    return event


class TestWindow:
    async def test_a_new_window_hears_why(self, tmp_path: Path) -> None:
        daemon, _, server = _daemon(tmp_path)
        watch = asyncio.create_task(daemon._cu_stop_watch(interval=0.01))
        try:
            _write(f"{cu_stopfile.STOPPED_REASON}\n")
            await _nth(server, 1)
        finally:
            watch.cancel()
        states = await _handshake_states(daemon)
        assert [(s.killed, s.reason) for s in states] == [(True, "stopped")]

    async def test_stop_from_the_window_is_plain_and_resume_clears_the_reason(
        self, tmp_path: Path
    ) -> None:
        daemon, _, server = _daemon(tmp_path)
        stopped = await _set_kill(daemon, True)
        assert (stopped.killed, stopped.reason) == (True, None)
        assert (await _nth(server, 1)).reason is None  # what the other windows are told

        watch = asyncio.create_task(daemon._cu_stop_watch(interval=0.01))
        try:
            _replace(f"{cu_stopfile.PAUSED_REASON}\n")
            assert (await _nth(server, 2)).reason == "paused"
        finally:
            watch.cancel()

        resumed = await _set_kill(daemon, False)
        assert (resumed.killed, resumed.reason) == (False, None)
        assert not cu_stopfile.stop_file_path().exists()
        assert await _handshake_states(daemon) == []


@pytest.fixture
async def fleet(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Fleet]:
    made = Fleet(monkeypatch)
    try:
        yield made
    finally:
        await made.close()


async def test_a_reason_left_from_before_start_shows_at_once(tmp_path: Path, fleet: Fleet) -> None:
    _write(f"{cu_stopfile.PAUSED_REASON}\n")
    daemon = await fleet.start(tmp_path / "d")
    async with window(daemon) as ws:
        state = await recv_until(ws, lambda f: f.get("type") == "cu_kill_state")
    assert state["killed"] is True
    assert state["reason"] == "paused"


async def test_a_window_that_comes_first_is_told_of_a_stop_from_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TD-5574: the file was read after the door opened. A window that came in between was
    told nothing, and the watch saw no change to tell it later."""
    _write(f"{cu_stopfile.STOPPED_REASON}\n")
    real = cu_stopfile.stop_state

    def slowly() -> Any:
        time.sleep(1.0)
        return real()

    monkeypatch.setattr(cu_stopfile, "stop_state", slowly)
    fleet = Fleet(monkeypatch)
    try:
        async with window(await fleet.start(tmp_path / "data")) as ws:
            told = await recv_until(ws, lambda f: f["type"] == "cu_kill_state")
    finally:
        await fleet.close()
    assert (told["killed"], told["reason"]) == (True, "stopped")
