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
import base64
import contextlib
import importlib
import io
import json
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, BinaryIO, NamedTuple, Protocol

from ..in_time import in_time
from ..logging import get_logger

log = get_logger("tstd.browser")

#: Where Chrome looks for its two pipes on Linux and macOS: it reads 3 and writes 4.
CHROME_READS, CHROME_WRITES = 3, 4
#: How much is read from the pipe at a time.
READ_BYTES = 1 << 18
#: How long a browser whose pipe was closed may take to end before it is killed.
END_WITHIN_S = 5.0
#: How long to wait for the browser's own ending once its pipe is closed, to say how it went.
ENDED_SOON_S = 0.5
#: How much of what the browser said on its way out goes into a message.
LAST_WORDS = 600
#: How much of what it said is looked through for that.
SAID_BYTES = 1 << 16
#: A file or a picture goes through the pipe in pieces of this size (3 bytes are
#: 4 letters there). In one piece it would hold up the whole engine: Python
#: does nothing else while it packs or reads one long text.
PIECE_BYTES = 3 << 18
#: A message longer than this is looked at for a picture.
LONG_MESSAGE = 1 << 20

#: ``(session, method, params)``: something that happened in the browser.
OnEvent = Callable[[str | None, str, dict[str, Any]], None]

#: Chrome's own log line: "[812:812:1228/195046.536753:FATAL:chrome/x.cc:315] Socket path ...".
_LOG_LINE = re.compile(r"\[[\d:/.]+:([A-Z]+\d*):([^\]]*)\]\s*(.*)")
#: The answer to a request for a picture, up to the picture itself.
_PICTURE = re.compile(rb'\{"id":\d+,"result":\{"data":"')
#: Serializes the brief soft RLIMIT_CORE drop around posix_spawn.
_SPAWN_LOCK = threading.Lock()


class PipeClosed(Exception):
    """The browser is gone; as text, a sentence that says so and how it went."""

    def __init__(self, how: str = "", said: str = "") -> None:
        self.how = how
        #: The end of all it wrote, and what of that is a reason.
        self.said = said
        self.last_words = reason_in(said)
        parts = ("The browser ended.", how, self.last_words and f"It said: {self.last_words}")
        super().__init__(" ".join(part for part in parts if part))


def reason_in(said: str, errors: bool = False) -> str:
    """Why it went, out of all that a browser writes.

    An ordinary run writes dozens of log lines, most of them about the
    desktop's message bus. So only the fatal ones count, or what isn't a log
    line at all. With *errors* also the last of its errors, when there is
    nothing better: one that didn't even start has written little else.
    """
    fatal, plain, wrong = [], [], []
    for line in filter(None, map(str.strip, said.splitlines())):
        log_line = _LOG_LINE.match(line)
        if log_line is None:
            plain.append(line)
        elif log_line.group(1) == "FATAL":
            fatal.append(log_line.group(3))
        elif log_line.group(1) == "ERROR" and not log_line.group(2).startswith("dbus/"):
            wrong.append(log_line.group(3))
    kept: list[str] = []
    for line in reversed(fatal or plain or (wrong[-1:] if errors else [])):
        if kept and len(line) + sum(map(len, kept)) > LAST_WORDS:
            break  # whole lines, the last ones
        kept.insert(0, line[:LAST_WORDS])
    return "\n".join(kept)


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

    def how(self) -> str:
        """How it ended, as a sentence, or "" when that isn't known."""

    def kill(self) -> None:
        """End it and everything it started, at once."""


class PosixProcess:
    """A process that ``os.posix_spawn`` started as the leader of its own group."""

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self._over = False
        self._code: int | None = None

    def ended(self, within_s: float) -> bool:
        until = time.monotonic() + within_s
        while not self._over:
            try:
                done, status = os.waitpid(self.pid, os.WNOHANG)
                if done:
                    self._code = os.waitstatus_to_exitcode(status)
            except ChildProcessError:
                done = self.pid  # somebody else has cleared it away
            if done:
                self._over = True
            elif time.monotonic() >= until:
                break
            else:
                time.sleep(0.02)
        return self._over

    def how(self) -> str:
        if self._code is None or self._code >= 0:
            return _exit_code(self._code)
        with contextlib.suppress(ValueError):
            return f"It was ended from outside or crashed ({signal.Signals(-self._code).name})."
        return f"It was ended by signal {-self._code}."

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

    def how(self) -> str:
        return _exit_code(self._popen.returncode)

    def kill(self) -> None:
        self._popen.kill()


