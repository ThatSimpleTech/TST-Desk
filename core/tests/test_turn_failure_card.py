"""A provider's failure is a card, not something the agent said (TD-5530).

A refused key or a dead server used to become an assistant message, "I
encountered an error: ...": shown as the agent's words, kept in the
conversation, and sent to the model with the next message. The failure now
rides on ``turn_complete``, and ``retry_turn`` runs the same message again on
the conversation as it stands, so nothing is typed, uploaded or done twice.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from itertools import pairwise
from pathlib import Path
from typing import Any, TypeVar

import httpx
import pytest

from tests.machine_helpers import eventually, loopback_serve, recv_until, window
from tests.test_dispatch import make_config
from tests.test_loop import wait_for_turn
from tests.test_peer_outbound import MACHINE, PHONE
from tstd.cli import _visible_event_line
from tstd.config import ModelConfig, ProviderRetryConfig
from tstd.daemon import Daemon
from tstd.keychain import KeychainError, KeychainLockedError
from tstd.loop import agent_loop
from tstd.managed_guard import PolicyRefusal
from tstd.mock import MockProvider, Script
from tstd.peer_policy import outbound_event
from tstd.protocol import (
    AssistantDelta,
    DaemonEvent,
    ProviderRetry,
    TurnComplete,
    TurnFailure,
    TurnRetried,
    UserTurn,
    build_hello_ack,
)
from tstd.provider import (
    NO_REPLY,
    ChatCompletionRequest,
    ChatMessage,
    FunctionCall,
    ProviderClient,
    RetryConfig,
    ToolCall,
)
from tstd.router import TierRouter
from tstd.scheduler.runner import turn_outcome
from tstd.session import QueuedUserMessage, Session, SessionRunner
from tstd.session_persist import LogTail, SessionPersist
from tstd.turn_seal import open_turn

_SSE = {"content-type": "text/event-stream"}
Reply = tuple[int, str]
_E = TypeVar("_E", bound=DaemonEvent)
#: What follows a turn that got no reply.
TURN = ("assistant", "user")


def _answer(text: str) -> Reply:
    chunks = [
        {"id": "c1", "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}]},
        {"id": "c1", "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
    ]
    return 200, "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"


def _refusal(status: int, message: str) -> Reply:
    return status, json.dumps({"error": {"message": message}})


class _Server:
    """A model server that gives *replies* in turn and keeps what it was asked."""

    def __init__(self, *replies: Reply | Exception) -> None:
        self._replies = list(replies)
        self.asked: list[list[dict[str, Any]]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(json.loads(request.content)["messages"])
        reply = self._replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        status, body = reply
        return httpx.Response(status, headers=_SSE if status == 200 else None, content=body)

    def client(self, retries: int) -> ProviderClient:
        return ProviderClient(
            "http://mock.local/v1",
            "test-key",
            client=httpx.AsyncClient(transport=httpx.MockTransport(self.handle)),
            retry_config=RetryConfig(
                max_retries=retries, initial_delay=0.001, max_delay=0.001, jitter_factor=0.0
            ),
        )

    def spoken(self, request: int) -> list[tuple[str, Any]]:
        """Request *request*'s messages without the system prompt."""
        return [(m["role"], m.get("content")) for m in self.asked[request] if m["role"] != "system"]


def _config(retries: int) -> ModelConfig:
    config = make_config()
    config.provider_retry = ProviderRetryConfig(
        max_retries=retries, initial_delay=0.001, max_delay=0.001
    )
    return config


@asynccontextmanager
async def _loop(
    tmp_path: Path, server: _Server, *, retries: int = 0, before: list[ChatMessage] | None = None
) -> AsyncIterator[Session]:
    session = Session(str(tmp_path))
    session.conversation.extend(before or [])
    client = server.client(retries)

    async def factory(*_args: object) -> ProviderClient:
        return client

    config = _config(retries)
    config.presets["test"].brain.vision = True
    runner = SessionRunner(
        session, loop_factory=lambda s: agent_loop(s, TierRouter(), factory, config)
    )
    await runner.start()
    try:
        yield session
    finally:
        await runner.cancel()
        await client.close()


def _of(session: Session, kind: type[_E]) -> list[_E]:
    return [e for e in session.event_log.all_events if isinstance(e, kind)]


def _said(session: Session) -> str:
    return "".join(e.delta for e in _of(session, AssistantDelta))


# ── what a failure leaves behind ─────────────────────────────────────────


