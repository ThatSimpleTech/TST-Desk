"""The engine that outlives its window, and the end of all work (TD-5603, engine half).

The loop, the socket and the files are the real ones; the model is a stand-in, and whether the
app's process lives is what the test says.
"""

from __future__ import annotations

import asyncio
import fcntl
import json
import os
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from tests.machine_helpers import ask, hello, loopback_serve, recv, window
from tests.test_between_steps import _RELEASE, _hold, _idle, _in_a_step, _model, _send
from tests.test_goes_on import (
    Model,
    Thinking,
    _asked,
    _chat,
    _crash,
    _daemon,
    _ended,
    _of,
    _place,
    quiet,
)
from tests.test_job_goes_on import SLOT, _at_work, _job, _save
from tests.test_run_goes_on import SLOW, Check, _kept, _run
from tests.test_server_wait import _call, _say, _turns, _until
from tstd import __version__, cli
from tstd.daemon import Daemon
from tstd.data_dir_lock import DataDirLock, app_is_open
from tstd.mock import MockProvider, Script
from tstd.peer_policy import PeerView
from tstd.protocol import QueuedMessages, TurnComplete, UserTurn
from tstd.provider import ChatMessage, content_as_text
from tstd.scheduler.cut import run_chats
from tstd.scheduler.history import list_runs
from tstd.scheduler.slot import CUT_OFF
from tstd.session import Session


@pytest.fixture(autouse=True)
def _loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("tstd.ws.serve", loopback_serve())


@pytest.fixture
def work(tmp_path: Path) -> Path:
    folder = tmp_path / "ws"
    folder.mkdir()
    return folder


class App:
    """The app that started the engine."""

    alive = True


@pytest.fixture
def app(monkeypatch: pytest.MonkeyPatch) -> App:
    made = App()
    monkeypatch.setattr("tstd.daemon._parent_alive", lambda _pid: made.alive)
    return made


@asynccontextmanager
async def _engine(
    data: Path, model: Model | list[Script] = _model, *, outlive: bool = True
) -> AsyncIterator[tuple[Daemon, asyncio.Task[None]]]:
    mock = (
        MockProvider(sequences={"test-brain": model})
        if isinstance(model, list)
        else Thinking(model)
    )
    daemon = Daemon(data_dir=data, provider=mock, parent_pid=1, outlive=outlive)
    daemon.skip_all_approvals = True
    daemon.config = quiet()
    daemon._parent_poll_interval = 0.02
    task = asyncio.create_task(daemon.run())
    try:
        await asyncio.wait_for(daemon._restore_done.wait(), 60)
        yield daemon, task
    finally:
        daemon._shutdown_event.set()
        await asyncio.wait_for(task, 60)


async def _still_runs(task: asyncio.Task[None]) -> None:
    await asyncio.sleep(0.3)
    assert not task.done()


# ── Without its app ──────────────────────────────────────────────────────


async def test_work_ends_well_without_the_app_and_then_the_engine_ends(
    tmp_path: Path, work: Path, app: App
) -> None:
    async with _engine(tmp_path / "d") as (daemon, task):
        chat = await _in_a_step(daemon, work)
        app.alive = False
        await _still_runs(task)
        (work / "go").touch()
        assert not (await _ended(chat, 1)).failed
        await asyncio.wait_for(task, 30)
        assert daemon._shutdown_reason == "host_gone"
        assert not (tmp_path / "d" / "port.json").exists()
    assert (work / "log.txt").read_text() == "begun\ndone\n"


async def test_with_nothing_to_do_it_ends_at_once(tmp_path: Path, work: Path, app: App) -> None:
    async with _engine(tmp_path / "d") as (daemon, task):
        await _idle(daemon, work)
        await _still_runs(task)
        app.alive = False
        await asyncio.wait_for(task, 30)


