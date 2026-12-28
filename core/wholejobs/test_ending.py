"""The runner's own tests: how an engine may start and end, and how a run itself ends."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from websockets.asyncio.server import ServerConnection, serve

from . import box, engine, run, start_sign
from .engine import Engine, EngineError
from .job import every
from .record import Recording
from .start_sign import StartSign
from .test_runner import _in_box
from .window import Way, Window

#: The smallest thing that starts and ends as an engine does. What it is told by its name:
#: seconds before the port, seconds before its end, the rights of a file it makes.
ENGINE = """
import asyncio, json, os, pathlib, sys
from websockets.asyncio.server import serve
waits, ends, rights = float(sys.argv[1]), float(sys.argv[2]), int(sys.argv[3], 8)
data = pathlib.Path(sys.argv[sys.argv.index("--data-dir") + 1])
async def main():
    over = asyncio.Event()
    async def line(ws):
        async for text in ws:
            if json.loads(text)["type"] == "shutdown":
                over.set()
                return
    await asyncio.sleep(waits)
    async with serve(line, "127.0.0.1", 0) as server:
        (data / "made.json").write_text("{}")
        (data / "made.json").chmod(rights)
        port = server.sockets[0].getsockname()[1]
        told = {"pid": os.getpid(), "port": port, "token": "t"}
        (data / "port.new").write_text(json.dumps(told))
        (data / "port.new").chmod(0o600)
        (data / "port.new").rename(data / "port.json")
        await over.wait()
    await asyncio.sleep(ends)
asyncio.run(main())
"""


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A folder in the place of the box's home, for an engine without a box."""
    monkeypatch.setattr(box, "HOME", tmp_path)
    monkeypatch.setattr(box, "DATA", tmp_path / "data")
    (tmp_path / "data").mkdir()
    return tmp_path


Makes = Callable[..., Engine]


@pytest.fixture
def make(home: Path) -> Iterator[Makes]:
    """Makes such an engine."""
    with contextlib.closing(Recording(home / "record")) as recording:

        def make(*, waits: float = 0, ends: float = 0, rights: str = "600") -> Engine:
            words = [sys.executable, "-c", ENGINE, str(waits), str(ends), rights]
            return Engine(words, recording, False, lambda _quits: None, lambda _why: None)

        yield make


# -- the engine's start and end ------------------------------------------------------