async def test_a_refused_key_is_not_something_the_agent_said(tmp_path: Path) -> None:
    server = _Server(_refusal(401, "Incorrect API key provided: abc"), _answer("Hello."))
    async with _loop(tmp_path, server) as session:
        await session.add_user_message("say hello")
        failed = await wait_for_turn(session, 1)

        assert (failed.failed, failed.error_code) == (True, "auth_failed")
        assert _said(session) == ""
        assert [m.role for m in session.conversation if m.role != "system"] == ["user"]
        failure = failed.failure
        assert failure is not None
        assert failure.detail
        assert "Incorrect API key provided: abc" in failure.raw
        assert (failure.model, failure.host) == ("test-brain", "mock.local")

        await session.add_user_message("are you there?")
        await wait_for_turn(session, 2)

    # What the model is told after a failure: both messages, and between them
    # only that the first got no reply. The error itself is not in there.
    assert server.spoken(1) == [
        ("user", "say hello"),
        ("assistant", NO_REPLY),
        ("user", "are you there?"),
    ]
    asked = [m.content for m in session.conversation if m.role == "user"]
    assert asked == ["say hello", "are you there?"]


class _Alternating(_Server):
    """A server whose chat template takes user and assistant in turn only.

    As Mistral's templates count: a tool result and an assistant message with
    tool calls are neither.
    """

    def handle(self, request: httpx.Request) -> httpx.Response:
        said = [
            m["role"]
            for m in json.loads(request.content)["messages"]
            if m["role"] in ("user", "assistant") and not m.get("tool_calls")
        ]
        if any(one == two for one, two in pairwise(said)):
            status, body = _refusal(400, "Conversation roles must alternate user/assistant/...")
            return httpx.Response(status, content=body)
        return super().handle(request)


async def test_a_strict_server_answers_again_after_a_failed_turn(tmp_path: Path) -> None:
    server = _Alternating(_refusal(503, "loading model"), *[_answer("Hello.")] * 3)
    async with _loop(tmp_path, server) as session:
        for n, text in enumerate(["one", "two", "three", "four"], start=1):
            await session.add_user_message(text)
            await wait_for_turn(session, n)
        assert [turn.failed for turn in _of(session, TurnComplete)] == [True, False, False, False]


async def test_a_strict_server_answers_again_after_a_turn_that_failed_at_work(
    tmp_path: Path,
) -> None:
    # The turn had run a tool, so its last message is the tool's result.
    server = _Alternating(_refusal(503, "loading model"), *[_answer("Hello.")] * 2)
    call = ToolCall(id="c1", function=FunctionCall(name="fs_read", arguments="{}"))
    before = [
        ChatMessage(role="system", content="You help."),
        ChatMessage(role="user", content="read it"),
        ChatMessage(role="assistant", tool_calls=[call]),
        ChatMessage(role="tool", content="the file", tool_call_id="c1"),
    ]
    async with _loop(tmp_path, server, before=before) as session:
        for n, text in enumerate(["one", "two", "three"], start=1):
            await session.add_user_message(text)
            await wait_for_turn(session, n)
        assert [turn.failed for turn in _of(session, TurnComplete)] == [True, False, False]
        assert [m.role for m in session.conversation].count("assistant") == 3
    assert [role for role, _ in server.spoken(0)] == ["user", "assistant", "tool", *TURN]


def test_only_a_turn_without_a_reply_is_closed() -> None:
    call = ToolCall(id="c1", function=FunctionCall(name="fs_read", arguments="{}"))
    messages = [
        ChatMessage(role="user", content="read it"),
        ChatMessage(role="assistant", tool_calls=[call]),
        ChatMessage(role="tool", content="the file", tool_call_id="c1"),
        # Typed while the turn ran: it joined that turn.
        ChatMessage(role="user", content="and the other one", steer=True),
        ChatMessage(role="assistant", content="Read both."),
        ChatMessage(role="user", content="thanks"),
    ]
    assert ChatCompletionRequest(model="m", messages=messages).sent_messages() == messages


async def test_a_missing_key_names_the_key_to_store(tmp_path: Path) -> None:
    session = Session(str(tmp_path))
    config = _config(0)
    config.presets["test"].brain.credential = "tower"

    async def factory(*_args: object) -> ProviderClient:
        raise KeychainError("no API key is stored for 'tower'")

    runner = SessionRunner(
        session, loop_factory=lambda s: agent_loop(s, TierRouter(), factory, config)
    )
    await runner.start()
    try:
        await session.add_user_message("hi")
        failed = await wait_for_turn(session, 1)
    finally:
        await runner.cancel()

    assert failed.error_code == "missing_api_key"
    assert failed.failure == TurnFailure(
        detail="no API key is stored for 'tower'",
        model="test-brain",
        host="mock.local",
        credential="tower",
    )
    assert _said(session) == ""
    assert all(m.role != "assistant" for m in session.conversation)