def _exit_code(code: int | None) -> str:
    return f"Its exit code was {code}." if code else ""


def spawn_posix(
    command: Sequence[str], env: Mapping[str, str], words: Path
) -> tuple[Process, int, int]:
    """Start *command* with its pipes at 3 and 4; the process, our writing and reading end.

    ``posix_spawn``, because ``subprocess`` can hand a descriptor on but not
    under another number, except by code that runs between fork and exec,
    which isn't safe in an engine with threads.
    """
    import fcntl
    import resource

    their_read, our_write = os.pipe()
    our_read, their_write = os.pipe()
    theirs: list[int] = []
    try:
        # Out of the way of 3 and 4, or the first of the two copies in the
        # child could overwrite the second one's source.
        for low in (their_read, their_write):
            theirs.append(fcntl.fcntl(low, fcntl.F_DUPFD_CLOEXEC, 10))
        actions: list[tuple[Any, ...]] = [
            (os.POSIX_SPAWN_OPEN, 0, os.devnull, os.O_RDONLY, 0),
            (os.POSIX_SPAWN_OPEN, 1, os.devnull, os.O_WRONLY, 0),
            (os.POSIX_SPAWN_OPEN, 2, str(words), os.O_WRONLY | os.O_CREAT, 0o600),
            (os.POSIX_SPAWN_DUP2, theirs[0], CHROME_READS),
            (os.POSIX_SPAWN_DUP2, theirs[1], CHROME_WRITES),
        ]
        # Close any inheritable descriptors above 4 so Chrome does not inherit
        # descriptors left open by a parent runner or shell (TD-5591).
        fd_dir = "/proc/self/fd" if os.path.isdir("/proc/self/fd") else "/dev/fd"
        keep = set(theirs)
        with contextlib.suppress(OSError):
            for entry in os.listdir(fd_dir):
                with contextlib.suppress(ValueError, OSError):
                    fd = int(entry)
                    if (
                        fd > CHROME_WRITES
                        and fd not in keep
                        and (fcntl.fcntl(fd, fcntl.F_GETFD) & fcntl.FD_CLOEXEC) == 0
                    ):
                        actions.append((os.POSIX_SPAWN_CLOSE, fd))
        start = (command[0], list(command), dict(env))
        # Don't let crashed headless Chrome renderers trigger multi-GB core dumps
        # (e.g., systemd-coredump holding do_exit for minutes when ulimit -c is unlimited).
        with _SPAWN_LOCK:
            saved_core: tuple[int, int] | None = None
            with contextlib.suppress(OSError, ValueError):
                soft, hard = resource.getrlimit(resource.RLIMIT_CORE)
                if soft != 0:
                    resource.setrlimit(resource.RLIMIT_CORE, (0, hard))
                    saved_core = (soft, hard)
            try:
                try:
                    pid = os.posix_spawn(*start, file_actions=actions, setsid=True)
                except NotImplementedError:
                    # An older macOS: a group of its own is all the kill needs.
                    pid = os.posix_spawn(*start, file_actions=actions, setpgroup=0)
            finally:
                if saved_core is not None:
                    with contextlib.suppress(OSError, ValueError):
                        resource.setrlimit(resource.RLIMIT_CORE, saved_core)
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