async def test_a_window_that_is_connected_keeps_it(tmp_path: Path, work: Path, app: App) -> None:
    async with _engine(tmp_path / "d") as (daemon, task):
        async with window(daemon):
            app.alive = False
            await _still_runs(task)
        await asyncio.wait_for(task, 30)


async def test_only_who_is_at_this_computer_is_a_window(tmp_path: Path, work: Path) -> None:
    async with _engine(tmp_path / "d") as (daemon, _):
        peers: dict[Any, PeerView] = daemon.ws_server._peers
        for view, here in (
            (PeerView(remote=True, machine=False, viewer=True, phone=True), False),
            (PeerView(remote=True, machine=True, viewer=True), False),
            (PeerView(remote=False, machine=False, viewer=True), True),
        ):
            peers.clear()
            peers["one"] = view
            assert daemon.ws_server.used_here() is here
        peers.clear()


async def test_a_job_and_a_chat_that_waits_keep_it(tmp_path: Path, work: Path, app: App) -> None:
    async with _engine(tmp_path / "d") as (daemon, task):
        assert daemon._in_flight.claim("a job")
        app.alive = False
        await _still_runs(task)
        chat = await _idle(daemon, work)
        daemon._drain.hold_for(60, between_steps=True)
        await chat.add_user_message("hello")
        await _until(lambda: chat.held_between_steps)
        daemon._in_flight.release("a job")
        await _still_runs(task)
        daemon._drain.hold_for(0)
        await asyncio.wait_for(task, 30)
        assert not _turns(chat)[0].failed


async def test_what_a_start_finds_open_goes_on_first(tmp_path: Path, work: Path, app: App) -> None:
    async with _engine(tmp_path / "d") as (daemon, _):
        chat = await _in_a_step(daemon, work)
        _crash(tmp_path / "d", tmp_path / "copy")
        (work / "go").touch()
        await _ended(chat, 1)
    app.alive = False
    async with _engine(tmp_path / "copy") as (daemon, task):
        again = _chat(daemon, chat.id)
        assert not (await _ended(again, 1)).failed
        await asyncio.wait_for(task, 30)


async def test_without_the_option_it_ends_with_the_app_as_before(
    tmp_path: Path, work: Path, app: App
) -> None:
    async with _engine(tmp_path / "d", outlive=False) as (daemon, task):
        said = json.loads((tmp_path / "d" / "port.json").read_text())
        assert set(said) == {"port", "token", "pid"}
        await _in_a_step(daemon, work)
        app.alive = False
        (work / "go").touch()
        await asyncio.wait_for(task, 30)


async def test_it_says_that_it_stays_and_which_version_it_is(tmp_path: Path) -> None:
    async with _engine(tmp_path / "d") as (daemon, _):
        assert json.loads((tmp_path / "d" / "port.json").read_text())["outlive"] is True
        async with window(daemon) as ws:
            await ws.close()
        from websockets.asyncio.client import connect

        async with connect(f"ws://127.0.0.1:{daemon.ws_server.port}/") as ws:
            await ws.send(hello(daemon.ws_server.token))
            assert (await recv(ws))["engine_version"] == __version__


# ── The end of all work ──────────────────────────────────────────────────


async def _stop_all(daemon: Daemon) -> None:
    async with window(daemon) as ws:
        await ws.send(json.dumps({"type": "shutdown", "stop_work": True}))
        await asyncio.wait_for(daemon._shutdown_event.wait(), 10)


async def _nothing_comes_back(data: Path, *chats: str) -> None:
    called: list[ChatMessage] = []

    def model(messages: list[ChatMessage]) -> Script:
        called.extend(messages)
        return _say("I went on.")

    async with _daemon(data, model) as (daemon, _):
        for sid in chats:
            await daemon._ensure_restored(sid)
        await asyncio.sleep(0.3)
        assert not called
        for sid in chats:
            chat = _chat(daemon, sid)
            assert not chat.at_work and _place(data, sid) is None
            (end,) = _of(chat, TurnComplete)
            assert (end.error_code, end.failed) == ("stopped", False)


