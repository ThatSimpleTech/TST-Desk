"""The computer stays awake while work runs, and only then (TD-5598).

The programs that hold the lock are stand-ins in ``PATH``: each writes down that
it was started, reads the engine's pipe as the real ones' ``cat`` does, and writes
down that it ended. Windows is a stand-in for the part of it that is asked.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import subprocess
import sys
import textwrap
import threading
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from tests.machine_helpers import PHONE_PATH, eventually, loopback_serve, recv, window
from tests.test_dispatch import make_config
from tests.test_server_wait import DOWN
from tests.test_workflow import _Provider
from tstd import questions, stay_awake
from tstd.config import PowerConfig, load_config
from tstd.config_editor_checks import ConfigEditRefused
from tstd.daemon import Daemon
from tstd.mock import MockProvider, Script
from tstd.protocol import (
    ApprovalRequest,
    Question,
    QuestionOption,
    QuestionRequest,
    TurnComplete,
)
from tstd.provider import ChatCompletionRequest
from tstd.session import Session
from tstd.stay_awake import (
    ProgramLock,
    StayAwake,
    ThreadLock,
    is_working,
    lock_commands,
    on_mains,
)

linux = pytest.mark.skipif(sys.platform != "linux", reason="Linux's programs")


# ── when ─────────────────────────────────────────────────────────────


def _chat(**has: Any) -> Session:
    chat = {
        "turn_in_flight": False,
        "at_work": has.get("turn_in_flight", False),
        "review_in_flight": False,
        "side_work_in_flight": False,
        "state": "running",
        "works_beside_question": False,
        "shell_jobs": SimpleNamespace(running=has.pop("commands", 0)),
        "workers": SimpleNamespace(at_work=has.pop("helper", False)),
    }
    return cast(Session, SimpleNamespace(**(chat | has)))


@pytest.mark.parametrize(
    ("has", "awake"),
    [
        ({}, False),
        ({"turn_in_flight": True}, True),
        ({"at_work": True}, True),  # an unattended run that checks its goal between two turns
        ({"at_work": True, "state": "paused"}, False),
        ({"turn_in_flight": True, "state": "awaiting_approval"}, False),
        ({"turn_in_flight": True, "state": "paused"}, False),
        ({"turn_in_flight": True, "state": "awaiting_approval", "helper": True}, True),
        (
            {"turn_in_flight": True, "state": "awaiting_approval", "works_beside_question": True},
            True,
        ),
        ({"turn_in_flight": True, "state": "awaiting_approval", "commands": 1}, True),
        ({"commands": 1}, True),
        ({"review_in_flight": True}, True),
        ({"side_work_in_flight": True}, True),
    ],
)
def test_what_counts_as_work(has: dict[str, Any], awake: bool) -> None:
    assert is_working(_chat(**has)) is awake


async def test_what_goes_on_beside_a_question(tmp_path: Path) -> None:
    """Calls of one reply run at the same time, and a workflow's tasks inside one of them."""
    chat = Session(str(tmp_path))
    await chat.set_state("running")
    asked = [Question(question="Red?", options=[QuestionOption(label=x) for x in ("Yes", "No")])]
    over = {name: asyncio.Event() for name in ("reads", "task", "flow")}

    async def asks(call: str) -> None:
        async with chat.beside():
            await questions.ask(chat, call, asked)

    async def works(name: str) -> None:
        async with chat.beside():
            await over[name].wait()

    async def flow() -> None:
        async with chat.beside():
            await asyncio.gather(asks("q2"), works("task"))
            await over["flow"].wait()

    calls = [asyncio.create_task(each) for each in (asks("q1"), works("reads"), flow())]
    await eventually(lambda: len(chat.pending_questions) == 2)
    assert chat.state == "awaiting_approval"
    assert chat.works_beside_question
    over["reads"].set()
    await eventually(calls[1].done)
    assert chat.works_beside_question, "one task of the workflow works, the other one asks"
    over["task"].set()
    await asyncio.sleep(0.05)
    assert not chat.works_beside_question, "all that is left waits for the person"
    chat.pending_questions["q2"].future.set_result(questions.QuestionReply("declined"))
    await eventually(lambda: len(chat.pending_questions) == 1)
    assert chat.works_beside_question, "the workflow goes on"
    over["flow"].set()
    await eventually(calls[2].done)
    assert not chat.works_beside_question
    chat.pending_questions["q1"].future.set_result(questions.QuestionReply("declined"))
    await asyncio.gather(*calls)
    assert not chat.works_beside_question


