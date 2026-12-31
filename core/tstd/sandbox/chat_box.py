"""One lasting closed-off space for a chat (TD-5592).

``shell_sandbox`` puts each command into a bubblewrap of its own, which ends
with it: a server is gone before the next command can ask it, ``/tmp`` is
empty again, and nothing outside reaches a port in there. A :class:`ChatBox`
stays open instead. ``box_runner`` runs inside and starts each command; what
one leaves running is there for the next, and :meth:`ChatBox.forward` leads
from this computer to a port in the box.

What the walls are is not decided here. The caller hands in *walls*, which
builds the plan (``shell_sandbox.build_plan`` with the chat's settings), and
the *channel* to the listed websites, if there is one.

The box ends when it is closed, when the engine ends in whatever way, or when
the runner does; no command in it can end or stop that one. Everything in the
box ends with it.
"""

from __future__ import annotations

import array
import asyncio
import contextlib
import errno
import functools
import itertools
import json
import os
import shlex
import signal
import socket
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..logging import get_logger
from ..proc_lifecycle import reap_subprocess, retain_subprocess_transport
from . import box_memory, box_runner, egress
from .box_names import Names
from .box_passage import Passage
from .box_plan import Walls, as_first, places_of, runner, with_app
from .box_process import attach
from .box_wire import latin, pair, readable, receive, sealed

if TYPE_CHECKING:
    from asyncio.subprocess import Process

    from ..shell_sandbox import SandboxPlan
    from ..tools.shell_memory import ShellMemoryCap

log = get_logger("tstd.sandbox.chat_box")

#: The exit code of a command that was killed, here by the end of the box.
_KILLED = -9
# The grace the shell tool gives a killed command (``shell_background``).
_REAP_SECS = 5.0
# As ``egress`` asks again when the other side has not read yet.
_RETRY_SECS = 0.01


class BoxEnded(OSError):
    """The box is gone, and with it its servers and its ``/tmp``."""


def listening(net: Path) -> set[int]:
    """The ports that servers listen on in the network that *net* (``/proc/<pid>/net``) shows."""
    found = set()
    for name in ("tcp", "tcp6"):
        with contextlib.suppress(OSError):
            for line in (net / name).read_text(encoding="ascii").splitlines()[1:]:
                _, here, _, state, *_ = line.split()
                if state == "0A":  # TCP_LISTEN
                    found.add(int(here.rpartition(":")[2], 16))
    return found


