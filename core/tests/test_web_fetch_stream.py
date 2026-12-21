"""web_fetch reads no more of a page than it may keep, and a slow name
lookup holds up nobody else (TD-5505).

One link to a large file used to be read whole into the process that hosts
every session, and one slow DNS server used to stop all of them.
"""

from __future__ import annotations

import asyncio
import contextlib
import gzip
import socket
import threading
import time
import tracemalloc
import zlib
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

import httpx
import pytest

import tstd.tools.web_search as search_mod
from tests.refusals import refused
from tests.streamed import Body, StreamedTransport
from tstd.tools.unpack import Unpacker
from tstd.tools.web_page import PAGE_CACHE

CAP = 100_000
FIFTY_MB = 50_000_000
#: What the two ends' socket buffers may hold on top of what was read.
IN_FLIGHT = 12_000_000

_RealAsyncClient = httpx.AsyncClient


@pytest.fixture(autouse=True)
def _limits(monkeypatch: pytest.MonkeyPatch) -> None:
    PAGE_CACHE.clear()
    monkeypatch.setattr(search_mod, "_endpoint", lambda: ("", 5.0, 5, CAP))


@dataclass
class _Server:
    """A local server that sends a body until the other side hangs up."""

    port: int = 0
    sent: dict[str, int] = field(default_factory=dict)

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"


@asynccontextmanager
async def _serving(size: int | None, content_type: str) -> AsyncIterator[_Server]:
    """Serve *size* bytes (None: without end) at any path; ``/go`` redirects to ``/page``."""
    state = _Server()
    done = asyncio.Event()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        path = (await reader.readuntil(b"\r\n\r\n")).split()[1].decode()
        head = "302 Found\r\nLocation: /page" if path == "/go" else "200 OK"
        length = f"Content-Length: {size}\r\n" if size is not None else ""
        writer.write(
            f"HTTP/1.1 {head}\r\nContent-Type: {content_type}\r\n{length}"
            "Connection: close\r\n\r\n".encode()
        )
        chunk = b"some text on a line\n" * 3_000
        with contextlib.suppress(ConnectionError):
            while size is None or state.sent.get(path, 0) < size:
                writer.write(chunk)
                await writer.drain()
                state.sent[path] = state.sent.get(path, 0) + len(chunk)
        writer.close()
        if path != "/go":
            done.set()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    state.port = server.sockets[0].getsockname()[1]
    try:
        yield state
        await asyncio.wait_for(done.wait(), 10)  # the server saw the hang-up
    finally:
        server.close()


@pytest.mark.parametrize("size", [FIFTY_MB, None], ids=["50 MB", "endless"])
async def test_a_large_body_is_left_at_the_cap(size: int | None) -> None:
    async with _serving(size, "text/plain") as server:
        async with asyncio.timeout(20):
            out = await search_mod.web_fetch(None, server.url("/big"), offset=CAP - 1_000)
    assert server.sent["/big"] < IN_FLIGHT
    assert f"characters {CAP - 1_000}-{CAP} of {CAP}." in out
    assert "longer than search.fetch_max_bytes" in out


async def test_a_large_html_page_is_left_at_its_own_allowance() -> None:
    """HTML may be read further than the cap, since its head can be all scripts."""
    async with _serving(None, "text/html") as server:
        async with asyncio.timeout(20):
            page = await search_mod._download(server.url("/big"), 5.0, CAP)
    assert server.sent["/big"] < search_mod._MAX_RAW_HTML + IN_FLIGHT
    assert page.cut and len(page.text) <= CAP


async def test_the_body_of_a_redirect_is_not_read() -> None:
    async with _serving(None, "text/plain") as server:
        async with asyncio.timeout(20):
            page = await search_mod._download(server.url("/go"), 5.0, CAP)
    assert page.url == server.url("/page") and page.cut
    assert server.sent["/go"] < IN_FLIGHT


