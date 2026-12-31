"""A helper's long answer is not cut off while it is being written (TD-5515).

Helpers streamed only when the provider was a bare ``ProviderClient``. For a
keyed endpoint the daemon hands out a ``RefreshingProvider`` around one, so in
the app every helper call went out non-streamed: ``read_timeout`` capped the
whole answer, and a slow local model's was thrown away and asked for again
from the start. These tests run helpers on the daemon's own client factory
against a model server on a real socket, with the timeouts scaled down.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import pytest

from tests.test_delegate import _parent_dispatcher, _workspace
from tstd.config import CredentialConfig, ModelConfig, Preset, ProviderRetryConfig, TierConfig
from tstd.context import PromptAssembler
from tstd.cost import CostTracker
from tstd.daemon import Daemon
from tstd.protocol import CostUpdate
from tstd.provider_refresh import RefreshingProvider
from tstd.reply_retry import CUT_OFF_RETRIES, STALL_RETRIES
from tstd.router import TierRouter
from tstd.session import Session
from tstd.tools.delegate import DelegateRuntime, run_worker_child
from tstd.tools.workflow import handle_workflow

# The longest silence the client sits through, and the server's pace.
READ = 0.4
GAP = 0.08
# Three times the read timeout to write, and never a gap near it.
LONG = tuple(f"line {n}. " for n in range(15))
USAGE = {"prompt_tokens": 50, "completion_tokens": 7, "total_tokens": 57}


@dataclass(frozen=True)
class Reply:
    """One scripted answer: its deltas, *GAP* apart, and how it ends."""

    deltas: tuple[str | dict[str, Any], ...]
    ends: Literal["stop", "tool_calls", "only done", "drops", "goes silent", "refused"] = "stop"


class ModelServer:
    """An OpenAI-compatible server on loopback; ``reply(n)`` is its nth answer."""

    def __init__(self, reply: Callable[[int], Reply]) -> None:
        self._reply = reply
        self.bodies: list[dict[str, Any]] = []
        # The first piece of a streamed answer is out.
        self.writing = asyncio.Event()
        # The caller closed the connection while an answer was unfinished.
        self.hung_up = asyncio.Event()

    async def __aenter__(self) -> ModelServer:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.url = f"http://127.0.0.1:{self._server.sockets[0].getsockname()[1]}/v1"
        return self

    async def __aexit__(self, *_exc: object) -> None:
        self._server.close()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(ConnectionError, asyncio.IncompleteReadError):
            head = await reader.readuntil(b"\r\n\r\n")
            size = next(
                int(line.split(b":")[1])
                for line in head.split(b"\r\n")
                if line.lower().startswith(b"content-length")
            )
            body = json.loads(await reader.readexactly(size))
            self.bodies.append(body)
            reply = self._reply(len(self.bodies))
            send = self._stream if body.get("stream") else self._whole
            sending = asyncio.create_task(send(writer, reply))
            caller_left = asyncio.create_task(reader.read())
            await asyncio.wait({sending, caller_left}, return_when=asyncio.FIRST_COMPLETED)
            if not sending.done():
                self.hung_up.set()
            for task in (sending, caller_left):
                task.cancel()
            await asyncio.gather(sending, caller_left, return_exceptions=True)
        writer.close()

    async def _whole(self, writer: asyncio.StreamWriter, reply: Reply) -> None:
        """A non-streamed answer: not a byte until all of it is written."""
        await asyncio.sleep(GAP * len(reply.deltas))
        if reply.ends == "drops":
            return
        if reply.ends == "goes silent":
            await asyncio.Event().wait()
        text = "".join(d for d in reply.deltas if isinstance(d, str))
        message = {"role": "assistant", "content": text}
        choice = {"index": 0, "message": message, "finish_reason": "stop"}
        payload = json.dumps({"id": "c1", "choices": [choice], "usage": USAGE}).encode()
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n"
            b"Content-Length: " + str(len(payload)).encode() + b"\r\n\r\n" + payload
        )
        await writer.drain()

    async def _stream(self, writer: asyncio.StreamWriter, reply: Reply) -> None:
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
            b"Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
        )

        async def event(data: str) -> None:
            line = f"data: {data}\n\n".encode()
            writer.write(f"{len(line):x}\r\n".encode() + line + b"\r\n")
            await writer.drain()

        async def choice(delta: dict[str, Any], finish: str | None = None) -> None:
            chunk = {"index": 0, "delta": delta, "finish_reason": finish}
            await event(json.dumps({"id": "c1", "choices": [chunk]}))

        for delta in reply.deltas:
            await choice({"content": delta} if isinstance(delta, str) else delta)
            self.writing.set()
            await asyncio.sleep(GAP)
        if reply.ends == "drops":
            return  # a chunked body with no last chunk: the connection was lost
        if reply.ends == "goes silent":
            await asyncio.Event().wait()
        if reply.ends == "refused":
            await event(json.dumps({"error": {"message": "bad request", "code": "400"}}))
        else:
            if reply.ends != "only done":
                await choice({}, reply.ends)
            await event(json.dumps({"id": "c1", "choices": [], "usage": USAGE}))
            await event("[DONE]")
        writer.write(b"0\r\n\r\n")
        await writer.drain()


def _config(url: str, *, retries: int, wait: float) -> ModelConfig:
    def tier(slug: str) -> TierConfig:
        return TierConfig(
            slug=slug,
            base_url=url,
            credential="gateway",
            input_price=1.0,
            output_price=2.0,
            cache_read_price=0.5,
            context_window=100_000,
            max_output_tokens=1_000,
            read_timeout=READ,
        )

    return ModelConfig(
        presets={
            "test": Preset(brain=tier("brain"), worker=tier("worker"), validator=tier("validator"))
        },
        active_preset="test",
        credentials={"gateway": CredentialConfig(name="Gateway", base_url=url)},
        provider_retry=ProviderRetryConfig(max_retries=retries, initial_delay=wait, max_delay=wait),
    )


Start = Callable[..., Any]


@pytest.fixture
async def start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Start]:
    """A chat whose helpers get their provider from the daemon, as in the app."""

    async def stored_key(_provider_name: str = "") -> str:
        return "test-key"

    monkeypatch.setattr("tstd.keychain.get_api_key", stored_key)
    daemons: list[Daemon] = []

    def chat(server: ModelServer, *, retries: int = 2, wait: float = 0.01) -> Session:
        config = _config(server.url, retries=retries, wait=wait)
        monkeypatch.setattr("tstd.daemon.cached_config", lambda: config)
        daemon = Daemon(data_dir=tmp_path / "data")
        daemons.append(daemon)
        workspace = _workspace(tmp_path)
        session = Session(str(workspace))
        session.router = TierRouter()
        session.router.set_ultracode(True)
        session.cost_tracker = CostTracker(config)
        session.delegate_runtime = DelegateRuntime(
            provider_factory=daemon._client_for,
            config=config,
            dispatcher=_parent_dispatcher(workspace),
            assembler=PromptAssembler(session.workspace_path),
            session_start=time.time(),
        )
        return session

    yield chat
    for daemon in daemons:
        for client in daemon._clients.values():
            # What the helpers were given is the wrapper, not a bare client.
            assert isinstance(client, RefreshingProvider)
            await client.close()


async def _delegate(chat: Session) -> str:
    return await run_worker_child(parent=chat, task="write it up")


async def _workflow(chat: Session) -> str:
    out = await handle_workflow(chat, [{"task": "write it up", "kind": "research"}], check=False)
    return out.text


def _assert_streamed(server: ModelServer) -> None:
    assert [body.get("stream") for body in server.bodies] == [True] * len(server.bodies)


# ── A long answer ────────────────────────────────────────────────────────


@pytest.mark.parametrize("run", [_delegate, _workflow])
async def test_an_answer_slower_than_the_read_timeout_needs_one_request(
    start: Start, run: Callable[[Session], Any]
) -> None:
    async with ModelServer(lambda n: Reply(LONG) if n == 1 else Reply(("Goal: met",))) as server:
        chat = start(server)
        began = time.monotonic()
        report = await run(chat)
        assert time.monotonic() - began > 2 * READ, "the answer outlasted the read timeout"

    # Before TD-5515: three requests, each cut at the read timeout, and
    # "Worker stopped: Request timed out". A research workflow task gets one
    # comparison after its answer (TD-5604), never a retry of the slow reply.
    assert "".join(LONG).strip() in report
    assert len(server.bodies) == (2 if run is _workflow else 1)
    _assert_streamed(server)


async def test_a_streamed_tool_call_runs_and_its_thinking_goes_back(start: Start) -> None:
    thinking = [{"type": "reasoning.text", "text": "Read it.", "index": 0}]

    def call(**function: str) -> dict[str, Any]:
        return {"tool_calls": [{"index": 0, "id": "call-1", "function": function}]}

    reads = Reply(
        (
            {"reasoning_details": thinking},
            call(name="fs_read", arguments='{"path": '),
            call(arguments='"notes.md"}'),
        ),
        ends="tool_calls",
    )
    async with ModelServer(lambda n: reads if n == 1 else Reply(("It says hello.",))) as server:
        assert await _delegate(start(server)) == "It says hello."

    step, result = server.bodies[1]["messages"][-2:]
    assert step["tool_calls"][0]["function"] == {
        "name": "fs_read",
        "arguments": '{"path": "notes.md"}',
    }
    assert step["reasoning_details"] == thinking
    assert "hello from notes" in result["content"]


@pytest.mark.parametrize("run", [_delegate, _workflow])
async def test_an_answer_that_ends_with_only_done_is_kept(
    start: Start, run: Callable[[Session], Any]
) -> None:
    """Some servers send no ``finish_reason``; ``[DONE]`` says the answer is whole."""
    async with ModelServer(
        lambda n: Reply(("All ", "done."), ends="only done") if n == 1 else Reply(("Goal: met",))
    ) as server:
        chat = start(server)
        report = await run(chat)

    expected = 2 if run is _workflow else 1
    assert "All done." in report
    assert len(server.bodies) == expected
    assert len(chat.cost_tracker.calls) == expected


async def test_a_piece_with_its_unused_fields_set_to_null_is_read(start: Start) -> None:
    piece = {"content": "All done.", "tool_calls": None}
    async with ModelServer(lambda _n: Reply((piece,))) as server:
        assert await _delegate(start(server)) == "All done."


# ── An answer that breaks partway ────────────────────────────────────────


@pytest.mark.parametrize("ends", ["drops", "goes silent"])
async def test_an_answer_that_breaks_partway_is_asked_for_again(
    start: Start, ends: Literal["drops", "goes silent"]
) -> None:
    async with ModelServer(
        lambda n: Reply(("The fix is to dele",), ends=ends) if n == 1 else Reply(("All done.",))
    ) as server:
        # The first try's text is no part of the report.
        assert await _delegate(start(server)) == "All done."

    assert len(server.bodies) == 2
    assert server.bodies[0] == server.bodies[1]
    _assert_streamed(server)


@pytest.mark.parametrize(
    ("reply", "retries", "requests", "error"),
    [
        # The main chat's own allowances, not provider_retry's five.
        (Reply(("half",), ends="drops"), 5, 1 + CUT_OFF_RETRIES, "interrupted mid-response"),
        (Reply(("half",), ends="goes silent"), 5, 1 + STALL_RETRIES, "partway through the reply"),
        # max_retries 0 turns both off.
        (Reply(("half",), ends="drops"), 0, 1, "interrupted mid-response"),
        (Reply(("half",), ends="goes silent"), 0, 1, "partway through the reply"),
        # Asking again would only be refused again.
        (Reply(("half",), ends="refused"), 5, 1, "bad request"),
        # Silent from the start: provider_retry's, and spent there once.
        (Reply((), ends="goes silent"), 1, 2, "after accepting the request"),
    ],
)
async def test_the_allowance_is_the_main_chats_and_then_the_helper_ends(
    start: Start, reply: Reply, retries: int, requests: int, error: str
) -> None:
    async with ModelServer(lambda _n: reply) as server:
        report = await _delegate(start(server, retries=retries))

    assert report.startswith("Worker stopped: ")
    assert error in report
    assert len(server.bodies) == requests
    _assert_streamed(server)


async def test_only_the_finished_answer_is_paid_for_and_once(start: Start) -> None:
    async with ModelServer(
        lambda n: Reply(("half",), ends="drops") if n == 1 else Reply(("All done.",))
    ) as server:
        chat = start(server)
        await _delegate(chat)

    (paid,) = chat.cost_tracker.calls
    assert (paid.prompt_tokens, paid.completion_tokens, paid.source) == (50, 7, "worker")
    assert len([e for e in chat.event_log.all_events if isinstance(e, CostUpdate)]) == 1


# ── Stop ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("end", [Session.stop_turn, Session.cancel])
@pytest.mark.parametrize("when", ["during the answer", "during the wait"])
async def test_stop_ends_the_helper_at_once_and_hangs_up(
    start: Start, end: Callable[[Session], Any], when: str
) -> None:
    waits = when == "during the wait"
    reply = Reply(("half",), ends="goes silent") if waits else Reply(LONG * 20)
    async with ModelServer(lambda _n: reply) as server:
        # A minute between tries, so only Stop can end the wait in time.
        chat = start(server, wait=60.0)
        await chat.set_state("running")
        await chat.add_user_message("go")
        helper = asyncio.create_task(_delegate(chat))
        await asyncio.wait_for(server.writing.wait(), 3)
        if waits:
            # The stalled answer is hung up on before the wait, not after it.
            await asyncio.wait_for(server.hung_up.wait(), 3)
            await asyncio.sleep(0.05)
        assert not helper.done()

        await end(chat)
        report = await asyncio.wait_for(helper, 1)

        assert report.startswith("Worker stopped: parent ")
        await asyncio.wait_for(server.hung_up.wait(), 1)
        assert len(server.bodies) == 1
