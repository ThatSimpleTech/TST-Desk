"""A command in the closed-off space, with the face of an ordinary child (TD-5592).

The shell tool, the background jobs and ``proc_lifecycle`` handle an
``asyncio.subprocess.Process``: its pipes, its number, ``wait`` and the
transport behind it. A command in a chat's box is not the engine's child, so
nothing would make that object for it. This does, with asyncio's own classes:
what they do on a pipe that stays open, a kill or a late exit is then the same
code for both.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import subprocess
from asyncio.base_subprocess import BaseSubprocessTransport
from asyncio.subprocess import Process, SubprocessStreamProtocol
from typing import IO, Any

#: What ``asyncio.create_subprocess_shell`` gives a stream.
_STREAM_LIMIT = 2**16


class _Inside:
    """What ``subprocess.Popen`` is to a child of one's own.

    *pid* is the command's number out here, and it leads its own group, so
    ``os.killpg`` reaches it from the engine as it reaches any other command.
    """

    stdin = None

    def __init__(self, pid: int, stdout: IO[bytes], stderr: IO[bytes]) -> None:
        self.pid = pid
        self.stdout = stdout
        self.stderr = stderr
        self.returncode: int | None = None

    def poll(self) -> int | None:
        return self.returncode

    def send_signal(self, number: int) -> None:
        if self.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                os.kill(self.pid, number)

    def terminate(self) -> None:
        self.send_signal(signal.SIGTERM)

    def kill(self) -> None:
        """End the command and its group, as the end of a box of its own did."""
        if self.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(self.pid, signal.SIGKILL)


class _Transport(BaseSubprocessTransport):
    """asyncio's transport over an :class:`_Inside`."""

    _proc: Any

    def _start(self, *args: Any, **kwargs: Any) -> None:
        self._proc = kwargs["inside"]


async def attach(pid: int, stdout: int, stderr: int, ended: asyncio.Future[int]) -> Process:
    """The process object for the command *pid*, whose exit code *ended* brings.

    Takes over the two descriptors it reads from.
    """
    loop = asyncio.get_running_loop()
    inside = _Inside(pid, open(stdout, "rb", 0), open(stderr, "rb", 0))  # noqa: ASYNC230, SIM115
    protocol = SubprocessStreamProtocol(limit=_STREAM_LIMIT, loop=loop)
    connected: asyncio.Future[None] = loop.create_future()
    transport = _Transport(
        loop,
        protocol,
        "a command in the box",  # for asyncio's debug log, never the command
        False,
        subprocess.DEVNULL,
        subprocess.PIPE,
        subprocess.PIPE,
        0,
        waiter=connected,
        inside=inside,
    )
    ended.add_done_callback(lambda done: transport._process_exited(done.result()))
    try:
        await connected
    except BaseException:
        transport.close()
        raise
    return Process(transport, protocol, loop)