def _answer(
    monkeypatch: pytest.MonkeyPatch, handler: Callable[[httpx.Request], httpx.Response]
) -> list[str]:
    """Serve *handler*, and list every address the wall is asked about."""
    asked: list[str] = []

    def client(*args: object, **kwargs: object) -> httpx.AsyncClient:
        kwargs["transport"] = StreamedTransport(handler)
        return _RealAsyncClient(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(search_mod.httpx, "AsyncClient", client)
    monkeypatch.setattr(search_mod, "_blocked_reason", asked.append)
    return asked


@pytest.mark.parametrize(
    ("body", "text", "cut"),
    [
        (b"a" * 10, "a" * 10, False),
        (b"a" * 11, "a" * 10, True),
        # The cap falls inside the last letter, which is left out whole.
        ("aaaaaaaaaé".encode(), "a" * 9, True),
        ("aaaaaaaaé".encode(), "aaaaaaaaé", False),
        (b"aaa\xff", "aaa�", False),
    ],
)
async def test_what_is_kept_at_the_cap(
    monkeypatch: pytest.MonkeyPatch, body: bytes, text: str, cut: bool
) -> None:
    _answer(
        monkeypatch,
        lambda _r: httpx.Response(200, content=body, headers={"content-type": "text/plain"}),
    )
    page = await search_mod._download("https://docs.example.com/x", 5.0, 10)
    assert (page.text, page.cut) == (text, cut)


async def test_the_cap_counts_the_unpacked_body(monkeypatch: pytest.MonkeyPatch) -> None:
    packed = gzip.compress(b"a" * 1_000_000)
    assert len(packed) < CAP
    headers = {"content-type": "text/plain", "content-encoding": "gzip"}
    _answer(monkeypatch, lambda _r: httpx.Response(200, content=packed, headers=headers))
    page = await search_mod._download("https://docs.example.com/x", 5.0, CAP)
    assert (len(page.text), page.cut) == (CAP, True)


@pytest.mark.parametrize("times", [1, 2, 3])
async def test_a_page_packed_over_and_over_cannot_fill_the_memory(
    monkeypatch: pytest.MonkeyPatch, times: int
) -> None:
    """A page of under a kilobyte once took 286 MB: httpx unpacks whole chunks."""
    packed = b"a" * 200_000_000
    for _ in range(times):
        packed = gzip.compress(packed, compresslevel=6)
    headers = {"content-type": "text/plain", "content-encoding": ", ".join(["gzip"] * times)}
    _answer(monkeypatch, lambda _r: httpx.Response(200, stream=Body(packed), headers=headers))
    tracemalloc.start()
    try:
        page = await search_mod._download("https://docs.example.com/x", 5.0, CAP)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert (len(page.text), page.cut) == (CAP, True)
    assert peak < 5_000_000


async def test_a_stream_that_unpacks_to_nothing_is_left(monkeypatch: pytest.MonkeyPatch) -> None:
    """TD-5505: empty deflate blocks never reach a limit on the unpacked text."""
    sent = 0

    class Blocks(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            nonlocal sent
            for _ in range(500):
                block = b"\x00\x00\x00\xff\xff" * 13_107
                sent += len(block)
                yield block

    headers = {"content-type": "text/plain", "content-encoding": "deflate"}
    _answer(monkeypatch, lambda _r: httpx.Response(200, stream=Blocks(), headers=headers))
    page = await search_mod._download("https://docs.example.com/x", 5.0, CAP)
    assert (page.text, page.cut) == ("", True)
    assert sent < 2 * CAP + 200_000


_WORDS = " ".join(str(n) for n in range(40_000)).encode()


def _bare_deflate(data: bytes) -> bytes:
    stream = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    return stream.compress(data) + stream.flush()


@pytest.mark.parametrize("chunk", [1, 7, 4096, 10**9])
@pytest.mark.parametrize(
    ("encoding", "packed"),
    [
        ("", _WORDS),
        ("identity", _WORDS),
        ("gzip", gzip.compress(_WORDS)),
        ("GZip", gzip.compress(_WORDS)),
        ("deflate", zlib.compress(_WORDS)),
        ("deflate", _bare_deflate(_WORDS)),
        ("deflate, gzip", gzip.compress(zlib.compress(_WORDS))),
    ],
)
def test_a_page_unpacks_to_what_was_packed(encoding: str, packed: bytes, chunk: int) -> None:
    if chunk == 1:
        packed = packed[:3000]
    unpacker = Unpacker(encoding.split(","))
    parts = [packed[at : at + chunk] for at in range(0, len(packed), chunk)]
    out = b"".join(piece for part in parts for piece in unpacker.feed(part))
    assert out == _WORDS if chunk != 1 else out and _WORDS.startswith(out)


async def test_a_page_that_does_not_unpack_is_a_failed_fetch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    headers = {"content-type": "text/plain", "content-encoding": "gzip"}
    _answer(monkeypatch, lambda _r: httpx.Response(200, stream=Body(b"not gzip"), headers=headers))
    said = await refused(search_mod.web_fetch(None, "https://docs.example.com/x"))
    assert said.startswith("Error: fetch failed (")


async def test_every_hop_and_the_last_address_are_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/end":
            return httpx.Response(200, text="done")
        to = {"/a": "https://two.example.com/b", "/b": "/end"}[request.url.path]
        return httpx.Response(302, headers={"location": to})

    asked = _answer(monkeypatch, handler)
    await search_mod.web_fetch(None, "https://one.example.com/a")
    end = "https://two.example.com/end"
    assert asked == [
        "https://one.example.com/a",
        "https://one.example.com/a",
        "https://two.example.com/b",
        end,
        end,
    ]


async def test_a_slow_lookup_does_not_hold_up_the_event_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def slow(*_args: object, **_kwargs: object) -> list[object]:
        time.sleep(1.0)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 80))]

    monkeypatch.setattr(search_mod.socket, "getaddrinfo", slow)
    loop = asyncio.get_running_loop()
    gaps: list[float] = []

    async def tick() -> None:
        while True:
            before = loop.time()
            await asyncio.sleep(0.01)
            gaps.append(loop.time() - before)

    ticker = asyncio.ensure_future(tick())
    try:
        said = await refused(search_mod.web_fetch(None, "http://slow.example.com/"))
    finally:
        ticker.cancel()
    assert said == "Error: that address cannot be fetched"
    assert len(gaps) > 20 and max(gaps) < 0.5