async def test_a_question_that_is_asked_alone_leaves_nothing_at_work(tmp_path: Path) -> None:
    chat = Session(str(tmp_path))
    await chat.set_state("running")
    asked = [Question(question="Red?", options=[QuestionOption(label=x) for x in ("Yes", "No")])]
    call = asyncio.create_task(questions.ask(chat, "q1", asked))
    await eventually(lambda: chat.state == "awaiting_approval")
    assert not chat.works_beside_question
    chat.pending_questions["q1"].future.set_result(questions.QuestionReply("declined"))
    await call


DRAINS = {"type": "Battery", "status": "Discharging"}


@pytest.mark.skipif(sys.platform == "win32", reason="Windows is asked, not its files")
@pytest.mark.parametrize(
    ("supplies", "mains"),
    [
        ({}, True),  # a computer with a plug and nothing else
        ({"AC": {"type": "Mains", "online": "1"}}, True),
        ({"AC": {"type": "Mains", "online": "2"}, "BAT0": DRAINS}, True),
        ({"AC": {"type": "Mains", "online": "0"}, "BAT0": DRAINS}, False),
        # Off alone is no battery: a port of a desktop that gives power says it too.
        ({"AC": {"type": "Mains", "online": "0"}}, True),
        ({"usb": {"type": "USB", "online": "0"}}, True),
        ({"ups": {"type": "UPS", "status": "Full"}}, True),  # says nothing of a plug
        ({"ups": {"type": "UPS"}, "BAT0": DRAINS}, False),
        ({"what": {"online": "1"}, "BAT0": DRAINS}, False),
        (
            {
                "AC": {"type": "Mains", "online": "0"},
                "usb": {"type": "USB", "online": "1"},
                "BAT0": {"type": "Battery", "status": "Charging"},
            },
            True,
        ),
        ({"BAT0": DRAINS}, False),
        ({"BAT0": {"type": "Battery"}}, False),  # does not say: taken to drain
        ({"BAT0": DRAINS | {"present": "0"}}, True),  # taken out
        ({"BAT0": {"type": "Battery", "status": "Full"}}, True),
        ({"mouse": DRAINS | {"scope": "Device"}}, True),
        # A USB-C port. It counts only where it takes power.
        ({"usb": {"type": "USB", "online": "1", "role": "[source] sink"}, "BAT0": DRAINS}, False),
        ({"usb": {"type": "USB", "online": "1", "role": "source [sink]"}, "BAT0": DRAINS}, True),
        ({"usb": {"type": "USB", "online": "1"}, "BAT0": DRAINS}, True),
    ],
)
def test_mains_or_battery(tmp_path: Path, supplies: dict[str, dict[str, str]], mains: bool) -> None:
    """What systemd's own ``systemd-ac-power`` answers for the same folders."""
    (listed := tmp_path / "power_supply").mkdir()
    for name, files in supplies.items():
        # As the system has them: a link to the device the supply belongs to.
        supply = tmp_path / "devices" / name / "power_supply" / name
        supply.mkdir(parents=True)
        (listed / name).symlink_to(supply)
        for file, text in files.items():
            if file == "role":
                (supply.parents[1] / "typec" / "port0").mkdir(parents=True)
                (supply.parents[1] / "typec" / "port0" / "power_role").write_text(text + "\n")
            else:
                (supply / file).write_text(text + "\n")
    assert on_mains(listed) is mains
    assert on_mains(tmp_path / "not there") is True


# ── the programs ─────────────────────────────────────────────────────

NAMES = ("gnome-session-inhibit", "kde-inhibit", "systemd-inhibit")


