"""The computer stays awake while work runs, and only then (TD-5598).

The programs that hold the lock are stand-ins in ``PATH``: each writes down that
it was started, reads the engine's pipe as the real ones' ``cat`` does, and writes
down that it ended.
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
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from tests.machine_helpers import eventually, loopback_serve
from tests.test_dispatch import make_config
from tests.test_server_wait import DOWN
from tstd import stay_awake
from tstd.config import PowerConfig, load_config
from tstd.config_editor_checks import ConfigEditRefused
from tstd.daemon import Daemon
from tstd.mock import MockProvider, Script
from tstd.protocol import QuestionRequest
from tstd.session import Session
from tstd.stay_awake import ProgramLock, StayAwake, is_working, lock_commands, on_mains

linux = pytest.mark.skipif(sys.platform != "linux", reason="Linux's programs")


# ── when ─────────────────────────────────────────────────────────────


def _chat(**has: Any) -> Session:
    chat = {
        "turn_in_flight": False,
        "review_in_flight": False,
        "side_work_in_flight": False,
        "state": "running",
        "shell_jobs": SimpleNamespace(running=has.pop("commands", 0)),
        "workers": SimpleNamespace(at_work=has.pop("helper", False)),
    }
    return cast(Session, SimpleNamespace(**(chat | has)))


@pytest.mark.parametrize(
    ("has", "awake"),
    [
        ({}, False),
        ({"turn_in_flight": True}, True),
        ({"turn_in_flight": True, "state": "awaiting_approval"}, False),
        ({"turn_in_flight": True, "state": "paused"}, False),
        ({"turn_in_flight": True, "state": "awaiting_approval", "helper": True}, True),
        ({"turn_in_flight": True, "state": "awaiting_approval", "commands": 1}, True),
        ({"commands": 1}, True),
        ({"review_in_flight": True}, True),
        ({"side_work_in_flight": True}, True),
    ],
)
def test_what_counts_as_work(has: dict[str, Any], awake: bool) -> None:
    assert is_working(_chat(**has)) is awake


@pytest.mark.skipif(sys.platform == "win32", reason="Windows is asked, not its files")
@pytest.mark.parametrize(
    ("supplies", "mains"),
    [
        ({}, True),  # a computer with a plug and nothing else
        ({"AC": {"type": "Mains", "online": "1"}}, True),
        ({"AC": {"type": "Mains", "online": "0"}}, False),
        (
            {
                "AC": {"type": "Mains", "online": "0"},
                "usb": {"type": "USB", "online": "1"},
                "BAT0": {"type": "Battery", "status": "Charging"},
            },
            True,
        ),
        ({"BAT0": {"type": "Battery", "status": "Discharging"}}, False),
        ({"BAT0": {"type": "Battery", "status": "Full"}}, True),
        ({"mouse": {"type": "Battery", "status": "Discharging", "scope": "Device"}}, True),
    ],
)
def test_mains_or_battery(tmp_path: Path, supplies: dict[str, dict[str, str]], mains: bool) -> None:
    for name, files in supplies.items():
        (tmp_path / name).mkdir()
        for file, text in files.items():
            (tmp_path / name / file).write_text(text + "\n")
    assert on_mains(tmp_path) is mains
    assert on_mains(tmp_path / "not there") is True


# ── the programs ─────────────────────────────────────────────────────

NAMES = ("gnome-session-inhibit", "kde-inhibit", "systemd-inhibit")


class Programs:
    """The stand-ins, and what each has done."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder / "bin"
        self.folder.mkdir()
        self._told = folder / "told"

    def install(self, name: str, *, refuses: bool = False) -> None:
        does = "exit 1" if refuses else f'cat; echo "{name} ended" >> "{self._told}"'
        text = f'#!/bin/sh\nPATH=/usr/bin:/bin\necho "{name} $*" >> "{self._told}"\n{does}\n'
        (self.folder / name).write_text(text)
        (self.folder / name).chmod(0o755)

    def told(self) -> list[str]:
        return self._told.read_text().splitlines() if self._told.exists() else []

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
    root: Path, monkeypatch: pytest.MonkeyPatch, *replies: Script
) -> AsyncIterator[tuple[Daemon, Session]]:
    monkeypatch.setattr("tstd.ws.serve", loopback_serve())
    (work := root / "ws").mkdir()
    daemon = Daemon(
        data_dir=root / "data", provider=MockProvider(sequences={"test-brain": list(replies)})
    )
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
