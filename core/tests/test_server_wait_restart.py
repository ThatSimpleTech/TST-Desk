"""A turn that waits for its model server goes on waiting after a restart.

Two daemons, one after the other, on one data folder. ``crash`` gives the
second one a copy of the folder as it was while the first still ran, which is
what a computer that lost power finds.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from tests.machine_helpers import loopback_serve, recv_until, window
from tests.test_dispatch import make_config
from tests.test_server_wait import DOWN, _call, _ended, _say, _turns, _until, _waits
from tstd.alert_text import message_for
from tstd.config import ModelConfig
from tstd.daemon import Daemon
from tstd.mock import MockProvider, Script
from tstd.protocol import (
    DaemonEvent,
    Drain,
    ProviderRetry,
    RunPermissions,
    RunRule,
    UserTurn,
)
from tstd.provider import content_as_text
from tstd.session import QueuedUserMessage, Session, SessionEventLog
from tstd.session_persist import AppendResult
from tstd.turn_seal import CUT_BY_RESTART, INTERRUPTED_BY_RESTART

pytestmark = pytest.mark.server_wait


@pytest.fixture(autouse=True)
def _waits_until_told(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("tstd.ws.serve", loopback_serve())
    _wait_seconds(monkeypatch, 60.0)


def _wait_seconds(monkeypatch: pytest.MonkeyPatch, seconds: float) -> None:
    monkeypatch.setattr("tstd.server_wait.FIRST_WAIT", seconds)
    monkeypatch.setattr("tstd.server_wait.LONGEST_WAIT", seconds)


@pytest.fixture
def work(tmp_path: Path) -> Path:
    folder = tmp_path / "ws"
    folder.mkdir()
    return folder


@asynccontextmanager
async def _daemon(
    data: Path, *replies: Script, config: ModelConfig | None = None, **others: list[Script]
) -> AsyncIterator[tuple[Daemon, MockProvider]]:
    mock = MockProvider(
        sequences={
            "test-brain": list(replies),
            **{name.replace("_", "-"): scripts for name, scripts in others.items()},
        }
    )
    daemon = Daemon(data_dir=data, provider=mock)
    daemon.skip_all_approvals = True
    daemon.config = config or make_config()
    task = asyncio.create_task(daemon.run())
    try:
        await asyncio.wait_for(daemon._restore_done.wait(), 10)
        yield daemon, mock
    finally:
        daemon._shutdown_event.set()
        await asyncio.wait_for(task, 10)


async def _asked(daemon: Daemon, work: Path, message: QueuedUserMessage | str) -> Session:
    raw = await daemon._start_session(str(work))
    assert raw is not None
    session = daemon.session_registry.get(str(json.loads(raw)["session_id"]))
    assert session is not None
    await session.add_user_message(message)
    return session


async def _row(daemon: Daemon, session_id: str) -> dict[str, Any]:
    rows = json.loads(await daemon._handle_list_sessions())["sessions"]
    return next(row for row in rows if row["session_id"] == session_id)


def _kept(data: Path, session_id: str) -> Any:
    """What a second daemon would read about the wait."""
    text = (data / "sessions.json").read_text(encoding="utf-8")
    return next(r for r in json.loads(text) if r["session_id"] == session_id)["server_wait"]


async def _crashed(data: Path, session_id: str, copy: Path) -> Path:
    """The data folder as a crash in the middle of the wait leaves it."""
    await _until(
        lambda: (
            _kept(data, session_id) is not None
            and any('"provider_retry"' in log.read_text("utf-8") for log in data.rglob("*.jsonl"))
        )
    )
    shutil.copytree(data, copy, ignore=shutil.ignore_patterns("*.tmp"))
    return copy


def _again(daemon: Daemon, session_id: str) -> Session:
    session = daemon.session_registry.get(session_id)
    assert session is not None, "nobody opened the chat, and it is not running"
    return session


@pytest.mark.parametrize("ending", ["stop", "crash"])
@pytest.mark.usefixtures("either_gate")
async def test_a_restart_in_the_middle_of_a_wait_goes_on_waiting_and_finishes(
    tmp_path: Path, work: Path, ending: str
) -> None:
    data = after = tmp_path / "d"
    data.mkdir()
    async with _daemon(data, _call("fs_list", path="."), DOWN) as (daemon, mock):
        first = await _asked(daemon, work, "Read the folder and say what is in it.")
        sid = first.id
        await _until(lambda: bool(_waits(first)))
        before = _waits(first)[0].waiting
        sent = [content_as_text(m.content) for m in mock.calls[1].messages]
        if ending == "crash":
            after = await _crashed(data, sid, tmp_path / "copy")

    async with _daemon(after, DOWN, _say("Nothing is in it.")) as (daemon, mock):
        # Nobody opened the chat: its turn is back, waiting, and not cut off.
        session = _again(daemon, sid)
        assert session.turn_in_flight and session.server_down is not None
        row = await _row(daemon, sid)
        assert row["waiting_for_server"] and row["attention"] is None and row["busy"]
        await asyncio.sleep(0.1)
        assert not mock.calls and not _turns(session)

        # The same outage goes on: the count and its start are the old ones.
        assert session.retry_turn() is None
        await _until(lambda: len(_waits(session)) == 2)
        again = _waits(session)[1].waiting
        assert (again.tries, again.since) == (2, before.since)
        assert [content_as_text(m.content) for m in mock.calls[0].messages] == sent

        assert session.retry_turn() is None
        turn = await _ended(session, 1)
        assert not turn.failed
        assert content_as_text(session.conversation[-1].content) == "Nothing is in it."
        assert not (await _row(daemon, sid))["waiting_for_server"]
        await _until(lambda: _kept(after, sid) is None)

        events = session.event_log.all_events
        assert len([e for e in events if isinstance(e, UserTurn)]) == 1
        assert not [e for e in events if e.type == "turn_retried"]
        said = [text for e in events if (text := message_for(e))]
        assert len([text for text in said if text.startswith("Waiting")]) == 1


async def test_a_stop_while_the_wait_is_being_logged_keeps_it(tmp_path: Path, work: Path) -> None:
    async with _daemon(tmp_path / "d", DOWN) as (daemon, _mock):
        write = daemon._persist_event

        async def slow_disk(session_id: str, event: DaemonEvent) -> AppendResult:
            if isinstance(event, ProviderRetry):
                await asyncio.sleep(0.3)
            return await write(session_id, event)

        daemon._persist_event = slow_disk  # type: ignore[method-assign]
        first = await _asked(daemon, work, "hello")
        await _until(lambda: bool(_waits(first)))
    async with _daemon(tmp_path / "d", _say("Hi.")) as (daemon, _mock):
        session = _again(daemon, first.id)
        assert session.server_down is not None and not _turns(session)


async def test_an_update_does_not_hold_for_a_turn_that_waits(tmp_path: Path, work: Path) -> None:
    """The turn goes on after the restart, so neither a drain nor the stop holds for it."""
    async with _daemon(tmp_path / "d", DOWN) as (daemon, _mock):
        session = await _asked(daemon, work, "hello")
        await _until(lambda: session.server_down is not None)
        started = time.monotonic()
        said = json.loads(await daemon._drain_turns(Drain(timeout_s=60, hold_s=0)))
        assert time.monotonic() - started < 30
        assert (said["drained"], said["running"], said["paused"]) == (False, [], [session.id])
        assert session.turn_in_flight, "the drain ends no turn"


async def test_the_next_try_comes_by_itself_after_a_restart(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its time came while TST Desk was off, so it is asked at once."""
    _wait_seconds(monkeypatch, 0.3)
    data = tmp_path / "d"
    async with _daemon(data, *[DOWN] * 20) as (daemon, _):
        first = await _asked(daemon, work, "hello")
        await _until(lambda: bool(_waits(first)))
    _wait_seconds(monkeypatch, 60.0)
    await asyncio.sleep(0.4)
    async with _daemon(data, _say("Hi.")) as (daemon, _):
        session = _again(daemon, first.id)
        assert not (await _ended(session, 1)).failed


