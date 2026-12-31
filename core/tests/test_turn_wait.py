"""Long commands go on in the background, the agent waits for them, and is woken (TD-5602).

- A command that reaches its time limit goes on as a background job, whoever ran it.
- ``wait_for`` keeps the turn open without a model call until the command ends, the time
  comes, the person writes or presses Go on now, or Stop. A restart goes on waiting.
- A command that ends while nobody waits for it is told: to the turn that runs, or in one
  that the app starts.
- What nobody would read or stop any more is stopped: at the end of a scheduled run, of an
  unattended run and of a helper, and after a crash.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from tests.chat_turns import GOAL
from tests.machine_helpers import ask, eventually, loopback_serve, window
from tests.test_between_steps import _hold
from tests.test_goes_on import _asked, _chat, _crash, _of, _place, _results, quiet
from tests.test_goes_on import _daemon as _any_daemon
from tests.test_server_wait import _call, _ended, _say, _turns, _until
from tstd.app_goal import sent_by_app, words_of
from tstd.approval_record import TST_DESK
from tstd.chat_history import history_before_window
from tstd.compaction import is_window_turn
from tstd.daemon import Daemon
from tstd.left_processes import LeftProcess, began, end_left
from tstd.protocol import (
    AssistantModel,
    ShellJobInfo,
    ShellJobs,
    TurnCard,
    TurnWait,
    UserTurn,
)
from tstd.provider import content_as_text
from tstd.session import Session, SessionRunner
from tstd.shell_jobs import MAX_RUNNING_JOBS
from tstd.tools import create_registry
from tstd.tools.delegate import worker_child_registry
from tstd.tools.results import HandlerRefusal
from tstd.tools.shell import run_shell
from tstd.tools.wait_for import wait_for

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX commands")

#: Runs until the file ``go`` is there, and says which process it is.
_UNTIL_GO = "echo $$ > pid.txt; while [ ! -f go ]; do sleep 0.05; done; echo built; exit 3"
_SERVER = "echo $$ > server.txt; sleep 60"


@pytest.fixture(autouse=True)
def _loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("tstd.ws.serve", loopback_serve())


@pytest.fixture
def work(tmp_path: Path) -> Path:
    folder = tmp_path / "ws"
    folder.mkdir()
    return folder


def _daemon(data: Path, script: list[Any]) -> Any:
    """One model for every step, and the turn alone, without the app's own questions."""
    config = quiet()
    config.tier("worker").slug = "test-brain"
    return _any_daemon(data, script, config=config)


def _long(command: str = _UNTIL_GO) -> Any:
    """A command that is still running when its time is over."""
    return _call("shell", command=command, timeout_secs=1)


def _waits(session: Session) -> list[TurnWait]:
    return _of(session, TurnWait)


async def _waiting(session: Session) -> None:
    await _until(lambda: _waits(session)[-1:] != [] and _waits(session)[-1].waiting is not None, 30)


def _calls(session: Session) -> int:
    return len(_of(session, AssistantModel))


def _read(session: Session) -> list[str]:
    """What the agent has read, message by message."""
    return [content_as_text(m.content) for m in session.conversation if m.role != "assistant"]


def _runs(file: Path) -> bool:
    try:
        os.kill(int(file.read_text()), 0)
    except (FileNotFoundError, ProcessLookupError, ValueError):
        return False
    return True


# ── a command that outlives its time ─────────────────────────────────────