async def test_an_engine_that_ends_too_late_is_told(
    make: Makes, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(engine, "QUIT_S", 1.0)
    quick = make()
    await quick.start()
    await quick.end()
    late = make(ends=3)
    await late.start()
    with pytest.raises(EngineError, match="still ran 1 s after it was asked to end"):
        await late.end()
    assert await late.ended(30) == 0


async def test_a_start_without_a_sign_is_given_up(
    home: Path, make: Makes, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(start_sign, "NO_SIGN_S", 1.0)
    slow = make(waits=3)
    with pytest.raises(EngineError, match="no sign that the engine is at work"):
        await slow.start()
    for pid in _at_work(home):
        os.kill(pid, signal.SIGKILL)
    await slow.ended()


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """The time as a test wants it."""
    clock = SimpleNamespace(now=1000.0)
    monkeypatch.setattr(start_sign, "time", SimpleNamespace(time=lambda: clock.now))
    return clock


@pytest.mark.parametrize(
    ("count", "stops_at", "given_up_at"),
    [
        # Seconds for a count that grows with each sign, for one that stands still, for signs that
        # stop after five seconds, and for none at all.
        (lambda second: second, 400, 300),
        (lambda second: 7, 400, 31),
        (lambda second: second, 5, 30),
        (lambda second: second, 0, 30),
    ],
)
def test_how_long_the_app_waits_for_a_start(
    tmp_path: Path, clock: SimpleNamespace, count: Any, stops_at: int, given_up_at: int
) -> None:
    file = tmp_path / "starting.json"
    sign = StartSign(file)
    for second in range(1, 400):
        clock.now += 1
        if second <= stops_at:
            told = {"pid": 1, "phase": "at work", "progress": count(second), "at": clock.now}
            file.write_text(json.dumps(told))
        sign.look()
        if sign.given_up():
            break
    assert second == given_up_at


def test_the_sign_of_the_last_start_says_nothing(tmp_path: Path, clock: SimpleNamespace) -> None:
    file = tmp_path / "starting.json"
    file.write_text(json.dumps({"pid": 1, "phase": "old", "progress": 9, "at": clock.now - 5}))
    sign = StartSign(file)
    sign.look()
    assert sign.signs == []


async def test_a_file_that_others_may_read_is_the_engines_or_the_jobs(
    home: Path, make: Makes
) -> None:
    given = home / "data/config.json"
    given.write_text("{}")
    given.chmod(0o644)
    closed = make()
    await closed.start()
    await closed.end()
    assert closed.open_files == set()
    for rights in ("640", "602"):
        (home / "data/made.json").unlink()
        some = make(rights=rights)
        await some.start()
        await some.end()
        assert some.open_files == {"made.json"}


# -- a job ---------------------------------------------------------------------------

_A_JOB = """
import subprocess, sys
from wholejobs import equal, job
from wholejobs.inside import play

@job("nothing", known_fault={"the first": "It is known."})
async def made_up(j):
    PROGRAM
    if equal(1, 2, "the first"):
        equal(1, 2, "the first, said again")
    equal(3, SECOND, "the second")

sys.exit(play("made-up", ["/bin/false"], False))
"""


def _played(folder: Path, second: int, program: str = "pass") -> dict[str, Any]:
    """What becomes of a job that meets the fault it is marked with."""
    text = _A_JOB.replace("SECOND", str(second)).replace("PROGRAM", program)
    start = f"import sys; sys.path.insert(0, {str(box.CORE)!r})\n"
    (folder / "job/home").mkdir(parents=True)
    (folder / "job/home/a.py").write_text(start + text)
    _, errors = _in_box(folder, "exec " + sys.executable + " a.py")
    ending = folder / "job/record/job.json"
    assert ending.is_file(), errors
    facts: dict[str, Any] = json.loads(ending.read_text())
    return facts


def test_a_job_goes_on_after_the_fault_it_is_marked_with(tmp_path: Path) -> None:
    facts = _played(tmp_path / "1", 3)
    assert (facts["good"], facts["known_fault"]) == (False, "It is known.")
    assert facts["why"] == "the first: 1 instead of 2"
    facts = _played(tmp_path / "2", 4)
    assert (facts["good"], facts["known_fault"]) == (False, "")
    assert facts["why"] == "the second: 3 instead of 4"


def test_what_is_left_running_makes_every_job_red(tmp_path: Path) -> None:
    facts = _played(tmp_path, 3, 'subprocess.Popen(["sleep", "1000"], start_new_session=True)')
    assert facts["left_running"] == ["sleep 1000"]
    assert facts["known_fault"] == ""
    assert facts["why"] == "the engine has left a program running: sleep 1000"


# -- a window's question -------------------------------------------------------------


async def test_an_answer_is_not_what_was_sent_unasked(tmp_path: Path) -> None:
    """On a busy computer news that was on its way comes between a question and its answer."""

    async def line(ws: ServerConnection) -> None:
        on = False
        async for text in ws:
            asked = json.loads(text)
            if asked["type"] == "switch":
                await ws.send(json.dumps({"type": "settings", "on": on, "news": True}))
                await asyncio.sleep(0.1)
                on = asked["on"]
                await ws.send(json.dumps({"type": "settings", "on": on}))
            elif asked["type"] == "rename":
                await ws.send(json.dumps({"type": "error", "code": "no", "message": "no"}))
            else:
                await ws.send(json.dumps({"type": "job_draft", "ok": False}))

    async with serve(line, "127.0.0.1", 0) as server:
        port = next(iter(server.sockets)).getsockname()[1]
        with contextlib.closing(Recording(tmp_path)) as recording:
            job: Any = SimpleNamespace(recording=recording, trouble=lambda: None)
            window = Window(job, 1, Way(port=port, token="t"))
            await window.connect()
            for on in (True, False, True):
                assert (await window.ask("switch", "settings", on=on)) == {
                    "type": "settings",
                    "on": on,
                }
            with pytest.raises(AssertionError, match="was told the error no"):
                await window.ask("rename", "settings")
            await window.leave()


# -- the box and the end of a run ----------------------------------------------------

_KEYRING = """
import ctypes, platform
calls = {"x86_64": 250, "aarch64": 219, "riscv64": 219, "ppc64le": 271, "s390x": 280}
print(ctypes.CDLL(None).syscall(calls[platform.machine()], 0, -3, 0))
"""


def test_the_box_has_a_session_keyring_of_its_own(tmp_path: Path) -> None:
    words = [sys.executable, "-c", _KEYRING]
    ours = subprocess.run(words, capture_output=True, text=True, check=True).stdout.strip()
    if ours == "-1":
        pytest.skip("this kernel has no keyrings")
    theirs = [_in_box(tmp_path / n, f"{sys.executable} -c '{_KEYRING}'")[0] for n in "12"]
    assert len({ours, *(each[0] for each in theirs)}) == 3, (ours, theirs)


def _at_work(folder: Path) -> list[int]:
    """The processes that have to do with this folder."""
    found = []
    for path in Path("/proc").glob("[0-9]*/cmdline"):
        with contextlib.suppress(OSError):
            if str(folder).encode() in path.read_bytes() and int(path.parent.name) != os.getpid():
                found.append(int(path.parent.name))
    return found


@pytest.fixture
def started(tmp_path: Path) -> Iterator[subprocess.Popen[str]]:
    """A run whose one job waits for an engine that says nothing, in a ``/tmp`` of its own."""
    if lack := box.missing():
        pytest.skip(lack)
    silent = tmp_path / "engine/silent"
    silent.parent.mkdir()
    silent.write_text("#!/bin/sh\nexec sleep 987\n")
    silent.chmod(0o755)
    (tmp_path / "tmp").mkdir()
    # Who starts the tests with ``nohup`` or in the background passes on that signals are ignored.
    words = ["env", "--default-signal", sys.executable, "-m", "wholejobs"]
    words += ["--engine", str(silent), "stop-in-an-answer"]
    process = subprocess.Popen(
        words, cwd=box.CORE, env={**os.environ, "TMPDIR": str(tmp_path / "tmp")},
        stdout=subprocess.PIPE, text=True, start_new_session=True,
    )  # fmt: skip
    until = time.monotonic() + 60
    while not any((tmp_path / "tmp").glob("whole-jobs-*/jobs/*/record/engine/*")):
        assert time.monotonic() < until, "the job has not begun"
        time.sleep(0.05)
    yield process
    process.kill()
    process.communicate()


@pytest.mark.parametrize("how", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGKILL])
def test_a_run_that_is_stopped_leaves_nothing_at_work(
    started: subprocess.Popen[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: int
) -> None:
    folder = tmp_path / "tmp"
    assert len(_at_work(folder)) > 1
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    assert run.left_behind() == []
    started.send_signal(how)
    told, _ = started.communicate(timeout=20)
    until = time.monotonic() + 5
    while (left := _at_work(folder)) and time.monotonic() < until:
        time.sleep(0.05)
    assert left == []
    if how == signal.SIGKILL:
        assert run.left_behind() == list(folder.iterdir())
    else:
        assert f"stopped by {signal.Signals(how).name}" in told
        assert started.returncode == 128 + how
        assert list(folder.iterdir()) == []


def test_only_the_folder_of_a_red_job_stays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if lack := box.missing():
        pytest.skip(lack)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    first = next(iter(every().values()))
    with run.running([first], run.How(engine=("/bin/false",))) as runs:
        result = runs.results[first.name].result()
    assert (result.folder / "job.json").is_file()
    (folder,) = tmp_path.iterdir()
    assert [path.name for path in folder.iterdir()] == ["jobs"]