class _Post(NamedTuple):
    """A request on its way. ``body``, when there is one, goes into its ``params``."""

    message: dict[str, Any]
    body: BinaryIO | None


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
        self._on_lost: Callable[[PipeClosed], None] = lambda _gone: None
        self._out: queue.SimpleQueue[_Post | None] = queue.SimpleQueue()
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

    def listen(
        self, on_event: OnEvent, on_lost: Callable[[PipeClosed], None] = lambda _gone: None
    ) -> None:
        """Hand every event from now on to *on_event*, on the loop.

        *on_lost* is told when the browser goes without having been asked to.
        """
        self._on_event, self._on_lost = on_event, on_lost

    def post(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        session: str | None = None,
        body: BinaryIO | None = None,
    ) -> int:
        """Send a request without waiting; a request after the end goes nowhere.

        *body* is an open file whose content goes along as ``params["body"]``. It is
        read while it is sent, a piece at a time, and closed.
        """
        self._number += 1
        message: dict[str, Any] = {"id": self._number, "method": method, "params": params or {}}
        if session is not None:
            message["sessionId"] = session
        self._out.put(_Post(message, body))
        return self._number

    async def ask(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        session: str | None = None,
        body: BinaryIO | None = None,
    ) -> dict[str, Any]:
        """Send a request and return what the browser answers. *body* as for :meth:`post`.

        Raises:
            PipeClosed: The browser is gone, or went before it answered.
            Refused: The browser answered with an error.
        """
        if self._gone is not None:
            raise PipeClosed(self._gone.how, self._gone.said)
        number = self.post(method, params, session, body)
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
            await in_time(self._over.wait(), within_s)
        except TimeoutError:
            self._process.kill()
            # What was killed is cleared away by the reading thread.
            with contextlib.suppress(TimeoutError):
                await in_time(self._over.wait(), END_WITHIN_S)

    # -- the two threads ----------------------------------------------------

    def _write(self) -> None:
        try:
            while (post := self._out.get()) is not None:
                for piece in pieces_of(post.message, post.body):
                    left = memoryview(piece)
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
                    with memoryview(buffer) as whole:
                        line = bytes(whole[:end])
                    del buffer[: end + 1]
                    looked = 0
                    self._tell(self._take, message_in(line))  # read here, not on the loop
        except (OSError, ValueError) as exc:
            log.warning("the browser's pipe broke: %s", exc)
        finally:
            os.close(self._read_fd)
            self._out.put(None)  # nobody reads any more: the writing thread ends too
            self._process.ended(ENDED_SOON_S)
            self._tell(self._lost, PipeClosed(self._process.how(), self._said()))
            if not self._process.ended(END_WITHIN_S):
                self._process.kill()
                self._process.ended(END_WITHIN_S)
            self._tell(self._over.set)

    def _tell(self, what: Callable[..., None], *values: object) -> None:
        # A loop that is closed has nobody left to tell.
        with contextlib.suppress(RuntimeError):
            self._loop.call_soon_threadsafe(what, *values)

    def _said(self) -> str:
        try:
            with open(self._words, "rb") as said:
                size = said.seek(0, os.SEEK_END)
                said.seek(max(0, size - SAID_BYTES))
                return said.read().decode("utf-8", "replace")
        except OSError:
            return ""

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

    def _lost(self, gone: PipeClosed) -> None:
        self._gone = gone
        for asked in list(self._answers.values()):
            if not asked.answer.done():
                asked.answer.set_exception(PipeClosed(gone.how, gone.said))
        if not self._closing:
            self._on_lost(gone)


def pieces_of(message: dict[str, Any], body: BinaryIO | None) -> Iterator[bytes]:
    """*message* as it goes through the pipe, with *body* (which is closed) in its params."""
    if body is None:
        yield json.dumps(message).encode("utf-8") + b"\0"
        return
    with body:
        # A zero stands where the body goes. It is the last one: only the session comes after it.
        text = json.dumps({**message, "params": {**message["params"], "body": "\0"}})
        before, _, after = text.rpartition("\\u0000")
        yield before.encode("utf-8")
        while piece := body.read(PIECE_BYTES):
            yield base64.b64encode(piece)
        yield after.encode("utf-8") + b"\0"


def message_in(line: bytes) -> dict[str, Any]:
    """The message in *line*. A long picture is unpacked at once: ``data`` is ``bytes`` then.

    Raises:
        ValueError: It isn't JSON.
    """
    if len(line) < LONG_MESSAGE or (head := _PICTURE.match(line)) is None:
        read: dict[str, Any] = json.loads(line)
        return read
    start, end = head.end(), line.index(b'"', head.end())
    message: dict[str, Any] = json.loads(line[:start] + line[end:])
    picture = io.BytesIO()
    letters = PIECE_BYTES // 3 * 4
    for at in range(start, end, letters):
        picture.write(base64.b64decode(line[at : min(end, at + letters)]))
    message["result"]["data"] = picture.getvalue()
    return message