async def test_a_build_outlives_its_time_and_is_waited_for(tmp_path: Path, work: Path) -> None:
    script = [_long(), _call("wait_for", job_id="job-1", why="the build"), _say("It is built.")]
    async with _daemon(tmp_path / "d", script) as (daemon, _):
        chat = await _asked(daemon, work, "Build it.")
        await _waiting(chat)
        asked = _calls(chat)
        shown = _waits(chat)[-1].waiting
        assert shown is not None and shown.job_id == "job-1" and shown.why == "the build"
        assert shown.command == _UNTIL_GO and shown.until is None
        await asyncio.sleep(0.5)
        assert chat.at_work and not _turns(chat) and _calls(chat) == asked == 2
        kept = _place(tmp_path / "d", chat.id)
        assert kept is not None and kept["wait_for"]["job_id"] == "job-1"
        (work / "go").touch()
        assert not (await _ended(chat, 1)).failed
        moved, waited = _results(chat)
        assert "still running after 1s — moved to background job job-1" in moved[0]
        assert waited[0].startswith("job-1: exited with code 3\n") and "built" in waited[0]
        assert [(w.waiting is not None, w.woken_by) for w in _waits(chat)] == [
            (True, None),
            (False, "job"),
        ]
        await asyncio.sleep(0.3)
        assert len(_turns(chat)) == 1, "the agent had read it: nothing wakes it once more"


async def test_a_command_goes_on_also_when_eight_run_already(tmp_path: Path) -> None:
    chat = Session(str(tmp_path))
    for _ in range(MAX_RUNNING_JOBS):
        await run_shell(chat, "sleep 60", background=True)
    with pytest.raises(HandlerRefusal):
        await run_shell(chat, "sleep 60", background=True)
    moved = await run_shell(chat, "sleep 60", timeout_secs=1)
    assert "moved to background job job-9" in moved
    await chat.shell_jobs.stop_all()


# ── what ends a wait ─────────────────────────────────────────────────────


async def test_a_time_ends_it(tmp_path: Path, work: Path) -> None:
    script = [_call("wait_for", minutes=0.01, why="the mail"), _say("Now I look.")]
    async with _daemon(tmp_path / "d", script) as (daemon, _):
        chat = await _asked(daemon, work, "Look again in a moment.")
        await _ended(chat, 1)
        assert _results(chat)[0][0].startswith("The time is up: it is 20")
        first = _waits(chat)[0].waiting
        assert first is not None and first.until is not None and first.job_id is None
        assert _waits(chat)[-1].woken_by == "time"


async def test_what_the_person_writes_meanwhile_joins_the_turn(tmp_path: Path, work: Path) -> None:
    script = [
        _long(),
        _call("wait_for", job_id="job-1", minutes=30, why="the build"),
        _say("Blue it is. The build goes on."),
    ]
    async with _daemon(tmp_path / "d", script) as (daemon, _):
        chat = await _asked(daemon, work, "Build it.")
        await _waiting(chat)
        await chat.add_user_message("Make it blue.")
        await _ended(chat, 1)
        said = _results(chat)[-1][0]
        assert said.startswith("The user wrote, so the wait ended after ")
        assert "It would have lasted until 20" in said and "job-1: running" in said
        assert _read(chat)[-1].startswith("Make it blue.")
        assert _of(chat, UserTurn)[-1].steer is not None
        assert _waits(chat)[-1].woken_by == "message"
        assert _runs(work / "pid.txt"), "the command goes on"


async def test_a_message_that_waited_already_is_read_at_once(tmp_path: Path, work: Path) -> None:
    script = [
        _call("shell", command="while [ ! -f wrote ]; do sleep 0.05; done"),
        _call("wait_for", minutes=30, why="the mail"),
        _say("Blue it is."),
    ]
    async with _daemon(tmp_path / "d", script) as (daemon, _):
        chat = await _asked(daemon, work, "Wait for the mail.")
        await _until(lambda: _calls(chat) == 1 and bool(chat.steering_turn))
        await chat.add_user_message("Make it blue.")
        (work / "wrote").touch()
        await _ended(chat, 1)
        assert _waits(chat)[-1].woken_by == "message" and len(_turns(chat)) == 1