class Programs:
    """The stand-ins, and what each has done."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder / "bin"
        self.folder.mkdir()
        self.log = folder / "told"

    def install(self, name: str, *, refuses: bool = False, does: str = "") -> None:
        does = does or ("exit 1" if refuses else f'cat; echo "{name} ended" >> "{self.log}"')
        text = f'#!/bin/sh\nPATH=/usr/bin:/bin\necho "{name} $*" >> "{self.log}"\n{does}\n'
        (self.folder / name).write_text(text)
        (self.folder / name).chmod(0o755)

    def told(self) -> list[str]:
        return self.log.read_text().splitlines() if self.log.exists() else []

    def held(self) -> set[str]:
        """The stand-ins that run now, those that refuse at once among them."""
        now: set[str] = set()
        for line in self.told():
            name = line.split()[0]
            now = now - {name} if line.endswith(" ended") else now | {name}
        return now


@pytest.fixture
def programs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Programs:
    """No program of this computer is found: only the stand-ins are."""
    made = Programs(tmp_path)
    monkeypatch.setenv("PATH", str(made.folder))
    return made


@linux
async def test_every_program_that_is_there_holds_the_lock_until_it_is_let_go(
    programs: Programs,
) -> None:
    for name in NAMES:
        programs.install(name)
    lock = ProgramLock()
    await lock.take(False)
    await eventually(lambda: programs.held() == set(NAMES))
    await lock.take(False)
    await lock.let_go()
    assert programs.held() == set()
    assert len(programs.told()) == 2 * len(NAMES), "each was started once and ended once"
    await lock.let_go()


@linux
def test_the_persons_own_sleep_and_the_lid_are_left_alone(programs: Programs) -> None:
    for name in NAMES:
        programs.install(name)
    for words in lock_commands(True, 1):
        assert not [word for word in words if "sleep" in word or "lid" in word]
    assert lock_commands(True, 1)[-1][1] == "--what=idle"


def test_macs_program_watches_the_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    assert lock_commands(False, 77) == [["caffeinate", "-s", "-w", "77"]]
    assert lock_commands(True, 77) == [["caffeinate", "-s", "-i", "-w", "77"]]


@linux
async def test_macs_program_is_told_to_end(
    programs: Programs, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``caffeinate`` reads no pipe: closing it would leave the program running."""
    monkeypatch.setattr(stay_awake, "sys", SimpleNamespace(platform="darwin"))
    ends = f'trap \'echo "caffeinate ended" >> "{programs.log}"; exit 0\' TERM'
    programs.install("caffeinate", does=f"{ends}\nwhile :; do sleep 0.05; done")
    lock = ProgramLock()
    await lock.take(False)
    await eventually(lambda: programs.held() == {"caffeinate"})
    await lock.take(True)  # the switch: other words, so another program
    await eventually(lambda: len(programs.told()) == 3)
    pid = os.getpid()
    begun = [f"caffeinate -s -w {pid}", f"caffeinate -s -i -w {pid}"]
    assert programs.told() == [begun[0], "caffeinate ended", begun[1]]
    await lock.let_go()
    assert programs.held() == set()


@linux
async def test_one_that_refuses_is_told_of_once_and_the_others_hold(
    programs: Programs, caplog: pytest.LogCaptureFixture
) -> None:
    programs.install("kde-inhibit", refuses=True)
    programs.install("systemd-inhibit")
    caplog.set_level(logging.INFO, logger="tstd.stay_awake")
    lock = ProgramLock()
    for _ in range(2):  # two pieces of work
        for _ in range(3):  # looked at three times each
            await lock.take(False)
            await asyncio.sleep(0.2)
        assert "systemd-inhibit" in programs.held()
        await lock.let_go()
    assert len([line for line in programs.told() if line == "kde-inhibit --power cat"]) == 2
    assert len(caplog.records) == 1


@linux
def test_the_lock_is_gone_after_the_engine_is_killed(programs: Programs, tmp_path: Path) -> None:
    programs.install("systemd-inhibit")
    engine = textwrap.dedent("""
        import asyncio
        from tstd.stay_awake import ProgramLock
        async def main():
            await ProgramLock().take(False)
            print("held", flush=True)
            await asyncio.sleep(60)
        asyncio.run(main())
    """)
    words = [sys.executable, "-c", engine]
    with subprocess.Popen(words, stdout=subprocess.PIPE, cwd=Path(__file__).parents[1]) as process:
        assert process.stdout is not None
        assert process.stdout.readline() == b"held\n"
        _wait_until(lambda: programs.held() == {"systemd-inhibit"})
        os.kill(process.pid, signal.SIGKILL)
    _wait_until(lambda: programs.held() == set())