async def test_a_lookup_that_never_answers_ends_at_the_fetch_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(search_mod, "_endpoint", lambda: ("", 0.2, 5, CAP))
    release = threading.Event()

    def stuck(*_args: object, **_kwargs: object) -> list[object]:
        release.wait(3)
        return []

    monkeypatch.setattr(search_mod.socket, "getaddrinfo", stuck)
    started = time.monotonic()
    try:
        said = await refused(search_mod.web_fetch(None, "http://slow.example.com/"))
        took = time.monotonic() - started
    finally:
        release.set()
    assert said == "Error: could not resolve host (no answer within search.timeout_seconds)"
    assert took < 2


async def test_the_lookup_at_connect_time_has_the_same_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def stuck(_host: str, _port: int) -> list[tuple[object, ...]]:
        await asyncio.sleep(3)
        return []

    monkeypatch.setattr(search_mod, "_endpoint", lambda: ("", 0.2, 5, CAP))
    monkeypatch.setattr(search_mod, "_blocked_reason", lambda _url: None)
    monkeypatch.setattr(search_mod, "_pinned_transport", lambda: search_mod._PinnedTransport(stuck))
    async with asyncio.timeout(2):
        said = await refused(search_mod.web_fetch(None, "http://slow.example.com/"))
    assert "could not resolve host (no answer within search.timeout_seconds)" in said
