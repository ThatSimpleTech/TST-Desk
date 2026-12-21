"""A mock web server whose pages arrive as a stream, as a real one's do."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable

import httpx


class Body(httpx.AsyncByteStream):
    """A body as it is on the wire: packed, and not read yet."""

    def __init__(self, data: bytes) -> None:
        self._data = data

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield self._data


class StreamedTransport(httpx.AsyncBaseTransport):
    """``httpx.MockTransport``, except that no body has been read already.

    A ``Response(content=...)`` counts as read and unpacked from the start,
    which no response from a socket is.
    """

    def __init__(self, handler: Callable[[httpx.Request], httpx.Response]) -> None:
        self._handler = handler

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        made = self._handler(request)
        if not isinstance(made.stream, httpx.ByteStream):
            return made
        return httpx.Response(
            made.status_code, headers=made.headers, stream=Body(b"".join(made.stream))
        )