def _wait_until(check: Any) -> None:
    asyncio.run(eventually(check))


# ── Windows ──────────────────────────────────────────────────────────

HOLD, LET_GO = 0x80000001, 0x80000000  # ES_CONTINUOUS, with and without ES_SYSTEM_REQUIRED


class Windows:
    """The two functions of ``kernel32`` that are asked, and what they were told."""

    def __init__(self) -> None:
        self.line = 1  # ACLineStatus: 0 battery, 1 mains, 255 not known
        self.answers = True
        self.told: list[int] = []
        self.threads: set[int] = set()

    def SetThreadExecutionState(self, flags: int) -> int:
        self.told.append(flags)
        self.threads.add(threading.get_ident())
        return LET_GO if self.answers else 0

    def GetSystemPowerStatus(self, status: Any) -> int:
        status[0] = self.line
        return int(self.answers)


@pytest.fixture
def windows(monkeypatch: pytest.MonkeyPatch) -> Windows:
    made = Windows()
    monkeypatch.setattr(stay_awake, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(stay_awake, "_windows_kernel", lambda: made)
    return made


async def test_windows_is_asked_once_and_told_once_that_it_is_over(windows: Windows) -> None:
    lock = stay_awake.system_lock()
    assert isinstance(lock, ThreadLock)
    await lock.let_go()
    for _ in range(3):
        await lock.take(False)
    assert windows.told == [HOLD]
    await lock.let_go()
    await lock.let_go()
    assert windows.told == [HOLD, LET_GO]


async def test_windows_refusing_is_said_in_the_log(
    windows: Windows, caplog: pytest.LogCaptureFixture
) -> None:
    windows.answers = False
    await stay_awake.system_lock().take(False)
    assert "Windows refused" in caplog.text


@pytest.mark.parametrize(
    ("line", "answers", "mains"),
    [(1, True, True), (0, True, False), (255, True, True), (0, False, True)],
)
def test_windows_says_where_its_power_comes_from(
    windows: Windows, line: int, answers: bool, mains: bool
) -> None:
    windows.line, windows.answers = line, answers
    assert on_mains() is mains


async def test_windows_from_the_first_work_to_the_last(
    windows: Windows, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stay_awake, "LOOK_SECONDS", 0.02)
    monkeypatch.setattr(stay_awake, "LINGER_SECONDS", 0.1)
    works, always = True, False
    awake = StayAwake(lambda: works, lambda: always)
    awake.look()
    await eventually(lambda: windows.told == [HOLD])
    windows.line = 0  # the plug is pulled
    await eventually(lambda: windows.told == [HOLD, LET_GO])
    always = True
    await eventually(lambda: windows.told == [HOLD, LET_GO, HOLD])
    works = False
    await eventually(lambda: not awake.watching)
    assert windows.told == [HOLD, LET_GO, HOLD, LET_GO]
    # The lock is the calling thread's: another one could not let it go.
    assert windows.threads == {threading.get_ident()}


# ── the holder ───────────────────────────────────────────────────────


class Seen:
    """A lock that writes down what is asked of it."""

    def __init__(self) -> None:
        self.held: bool | None = None

    async def take(self, always: bool) -> None:
        self.held = True

    async def let_go(self) -> None:
        self.held = False


@pytest.fixture
def quick(monkeypatch: pytest.MonkeyPatch) -> Iterator[Seen]:
    seen = Seen()
    monkeypatch.setattr(stay_awake, "system_lock", lambda: seen)
    monkeypatch.setattr(stay_awake, "LOOK_SECONDS", 0.02)
    monkeypatch.setattr(stay_awake, "LINGER_SECONDS", 0.2)
    monkeypatch.setattr(stay_awake, "on_mains", lambda: True)
    yield seen


async def test_a_pause_between_two_rounds_lets_nothing_go(quick: Seen) -> None:
    works = True
    awake = StayAwake(lambda: works, lambda: False)
    awake.look()
    await eventually(lambda: quick.held is True)
    works = False
    await asyncio.sleep(0.1)
    works = True
    await asyncio.sleep(0.3)
    assert quick.held is True
    works = False
    await eventually(lambda: not awake.watching)
    assert quick.held is False


@pytest.mark.skipif(sys.platform == "darwin", reason="caffeinate looks at the plug itself")
async def test_on_battery_only_with_the_switch(
    quick: Seen, monkeypatch: pytest.MonkeyPatch
) -> None:
    mains, always = True, False
    monkeypatch.setattr(stay_awake, "on_mains", lambda: mains)
    monkeypatch.setattr(stay_awake, "LOOK_SECONDS", 0.05)
    awake = StayAwake(lambda: True, lambda: always)
    awake.look()
    await eventually(lambda: quick.held is True)
    mains = False  # the plug is pulled in the middle of the work
    await eventually(lambda: quick.held is False)
    monkeypatch.setattr(stay_awake, "LOOK_SECONDS", 60)
    await asyncio.sleep(0.1)
    always = True
    awake.setting_changed()
    await eventually(lambda: quick.held is True)
    await awake.close()
    assert quick.held is False
    awake.look()
    assert not awake.watching, "an engine that ends holds nothing any more"


@pytest.mark.skipif(sys.platform == "darwin", reason="caffeinate looks at the plug itself")
async def test_a_question_somebody_can_answer_from_afar_holds_on_mains_only(
    quick: Seen, monkeypatch: pytest.MonkeyPatch
) -> None:
    mains, works, asks = True, False, True
    monkeypatch.setattr(stay_awake, "on_mains", lambda: mains)
    awake = StayAwake(lambda: works, lambda: True, lambda: asks)
    awake.look()
    await asyncio.sleep(0.4)  # longer than the lock stays after the last work
    assert quick.held is True
    mains = False  # the switch for the battery is about work
    await eventually(lambda: quick.held is False)
    assert awake.watching
    works = True
    await eventually(lambda: quick.held is True)
    works, mains = False, True
    await asyncio.sleep(0.4)
    assert quick.held is True
    asks = False
    await eventually(lambda: not awake.watching)
    assert quick.held is False


async def test_a_lock_that_breaks_stops_no_work(
    quick: Seen, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def breaks(_always: bool) -> None:
        raise OSError("no")

    monkeypatch.setattr(quick, "take", breaks)
    awake = StayAwake(lambda: True, lambda: False)
    awake.look()
    await eventually(lambda: not awake.watching)
    assert "keeping the computer awake failed" in caplog.text


# ── the engine ───────────────────────────────────────────────────────


@asynccontextmanager
async def _daemon(
    root: Path, monkeypatch: pytest.MonkeyPatch, *replies: Script, provider: Any = None
) -> AsyncIterator[tuple[Daemon, Session]]:
    monkeypatch.setattr("tstd.ws.serve", loopback_serve())
    (work := root / "ws").mkdir()
    provider = provider or MockProvider(sequences={"test-brain": list(replies)})
    daemon = Daemon(data_dir=root / "data", provider=provider)
    daemon.config = make_config()
    daemon.skip_all_approvals = True
    task = asyncio.create_task(daemon.run())
    try:
        await asyncio.wait_for(daemon._restore_done.wait(), 10)
        raw = await daemon._start_session(str(work))
        assert raw is not None
        session = daemon.session_registry.get(json.loads(raw)["session_id"])
        assert session is not None
        yield daemon, session
    finally:
        daemon._shutdown_event.set()
        await asyncio.wait_for(task, 10)


@pytest.mark.server_wait
async def test_held_while_a_turn_waits_for_its_model_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, quick: Seen
) -> None:
    monkeypatch.setattr("tstd.server_wait.FIRST_WAIT", 60.0)
    async with _daemon(tmp_path, monkeypatch, DOWN, DOWN, DOWN, DOWN) as (daemon, session):
        assert not daemon.awake.watching
        await session.add_user_message("Go.")
        await eventually(lambda: session.server_wait.waiting)
        await asyncio.sleep(0.4)  # longer than the lock stays after the last work
        assert quick.held is True
        await session.cancel()
        await eventually(lambda: quick.held is False and not daemon.awake.watching)


async def test_held_in_a_turn_and_not_while_the_person_is_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, quick: Seen
) -> None:
    question = Script(
        kind="tool_call",
        tool_name="ask_user",
        tool_arguments=json.dumps(
            {
                "questions": [
                    {
                        "header": "Colour",
                        "question": "Red?",
                        "options": [{"label": "Yes"}, {"label": "No"}],
                    }
                ]
            }
        ),
    )
    done = Script(kind="text", content="Done.")
    async with _daemon(tmp_path, monkeypatch, question, done) as (_, session):
        await session.add_user_message("Go.")
        await eventually(lambda: quick.held is True)
        await eventually(
            lambda: any(isinstance(e, QuestionRequest) for e in session.event_log.all_events)
        )
        await eventually(lambda: quick.held is False)
        assert session.turn_in_flight