async def test_every_turn_ends_as_by_stop_and_none_comes_back(tmp_path: Path, work: Path) -> None:
    data = tmp_path / "d"

    def model(messages: list[ChatMessage]) -> Script:
        said = [content_as_text(m.content).split("\n")[0] for m in messages if m.role == "user"]
        return _call("shell", command="echo hi") if said == ["a card"] else _model(messages)

    async with _engine(data, model) as (daemon, task):
        works = await _in_a_step(daemon, work)
        await works.add_user_message("and then this")
        daemon.skip_all_approvals = False
        asks = await _asked(daemon, work, "a card")
        await _until(lambda: asks.state == "awaiting_approval")
        stands = await _idle(daemon, work)
        async with window(daemon) as ws:
            await ask(ws, {**_hold(), "timeout_s": 0}, "drain_result")
            await _send(ws, stands.id, "stay")
            await _until(lambda: stands.held_between_steps)
            await ask(ws, _RELEASE, "drain_result")
            await ask(ws, {**_hold(), "timeout_s": 0}, "drain_result")
        await _stop_all(daemon)
        await asyncio.wait_for(task, 30)
        assert not (work / "go").exists() and "done" not in (work / "log.txt").read_text()
    await _nothing_comes_back(data, works.id, asks.id, stands.id)


async def test_a_message_behind_the_stopped_turn_waits_for_send(tmp_path: Path, work: Path) -> None:
    data = tmp_path / "d"
    async with _engine(data) as (daemon, task):
        chat = await _in_a_step(daemon, work)
        async with window(daemon) as ws:
            await _send(ws, chat.id, "and then this")
            await ask(ws, {**_hold(), "timeout_s": 0}, "drain_result")
            await _send(ws, chat.id, "and this")
        await _stop_all(daemon)
        await asyncio.wait_for(task, 30)
        assert [e.content for e in _of(chat, UserTurn)] == ["work"]
    await _nothing_comes_back(data, chat.id)
    async with _daemon(data, _model) as (daemon, _):
        await daemon._ensure_restored(chat.id)
        again = _chat(daemon, chat.id)
        assert [m.display for m in again.held_messages] == ["and then this", "and this"]
        assert [m.content for m in _of(again, QueuedMessages)[-1].messages] == [
            "and then this",
            "and this",
        ]
        await again.send_held(again.held_messages[0].id)
        assert not (await _ended(again, 2)).failed


@pytest.mark.parametrize("opened", [True, False], ids=["open", "not opened yet"])
async def test_a_message_between_two_turns_waits_for_send_too(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch, opened: bool
) -> None:
    """Without the end of all work it would begin by itself (TD-5587)."""
    data = tmp_path / "d"
    async with _engine(data) as (daemon, task):
        chat = await _asked(daemon, work, "hello")
        await _ended(chat, 1)
        await _until(lambda: not chat.at_work)
        chat.worktree_ready = asyncio.Event()  # the loop takes no message
        await chat.add_user_message("and then this")
        if opened:
            await _stop_all(daemon)
            await asyncio.wait_for(task, 30)
        else:
            _crash(data, tmp_path / "copy")
    if not opened:
        data = tmp_path / "copy"
        await _stopped_before_it_is_opened(data, chat.id, monkeypatch)
    chat = await _asks_nobody(data, chat.id)
    assert [m.display for m in chat.held_messages] == ["and then this"]


