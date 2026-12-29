"""A running Chrome and the pipe its control protocol goes through (TD-5591).

Chrome, Edge, Chromium and Brave can be driven over two pipes instead of a
port (``--remote-debugging-pipe``): one JSON message after another, each
ended by a zero byte. So nothing listens on a socket, and the browser ends by
itself once the engine is gone, ``kill -9`` included, because its pipe closes.

On Linux and macOS the browser finds the pipes at the descriptors 3 and 4. On
Windows it is told the numbers of two inherited handles. Reading and writing
have a thread each: a full pipe never holds up the engine's loop.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple, Protocol

from ..logging import get_logger

log = get_logger("tstd.browser")

#: Where Chrome looks for its two pipes on Linux and macOS: it reads 3 and writes 4.
CHROME_READS, CHROME_WRITES = 3, 4
#: How much is read from the pipe at a time.
READ_BYTES = 1 << 18
#: How long a browser whose pipe was closed may take to end before it is killed.
END_WITHIN_S = 5.0
#: How much of what the browser said on its way out goes into a message.
LAST_WORDS = 600

#: ``(session, method, params)``: something that happened in the browser.
OnEvent = Callable[[str | None, str, dict[str, Any]], None]


class PipeClosed(Exception):
    """The browser is gone. ``last_words`` is what it wrote before it went."""

    def __init__(self, last_words: str = "") -> None:
        super().__init__(last_words or "the browser is gone")
        self.last_words = last_words


class Refused(Exception):
    """The browser answered a request with an error."""

    def __init__(self, method: str, message: str) -> None:
        super().__init__(f"{method}: {message}")
        self.method = method
        self.message = message


class Process(Protocol):
    """The browser's process, however it was started."""

    pid: int

    def ended(self, within_s: float) -> bool:
        """Wait up to *within_s* seconds; whether it is over (and cleared away)."""

    def kill(self) -> None:
        """End it and everything it started, at once."""


class PosixProcess:
    """A process that ``os.posix_spawn`` started as the leader of its own group."""

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self._over = False

    def ended(self, within_s: float) -> bool:
        until = time.monotonic() + within_s
        while not self._over:
            try:
                done, _ = os.waitpid(self.pid, os.WNOHANG)
            except ChildProcessError:
                done = self.pid  # somebody else has cleared it away
            if done:
                self._over = True
            elif time.monotonic() >= until:
                break
            else:
                time.sleep(0.02)
        return self._over

    def kill(self) -> None:
        # Once it is cleared away its number may belong to somebody else.
        if not self._over:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(self.pid, signal.SIGKILL)


class WindowsProcess:
    """A process that ``subprocess.Popen`` started.

    Chrome's own children end with it on Windows: it holds them in a job.
    """

    def __init__(self, popen: subprocess.Popen[bytes]) -> None:
        self._popen = popen
        self.pid = popen.pid

    def ended(self, within_s: float) -> bool:
        try:
            self._popen.wait(within_s)
        except subprocess.TimeoutExpired:
            return False
        return True

    def kill(self) -> None:
        self._popen.kill()


def spawn_posix(
    command: Sequence[str], env: Mapping[str, str], words: Path
) -> tuple[Process, int, int]:
    """Start *command* with its pipes at 3 and 4; the process, our writing and reading end.

    ``posix_spawn``, because ``subprocess`` can hand a descriptor on but not
    under another number, except by code that runs between fork and exec,
    which isn't safe in an engine with threads.
    """
    import fcntl

    their_read, our_write = os.pipe()
    our_read, their_write = os.pipe()
    theirs: list[int] = []
    try:
        # Out of the way of 3 and 4, or the first of the two copies in the
        # child could overwrite the second one's source.
        for low in (their_read, their_write):
            theirs.append(fcntl.fcntl(low, fcntl.F_DUPFD_CLOEXEC, 10))
        actions = [
            (os.POSIX_SPAWN_OPEN, 0, os.devnull, os.O_RDONLY, 0),
            (os.POSIX_SPAWN_OPEN, 1, os.devnull, os.O_WRONLY, 0),
            (os.POSIX_SPAWN_OPEN, 2, str(words), os.O_WRONLY | os.O_CREAT, 0o600),
            (os.POSIX_SPAWN_DUP2, theirs[0], CHROME_READS),
            (os.POSIX_SPAWN_DUP2, theirs[1], CHROME_WRITES),
        ]
        start = (command[0], list(command), dict(env))
        try:
            pid = os.posix_spawn(*start, file_actions=actions, setsid=True)
        except NotImplementedError:
            # An older macOS: a group of its own is all the kill needs.
            pid = os.posix_spawn(*start, file_actions=actions, setpgroup=0)
    except BaseException:
        os.close(our_write)
        os.close(our_read)
        raise
    finally:
        for fd in (their_read, their_write, *theirs):
            os.close(fd)
    return PosixProcess(pid), our_write, our_read