async def test_go_on_now_ends_it_and_the_command_goes_on(tmp_path: Path, work: Path) -> None:
    script = [_long(), _call("wait_for", job_id="job-1", why="the build"), _say("On I go.")]
    async with _daemon(tmp_path / "d", script) as (daemon, _):
        chat = await _asked(daemon, work, "Build it.")
        press = json.dumps({"type": "end_wait", "session_id": chat.id})
        refused = await daemon._handle_message(press, None)
        assert refused is not None and json.loads(refused)["code"] == "nothing_waits"
        await _waiting(chat)
        assert await daemon._handle_message(press, None) is None
        await _ended(chat, 1)
        assert _results(chat)[-1][0].startswith("The user pressed Go on now after ")
        assert _waits(chat)[-1].woken_by == "go_on" and _runs(work / "pid.txt")


async def test_stop_ends_the_wait_and_the_command_waited_for(tmp_path: Path, work: Path) -> None:
    script = [
        _call("shell", command=_SERVER, background=True),
        _long(),
        _call("wait_for", job_id="job-2", why="the build"),
    ]
    async with _daemon(tmp_path / "d", script) as (daemon, _):
        chat = await _asked(daemon, work, "Build it.")
        await _waiting(chat)
        await chat.stop_turn()
        assert (await _ended(chat, 1)).error_code == "stopped"
        assert _waits(chat)[-1].woken_by == "stop"
        assert not _runs(work / "pid.txt") and _runs(work / "server.txt")
        await asyncio.sleep(0.3)
        assert len(_turns(chat)) == 1, "nothing wakes a chat that the person stopped"


async def test_it_needs_a_job_or_a_time(tmp_path: Path) -> None:
    chat = Session(str(tmp_path))
    for wrong in ({}, {"minutes": 0}, {"minutes": float("inf")}, {"job_id": "job-7"}):
        with pytest.raises(HandlerRefusal):
            await wait_for(session=chat, why="x", **wrong)  # type: ignore[arg-type]
    assert not _waits(chat)


async def test_a_job_that_ended_is_not_waited_for(tmp_path: Path) -> None:
    chat = Session(str(tmp_path))
    await run_shell(chat, "echo done", background=True)
    await _until(lambda: chat.shell_jobs.list()[0].status == "exited")
    said = await wait_for(session=chat, job_id="job-1", why="the build")
    assert said.startswith("job-1: exited with code 0\n") and "done" in said


# ── a restart in between ─────────────────────────────────────────────────


async def test_after_a_crash_the_wait_ends_with_the_command_lost(
    tmp_path: Path, work: Path
) -> None:
    script = [_long(), _call("wait_for", job_id="job-1", why="the build")]
    async with _daemon(tmp_path / "d", script) as (daemon, _):
        first = await _asked(daemon, work, "Build it.")
        await _waiting(first)
        await _until(lambda: (tmp_path / "d/sessions" / first.id / "jobs.json").exists())
        copy = _crash(tmp_path / "d", tmp_path / "copy")
        assert _runs(work / "pid.txt")
        async with _daemon(copy, [_long("true"), _say("Built the second time.")]) as (again, _):
            chat = _chat(again, first.id)
            assert not _runs(work / "pid.txt"), "the crash left it, and the start ended it"
            assert not (await _ended(chat, 1)).failed
            lost, new = [out for out, _ in _results(chat)][1:]
            assert lost.startswith("job-1: lost\nTST Desk was restarted while it ran")
            assert new.startswith("exit code: 0")
            assert not (copy / "sessions" / chat.id / "jobs.json").exists()


async def test_after_a_restart_a_time_is_the_same_time(tmp_path: Path, work: Path) -> None:
    script = [_call("wait_for", minutes=0.1, why="the mail")]
    async with _daemon(tmp_path / "d", script) as (daemon, _):
        first = await _asked(daemon, work, "Look again in a moment.")
        await _waiting(first)
        shown = _waits(first)[0].waiting
        assert shown is not None
        until = shown.until
    kept = _place(tmp_path / "d", first.id)
    assert kept is not None and kept["wait_for"]["until"] == until
    async with _daemon(tmp_path / "d", [_say("Now I look.")]) as (daemon, _):
        chat = _chat(daemon, first.id)
        assert not (await _ended(chat, 1)).failed
        assert until is not None and time.time() >= until
        assert [w.waiting.until for w in _waits(chat) if w.waiting] == [until, until]
        assert len(_results(chat)) == 1