async def test_held_while_one_helper_asks_and_the_other_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, quick: Seen
) -> None:
    """Both were started in one reply. The chat's state says only that one of them asks."""
    goes_on = asyncio.Event()

    def answer(request: ChatCompletionRequest) -> Script:
        answered = request.messages[-1].role == "tool"
        if request.model == "test-brain":
            if answered:
                return Script(kind="text", content="Done.")
            tasks = ({"task": "ALPHA", "kind": "worker"}, {"task": "BETA", "kind": "research"})
            batch = tuple(("delegate", json.dumps(task)) for task in tasks)
            return Script(kind="tool_call", tool_batch=batch)
        if "ALPHA" in str(request.messages) and not answered:
            return Script(
                kind="tool_call", tool_name="shell", tool_arguments='{"command": "make deploy"}'
            )
        return Script(kind="text", content="Found.")

    class Provider(_Provider):
        async def chat_completion_stream(self, request: ChatCompletionRequest) -> Any:
            if request.model != "test-brain" and "BETA" in str(request.messages):
                await goes_on.wait()
            async for chunk in super().chat_completion_stream(request):
                yield chunk

    async with _daemon(tmp_path, monkeypatch, provider=Provider(answer)) as (daemon, session):
        daemon.skip_all_approvals = False

        def helper_asks() -> bool:
            cards = [e for e in session.event_log.all_events if isinstance(e, ApprovalRequest)]
            for card in cards:
                if card.tool_name == "delegate":
                    session.resolve_approval(card.tool_call_id, True)
            return any(card.tool_name == "shell" for card in cards)

        await session.add_user_message("Go.")
        await eventually(lambda: helper_asks() and session.state == "awaiting_approval")
        await asyncio.sleep(0.4)  # longer than the lock stays after the last work
        assert quick.held is True, "one helper is at work"
        goes_on.set()
        await eventually(lambda: quick.held is False)
        assert session.state == "awaiting_approval", "all that is left waits for the person"
        await session.stop_turn()


