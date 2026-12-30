"""A cancel that lands as a connection opens (TD-5602).

``anyio`` keeps such a cancel for itself, and what was cancelled goes on; a moment earlier it
leaves the new connection open. Each test cancels after every number of steps of the loop from
the beginning of a request until it waits for its answer, so the moment is always among them.
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest

from tstd.abortable import until_abort
from tstd.mcp.era import LATEST_MODERN, Negotiated
from tstd.mcp.http import HttpMcpClient
from tstd.provider import ChatCompletionRequest, ChatMessage, ProviderClient
from tstd.steady_connect import SteadyBackend, steady
from tstd.tools.web_search import _GuardedBackend

STEPS = range(25)


@pytest.fixture(autouse=True)
def _nothing_else_closes_a_connection() -> Iterator[None]:
    gc.disable()
    yield
    gc.enable()


class _Silent:
    """A server that takes each request and never answers."""

    def __init__(self) -> None:
        self.open: set[asyncio.StreamWriter] = set()
        self.url = ""

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.open.add(writer)
        try:
            with contextlib.suppress(ConnectionError):
                while await reader.read(65536):
                    pass
        finally:
            self.open.discard(writer)
            writer.close()

    async def left(self) -> int:
        """The connections that are still open once they had the time to close."""
        for _ in range(50):
            await asyncio.sleep(0.01)
            if not self.open:
                break
        left = len(self.open)
        for writer in list(self.open):
            writer.close()
        self.open.clear()
        return left


@pytest.fixture
async def silent() -> AsyncIterator[_Silent]:
    server = _Silent()
    async with await asyncio.start_server(server._serve, "127.0.0.1", 0) as listening:
        server.url = f"http://127.0.0.1:{listening.sockets[0].getsockname()[1]}"
        yield server


async def _end(task: asyncio.Task[None]) -> None:
    """End *task*, also when a lost cancel left what it waits for at work."""
    while not (await asyncio.wait({task}, timeout=0.05))[0]:
        for one in asyncio.all_tasks() - {asyncio.current_task()}:
            one.cancel()


class _Chat:
    def __init__(self) -> None:
        self.stopped = asyncio.Event()

    async def wait_for_turn_abort(self) -> None:
        await self.stopped.wait()


async def test_a_stop_as_the_request_connects_ends_it(silent: _Silent) -> None:
    asked = ChatCompletionRequest(model="m", messages=[ChatMessage(role="user", content="hi")])
    went_on, left_open = [], []
    for steps in STEPS:
        chat, client = _Chat(), ProviderClient(base_url=f"{silent.url}/v1", api_key="x")

        async def turn(chat: _Chat = chat, client: ProviderClient = client) -> None:
            async for _ in until_abort(client.chat_completion_stream(asked), chat):
                pass

        asking = asyncio.create_task(turn())
        for _ in range(steps):
            await asyncio.sleep(0)
        chat.stopped.set()
        if not (await asyncio.wait({asking}, timeout=2))[0]:
            went_on.append(steps)
        await _end(asking)
        await client.close()
        if await silent.left():
            left_open.append(steps)
    assert (went_on, left_open) == ([], [])


async def test_a_reload_as_the_listener_connects_closes_it(silent: _Silent) -> None:
    """It stood still for good, and every new chat waited for it."""
    went_on, left_open = [], []
    for steps in STEPS:
        client = HttpMcpClient(f"{silent.url}/mcp")
        client._open()
        client.negotiated = Negotiated(era="modern", version=LATEST_MODERN, capabilities={})
        client._listener = asyncio.create_task(client._listen_modern())
        for _ in range(steps):
            await asyncio.sleep(0)
        closing = asyncio.create_task(client.aclose())
        if not (await asyncio.wait({closing}, timeout=2))[0]:
            went_on.append(steps)
        if await silent.left():
            left_open.append(steps)
        await _end(closing)
    assert (went_on, left_open) == ([], [])


async def test_a_connection_that_nobody_waits_for_is_closed(silent: _Silent) -> None:
    """Also behind a proxy, and through the wall of web_fetch, which has it as its base."""
    host, port = silent.url.removeprefix("http://").split(":")
    client = steady(httpx.AsyncClient(proxy=silent.url))
    pools = [one._pool for one in client._mounts.values() if one is not None]
    assert [type(pool._network_backend) for pool in pools] == [SteadyBackend]
    left_open = []
    for backend in (pools[0]._network_backend, _GuardedBackend()):
        for steps in STEPS:
            opening = asyncio.create_task(backend.connect_tcp(host, int(port), 2.0))
            for _ in range(steps):
                await asyncio.sleep(0)
            opening.cancel()
            await asyncio.wait({opening}, timeout=2)
            if not opening.cancelled():
                await opening.result().aclose()
            if await silent.left():
                left_open.append(steps)
    await client.aclose()
    assert left_open == []