@pytest.mark.parametrize(
    ("refusal", "code"),
    [
        (
            PolicyRefusal("mock.local is not a model host your organisation allows"),
            "managed_by_policy",
        ),
        (KeychainLockedError("The login keychain is locked"), "keychain_locked"),
    ],
)
async def test_a_refused_call_ends_with_its_own_reason(
    tmp_path: Path, refusal: KeychainError, code: str
) -> None:
    """TD-5536: neither is a missing key, so the window must not ask for one."""
    session = Session(str(tmp_path))
    config = _config(0)

    async def factory(*_args: object) -> ProviderClient:
        raise refusal

    runner = SessionRunner(
        session, loop_factory=lambda s: agent_loop(s, TierRouter(), factory, config)
    )
    await runner.start()
    try:
        await session.add_user_message("hi")
        failed = await wait_for_turn(session, 1)
    finally:
        await runner.cancel()

    assert failed.error_code == code
    assert failed.failure is not None
    assert failed.failure.detail == str(refusal)


async def test_an_empty_reply_is_not_something_the_agent_said(tmp_path: Path) -> None:
    server = _Server(_answer(""), _answer(""), _answer(""))
    async with _loop(tmp_path, server) as session:
        await session.add_user_message("say hello")
        failed = await wait_for_turn(session, 1)

    assert failed.error_code == "empty_completion"
    assert failed.failure is not None
    assert failed.failure.detail.startswith("No answer: ")
    assert _said(session) == ""
    assert all(m.role != "assistant" for m in session.conversation)


async def test_a_scheduled_run_still_says_why_it_failed(tmp_path: Path) -> None:
    """The receipt and the mail had the error as reply text; now it is added to them."""
    server = _Server(_refusal(401, "Incorrect API key provided: abc"))
    async with _loop(tmp_path, server) as session:
        await session.add_user_message("say hello")
        failed = await wait_for_turn(session, 1)

    assert failed.failure is not None
    assert turn_outcome(session) == (failed.failure.detail, True, "auth_failed")


def test_a_terminal_says_why_the_turn_failed() -> None:
    ended = {"type": "turn_complete", "failed": True, "error_code": "auth_failed"}
    assert _visible_event_line(ended) == "turn failed: auth_failed"
    ended["failure"] = {"detail": "The key was refused."}
    assert _visible_event_line(ended) == "turn failed: auth_failed: The key was refused."


def test_another_computers_window_does_not_learn_the_address() -> None:
    """The same as a fallback's hosts: the model's name goes, its address does not."""
    failure = TurnFailure(detail="refused", model="m", host="10.0.0.5:4000", credential="tower")
    ended = TurnComplete(
        session_id="s",
        tokens=0,
        cost=0,
        tier="brain",
        duration=0,
        failed=True,
        failure=failure,
        seq=1,
    )
    assert outbound_event(ended, PHONE) is ended
    sent = outbound_event(ended, MACHINE)
    assert isinstance(sent, TurnComplete)
    assert sent.failure == TurnFailure(detail="refused", model="m")


# ── trying again ─────────────────────────────────────────────────────────


