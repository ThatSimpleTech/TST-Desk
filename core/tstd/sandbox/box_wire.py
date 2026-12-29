"""How the engine and ``box_runner`` talk to each other: the engine's side (TD-5592)."""

from __future__ import annotations

import array
import asyncio
import os
import socket
import struct

_CREDENTIALS = struct.Struct("3i")


def receive(sock: socket.socket) -> tuple[bytes, list[int], int]:
    """One message: its text, the descriptors with it, and who sent it."""
    fds = array.array("i")
    sender = 0
    room = socket.CMSG_SPACE(fds.itemsize) + socket.CMSG_SPACE(_CREDENTIALS.size)
    data, extra, _, _ = sock.recvmsg(4096, room, socket.MSG_CMSG_CLOEXEC)
    for level, kind, raw in extra:
        if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
            fds.frombytes(raw[: len(raw) - len(raw) % fds.itemsize])
        elif level == socket.SOL_SOCKET and kind == socket.SCM_CREDENTIALS:
            sender = _CREDENTIALS.unpack(raw)[0]
    return data, list(fds), sender


def pair() -> tuple[socket.socket, socket.socket]:
    """Our end and theirs; ours is told the sender's process number out here."""
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    ours.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
    ours.setblocking(False)
    return ours, theirs


async def readable(fd: int) -> None:
    """Wait until there is something to read at *fd*."""
    loop = asyncio.get_running_loop()
    ready: asyncio.Future[None] = loop.create_future()
    loop.add_reader(fd, lambda: None if ready.done() else ready.set_result(None))
    try:
        await ready
    finally:
        loop.remove_reader(fd)


def latin(text: str) -> str:
    """*text* as bytes that JSON can carry, whatever a name on the disk holds."""
    raw = os.fsencode(text)
    if b"\0" in raw:
        raise ValueError("embedded null byte")
    return raw.decode("latin-1")