async def _stopped_before_it_is_opened(
    data: Path, sid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def looks_long(self: Daemon) -> int:
        await self._shutdown_event.wait()
        return 0

    with monkeypatch.context() as slow:
        slow.setattr(Daemon, "_survey_waiting", looks_long)
        daemon = Daemon(data_dir=data, provider=Thinking(_model))
        daemon.config = quiet()
        task = asyncio.create_task(daemon.run())
        await _until(lambda: daemon.ws_server.port != 0 and sid in daemon._restore_pending)
        await _stop_all(daemon)
        await asyncio.wait_for(task, 30)


async def test_a_chat_that_this_engine_has_not_opened_does_not_come_back(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The app starts an engine only to end what stands on the disk ("Stop everything")."""
    async with _engine(tmp_path / "d") as (daemon, _):
        chat = await _in_a_step(daemon, work)
        _crash(tmp_path / "d", tmp_path / "copy")
        (work / "go").touch()
        await _ended(chat, 1)
    assert _place(tmp_path / "copy", chat.id) is not None
    await _stopped_before_it_is_opened(tmp_path / "copy", chat.id, monkeypatch)
    await _nothing_comes_back(tmp_path / "copy", chat.id)


async def _under_way(data: Path, chat: Session) -> None:
    """Its turn has its place and its point for the undo: a quit waits for a point that is
    only half written, on a slow disk longer than an engine may take to end."""
    await _until(lambda: _place(data, chat.id) is not None, 20)
    undo = chat.undo
    assert undo is not None
    await _until(lambda: undo._turn is not None, 20)
    await undo.settle()


async def _asks_nobody(data: Path, sid: str) -> Session:
    """The chat as the next start finds it. No model is called for anything."""
    async with _daemon(data, []) as (daemon, mock):
        await daemon._ensure_restored(sid)
        await asyncio.sleep(0.5)
        chat = _chat(daemon, sid)
        assert not mock.calls and not chat.at_work and _place(data, sid) is None
        return chat


@pytest.mark.parametrize("where", ["in a turn", "between two turns"])
async def test_an_unattended_run_ends_too(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    async def tell(_config: object, _message: str) -> None:
        return None

    monkeypatch.setattr("tstd.daemon.notify_autonomy_stop", tell)
    data, check = tmp_path / "d", Check(holds=True)
    model = [SLOW] if where == "in a turn" else [_say("Done.")]
    async with _engine(data, model) as (daemon, task):
        run = await _run(daemon, work, check, max_iterations=9)
        await (
            _under_way(data, run) if where == "in a turn" else _until(lambda: check.began == 1, 20)
        )
        assert _kept(data, run.id) is not None
        await _stop_all(daemon)
        await asyncio.wait_for(task, 30)
    assert _kept(data, run.id) is None
    chat = await _asks_nobody(data, run.id)
    assert not chat.autonomy and len(_of(chat, UserTurn)) == 1


async def test_a_scheduled_run_ends_too(tmp_path: Path, work: Path) -> None:
    data = tmp_path / "d"
    data.mkdir()
    _save(data, work)
    async with _engine(data, [SLOW]) as (daemon, task):
        run = await _at_work(daemon, data)
        await _under_way(data, run)
        await _stop_all(daemon)
        await asyncio.wait_for(task, 30)
    await _the_job_is_over(data, run.id, "stopped before it finished")


async def test_a_scheduled_run_that_was_cut_is_not_taken_up_after_it(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The person ends all work before the new engine has looked for it."""
    data, copy = tmp_path / "d", tmp_path / "copy"
    data.mkdir()
    _save(data, work)
    async with _engine(data, [SLOW]) as (daemon, _):
        run = await _at_work(daemon, data)
        await _under_way(data, run)
        _crash(data, copy)
    assert _job(copy).running is not None
    ends = threading.Event()

    def looks_long(folder: Path) -> list[str]:
        ends.wait(30)
        return run_chats(folder)

    async def surveys_long(self: Daemon) -> int:
        await self._shutdown_event.wait()
        return 0

    with monkeypatch.context() as slow:
        slow.setattr("tstd.daemon.run_chats", looks_long)
        slow.setattr(Daemon, "_survey_waiting", surveys_long)
        daemon = Daemon(data_dir=copy, provider=Thinking(_model))
        daemon.config = quiet()
        task = asyncio.create_task(daemon.run())
        await _until(lambda: daemon.ws_server.port != 0 and run.id in daemon._restore_pending)
        await _stop_all(daemon)
        ends.set()
        await asyncio.wait_for(task, 30)
    await _the_job_is_over(copy, run.id, CUT_OFF)


async def _the_job_is_over(data: Path, sid: str, summary: str) -> None:
    """The run has one line, which says how it ended, and its time isn't run again."""
    assert _job(data).running is None
    await _asks_nobody(data, sid)
    job = _job(data)
    assert (job.next_run != SLOT, job.running, job.last_summary) == (True, None, summary)
    assert [line.summary for line in list_runs(data, job.id)] == [summary]


async def test_a_plain_shutdown_still_leaves_the_work_to_the_next_start(
    tmp_path: Path, work: Path
) -> None:
    data = tmp_path / "d"
    async with _engine(data) as (daemon, task):
        chat = await _in_a_step(daemon, work)
        async with window(daemon) as ws:
            await ws.send(json.dumps({"type": "shutdown"}))
            await asyncio.wait_for(task, 30)
        assert _place(data, chat.id) is not None


# ── tst stop ─────────────────────────────────────────────────────────────


async def _tst_stop(data: Path) -> int:
    """The real entry point, on its own thread: it runs its own event loop."""
    return await asyncio.to_thread(cli.main, ["stop", "--data-dir", str(data)])


async def test_tst_stop_ends_the_engine_and_says_what_it_stopped(
    tmp_path: Path, work: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    async with _engine(tmp_path / "d") as (daemon, task):
        chat = await _in_a_step(daemon, work)
        await _idle(daemon, work)
        assert await _tst_stop(tmp_path / "d") == 0
        await asyncio.wait_for(task, 30)
        assert [e.error_code for e in _of(chat, TurnComplete)] == ["stopped"]
    out = capsys.readouterr().out
    assert "TST Desk's engine has ended. Stopped 1 chat:\n  " in out and "schedule" not in out
    assert await _tst_stop(tmp_path / "d") == 0  # it starts none
    assert "No TST Desk engine is running" in capsys.readouterr().out


async def test_tst_stop_names_the_jobs_that_will_not_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from tstd import cli_stop

    asked = cli_stop._ask

    async def two_jobs(ws: Any, kind: str, answer: str) -> dict[str, Any]:
        if kind != "list_jobs":
            return await asked(ws, kind, answer)
        due = {"next_run": "2030-01-01T09:00:00Z"}
        return {"jobs": [due, due, {**due, "paused": True}, {"next_run": None}]}

    monkeypatch.setattr(cli_stop, "_ask", two_jobs)
    async with _engine(tmp_path / "d") as (_, task):
        assert await _tst_stop(tmp_path / "d") == 0
        await asyncio.wait_for(task, 30)
    out = capsys.readouterr().out
    assert "No chat was at work." in out
    assert "2 jobs on a schedule. They do not run until TST Desk is started." in out


async def test_tst_stop_says_that_the_open_app_starts_an_engine_again(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = tmp_path / "d"
    async with _engine(data) as (_, task):
        assert not app_is_open(data)
        fd = os.open(data / "window.lock", os.O_RDWR | os.O_CREAT)
        assert not app_is_open(data)  # the file stays when the app has ended
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            assert app_is_open(data)
            assert await _tst_stop(data) == 1
        finally:
            os.close(fd)
        await asyncio.wait_for(task, 30)
    assert "starts its engine again" in capsys.readouterr().err


async def test_tst_stop_waits_until_the_folder_is_free(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from tstd import cli_stop

    monkeypatch.setattr(cli_stop, "_END_SECS", 0.5)
    lock = DataDirLock(tmp_path / "d")
    assert lock.try_acquire()
    async with _engine(tmp_path / "d") as (_, task):
        code = await _tst_stop(tmp_path / "d")
        await asyncio.wait_for(task, 30)
    lock.release()
    assert code == 1 and "has not ended" in capsys.readouterr().err