def _turns_ended(session: Session) -> int:
    return sum(isinstance(event, TurnComplete) for event in session.event_log.all_events)


async def test_held_while_the_chat_is_summed_up_by_hand(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, quick: Seen
) -> None:
    """No event of the chat says that this work begins."""
    summing_up = False
    goes_on = asyncio.Event()

    class Provider(_Provider):
        async def chat_completion_stream(self, request: ChatCompletionRequest) -> Any:
            if summing_up:
                await goes_on.wait()
            async for chunk in super().chat_completion_stream(request):
                yield chunk

    provider = Provider(lambda _request: Script(kind="text", content="Read."))
    async with _daemon(tmp_path, monkeypatch, provider=provider) as (daemon, session):
        for number in range(4):
            await session.add_user_message(f"Go {number}. " + "word " * 2000)
            await eventually(lambda ended=number + 1: _turns_ended(session) == ended)  # type: ignore[misc]
        await eventually(lambda: not daemon.awake.watching)
        summing_up = True
        async with window(daemon) as ws:
            await ws.send(json.dumps({"type": "compact_context", "session_id": session.id}))
            await eventually(lambda: session.side_work_in_flight)
            await eventually(lambda: quick.held is True, 1)
            goes_on.set()
            await eventually(lambda: quick.held is False)


