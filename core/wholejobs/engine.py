"""The engine under test: a command, started, ended and killed the way the app does it.

What is known of it is what the app's window knows: the command line it is given,
the port file it writes, its socket, its exit.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from websockets.asyncio.client import connect

from . import box
from .record import Recording
from .start_sign import STILL_S, StartSign

#: Seconds it has to end after the app has asked it to; then the app ends it.
QUIT_S = 10.0
#: Seconds a job waits for an end it has brought about in another way.
END_S = 30.0


def beside() -> list[str]:
    """The engine whose source lies beside this folder, as `tstd` starts it.

    The path comes first so that it is this source, whatever the environment has
    installed. The byte code goes to the job's own cache, not beside the source.
    """
    start = (
        f"import sys; sys.path.insert(0, {str(box.CORE)!r}); "
        "from tstd.daemon import main; sys.exit(main())"
    )
    return [sys.executable, "-X", f"pycache_prefix={box.BYTE_CODE}", "-c", start]


class EngineError(Exception):
    """The engine did not start, or did not end, as the app needs it to."""


class Engine:
    """One engine on the job's data folder; it can be started again after its end."""

    def __init__(
        self,
        command: Sequence[str],
        recording: Recording,
        watch: bool,
        quits: Callable[[bool], None],
        trouble: Callable[[str], None],
    ) -> None:
        self.command = list(command)
        #: The word the app gives it for its log; a job may change it before a start.
        self.log_level = "INFO"
        #: The app starts it so that it goes on without the app until its work is done.
        self.outlives = False
        self.port = 0
        self.token = ""
        #: How each start went, for the recording.
        self.runs: list[dict[str, Any]] = []
        self._recording = recording
        self._watch = watch
        #: Told True when the engine is asked to end, False when it starts.
        self._quits = quits
        #: Told what goes wrong while the job does something else.
        self._trouble = trouble
        self._process: asyncio.subprocess.Process | None = None
        self._reading: asyncio.Task[None] | None = None
        #: Files of the data folder that others may read and that the engine has made.
        self.open_files: set[str] = set()
        self._given: set[int] = set()

    @property
    def running(self) -> bool:
        """Whether it was started and has not ended."""
        return self._process is not None and self._process.returncode is None

    def words(self, parent: int | None = None) -> list[str]:
        """The command line the app starts it with; *parent* is the app's own process."""
        return [
            *self.command,
            *("--data-dir", str(box.DATA), "--parent-pid", str(parent or os.getpid())),
            *("--log-level", self.log_level),
            *(["--outlive"] if self.outlives else []),
        ]

    async def start(self, parent: int | None = None) -> None:
        """Start it as the app does and wait until its socket is there."""
        if self.running:
            raise EngineError("the engine runs already")
        number = len(self.runs) + 1
        port_file = box.DATA / "port.json"
        old = port_file.read_bytes() if port_file.exists() else b""
        box.DATA.mkdir(parents=True, exist_ok=True)
        command = [*self._watcher(number), *self.words(parent)]
        self._quits(False)
        # What lies there with its rights by now is the job's doing, not this start's.
        self._given |= {inode for inode, _ in _open_files()}
        began, sign = time.monotonic(), StartSign(box.DATA / "starting.json")
        with self._recording.engine_output(number) as errors:
            self._process = await asyncio.create_subprocess_exec(
                *command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=errors,
                cwd=box.HOME,
                start_new_session=True,
            )
        self.runs.append({"started_at": self._recording.at()})
        self.runs[-1]["signs"] = sign.signs
        while True:
            if self._process.returncode is not None:
                raise EngineError(f"the engine ended at once, with {self._process.returncode}")
            sign.look()
            if why := sign.given_up():
                raise EngineError(why)
            with contextlib.suppress(OSError, ValueError, KeyError):
                raw = port_file.read_bytes()
                found = json.loads(raw)
                if raw != old and _alive(int(found["pid"])):
                    self.port, self.token = int(found["port"]), str(found["token"])
                    self.runs[-1]["pid"] = int(found["pid"])
                    break
            await asyncio.sleep(0.02)
        self.runs[-1]["ready_after"] = round(time.monotonic() - began, 3)
        self._reading = asyncio.create_task(self._read_signs(sign))

    async def _read_signs(self, sign: StartSign) -> None:
        """After its port is open the engine wakes the chats; until then the sign stays."""
        while sign.file.exists() and self.running:
            sign.look()
            if sign.stands_still:
                self._trouble(f"the count in starting.json stood still for {STILL_S:.0f} s")
                return
            await asyncio.sleep(0.02)
        self.runs[-1]["all_awake_after"] = round(time.time() - sign.began, 3)

    async def _over(self) -> None:
        """The engine has ended: nothing more to read, and what it made can be looked at."""
        if self._reading:
            self._reading.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._reading
            self._reading = None
        self.open_files |= {name for inode, name in _open_files() if inode not in self._given}

    def _watcher(self, number: int) -> list[str]:
        if not self._watch:
            return []
        out = self._recording.folder / f"engine/files-{number}.txt"
        calls = "trace=%file,connect,bind,sendto"
        return ["strace", "-f", "-qq", "-s", "300", "-e", calls, "-o", str(out)]

    async def end(self) -> None:
        """Ask it to end, as the app does when it is quit, and wait for its exit."""
        if self._process is None or not self.running:
            return
        self._count()
        self._quits(True)
        began = time.monotonic()
        async with connect(f"ws://127.0.0.1:{self.port}", max_size=None) as ws:
            await ws.send(json.dumps({"type": "hello", "token": self.token, "version": 1}))
            await ws.send(json.dumps({"type": "shutdown"}))
            with contextlib.suppress(Exception):  # whatever ends the line, the exit counts
                async with asyncio.timeout(QUIT_S):
                    async for _message in ws:
                        pass
        left = max(0.0, QUIT_S - (time.monotonic() - began))
        try:
            code = await asyncio.wait_for(self._process.wait(), left)
        except TimeoutError as e:
            raise EngineError(
                f"the engine still ran {QUIT_S:.0f} s after it was asked to end"
            ) from e
        took = round(time.monotonic() - began, 3)
        self.runs[-1] |= {"exit": code, "ended_after": took}
        await self._over()
        if code != 0:
            raise EngineError(f"the engine ended with {code}, {took:.1f} s after it was asked")

    def will_end(self) -> None:
        """Say this before the job ends it in a way of its own.

        At its end the engine asks the model what to keep of the chats, and hangs up when the
        answer is not there at once. So the model answers nothing then, as with ``end``: else
        it would be chance whether that call counts.
        """
        self._quits(True)

    async def ended(self, seconds: float = END_S) -> int:
        """Until it has ended by itself, or by a signal the job sent it; its exit code."""
        if self._process is None:
            raise EngineError("there is no engine to wait for")
        self._quits(True)
        code = await asyncio.wait_for(self._process.wait(), seconds)
        self.runs[-1]["exit"] = code
        await self._over()
        return code

    async def kill(self, *, alone: bool = False) -> None:
        """End it in the middle of everything, with all it started, as a power cut would.

        With *alone* only the engine ends, as when it crashes: what it started runs on.
        """
        if self._process is None:
            raise EngineError("there is no engine to kill")
        self._count()
        for pid in [int(self.runs[-1]["pid"])] if alone else _others():
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
        await self._process.wait()
        self.runs[-1]["exit"] = "killed"
        await self._over()

    def _count(self) -> None:
        """What the engine has written so far, its helpers' bytes included."""
        run = self.runs[-1]
        with contextlib.suppress(OSError):
            text = Path(f"/proc/{run['pid']}/io").read_text()
            told = dict(line.split(": ") for line in text.splitlines())
            run["bytes_written"] = int(told["wchar"])
            run["bytes_to_disk"] = int(told["write_bytes"])


def _open_files() -> list[tuple[int, str]]:
    """The files of the data folder that others may read or write: what they are, their names."""
    found = []
    for path in sorted(box.below(box.DATA)):
        with contextlib.suppress(FileNotFoundError):
            about = path.lstat()
            if stat.S_ISREG(about.st_mode) and about.st_mode & 0o077:
                found.append((about.st_ino, str(path.relative_to(box.DATA))))
    return found


def _alive(pid: int) -> bool:
    return Path(f"/proc/{pid}").is_dir()


def _others() -> list[int]:
    """Every process of the box but its first one and this runner."""
    pids = [int(p.name) for p in Path("/proc").iterdir() if p.name.isdigit()]
    return [pid for pid in pids if pid not in (1, os.getpid())]


def left_running(seconds: float = 1.0) -> list[str]:
    """What still runs in the box after the engine's end, and goes on for so long."""
    until = time.monotonic() + seconds
    while (found := _running()) and time.monotonic() < until:
        time.sleep(0.02)
    return found


def _running() -> list[str]:
    found = []
    for pid in _others():
        with contextlib.suppress(OSError):
            words = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode()
            if words:  # a zombie has none
                found.append(words.strip())
    return sorted(found)