class ChatBox:
    """The closed-off space of one chat. Made with :meth:`open`."""

    def __init__(self, workspace: str, walls: Walls, channel: egress.Channel | None = None) -> None:
        self.workspace = workspace
        self._walls = walls
        self._channel = channel
        self._ids = itertools.count(1)
        self._codes: dict[int, asyncio.Future[int]] = {}
        self._sockets: dict[int, asyncio.Future[socket.socket | None]] = {}
        self._passages: dict[int, tuple[Passage, int]] = {}
        self._opening = asyncio.Lock()
        self._ended: str | None = None
        self._closing = False
        self._plan: SandboxPlan | None = None
        self._laid_on: dict[str, tuple[int, int]] = {}
        #: Why :meth:`fits` last said no: "settings", or the paths that are not what they were.
        self.changed: str | list[str] = ""
        self._names: Names | None = None
        self._notes: list[str] = []
        self._last = 0  # the last command the runner was told of
        self._busy = False  # something of a command may be alive in the box
        self._ours: socket.socket | None = None
        self._up: asyncio.Future[int] | None = None
        self._first: int | None = None  # a pidfd of the runner, process 1 of the box
        self._proc: Process | None = None
        self._watcher: asyncio.Task[None] | None = None

    @classmethod
    async def open(
        cls, workspace: str, walls: Walls, channel: egress.Channel | None = None
    ) -> ChatBox:
        """Open the box for the folder *workspace*. It takes over *channel*.

        Raises:
            BoxEnded: It could not start; the text is what bubblewrap said.
        """
        box = cls(workspace, walls, channel)
        try:
            await box._open()
        except BaseException:
            await box.close()
            raise
        return box

    @property
    def ended(self) -> str | None:
        """Why the box is gone, or None while it is open."""
        return self._ended

    def _planned(self, walls: Walls, fd: int) -> SandboxPlan:
        bridge = self._channel.bridge if self._channel is not None else ()
        fds = (fd, *((self._channel.child_fd,) if self._channel is not None else ()))
        argv, _ = runner()
        return as_first(with_app(walls("exec " + shlex.join([*argv, str(fd)]), bridge, fds)))

    async def _open(self) -> None:
        loop = asyncio.get_running_loop()
        self._up = loop.create_future()
        self._ours, theirs = pair()
        self._fd = theirs.fileno()
        self._names = Names(self.workspace)
        with theirs, sealed(Path(runner()[1]).read_bytes()) as program:  # noqa: ASYNC240
            self._plan = plan = await asyncio.to_thread(self._planned, self._walls, self._fd)
            self._laid_on = await asyncio.to_thread(places_of, plan)
            spawn = asyncio.ensure_future(
                asyncio.create_subprocess_shell(
                    plan.shell_text(),
                    cwd=self.workspace,
                    # The runner needs nothing of the engine's; a command
                    # brings its own environment (``start``).
                    env={"PATH": os.environ.get("PATH", os.defpath)},
                    stdin=program,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.PIPE,
                    start_new_session=True,
                    pass_fds=plan.pass_fds,
                )
            )
            try:
                self._proc = await asyncio.shield(spawn)
            except asyncio.CancelledError:
                with contextlib.suppress(OSError):
                    self._proc = await spawn
                raise
        if self._channel is not None:
            self._channel.started()
        self._watcher = loop.create_task(self._watch(self._proc), name="chat-box")
        loop.add_reader(self._ours, self._hear)
        first = await self._up
        with contextlib.suppress(OSError):
            self._first = os.pidfd_open(first)

    # ── What the runner says ──────────────────────────────────────────────

    def _hear(self) -> None:
        """Take in every message that is there."""
        while self._ours is not None:
            try:
                data, fds, sender = receive(self._ours)
            except BlockingIOError:
                return
            except OSError:
                data, fds, sender = b"", [], 0
            if not data:
                # The end itself comes with the process (``_watch``).
                asyncio.get_running_loop().remove_reader(self._ours)
                return
            self._heard(json.loads(data), fds, sender)

    def _heard(self, message: dict[str, Any], fds: list[int], sender: int) -> None:
        if "up" in message:
            if self._up is not None and not self._up.done():
                self._up.set_result(sender)
            return
        if "quiet" in message:
            # Unless it was said before the runner heard of the next command.
            if message["quiet"] == self._last and not self._codes:
                self._look()
                self._busy = False
            return
        number = message["id"]
        if "rc" in message:
            code = self._codes.pop(number, None)
            if code is not None and not code.done():
                code.set_result(message["rc"])
            return
        made = [socket.socket(fileno=fd) for fd in fds]
        wanted = self._sockets.pop(number, None)
        if wanted is not None and not wanted.done():
            wanted.set_result(made.pop() if made else None)
        for left in made:
            left.close()

    async def _tell(self, message: dict[str, int], fds: Sequence[int] = ()) -> None:
        rights = [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", fds))] if fds else []
        while self._ours is not None and self._ended is None:
            try:
                self._ours.sendmsg([json.dumps(message).encode()], rights)
                return
            except BlockingIOError:  # hundreds of starts at once
                await asyncio.sleep(_RETRY_SECS)
            except OSError:
                break
        raise BoxEnded(self._why())

    def _look(self) -> None:
        if self._names is not None:
            self._notes += self._names.look(self._busy)

    def look(self) -> list[str]:
        """What was done about the guarded names since this was last asked; often nothing.

        To be asked after a command, in place of ``guard_restore``, and once
        more after the end of the box (``Names.look`` says what is done).
        """
        self._look()
        notes, self._notes = self._notes, []
        return notes

    def wrote(self, name: str) -> None:
        """The app itself has just written the guarded *name*, as its file tools
        may with the person's yes. Else :meth:`look` would take it for a command's
        while one is running."""
        if self._names is not None:
            self._names.accept(name)

    def _why(self) -> str:
        return self._ended or "the closed-off space has ended"

    @property
    def busy(self) -> bool:
        """Whether something of a command may be alive in the box, or was when it ended."""
        return self._busy or bool(self._codes)

    @property
    def channel(self) -> egress.Channel | None:
        """Its way to the listed websites, if it has one."""
        return self._channel

    # ── Commands ──────────────────────────────────────────────────────────

    def _environment(self, env: Mapping[str, str]) -> dict[str, str]:
        """*env* as a command in the box gets it."""
        assert self._plan is not None
        given = {k: v for k, v in env.items() if k not in self._plan.unset_env}
        if self._channel is not None:
            given |= self._channel.env
        return given

    async def start(
        self, command: str, env: Mapping[str, str], cap: ShellMemoryCap | None = None
    ) -> Process:
        """Start *command* in the box, as the shell tool starts one outside it.

        Cancelled, it leaves nothing of the command behind, so nobody has to
        wait for a start that was given up.

        Raises:
            BoxEnded: The box is gone.
            OSError: The command could not be started.
        """
        if self._ended is not None or self._plan is None:
            raise BoxEnded(self._why())
        # The shell that a box of its own would have run the command in.
        shell = self._plan.argv[-3]
        job = {
            "cwd": latin(self.workspace),
            "argv": [latin(part) for part in (shell, "-c", command)],
            "env": {latin(k): latin(v) for k, v in self._environment(env).items()},
        }
        # What somebody outside did while nothing ran in here is not the command's.
        self._look()
        self._busy = True
        loop = asyncio.get_running_loop()
        number = next(self._ids)
        self._codes[number] = code = loop.create_future()
        reads: list[int] = []
        writes: list[int] = []
        gate, theirs = pair()
        try:
            with theirs, open(os.memfd_create("command"), "wb") as file:  # noqa: ASYNC230
                file.write(json.dumps(job).encode())
                file.flush()
                try:
                    for _ in ("output", "errors"):
                        read, write = os.pipe()
                        reads.append(read)
                        writes.append(write)
                    await self._tell({"id": number}, (file.fileno(), *writes, theirs.fileno()))
                    self._last = max(self._last, number)
                finally:
                    for fd in writes:
                        os.close(fd)
            pid = await self._let_go(gate, cap, code)
            # From here on the process object closes them.
            (out, err), reads = reads, []
            return await attach(pid, out, err, code)
        except BaseException:
            self._codes.pop(number, None)
            raise
        finally:
            gate.close()
            for fd in reads:
                os.close(fd)

    async def _let_go(
        self, gate: socket.socket, cap: ShellMemoryCap | None, code: asyncio.Future[int]
    ) -> int:
        """See the command through its start; its process number out here."""

        async def answer() -> tuple[bytes, int]:
            await readable(gate.fileno())
            try:
                said, _, sender = receive(gate)
            except ConnectionError:  # ended with a word of ours unread
                return b"", 0
            return said, sender

        said, pid = await answer()
        if said == box_runner.HERE:
            await box_memory.hold(pid, cap)
            with contextlib.suppress(OSError):
                gate.send(box_runner.GO)
            try:
                said, _ = await answer()
            except asyncio.CancelledError:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(pid, signal.SIGKILL)
                raise
            if not said:
                return pid
        if not said:
            # It is gone without a word: alone, or with the box. Which of the
            # two it was is known once its end is.
            await code
            if self._ended is not None:
                raise BoxEnded(self._ended)
            raise OSError(errno.ECANCELED, "the command was ended before it began")
        number = int(said)
        raise OSError(number, os.strerror(number))

    def kill(self, proc: Process) -> None:
        """End *proc* and what it started in its group; the box stays."""
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)

    # ── Ways in ───────────────────────────────────────────────────────────

    async def forward(self, port: int) -> int:
        """A port of this computer that leads to *port* in the box.

        The same number when this computer gives it: not when it is taken, and
        not below 1024 where those are kept for the system. Asked again, the
        answer is the same. The port is taken until :meth:`unforward` or the
        end of the box, whether or not a server answers in there.

        Raises:
            BoxEnded: The box is gone.
            OSError: There is no such port.
        """
        if not 0 < port < 65536:
            raise OSError(errno.EINVAL, f"no such port: {port}")
        async with self._opening:
            if port not in self._passages:
                passage = Passage(functools.partial(self._dial, port))
                self._passages[port] = (passage, await passage.open(port))
        if self._ended is not None:
            self._passages[port][0].close()
            raise BoxEnded(self._ended)
        return self._passages[port][1]

    @property
    def ways(self) -> set[int]:
        """The ports in the box that have a port of this computer."""
        return set(self._passages)

    async def unforward(self, port: int) -> None:
        """Close the way to *port* in the box, and what goes through it."""
        async with self._opening:
            passage, _ = self._passages.pop(port, (None, 0))
            if passage is not None:
                passage.close()

    def ports(self) -> set[int]:
        """Where servers in the box listen. The bridge is none of them."""
        with contextlib.suppress(OSError, ValueError, StopIteration):
            info = Path(f"/proc/self/fdinfo/{self._first}").read_text(encoding="ascii")
            pid = int(next(line for line in info.splitlines() if line.startswith("Pid:"))[4:])
            if self._ended is None and pid > 0:
                return listening(Path(f"/proc/{pid}/net")) - {egress.BRIDGE_PORT}
        return set()

    async def _dial(self, port: int) -> socket.socket | None:
        """A connection to *port* in the box; a server may listen on either address."""
        loop = asyncio.get_running_loop()
        for family, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
            number = next(self._ids)
            self._sockets[number] = wanted = loop.create_future()
            try:
                await self._tell({"id": number, "family": int(family)})
                made: socket.socket | None = await wanted
            finally:
                self._sockets.pop(number, None)
            if made is None:
                continue
            made.setblocking(False)
            try:
                await loop.sock_connect(made, (host, port))
            except OSError:
                made.close()
            except BaseException:
                made.close()
                raise
            else:
                return made
        return None

    # ── The end ───────────────────────────────────────────────────────────

    def fits(self, walls: Walls, hosts: Collection[str]) -> bool:
        """Whether a box opened now would have the walls this one has.

        *hosts* are the websites it would reach, as ``open_channel`` takes
        them; none when the network is off.

        To be asked before a command, and off the event loop. False when the
        settings behind *walls* or the websites changed, and when a path that
        is shut or hidden came, went or was replaced: a mount is laid on the
        file that was there when the box opened, and Linux takes it away when
        another file is put in that one's place, as many editors save. The box
        has to be opened again then.
        """
        if self._ended is not None or self._plan is None:
            return False
        self.changed = "settings"
        # Without a program for the bridge there is no channel, whatever is listed.
        reached = frozenset(hosts if egress.bridge_program() is not None else ())
        if reached != (self._channel.hosts if self._channel is not None else frozenset()):
            return False
        now = self._planned(walls, self._fd)
        places = places_of(now)
        moved = [path for path, _ in places.items() ^ self._laid_on.items()]
        if moved:
            self.changed = sorted(set(moved))
        return not moved and now.argv == self._plan.argv

    async def _watch(self, proc: Process) -> None:
        """Wait for the box to end, then finish what was going on in it."""
        said = b""
        code: int | None = None
        try:
            assert proc.stderr is not None
            while more := await proc.stderr.read(4096):
                said = (said + more)[-2000:]
            code = await proc.wait()
            if self._first is not None:
                # bubblewrap may be gone a moment before the runner, and that
                # one goes last of all in the box.
                await readable(self._first)
        finally:
            self._hear()  # what ended by itself keeps its own exit code
            self._end(said.decode(errors="replace").strip() or f"exit {code}")
            retain_subprocess_transport(proc)

    def _end(self, said: str) -> None:
        if self._ended is not None:
            return
        self._ended = f"the closed-off space has ended: {'closed' if self._closing else said}"
        if self._up is not None and not self._up.done():
            self._up.set_exception(BoxEnded(self._ended))
            self._up.exception()  # seen: nobody may be waiting for it any more
        for code in self._codes.values():
            if not code.done():
                code.set_result(_KILLED)
        self._codes.clear()
        for wanted in self._sockets.values():
            if not wanted.done():
                wanted.set_exception(BoxEnded(self._ended))
        for passage, _ in self._passages.values():
            passage.close()
        if self._ours is not None:
            asyncio.get_running_loop().remove_reader(self._ours)
            self._ours.close()
            self._ours = None
        if self._first is not None:
            os.close(self._first)
            self._first = None
        if self._channel is not None:
            self._channel.close()
        if self._names is not None:
            self._look()  # nothing in there can change them any more
            self._names.let_go()
            self._names = None

    async def close(self) -> None:
        """End the box and everything in it, and wait until it is gone."""
        self._closing = True
        with contextlib.suppress(ProcessLookupError):
            if self._first is not None:
                signal.pidfd_send_signal(self._first, signal.SIGKILL)
            if self._proc is not None and self._proc.returncode is None:
                os.killpg(self._proc.pid, signal.SIGKILL)
        if self._watcher is not None:
            await asyncio.wait({self._watcher}, timeout=_REAP_SECS)
            if not self._watcher.done():
                log.warning("a closed-off space is still ending %s s after its kill", _REAP_SECS)
                self._watcher.cancel()
                await asyncio.wait({self._watcher})
        elif self._proc is not None:
            await reap_subprocess(self._proc, timeout=_REAP_SECS)
        self._end("")