async def test_held_while_a_question_waits_for_a_phone_that_can_answer_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, quick: Seen
) -> None:
    """A computer that sleeps never hears the press."""
    question = Script(kind="tool_call", tool_name="shell", tool_arguments='{"command": "make x"}')
    done = Script(kind="text", content="Done.")
    async with _daemon(tmp_path, monkeypatch, question, done) as (daemon, session):
        daemon.skip_all_approvals = False
        key = daemon.remote_devices.add("Pixel")[1]
        await session.add_user_message("Go.")
        await eventually(lambda: session.state == "awaiting_approval")
        await eventually(lambda: not daemon.awake.watching)
        assert quick.held is False, "nobody away from the computer can answer"
        async with window(daemon, ["alerts"], token=key, path=PHONE_PATH) as phone:
            [alert] = (await recv(phone))["alerts"]
            await asyncio.sleep(0.4)  # longer than the lock stays after the last work
            assert quick.held is True
            press = {"session_id": session.id, "tool_call_id": alert["tool_call_id"]}
            await phone.send(json.dumps({"type": "deny", **press}))
            await eventually(lambda: not session.turn_in_flight)
            await eventually(lambda: quick.held is False)


async def test_let_go_when_the_phone_is_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, quick: Seen
) -> None:
    question = Script(kind="tool_call", tool_name="shell", tool_arguments='{"command": "make x"}')
    async with _daemon(tmp_path, monkeypatch, question) as (daemon, session):
        daemon.skip_all_approvals = False
        key = daemon.remote_devices.add("Pixel")[1]
        async with window(daemon, ["alerts"], token=key, path=PHONE_PATH):
            await session.add_user_message("Go.")
            await eventually(lambda: session.state == "awaiting_approval")
            await asyncio.sleep(0.4)
            assert quick.held is True
        await eventually(lambda: quick.held is False)
        assert session.state == "awaiting_approval"
        await session.stop_turn()


async def test_the_switch_counts_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, quick: Seen
) -> None:
    """In the middle of the work, on battery, and not only at the next look."""
    monkeypatch.setattr(stay_awake, "on_mains", lambda: False)
    monkeypatch.setattr(stay_awake, "LOOK_SECONDS", 60.0)
    hold = asyncio.Event()
    provider = _Provider(lambda _request: Script(kind="text", content="Done."), hold=hold)
    async with _daemon(tmp_path, monkeypatch, provider=provider) as (daemon, session):
        await session.add_user_message("Go.")
        await eventually(lambda: quick.held is False)
        async with window(daemon) as ws:
            for enabled in (True, False):
                await ws.send(json.dumps({"type": "set_awake_on_battery", "enabled": enabled}))
                await eventually(lambda now=enabled: quick.held is now)  # type: ignore[misc]
        hold.set()


async def test_let_go_with_the_engines_orderly_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, quick: Seen
) -> None:
    hold = asyncio.Event()
    provider = _Provider(lambda _request: Script(kind="text", content="Done."), hold=hold)
    async with _daemon(tmp_path, monkeypatch, provider=provider) as (daemon, session):
        await session.add_user_message("Go.")
        await eventually(lambda: quick.held is True)
    assert quick.held is False
    assert not daemon.awake.watching


async def test_held_while_a_background_command_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, quick: Seen
) -> None:
    arguments = json.dumps({"command": "sleep 60", "background": True})
    server = Script(kind="tool_call", tool_name="shell", tool_arguments=arguments)
    done = Script(kind="text", content="It runs.")
    async with _daemon(tmp_path, monkeypatch, server, done) as (_, session):
        await session.add_user_message("Start the server.")
        await eventually(lambda: bool(session.shell_jobs.running) and not session.turn_in_flight)
        await asyncio.sleep(0.4)  # longer than the lock stays after the last work
        assert quick.held is True
        await session.shell_jobs.stop(session.shell_jobs.list()[0])
        await eventually(lambda: quick.held is False)


# ── the setting ──────────────────────────────────────────────────────


def test_the_setting_is_a_line_of_the_file(tmp_path: Path) -> None:
    assert PowerConfig().stay_awake == "mains"
    load_config(path := tmp_path / "config.yaml")
    stay_awake.write_setting(path, True)
    assert load_config(path).power.stay_awake == "always"
    stay_awake.write_setting(path, False)
    assert load_config(path).power.stay_awake == "mains"
    path.write_text("presets: [", encoding="utf-8")
    with pytest.raises(ConfigEditRefused):
        stay_awake.write_setting(path, True)