def spawn_windows(
    command: Sequence[str], env: Mapping[str, str], words: Path
) -> tuple[Process, int, int]:
    """Start *command* with two inherited handles, whose numbers it is told.

    Only these two and the standard ones are inherited, not everything the
    engine has open. Not tried on Windows yet, only against stand-ins.
    """
    msvcrt: Any = importlib.import_module("msvcrt")
    windows: Any = subprocess
    their_read, our_write = os.pipe()
    our_read, their_write = os.pipe()
    try:
        handles = [msvcrt.get_osfhandle(fd) for fd in (their_read, their_write)]
        set_inheritable: Any = getattr(os, "set_handle_inheritable")  # noqa: B009
        for handle in handles:
            set_inheritable(handle, True)
        with open(words, "wb") as said:
            popen = subprocess.Popen(
                [*command, f"--remote-debugging-io-pipes={handles[0]},{handles[1]}"],
                env=dict(env),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=said,
                startupinfo=windows.STARTUPINFO(lpAttributeList={"handle_list": handles}),
                creationflags=windows.CREATE_NO_WINDOW | windows.CREATE_NEW_PROCESS_GROUP,
            )
    except BaseException:
        os.close(our_write)
        os.close(our_read)
        raise
    finally:
        os.close(their_read)
        os.close(their_write)
    return WindowsProcess(popen), our_write, our_read


class _Asked(NamedTuple):
    """A request that waits for its answer."""

    method: str
    session: str | None
    answer: asyncio.Future[dict[str, Any]]


