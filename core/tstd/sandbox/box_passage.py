"""A way from this computer to a server in the closed-off space (TD-5592).

The box has a network of its own, so ``localhost:5173`` in it is not the
``localhost:5173`` the app's browser asks. A passage listens out here on both
loopback addresses, never on another, and joins each connection to one made in
the box.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import socket
from collections.abc import Awaitable, Callable

#: Makes a connection to the server in the box, or None when nobody answers.
Dial = Callable[[], Awaitable[socket.socket | None]]

_CHUNK = 65536


class Passage:
    """One port of the box, reachable from outside."""

    def __init__(self, dial: Dial) -> None:
        self._dial = dial
        self._servers: list[asyncio.Server] = []
        self._joined: set[asyncio.Task[None]] = set()

    async def open(self, port: int) -> int:
        """Listen on *port*, or on a free one when it is taken. The number."""
        while not await self._listen(port):
            port = 0
        number: int = self._servers[0].sockets[0].getsockname()[1]
        return number

    async def _listen(self, port: int) -> bool:
        """One number on both addresses: a browser may take either for ``localhost``."""
        try:
            first = await asyncio.start_server(self._join, "127.0.0.1", port)
        except OSError:
            if port == 0:
                raise
            return False
        try:
            number = first.sockets[0].getsockname()[1]
            second = await asyncio.start_server(self._join, "::1", number)
        except OSError as e:
            if e.errno == errno.EADDRINUSE:
                first.close()
                return False
            self._servers = [first]  # a computer without IPv6
        except BaseException:
            first.close()
            raise
        else:
            self._servers = [first, second]
        return True

    async def _join(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task is not None
        self._joined.add(task)
        inner: asyncio.StreamWriter | None = None
        try:
            near = await self._dial()
            if near is None:
                writer.transport.abort()
                return
            answer, inner = await asyncio.open_connection(sock=near)
            await asyncio.gather(_pump(reader, inner), _pump(answer, writer))
        except (OSError, asyncio.CancelledError):
            pass  # the box or this passage has gone
        finally:
            self._joined.discard(task)
            for end in (inner, writer):
                if end is not None:
                    end.close()

    def close(self) -> None:
        for server in self._servers:
            server.close()
        for task in list(self._joined):
            task.cancel()


async def _pump(source: asyncio.StreamReader, target: asyncio.StreamWriter) -> None:
    """Pass on what comes, then that it has ended. The other way stays open."""
    while data := await source.read(_CHUNK):
        target.write(data)
        await target.drain()
    with contextlib.suppress(OSError):
        target.write_eof()
