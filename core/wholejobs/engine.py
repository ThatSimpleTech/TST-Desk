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
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from websockets.asyncio.client import connect

from . import box
from .record import Recording

#: Seconds the engine has to write its port file. A start takes one or two; a
#: busy computer makes it longer, and a job is not about that.
START_S = 90.0
#: Seconds it has to end after it was asked to.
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
    ) -> None:
        self.command = list(command)
        self.port = 0
        self.token = ""
        #: How each start went, for the recording.
        self.runs: list[dict[str, Any]] = []
        self._recording = recording
        self._watch = watch
        #: Told True when the engine is asked to end, False when it starts.
        self._quits = quits
        self._process: asyncio.subprocess.Process | None = None

    @property
    def running(self) -> bool:
        """Whether it was started and has not ended."""
        return self._process is not None and self._process.returncode is None

    def words(self, parent: int | None = None) -> list[str]:
        """The command line the app starts it with; *parent* is the app's own process."""
        return [
            *self.command,
            *("--data-dir", str(box.DATA), "--parent-pid", str(parent or os.getpid())),
            *("--log-level", "INFO"),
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
        began = time.monotonic()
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
        while True:
            if self._process.returncode is not None:
                raise EngineError(f"the engine ended at once, with {self._process.returncode}")
            if time.monotonic() - began > START_S:
                raise EngineError(f"no port file after {START_S:.0f} s")
            with contextlib.suppress(OSError, ValueError, KeyError):
                raw = port_file.read_bytes()
                found = json.loads(raw)
                if raw != old and _alive(int(found["pid"])):
                    self.port, self.token = int(found["port"]), str(found["token"])
                    self.runs[-1]["pid"] = int(found["pid"])
                    break
            await asyncio.sleep(0.02)
        self.runs[-1]["ready_after"] = round(time.monotonic() - began, 3)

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
                async with asyncio.timeout(END_S):
                    async for _message in ws:
                        pass
        try:
            code = await asyncio.wait_for(self._process.wait(), END_S)
        except TimeoutError as e:
            raise EngineError(f"the engine did not end within {END_S:.0f} s of being asked") from e
        took = round(time.monotonic() - began, 3)
        self.runs[-1] |= {"exit": code, "ended_after": took}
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
        return code

    async def kill(self) -> None:
        """End it in the middle of everything, with all it started, as a power cut would."""
        if self._process is None:
            raise EngineError("there is no engine to kill")
        self._count()
        for pid in _others():
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
        await self._process.wait()
        self.runs[-1]["exit"] = "killed"

    def _count(self) -> None:
        """What the engine has written so far, its helpers' bytes included."""
        run = self.runs[-1]
        with contextlib.suppress(OSError):
            text = Path(f"/proc/{run['pid']}/io").read_text()
            told = dict(line.split(": ") for line in text.splitlines())
            run["bytes_written"] = int(told["wchar"])
            run["bytes_to_disk"] = int(told["write_bytes"])


def _alive(pid: int) -> bool:
    return Path(f"/proc/{pid}").is_dir()


def _others() -> list[int]:
    """Every process of the box but its first one and this runner."""
    pids = [int(p.name) for p in Path("/proc").iterdir() if p.name.isdigit()]
    return [pid for pid in pids if pid not in (1, os.getpid())]


def left_running() -> list[str]:
    """What still runs in the box after the engine's end."""
    found = []
    for pid in _others():
        with contextlib.suppress(OSError):
            words = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode()
            if words:  # a zombie has none
                found.append(words.strip())
    return sorted(found)