async def test_crashes_while_it_waits_never_make_the_turn_wait_for_the_person(
    tmp_path: Path, work: Path
) -> None:
    data = tmp_path / "d"
    script = [_call("wait_for", minutes=0.3, why="the mail")]
    async with _daemon(data, script) as (daemon, _):
        chat = await _asked(daemon, work, "Look again in a moment.")
        await _waiting(chat)
        copy = _crash(data, tmp_path / "copy-0")
    for number in (1, 2):
        async with _daemon(copy, []) as (daemon, _):
            await _waiting(_chat(daemon, chat.id))
            copy = _crash(copy, tmp_path / f"copy-{number}")
    async with _daemon(copy, [_say("Now I look.")]) as (daemon, _):
        last = _chat(daemon, chat.id)
        assert not (await _ended(last, 1)).failed and last.state != "paused"


def test_a_number_that_another_process_has_now_is_let_be() -> None:
    other = subprocess.Popen(["sleep", "60"], start_new_session=True)
    try:
        left = LeftProcess.of(other.pid)
        assert left is not None and left == LeftProcess.read(left.row())
        earlier = {"job_id": "job-1", "pid": other.pid, "born": "another time"}
        assert end_left({"jobs": [earlier, {"pid": 1}, "no row"]}) == 0
        assert other.poll() is None
        assert end_left({"jobs": [{"job_id": "job-1", **left.row()}]}) == 1
        assert other.wait(5) != 0 and began(other.pid) == "" and not left.end()
    finally:
        other.kill()
        other.wait()


# ── a command that ends while nobody waits ───────────────────────────────


async def test_a_turn_that_works_hears_of_it_before_its_next_step(
    tmp_path: Path, work: Path
) -> None:
    # The first one ends while the second runs, however slow the computer is.
    first = "until [ -e go ]; do sleep 0.1; done; echo oh; touch over; exit 4"
    script = [
        _call("shell", command=first, background=True),
        _call("shell", command="touch go; until [ -e over ]; do sleep 0.1; done; sleep 2"),
        _say("The other one failed."),
    ]
    async with _daemon(tmp_path / "d", script) as (daemon, _):
        chat = await _asked(daemon, work, "Do both.")
        await _ended(chat, 1)
        note = _read(chat)[-1]
        assert sent_by_app(note) and not is_window_turn(chat.conversation[-2])
        assert f"job-1: exited with code 4 ({first})" in note
        assert "── its last lines ──\noh" in note
        assert [w.woken_by for w in _waits(chat)] == ["job"] and len(_of(chat, UserTurn)) == 1


async def test_an_ended_turn_is_followed_by_one_of_the_apps(tmp_path: Path, work: Path) -> None:
    script = [_long(), _say("I will go on when it is built."), _say("It is built.")]
    async with _daemon(tmp_path / "d", script) as (daemon, _):
        chat = await _asked(daemon, work, "Build it.")
        await _ended(chat, 1)
        await asyncio.sleep(0.3)
        assert len(_turns(chat)) == 1
        (work / "go").touch()
        await _ended(chat, 2)
        woken = _of(chat, UserTurn)[-1]
        assert woken.from_app and woken.steer is None and not words_of([woken])
        assert woken.content.endswith("has ended with exit code 3.") and "\n" not in woken.content
        note = _read(chat)[-1]
        assert sent_by_app(note) and "── its last lines ──" in note and woken.content in note
        # The chat's older part, which the log no longer has, shows it alike.
        after = [event for event in chat.event_log.all_events if event.seq > woken.seq]
        older = history_before_window(chat.id, chat.conversation, after)
        assert older.messages[-1].from_app and older.messages[-1].text == woken.content
        older = history_before_window(chat.id, chat.conversation, [woken, *after])
        assert older.user_turns == 1 and not any(row.from_app for row in older.messages)
        assert not (tmp_path / "d/sessions" / chat.id / "queued.json").exists()