async def test_retry_runs_the_same_message_once_more_with_its_files(tmp_path: Path) -> None:
    picture = [
        {"type": "text", "text": "what is this?"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
    ]
    server = _Server(httpx.ConnectError("refused"), _answer("A cat."))
    async with _loop(tmp_path, server) as session:
        await session.add_user_message(QueuedUserMessage(display="what is this?", provider=picture))
        failed = await wait_for_turn(session, 1)
        assert failed.error_code == "connection_error"

        assert session.retry_turn() is None
        assert session.turn_in_flight
        done = await wait_for_turn(session, 2)

        assert (done.failed, _said(session)) == (False, "A cat.")
        (asked,) = _of(session, UserTurn)
        (retried,) = _of(session, TurnRetried)
        assert retried.turn_id == asked.turn_id
        assert not session.turn_in_flight

    assert server.asked[0] == server.asked[1]


def test_the_handshake_says_the_engine_can_retry() -> None:
    assert json.loads(build_hello_ack())["retry_turn"] is True


async def test_retry_is_refused_when_nothing_failed(tmp_path: Path) -> None:
    server = _Server(_answer("Hello."))
    async with _loop(tmp_path, server) as session:
        assert session.retry_turn() == "nothing_to_retry"
        await session.add_user_message("say hello")
        assert session.retry_turn() == "turn_in_progress"
        await wait_for_turn(session, 1)
        assert session.retry_turn() == "nothing_to_retry"
    assert len(server.asked) == 1


async def test_a_grok_chat_is_not_run_again_here(tmp_path: Path) -> None:
    """Grok holds that conversation; running it here would answer from an empty one."""
    session = Session(str(tmp_path))
    session.engine = "grok"
    assert session.retry_turn() == "retry_unsupported"


async def test_retry_drops_the_failure_line_an_older_version_stored(tmp_path: Path) -> None:
    """A chat that failed before this version has the error as the agent's words."""
    before = [
        ChatMessage(role="user", content="say hello"),
        ChatMessage(role="assistant", content="I encountered an error: Incorrect API key."),
    ]
    server = _Server(_answer("Hello."))
    async with _loop(tmp_path, server, before=before) as session:
        for event in (
            UserTurn(session_id=session.id, turn_id="t-1", content="say hello", seq=1),
            TurnComplete(
                session_id=session.id,
                tokens=0,
                cost=0,
                tier="brain",
                duration=0,
                failed=True,
                error_code="auth_failed",
                seq=1,
            ),
        ):
            await session.event_log.add(event)
        assert session.retry_turn() is None
        await wait_for_turn(session, 2)

    assert server.spoken(0) == [("user", "say hello")]


async def test_a_wait_before_the_next_try_says_which_try_it_is(tmp_path: Path) -> None:
    server = _Server(
        _refusal(503, "upstream is down"), httpx.ConnectError("refused"), _answer("Hello.")
    )
    async with _loop(tmp_path, server, retries=3) as session:
        await session.add_user_message("say hello")
        done = await wait_for_turn(session, 1)

        assert not done.failed
        assert [(r.attempt, r.of, r.code) for r in _of(session, ProviderRetry)] == [
            (2, 4, "service_unavailable"),
            (3, 4, "connection_error"),
        ]
        order = [type(e) for e in session.event_log.all_events]
        assert order.index(AssistantDelta) > max(
            at for at, kind in enumerate(order) if kind is ProviderRetry
        )


def test_a_retried_turn_is_an_open_turn() -> None:
    """A restart in the middle of the second try finds a cut turn, not a failed one."""
    asked = UserTurn(session_id="s", turn_id="t-1", content="hi", seq=1)
    failed = TurnComplete(
        session_id="s", tokens=0, cost=0, tier="brain", duration=0, failed=True, seq=2
    )
    retried = TurnRetried(session_id="s", turn_id="t-1", seq=3)
    assert not open_turn([asked, failed])
    assert open_turn([asked, failed, retried])

    tail = LogTail(events=((1, "user_turn"), (2, "turn_complete"), (3, "turn_retried")), whole=True)
    assert SessionPersist(Path("/nonexistent")).turn_open("s", tail)


# ── over the socket ──────────────────────────────────────────────────────


@asynccontextmanager
async def _running(data: Path, provider: Any) -> AsyncIterator[Daemon]:
    daemon = Daemon(data_dir=data, provider=provider)
    task = asyncio.create_task(daemon.run())
    try:
        await asyncio.wait_for(daemon._restore_done.wait(), 10)
        yield daemon
    finally:
        daemon._shutdown_event.set()
        await asyncio.wait_for(task, 10)


def _is(kind: str) -> Callable[[dict[str, Any]], bool]:
    return lambda frame: frame.get("type") == kind


async def test_a_window_retries_a_failed_turn_also_after_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("tstd.ws.serve", loopback_serve())
    work = tmp_path / "ws"
    work.mkdir()
    down = MockProvider(default=Script(kind="error", status_code=401, error_code="auth_failed"))
    async with _running(tmp_path / "data", down) as daemon, window(daemon) as ws:
        raw = await daemon._start_session(str(work))
        assert raw is not None
        sid = str(json.loads(raw)["session_id"])
        await ws.send(json.dumps({"type": "attach", "session_id": sid, "from_seq": 1}))
        await ws.send(json.dumps({"type": "user_message", "session_id": sid, "content": "hi"}))
        failed = await recv_until(ws, _is("turn_complete"))
        assert failed["failure"]["detail"]

    up = MockProvider(default=Script(kind="stream", content="Hello."))
    async with _running(tmp_path / "data", up) as daemon, window(daemon) as ws:
        await ws.send(json.dumps({"type": "attach", "session_id": sid, "from_seq": 1}))
        await recv_until(ws, _is("turn_complete"))
        await ws.send(json.dumps({"type": "retry_turn", "session_id": sid}))
        await recv_until(ws, _is("turn_retried"))
        done = await recv_until(ws, _is("turn_complete"))
        assert done["failed"] is False
        row = daemon._session_store.get(sid)
        await eventually(lambda: row is not None and row.attention is None)

        await ws.send(json.dumps({"type": "retry_turn", "session_id": sid}))
        refused = await recv_until(ws, _is("error"))
        assert (refused["code"], refused["in_reply_to"]) == ("nothing_to_retry", "retry_turn")