class ChromePipe:
    """One running browser. Made by :meth:`start`, on the loop that uses it."""

    def __init__(self, process: Process, write_fd: int, read_fd: int, words: Path) -> None:
        self.pid = process.pid
        self._process = process
        self._write_fd = write_fd
        self._read_fd = read_fd
        self._words = words
        self._loop = asyncio.get_running_loop()
        self._on_event: OnEvent = lambda _session, _method, _params: None
        self._out: queue.SimpleQueue[dict[str, Any] | None] = queue.SimpleQueue()
        self._answers: dict[int, _Asked] = {}
        self._number = 0
        self._closing = False
        self._gone: PipeClosed | None = None
        self._over = asyncio.Event()
        for work, name in ((self._read, "chrome-read"), (self._write, "chrome-write")):
            threading.Thread(target=work, name=name, daemon=True).start()

    @classmethod
    async def start(cls, command: Sequence[str], env: Mapping[str, str], words: Path) -> ChromePipe:
        """Start *command*, a browser with its flags; what it says goes to the file *words*.

        Raises:
            OSError: The program can't be started.
        """
        spawn = spawn_windows if sys.platform == "win32" else spawn_posix
        started = asyncio.create_task(asyncio.to_thread(spawn, command, env, words))
        try:
            process, write_fd, read_fd = await asyncio.shield(started)
        except asyncio.CancelledError:
            # The thread goes on: what it starts must not stay behind.
            process, write_fd, read_fd = await started
            await cls(process, write_fd, read_fd, words).end(0)
            raise
        return cls(process, write_fd, read_fd, words)

    @property
    def alive(self) -> bool:
        """Whether requests still reach the browser."""
        return self._gone is None and not self._closing

    def listen(self, on_event: OnEvent) -> None:
        """Hand every event from now on to *on_event*, on the loop."""
        self._on_event = on_event

    def post(
        self, method: str, params: dict[str, Any] | None = None, session: str | None = None
    ) -> int:
        """Send a request without waiting; a request after the end goes nowhere."""
        self._number += 1
        message: dict[str, Any] = {"id": self._number, "method": method, "params": params or {}}
        if session is not None:
            message["sessionId"] = session
        self._out.put(message)
        return self._number

    async def ask(
        self, method: str, params: dict[str, Any] | None = None, session: str | None = None
    ) -> dict[str, Any]:
        """Send a request and return what the browser answers.

        Raises:
            PipeClosed: The browser is gone, or went before it answered.
            Refused: The browser answered with an error.
        """
        if self._gone is not None:
            raise PipeClosed(self._gone.last_words)
        number = self.post(method, params, session)
        answer: asyncio.Future[dict[str, Any]] = self._loop.create_future()
        self._answers[number] = _Asked(method, session, answer)
        try:
            return await answer
        finally:
            self._answers.pop(number, None)

    def give_up(self, session: str, why: str) -> None:
        """Answer what was asked in *session* with ``Refused``: a page that crashed never does."""
        for asked in list(self._answers.values()):
            if asked.session == session and not asked.answer.done():
                asked.answer.set_exception(Refused(asked.method, why))

    async def end(self, within_s: float | None = None) -> None:
        """Close the pipe, which ends the browser; kill it when it stays longer."""
        within_s = END_WITHIN_S if within_s is None else within_s
        self._closing = True
        self._out.put(None)
        try:
            await asyncio.wait_for(self._over.wait(), within_s)
        except TimeoutError:
            self._process.kill()
            # What was killed is cleared away by the reading thread.
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._over.wait(), END_WITHIN_S)

    # -- the two threads ----------------------------------------------------

    def _write(self) -> None:
        try:
            while (message := self._out.get()) is not None:
                left = memoryview(json.dumps(message).encode("utf-8") + b"\0")
                while left:
                    left = left[os.write(self._write_fd, left) :]
        except OSError:
            pass  # the browser is gone; the reading side says so
        finally:
            os.close(self._write_fd)

    def _read(self) -> None:
        buffer = bytearray()
        try:
            while True:
                looked = len(buffer)
                chunk = os.read(self._read_fd, READ_BYTES)
                if not chunk:
                    break
                buffer += chunk
                while (end := buffer.find(0, looked)) >= 0:
                    line = bytes(buffer[:end])
                    del buffer[: end + 1]
                    looked = 0
                    self._tell(self._take, json.loads(line))  # read here, not on the loop
        except (OSError, ValueError) as exc:
            log.warning("the browser's pipe broke: %s", exc)
        finally:
            os.close(self._read_fd)
            self._out.put(None)  # nobody reads any more: the writing thread ends too
            self._tell(self._lost, self._last_words())
            if not self._process.ended(END_WITHIN_S):
                self._process.kill()
                self._process.ended(END_WITHIN_S)
            self._tell(self._over.set)

    def _tell(self, what: Callable[..., None], *values: object) -> None:
        # A loop that is closed has nobody left to tell.
        with contextlib.suppress(RuntimeError):
            self._loop.call_soon_threadsafe(what, *values)

    def _last_words(self) -> str:
        try:
            said = self._words.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        return said.strip()[-LAST_WORDS:]

    # -- on the loop --------------------------------------------------------

    def _take(self, message: dict[str, Any]) -> None:
        number = message.get("id")
        if number is None:
            self._on_event(
                message.get("sessionId"), str(message.get("method")), message.get("params") or {}
            )
            return
        asked = self._answers.get(number)
        if asked is None or asked.answer.done():
            return  # posted, or nobody waits any more
        error = message.get("error")
        if error is None:
            asked.answer.set_result(message.get("result") or {})
        else:
            asked.answer.set_exception(Refused(asked.method, str(error.get("message") or error)))

    def _lost(self, last_words: str) -> None:
        self._gone = PipeClosed(last_words)
        for asked in list(self._answers.values()):
            if not asked.answer.done():
                asked.answer.set_exception(PipeClosed(last_words))