async def test_a_turn_that_ends_waiting_is_woken_and_asks_for_no_look(
    tmp_path: Path, work: Path
) -> None:
    """Its card says what comes, its row says that it is at work, and has no mark."""

    async def row() -> dict[str, Any]:
        rows = json.loads(await daemon._handle_list_sessions())["sessions"]
        return next(one for one in rows if one["session_id"] == chat.id)

    step = {"content": "Look at the build", "status": "blocked", "note": "It is not built yet"}
    waits = _call("task_list", tasks=[{**step, "waits_for": "The build is running"}], goal=GOAL)
    script = [_long(), waits, _say("I look at it once it is built."), _say("It is built.")]
    async with _daemon(tmp_path / "d", script) as (daemon, _):
        chat = await _asked(daemon, work, "Build it.")
        ended = await _ended(chat, 1)
        assert ended.card == TurnCard(state="waiting", line="The build is running.", wakes=True)
        kept = daemon._session_store.get(chat.id)
        assert kept is not None
        await _until(lambda: kept.card is not None and not chat.turn_in_flight)
        shown = await row()
        assert (shown["busy"], shown["card"], shown["attention"]) == (True, "waiting", None)
        (work / "go").touch()
        await _ended(chat, 2)
        assert _of(chat, UserTurn)[-1].from_app
        await _until(lambda: not chat.turn_in_flight)
        assert not (await row())["busy"]


async def test_nothing_wakes_a_chat_for_a_command_that_was_stopped(
    tmp_path: Path, work: Path
) -> None:
    script = [
        _call("shell", command=_SERVER, background=True),
        _call("shell_job_stop", job_id="job-1"),
        _say("Off."),
    ]
    async with _daemon(tmp_path / "d", script) as (daemon, _):
        chat = await _asked(daemon, work, "Start it and stop it.")
        await _ended(chat, 1)
        await asyncio.sleep(0.3)
        assert len(_turns(chat)) == 1 and not _waits(chat)


async def test_after_stop_the_next_message_brings_the_news(tmp_path: Path, work: Path) -> None:
    script = [
        _call("shell", command=_UNTIL_GO, background=True),
        _call("shell", command="sleep 60"),
        _say("It ended with 3."),
    ]
    async with _daemon(tmp_path / "d", script) as (daemon, _):
        chat = await _asked(daemon, work, "Do both.")
        await _until(lambda: _calls(chat) == 2 and (work / "pid.txt").exists(), 30.0)
        await chat.stop_turn()
        await _ended(chat, 1)
        (work / "go").touch()
        await _until(lambda: bool(chat.shell_jobs.untold()))
        await asyncio.sleep(0.3)
        assert len(_turns(chat)) == 1
        await chat.add_user_message("How is it?")
        await _ended(chat, 2)
        note, asked = _read(chat)[-2:]
        assert "job-1: exited with code 3" in note and asked.startswith("How is it?")


# ── nothing is left running where nobody stays ───────────────────────────


async def test_a_scheduled_run_starts_a_server_and_leaves_nothing_running(
    tmp_path: Path, work: Path
) -> None:
    look = "while [ ! -s server.txt ]; do sleep 0.05; done; kill -0 $(cat server.txt)"
    script = [
        _call("shell", command=_SERVER, background=True),
        _call("shell", command=look),
        _say("The server answers."),
    ]
    async with _daemon(tmp_path / "d", script) as (daemon, _):
        result = await daemon._scheduled_run_turn(work, "Start it and test it.")
        assert result.session_id is not None
        chat = _chat(daemon, result.session_id)
        started, tested = [out for out, _ in _results(chat)]
        assert "It stops when this run ends." in started and tested.startswith("exit code: 0")
        assert [job.status for job in _of(chat, ShellJobs)[-1].jobs] == ["stopped"]
        assert not _runs(work / "server.txt") and len(_turns(chat)) == 1