async def test_the_row_says_that_it_waits_while_the_chat_is_taken_up(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A window that is back early asks for the list then, and "no" would take its card away."""
    data = tmp_path / "d"
    async with _daemon(data, DOWN) as (daemon, _):
        first = await _asked(daemon, work, "hello")
        await _until(lambda: bool(_waits(first)))
    said: list[bool] = []

    def looks(name: str) -> None:
        real = getattr(Daemon, name)

        async def look(self: Daemon, *args: Any) -> Any:
            said.append((await _row(self, first.id))["waiting_for_server"])
            result = await real(self, *args)
            said.append((await _row(self, first.id))["waiting_for_server"])
            return result

        monkeypatch.setattr(Daemon, name, look)

    for step in ("_restore_record", "_goes_on", "_attach_session_runtime"):
        looks(step)
    async with _daemon(data) as (daemon, _):
        said.append((await _row(daemon, first.id))["waiting_for_server"])
    assert said == [True] * 7


async def test_a_message_joins_the_turn_after_a_restart(tmp_path: Path, work: Path) -> None:
    data = tmp_path / "d"
    async with _daemon(data, DOWN) as (daemon, _):
        first = await _asked(daemon, work, "Pick a colour.")
        await _until(lambda: bool(_waits(first)))
    async with _daemon(data, _say("Blue it is.")) as (daemon, mock):
        session = _again(daemon, first.id)
        await session.add_user_message("Make it blue.")
        assert not (await _ended(session, 1)).failed
        asked = [content_as_text(m.content) for m in mock.calls[0].messages if m.role == "user"]
        assert "Pick a colour." in asked[0] and "Make it blue." in asked[1]
        await asyncio.sleep(0.05)
        assert not session.turn_in_flight and len(_turns(session)) == 1


async def test_a_run_keeps_only_its_deny_rules_after_a_restart(tmp_path: Path, work: Path) -> None:
    """As a held message does: nobody who gave the wider ones is there any more."""
    data = tmp_path / "d"
    rules = RunPermissions(allow=[RunRule(tool="shell")], deny=[RunRule(tool="fs_write")])
    async with _daemon(data, DOWN) as (daemon, _):
        first = await _asked(
            daemon, work, QueuedUserMessage(display="go", provider="go", run_permissions=rules)
        )
        await _until(lambda: bool(_waits(first)))
    async with _daemon(data) as (daemon, _):
        session = _again(daemon, first.id)
        await _until(lambda: session.run_permissions is not None)
        assert session.run_permissions == RunPermissions(deny=rules.deny)


@pytest.mark.parametrize("ending", ["stop", "crash"])
async def test_a_turn_that_waited_for_a_helper_goes_on(
    tmp_path: Path, work: Path, ending: str
) -> None:
    """The helper is gone. The agent reads that and is asked at once."""
    data = after = tmp_path / "d"
    config = make_config()
    config.presets["test"].worker.slug = "test-brain"  # what the chat itself works with
    async with _daemon(data, _call("delegate", task="read a.txt"), DOWN, config=config) as (
        daemon,
        _,
    ):
        first = await _asked(daemon, work, "look")
        await _until(lambda: first.server_down is not None)
        assert (await _row(daemon, first.id))["waiting_for_server"]
        if ending == "crash":
            after = await _crashed(data, first.id, tmp_path / "copy")
    async with _daemon(after, _say("I looked myself.")) as (daemon, mock):
        session = _again(daemon, first.id)
        assert not (await _ended(session, 1)).failed
        told = content_as_text(mock.calls[0].messages[-1].content)
        assert told.startswith(
            CUT_BY_RESTART if ending == "crash" else "Stopped before finishing: parent cancelled."
        )


def _busy_disk(monkeypatch: pytest.MonkeyPatch) -> None:
    """What a call came to takes a moment to be written, as on a busy computer."""
    real = SessionEventLog.add

    async def add(self: SessionEventLog, event: DaemonEvent) -> Any:
        if event.type == "tool_result":
            await asyncio.sleep(0.2)
        return await real(self, event)

    monkeypatch.setattr(SessionEventLog, "add", add)


def _helper_that_found_something() -> list[Script]:
    look = _call("fs_list", path=".")
    look.narration = "It says 42."
    return [_call("delegate", task="read a.txt"), look, DOWN]


async def test_what_a_helper_had_found_comes_over_a_quit(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also when the disk is busy: the turn has the time to write down what came of its call."""
    _busy_disk(monkeypatch)
    config = make_config()
    config.presets["test"].worker.slug = "test-brain"
    async with _daemon(tmp_path / "d", *_helper_that_found_something(), config=config) as (
        daemon,
        _,
    ):
        first = await _asked(daemon, work, "look")
        await _until(lambda: first.server_down is not None)
    async with _daemon(tmp_path / "d", _say("It says 42.")) as (daemon, mock):
        assert not (await _ended(_again(daemon, first.id), 1)).failed
        told = content_as_text(mock.calls[0].messages[-1].content)
    assert told.startswith("Stopped before finishing: parent cancelled. What it had:")
    assert "It says 42." in told


@pytest.mark.parametrize("quits", [False, True], ids=["alone", "and-quit"])
async def test_a_stop_while_a_helper_waits_holds(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch, quits: bool
) -> None:
    """Nothing is asked after it, also when the app quits before the turn has ended."""
    _busy_disk(monkeypatch)
    config = make_config()
    config.presets["test"].worker.slug = "test-brain"
    data = tmp_path / "d"
    async with _daemon(data, *_helper_that_found_something(), config=config) as (daemon, mock):
        first = await _asked(daemon, work, "look")
        await _until(lambda: first.server_down is not None)
        asked = len(mock.calls)
        await first.stop_turn()
        if not quits:
            await _ended(first, 1)
            await asyncio.sleep(0.1)
            assert not first.turn_in_flight
    assert len(mock.calls) == asked
    async with _daemon(data) as (daemon, mock):
        row = await _row(daemon, first.id)
        assert not row["waiting_for_server"] and not row["busy"]
        assert daemon.session_registry.get(first.id) is None, "nothing takes it up"
        await daemon._ensure_restored(first.id)
        await asyncio.sleep(0.1)
        assert not _again(daemon, first.id).turn_in_flight and not mock.calls


async def test_every_window_hears_that_a_chat_waits_and_that_it_is_over(
    tmp_path: Path, work: Path
) -> None:
    def says(sid: str, waiting: bool) -> Callable[[dict[str, Any]], bool]:
        def check(frame: dict[str, Any]) -> bool:
            return frame["type"] == "session_list" and any(
                row["session_id"] == sid and row["waiting_for_server"] is waiting
                for row in frame["sessions"]
            )

        return check

    async with (
        _daemon(tmp_path / "d", DOWN, _say("Hi.")) as (daemon, _),
        window(daemon, ["machines"]) as ws,
    ):
        session = await _asked(daemon, work, "hello")
        await recv_until(ws, says(session.id, True))
        assert session.retry_turn() is None
        await recv_until(ws, says(session.id, False))


# ── a turn that does not wait on ─────────────────────────────────────────


async def _cut_off(daemon: Daemon, session_id: str) -> None:
    """The chat waits to be opened, and its turn is sealed when it is."""
    assert daemon.session_registry.get(session_id) is None
    row = await _row(daemon, session_id)
    assert row["attention"] == "cut_off" and not row["waiting_for_server"]
    await daemon._ensure_restored(session_id)
    session = _again(daemon, session_id)
    assert [t.error_code for t in _turns(session)] == [INTERRUPTED_BY_RESTART]
    assert not session.turn_in_flight


async def test_a_turn_at_work_again_goes_on_and_does_not_wait(tmp_path: Path, work: Path) -> None:
    """The server answered, and the restart came in the middle of its reply: it is asked
    again at once."""
    data = tmp_path / "d"
    slow = Script(kind="stream", content="one two three four five", chunk_delay=0.5)
    async with _daemon(data, DOWN, slow) as (daemon, _):
        first = await _asked(daemon, work, "hello")
        await _until(lambda: bool(_waits(first)))
        assert first.retry_turn() is None
        await _until(lambda: any(e.type == "assistant_delta" for e in first.event_log.all_events))
        assert first.server_down is None
        assert not (await _row(daemon, first.id))["waiting_for_server"]
    async with _daemon(data, _say("Hi.")) as (daemon, mock):
        session = _again(daemon, first.id)
        assert not (await _ended(session, 1)).failed
        assert len(mock.calls) == 1 and session.server_down is None


async def test_retries_turned_off_end_the_wait_at_the_next_start(
    tmp_path: Path, work: Path
) -> None:
    """The server is asked once more, and what it says ends the turn (TD-5587)."""
    data = tmp_path / "d"
    async with _daemon(data, DOWN) as (daemon, _):
        first = await _asked(daemon, work, "hello")
        await _until(lambda: bool(_waits(first)))
    config = make_config()
    config.provider_retry.max_retries = 0
    async with _daemon(data, DOWN, config=config) as (daemon, mock):
        session = _again(daemon, first.id)
        assert (await _ended(session, 1)).error_code == "service_unavailable"
        assert len(mock.calls) == 1 and session.server_down is None


@pytest.mark.parametrize("kind", ["scheduled_run", "autonomy"])
async def test_the_turn_of_a_job_or_a_run_that_is_gone_is_not_taken_up(
    tmp_path: Path, work: Path, kind: str
) -> None:
    """Nothing on the disk says who sent it. With its job or its charter the turn goes on
    (test_job_goes_on.py, test_run_goes_on.py)."""
    data = tmp_path / "d"
    async with _daemon(data, DOWN) as (daemon, _):
        raw = await daemon._start_session(str(work))
        assert raw is not None
        first = _again(daemon, str(json.loads(raw)["session_id"]))
        setattr(first, kind, True)
        await first.add_user_message("hello")
        await _until(lambda: bool(_waits(first)))
        assert (await _row(daemon, first.id))["waiting_for_server"]
    async with _daemon(data) as (daemon, _):
        await _cut_off(daemon, first.id)


async def test_a_stop_during_the_wait_leaves_nothing_to_take_up(tmp_path: Path, work: Path) -> None:
    data = tmp_path / "d"
    async with _daemon(data, DOWN) as (daemon, _):
        first = await _asked(daemon, work, "hello")
        await _until(lambda: bool(_waits(first)))
        await first.stop_turn()
        await _ended(first, 1)
    async with _daemon(data) as (daemon, _):
        row = await _row(daemon, first.id)
        assert row["attention"] is None and not row["waiting_for_server"] and not row["busy"]
        assert daemon.session_registry.get(first.id) is None
