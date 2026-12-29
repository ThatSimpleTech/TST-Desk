"""The engine as a program: how it starts on a folder, and every way in which it ends."""

import asyncio
import fcntl
import json
import os
import shutil
import signal
import time
from collections.abc import Callable, Sequence
from subprocess import DEVNULL

from wholejobs import WOKEN, Job, Way, Window, equal, holds, job, say, true, wait
from wholejobs.engine import EngineError


async def _until(so: Callable[[], bool]) -> None:
    """Look often until it is so; the job's own time ends a wait for nothing."""
    while True:
        if so():
            return
        await asyncio.sleep(0.005)


async def _with_little_time(j: Job) -> None:
    """Let the engine work a fiftieth of each second while it starts, as on a busy computer.

    So its start takes long enough for a few signs. After five it gets all of the time again.
    """
    sign = j.data / "starting.json"
    await _until(sign.exists)
    pid = json.loads(sign.read_text())["pid"]
    while sign.exists() and len(j.engine.runs[-1]["signs"]) < 5:
        os.kill(pid, signal.SIGSTOP)
        await asyncio.sleep(1)
        os.kill(pid, signal.SIGCONT)
        await asyncio.sleep(0.02)


async def _exit(words: Sequence[str], folder: str, seconds: float) -> int:
    """Run it beside the engine of the job until it ends; its exit code."""
    process = await asyncio.create_subprocess_exec(
        *words, stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL, cwd=folder
    )
    return await asyncio.wait_for(process.wait(), seconds)


async def _ends(j: Job, window: Window) -> None:
    """The engine ends in order: the port file goes first, then the lines, then itself."""
    equal((await window.closed())[0], 1001, "how the window's line was closed")
    true(not (j.data / "port.json").exists(), "the port file is still there after the line closed")
    equal(await j.engine.ended(), 0, "the engine's exit code")
    true(not (j.data / "starting.json").exists(), "the sign that it starts was left behind")


@job(
    "The engine has a folder for itself, and ends in order when it is told to or the app is gone.",
    may_swap=WOKEN,
    long=True,
)
async def engine_comes_and_goes(j: Job) -> None:
    j.model.will(
        say("One. ", wait("never"), "Two.", asked="Count to two."),
        say("One, two.", asked="Count to two."),
        say("Here.", asked="Go on."),
    )
    # The app is quit while its engine still starts: it ends, and its port is never opened.
    sign = j.data / "starting.json"
    start = asyncio.create_task(j.start())
    await _until(sign.exists)
    os.kill(json.loads(sign.read_text())["pid"], signal.SIGTERM)
    try:
        await start
    except EngineError as ended:
        holds(str(ended), "ended at once", "how a start that was called off ended")
    else:
        true(False, "the engine did not hear that it should end")
    true(not (j.data / "port.json").exists(), "the port of a start that was called off")

    # Somebody else still has the folder, as an engine that is just ending has: it waits for it.
    shutil.rmtree(j.data)
    j.data.mkdir()
    lock = os.open(j.data / "tstd.lock", os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(lock, fcntl.LOCK_EX)
    start = asyncio.create_task(j.start())
    await asyncio.sleep(2)
    left = sorted(path.name for path in j.data.iterdir() if path.name != "logs")
    equal(left, ["tstd.lock"], "what it writes into a folder it does not have yet")
    os.close(lock)
    # Until its port is open a sign tells the app that it is at work.
    await _until(sign.exists)
    told = sign.read_text()
    for name in ("pid", "phase", "progress", "at"):
        holds(told, f'"{name}"', "the sign that it starts")
    await start
    window = await j.open_chat()
    await _until(lambda: not sign.exists())

    # Another one on the same folder gives up after ten seconds; a wrong word ends it at once.
    second = _exit(j.engine.words(), str(j.home), 60)
    wrong = _exit([*j.engine.words(), "--what"], str(j.home), 60)
    codes = await asyncio.gather(second, wrong)
    equal(codes, [1, 2], "the exit codes of a second engine and of one with a wrong word")
    true((j.data / "port.json").exists(), "the second engine took the first one's port file away")

    # Quit from the window in the middle of an answer. The closed line is the answer.
    await window.write("Count to two.")
    await window.sees("One. ")
    old = j.engine.token
    j.engine.will_end()
    await window.send("shutdown")
    await _ends(j, window)

    # The next start has another token, and the chat goes on. While it works at its start the
    # count in the sign grows: the app takes one that stands still for an engine that hangs.
    start = asyncio.create_task(j.start_again(window))
    await _with_little_time(j)
    await start
    counts = [count for _, count, _ in j.engine.runs[-1]["signs"]]
    true(len(counts) < 3 or counts[-1] > counts[0], f"the count of its start stood still: {counts}")
    stranger = await j.line(Way(token=old))
    await stranger.send("hello", token=old, version=1)
    equal((await stranger.wait("error"))["code"], "auth_failed", "the token of the last start")
    await window.show(window.chat, window.last_seq() + 1)
    equal((await window.end())["failed"], False, "how the turn that was cut off ended")
    equal(window.answer(), "One, two.", "its answer, with nothing twice")
    await window.say("Go on.")
    equal(window.answer(), "Here.", "the next answer")

    # The system tells it to end, as at a logout, when all of the turn is on the disk.
    await j.saved("Here.")
    j.engine.will_end()
    os.kill(j.engine.runs[-1]["pid"], signal.SIGTERM)
    await _ends(j, window)

    # The app is gone without a word: the engine does not stay behind.
    app = await asyncio.create_subprocess_exec("sleep", "600")
    await j.start_again(window, parent=app.pid)
    await window.show(window.chat, window.last_seq() + 1)
    j.engine.will_end()
    app.kill()
    await app.wait()
    gone = time.monotonic()
    await _ends(j, window)
    stayed = time.monotonic() - gone
    j.tell(f"the engine was there for {stayed:.1f} s after its app")
    true(stayed <= 10, f"the engine was there for {stayed:.1f} s after its app")


#: What the app's log holds before a new one is begun.
FULL = 10 * 2**20


@job("The app's log ends at its size, goes on in a new one and says no more than it is told to.")
async def log_has_an_end_and_a_level(j: Job) -> None:
    window = await j.window()
    logs = j.data / "logs"

    async def start_and_end() -> set[str]:
        """What kinds of line stand in the log after one more start and end of the engine."""
        await j.start_again(window)
        await j.engine.end()
        await window.closed()
        lines = (logs / "tstd.log").read_text("utf-8").split("\n")
        return {json.loads(line)["level"] for line in lines if line}

    await j.engine.end()
    await window.closed()
    line = (logs / "tstd.log").read_bytes().split(b"\n")[0] + b"\n"
    (logs / "tstd.log").write_bytes(line * (FULL // len(line)))
    levels = await start_and_end()
    sizes = {path.name: path.stat().st_size for path in logs.glob("tstd.log*")}
    equal(sorted(sizes), ["tstd.log", "tstd.log.1"], "the logs when the first one was full")
    true(max(sizes.values()) <= FULL, f"a log is longer than its size: {sizes}")
    holds(str(levels), "INFO", "the kinds of line in a log that is told to hold them")
    for path in logs.glob("tstd.log*"):
        path.unlink()
    j.engine.log_level = "ERROR"
    levels = await start_and_end()
    equal(levels - {"ERROR", "CRITICAL"}, set(), "the other lines in a log for errors alone")