async def test_a_helper_leaves_nothing_running(tmp_path: Path, work: Path) -> None:
    script = [
        _call("delegate", task="Start the server and look at it."),
        _call("shell", command=_SERVER, background=True),
        _call("wait_for", minutes=0.01, why="the server"),
        _say("It runs."),
        _say("The helper looked."),
    ]
    async with _daemon(tmp_path / "d", script) as (daemon, _):
        chat = await _asked(daemon, work, "Let a helper look.")
        await _ended(chat, 1)
        assert (work / "server.txt").exists() and not _runs(work / "server.txt")
        assert not _waits(chat), "a helper's wait is not the chat's"
        assert not (tmp_path / "d/sessions" / chat.id / "jobs.json").exists()


async def test_an_unattended_run_leaves_nothing_running(work: Path) -> None:
    async def run(session: Session) -> None:
        await run_shell(session, _SERVER, background=True)
        await _until((work / "server.txt").exists)

    chat = Session(str(work))
    await SessionRunner(chat, run).start()
    await _until(lambda: chat.state == "complete")
    assert [job.status for job in chat.shell_jobs.list()] == ["stopped"]
    assert not _runs(work / "server.txt")


def test_a_helper_with_shell_has_what_its_commands_need() -> None:
    tools = create_registry()
    ours = {"shell_job_output", "wait_for", "shell_job_stop"}
    for kind in ("worker", "research"):
        names = {t.name for t in worker_child_registry(tools, kind).list_tools()}  # type: ignore[arg-type]
        assert ours <= names
    only_reads = worker_child_registry(tools, names=("fs_read",)).list_tools()
    assert [t.name for t in only_reads] == ["fs_read"]


# ── what the chat says of it ─────────────────────────────────────────────


async def test_a_command_the_chat_waits_for_is_work(tmp_path: Path) -> None:
    chat = Session(str(tmp_path))
    await run_shell(chat, "sleep 60", background=True)
    await run_shell(chat, "sleep 60", timeout_secs=1)
    assert not chat.at_work
    server, build = chat.shell_jobs.waited_for("job-1, job-2")
    assert chat.shell_jobs.waited_for("job-1 to end") == [server]
    assert chat.shell_jobs.waited_for("the build") == [build]
    await chat.shell_jobs.leave([build])
    assert chat.at_work and [j.awaited for j in _of(chat, ShellJobs)[-1].jobs] == [False, True]
    await chat.shell_jobs.begin_turn()
    assert not chat.at_work
    await chat.shell_jobs.stop_all()


def _lost(*statuses: str, awaited: bool = False) -> ShellJobs:
    jobs = [
        ShellJobInfo(
            job_id=f"job-{n}",
            command="npm start",
            status=status,  # type: ignore[arg-type]
            started_at=1.0,
            awaited=awaited,
        )
        for n, status in enumerate(statuses, start=1)
    ]
    return ShellJobs(session_id="s", jobs=jobs, seq=1)


async def test_after_a_restart_the_agent_hears_what_it_takes_for_running(tmp_path: Path) -> None:
    chat = Session(str(tmp_path))
    said = AssistantModel(session_id="s", response_id="r", tier="brain", model="m", seq=1)
    log = [_lost("running", "running", "stopped"), said, _lost("running", "exited", "stopped")]
    events = [e.model_copy(update={"seq": n}) for n, e in enumerate(log, start=1)]
    assert not await chat.shell_jobs.restore(events)
    assert [job.status for job in chat.shell_jobs.list()] == ["lost", "exited", "stopped"]
    assert [job.job_id for job in chat.shell_jobs.untold()] == ["job-1", "job-2"]
    assert "job-4" in await run_shell(chat, "true", background=True), "no number comes twice"
    await chat.shell_jobs.stop_all()


