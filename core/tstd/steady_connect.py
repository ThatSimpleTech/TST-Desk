"""Connections that a cancel ends whenever it comes (TD-5602).

``anyio`` opens the connections of ``httpx``, in a group of tasks. A cancel that reaches it in
the very step of the loop in which the connection opens is lost: the request that was to end
goes on, for as long as the server likes. One that comes a step sooner leaves the new
connection open. So Stop did not end a request to a silent model server, and closing an MCP
server's stream stood still.

Here a connection opens in a task of its own, which nobody cancels. The request that waits for
it ends at once, and a connection that comes too late is closed.

Import this where it is needed: it brings ``httpx`` with it (:mod:`tstd.late`).
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from typing import Any

import httpcore
import httpx

#: Those that nobody waits for any more, until they are closed.
_late: set[asyncio.Future[Any]] = set()


def _hang_up(opening: asyncio.Future[httpcore.AsyncNetworkStream]) -> None:
    _late.discard(opening)
    if opening.cancelled() or opening.exception() is not None:
        return
    closing = asyncio.ensure_future(opening.result().aclose())
    _late.add(closing)
    closing.add_done_callback(_late.discard)


class SteadyBackend(httpcore.AnyIOBackend):
    """How ``httpcore`` opens connections, with each in a task of its own."""

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,  # noqa: ASYNC109 - signature is httpcore's override
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        opening = asyncio.ensure_future(
            super().connect_tcp(host, port, timeout, local_address, socket_options)
        )
        try:
            await asyncio.wait({opening})
        except asyncio.CancelledError:
            _late.add(opening)
            opening.add_done_callback(_hang_up)
            raise
        return opening.result()


def steady(client: httpx.AsyncClient) -> httpx.AsyncClient:
    """*client*, new and with its own transports, whose connections open like that."""
    for transport in (client._transport, *client._mounts.values()):
        if isinstance(transport, httpx.AsyncHTTPTransport):
            transport._pool._network_backend = SteadyBackend()
    return client


__all__ = ["SteadyBackend", "steady"]