async def test_only_a_chat_that_waited_is_woken_by_a_restart(tmp_path: Path, work: Path) -> None:
    for awaited, turns in ((False, 1), (True, 2)):
        data = tmp_path / f"d-{awaited}"
        script = [_call("shell", command=_SERVER, background=True), _say("It runs.")]
        async with _daemon(data, script) as (daemon, _):
            chat = await _asked(daemon, work, "Start it.")
            await _ended(chat, 1)
            if awaited:
                await chat.shell_jobs.leave(chat.shell_jobs.waited_for("job-1"))
        async with _daemon(data, [_say("It is gone.")]) as (daemon, _):
            assert (daemon.session_registry.get(chat.id) is not None) is awaited
            await daemon._ensure_restored(chat.id)
            again = _chat(daemon, chat.id)
            if awaited:
                await _ended(again, 2)
                assert _of(again, UserTurn)[-1].content.endswith("was ended by the restart.")
            await asyncio.sleep(0.3)
            assert len(_turns(again)) == turns
            assert bool(again.shell_jobs.untold()) is not awaited


# ── an update, and the end of all work (TD-5603) ─────────────────────────

_WAITS_AT_THE_END = [_call("shell", command=_UNTIL_GO, background=True), _say("I wait for job-1.")]


async def _left_waiting(daemon: Any, work: Path) -> Session:
    """A chat whose turn is over, and which its command will wake."""
    chat = await _asked(daemon, work, "Build it.")
    await _ended(chat, 1)
    await _until(lambda: not chat.turn_in_flight and (work / "pid.txt").exists())
    await chat.shell_jobs.leave(chat.shell_jobs.waited_for("job-1"))
    return chat


@pytest.mark.parametrize("open_turn", [False, True])
async def test_an_update_waits_for_a_command_the_chat_waits_for(
    tmp_path: Path, work: Path, open_turn: bool
) -> None:
    """A restart would end the command. What comes after it goes on after the restart."""
    data = tmp_path / "d"
    waits = _call("wait_for", job_id="job-1", why="the build")
    script = [_WAITS_AT_THE_END[0], waits] if open_turn else _WAITS_AT_THE_END
    async with _daemon(data, script) as (daemon, mock), window(daemon) as ws:
        if open_turn:
            chat = await _asked(daemon, work, "Build it.")
            await _waiting(chat)
        else:
            chat = await _left_waiting(daemon, work)
        assert chat.at_work and chat.in_a_step
        await ws.send(json.dumps(_hold()))
        await eventually(lambda: daemon._drain.between_steps)
        await asyncio.sleep(0.5)
        assert chat.in_a_step and _runs(work / "pid.txt")
        (work / "go").touch()
        answer = await ask(ws, {"type": "list_sessions"}, "drain_result")
        assert (answer["running"], answer["paused"]) == ([], [chat.id])
        assert chat.held_between_steps and len(mock.calls) == 2
    async with _daemon(data, [_say("It ended with 3.")]) as (daemon, mock):
        again = _chat(daemon, chat.id)
        await _ended(again, 1 if open_turn else 2)
        assert len(mock.calls) == 1 and "job-1: exited with code 3" in "\n".join(_read(again))


async def test_an_update_does_not_wait_for_a_turn_that_waits_for_a_time(
    tmp_path: Path, work: Path
) -> None:
    data = tmp_path / "d"
    script = [_call("wait_for", minutes=20, why="the mail")]
    async with _daemon(data, script) as (daemon, _), window(daemon) as ws:
        chat = await _asked(daemon, work, "Look in 20 minutes.")
        await _waiting(chat)
        first = _waits(chat)[-1].waiting
        assert chat.at_work and not chat.in_a_step
        answer = await asyncio.wait_for(ask(ws, _hold(), "drain_result"), 5)
        assert (answer["running"], answer["paused"]) == ([], [chat.id])
        assert chat.agent_wait is not None
    async with _daemon(data, [_say("I looked.")]) as (daemon, mock):
        again = _chat(daemon, chat.id)
        await _until(lambda: again.agent_wait is not None, 30.0)
        assert first is not None and again.agent_wait is not None
        assert again.agent_wait.until == first.until and mock.calls == []
        assert again.end_wait()
        assert not (await _ended(again, 1)).failed


async def test_at_no_moment_between_the_command_and_its_turn_is_the_chat_idle(
    tmp_path: Path, work: Path
) -> None:
    """An engine whose app is gone would end there."""
    async with _daemon(tmp_path / "d", [*_WAITS_AT_THE_END, _say("Built.")]) as (daemon, _):
        chat = await _left_waiting(daemon, work)
        (work / "go").touch()
        while len(_turns(chat)) < 2:
            assert chat.at_work
            await asyncio.sleep(0)


async def test_a_chat_that_cannot_be_woken_waits_no_more(tmp_path: Path, work: Path) -> None:
    async with _daemon(tmp_path / "d", _WAITS_AT_THE_END) as (daemon, _):
        chat = await _left_waiting(daemon, work)
        (job,) = chat.shell_jobs.list()
        await asyncio.to_thread(work.rename, tmp_path / "elsewhere")
        (tmp_path / "elsewhere" / "go").touch()
        await _until(lambda: job.untold and not chat.at_work)
        assert len(_turns(chat)) == 1


@pytest.mark.parametrize("opened", [True, False])
async def test_the_end_of_all_work_wakes_nobody_after_the_next_start(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch, opened: bool
) -> None:
    """ "Stop everything": also for a chat that this engine has not opened since a crash."""
    data = tmp_path / "d"
    async with _daemon(data, _WAITS_AT_THE_END) as (daemon, _):
        chat = await _left_waiting(daemon, work)
        if opened:
            await daemon._end_all_work(TST_DESK)
            assert not chat.at_work
        else:
            _crash(data, tmp_path / "copy")
    if not opened:
        data = tmp_path / "copy"

        restored = Daemon._ensure_restored

        async def no_look(_self: Daemon) -> int:
            return 0

        async def killed_here(self: Daemon, sid: str) -> Any:
            """The app gives the engine five seconds: it may get no further than this."""
            _crash(data, tmp_path / "killed")
            return await restored(self, sid)

        with monkeypatch.context() as early:
            early.setattr(Daemon, "_survey_waiting", no_look)
            early.setattr(Daemon, "_ensure_restored", killed_here)
            async with _daemon(data, []) as (daemon, mock):
                assert daemon.session_registry.get(chat.id) is None
                await daemon._end_all_work(TST_DESK)
                assert mock.calls == []
        data = tmp_path / "killed"
    async with _daemon(data, []) as (daemon, mock):
        assert daemon.session_registry.get(chat.id) is None
        await daemon._ensure_restored(chat.id)
        again = _chat(daemon, chat.id)
        await asyncio.sleep(0.3)
        assert mock.calls == [] and len(_turns(again)) == 1 and not again.at_work
        assert [job.status for job in again.shell_jobs.untold()] == ["lost"]
    assert not _runs(work / "pid.txt")


async def test_the_clock_cap_does_not_count_the_wait(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Every wait is 90 minutes, in which nothing happens: the clock jumps.
    real, waited = time.time, [0.0]

    async def ninety(*_args: object) -> bool:
        waited[0] += 5400
        return False

    monkeypatch.setattr("time.time", lambda: real() + waited[0])
    monkeypatch.setattr("tstd.server_wait._until", ninety)
    script = [
        _call("wait_for", minutes=90, why="the mail"),
        _call("wait_for", minutes=90, why="the mail"),
        _say("Now I look."),
    ]
    async with _daemon(tmp_path / "d", script) as (daemon, _):
        chat = await _asked(daemon, work, "Look twice.", first=lambda: None)
        chat.boundary_config.caps.wall_clock_hours = 2
        assert not (await _ended(chat, 1)).failed
        assert waited[0] == 10_800 and _turns(chat)[0].duration > 10_800
