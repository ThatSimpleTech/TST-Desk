"""While many answers come at once their pieces go out a few at a time (TD-5578)."""

from __future__ import annotations

import asyncio
import random
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest

from tests.test_stream_key_redaction import AROUND, KNOWN, SHAPES
from tests.test_turn_stream_errors import _DONE, _ROLE, _SSE, _event, _text
from tstd import piece_join
from tstd.logging import redact_secrets, register_secret_value
from tstd.loop import agent_loop
from tstd.piece_join import ONE_BY_ONE, PieceWriter
from tstd.protocol import (
    AssistantDelta,
    AssistantReasoning,
    DaemonEvent,
    SessionState,
    TurnComplete,
)
from tstd.provider import ProviderClient
from tstd.router import TierRouter
from tstd.session import Session, SessionEventLog, SessionRunner
from tstd.tools import ToolDispatcher, ToolRegistry

from .test_dispatch import make_config

SID = "s1"
#: Longer than the engine's, so that a busy computer does not decide what waits.
JOIN_S = 0.5


@pytest.fixture(autouse=True)
def nothing_else_answers(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(PieceWriter, "_coming", set())
    monkeypatch.setattr(piece_join, "APART_S", JOIN_S)
    monkeypatch.setattr(piece_join, "JOIN_S", JOIN_S)
    yield
    assert not PieceWriter._coming, "an answer is over and still counted"


def _said(text: str) -> AssistantDelta:
    return AssistantDelta(session_id=SID, delta=text, response_id="r1", seq=1)


def _thought(text: str) -> AssistantReasoning:
    return AssistantReasoning(session_id=SID, delta=text, response_id="r1", seq=1)


def _told(log: SessionEventLog) -> list[tuple[str, str]]:
    """What the log has: the type, and the text of a piece."""
    return [(event.type, getattr(event, "delta", "")) for event in log.all_events]


class _Never:
    """A timer that does not go off."""

    def cancel(self) -> None:
        pass


@asynccontextmanager
async def _others(count: int) -> AsyncIterator[None]:
    """So many other chats have an answer coming."""
    writers = [PieceWriter(SessionEventLog()) for _ in range(count)]
    for writer in writers:
        await writer.write(_said("x"))
    try:
        yield
    finally:
        for writer in writers:
            await writer.close()


async def test_with_few_answers_each_piece_goes_out_as_it_comes() -> None:
    log = SessionEventLog()
    writer = PieceWriter(log)
    async with _others(ONE_BY_ONE - 1):
        for n in range(50):
            await writer.write(_said(f"w{n} "))
            assert _told(log)[-1] == ("assistant_delta", f"w{n} ")
        await writer.close()
    assert len(_told(log)) == 50


async def test_with_many_answers_the_pieces_that_come_soon_are_one() -> None:
    log = SessionEventLog()
    writer = PieceWriter(log)
    async with _others(ONE_BY_ONE):
        for n in range(20):
            await writer.write(_said(f"w{n} "))
        # The first is there at once, the others wait for the clock and no other piece.
        assert _told(log) == [("assistant_delta", "w0 ")]
        await asyncio.sleep(2.5 * JOIN_S)
        rest = "".join(f"w{n} " for n in range(1, 20))
        assert _told(log)[1:] == [("assistant_delta", rest)]
        # Nothing came for a while: the next is there at once.
        await writer.write(_said("late "))
        assert _told(log)[-1] == ("assistant_delta", "late ")
        # The answer ends: what still waits does not wait any longer.
        await writer.write(_said("The "))
        await writer.write(_said("end."))
        await writer.close()
        assert _told(log)[-1] == ("assistant_delta", "The end.")
    assert [event.seq for event in log.all_events] == [1, 2, 3, 4]


async def test_the_more_answers_the_longer_a_piece_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(piece_join, "APART_S", 0.003)
    monkeypatch.setattr(piece_join, "JOIN_S", 0.1)
    waits = []
    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "time", lambda: 1000.0)
    monkeypatch.setattr(loop, "call_later", lambda wait, due: waits.append(wait) or _Never())
    for others in (ONE_BY_ONE, ONE_BY_ONE + 7, 32, 60):
        async with _others(others):
            writer = PieceWriter(SessionEventLog())
            await writer.write(_said("a"))
            waits.clear()
            await writer.write(_said("b"))
            assert waits == pytest.approx([min(0.1, 0.003 * (others + 1))])
            await writer.close()


async def test_when_the_others_are_through_the_pieces_come_alone_again() -> None:
    log = SessionEventLog()
    writer = PieceWriter(log)
    async with _others(ONE_BY_ONE):
        await writer.write(_said("a "))
        await writer.write(_said("b "))
    await writer.write(_said("c "))
    await writer.write(_said("d "))
    assert _told(log) == [("assistant_delta", text) for text in ("a ", "b c ", "d ")]
    await writer.close()


async def test_nothing_overtakes_the_pieces_that_wait() -> None:
    """The order in the log is the one in which it happened."""
    log = SessionEventLog()
    writer = PieceWriter(log)
    async with _others(ONE_BY_ONE):
        await writer.write(_thought("Hm. "))
        await writer.write(_thought("Yes. "))
        await writer.write(_said("One. "))
        await writer.write(_said("Two. "))
        await log.add(SessionState(session_id=SID, state="cancelled", seq=1))
        await writer.write(_said("Three. "))
        await writer.close()
    assert _told(log) == [
        ("assistant_reasoning", "Hm. "),
        ("assistant_reasoning", "Yes. "),
        ("assistant_delta", "One. Two. "),
        ("session_state", ""),
        ("assistant_delta", "Three. "),
    ]


async def test_two_answers_of_one_chat_keep_their_own_pieces() -> None:
    log = SessionEventLog()
    writers = [PieceWriter(log), PieceWriter(log)]
    async with _others(ONE_BY_ONE):
        for n in range(6):
            for name, writer in zip("ab", writers, strict=True):
                piece = _said(f"{name}{n} ").model_copy(update={"response_id": name})
                await writer.write(piece)
        for writer in writers:
            await writer.close()
    for name in "ab":
        pieces = [e for e in log.all_events if isinstance(e, AssistantDelta)]
        text = "".join(e.delta for e in pieces if e.response_id == name)
        assert text == "".join(f"{name}{n} " for n in range(6))


@pytest.mark.parametrize("seed", range(25))
async def test_a_key_in_the_pieces_stays_hidden(seed: int, monkeypatch: pytest.MonkeyPatch) -> None:
    """Whichever pieces are joined, the log has what the scrub of the whole text gives."""
    monkeypatch.setattr("tstd.logging._KNOWN_SECRETS", ())
    register_secret_value(KNOWN)
    monkeypatch.setattr(piece_join, "ONE_BY_ONE", 0)
    monkeypatch.setattr(piece_join, "JOIN_S", 0.002)
    rng = random.Random(seed)
    keys = rng.sample([*SHAPES.values(), *AROUND.values()], 3)
    text = "So: " + " and ".join(keys) + ", he asks."
    log = SessionEventLog()
    writer = PieceWriter(log)
    at = 0
    while at < len(text):
        size = rng.randint(1, 9)
        await writer.write(_said(text[at : at + size]))
        at += size
        if rng.random() < 0.3:
            await asyncio.sleep(rng.choice([0, 0.001, 0.004]))
    await writer.close()
    await log.end_reply("r1")
    assert "".join(text for _, text in _told(log)) == redact_secrets(text)


# -- through the loop ---------------------------------------------------------------


class _Slowly(httpx.AsyncByteStream):
    """An answer in pieces that stays open until *go_on*."""

    def __init__(self, pieces: list[bytes], rest: list[bytes], go_on: asyncio.Event) -> None:
        self._pieces, self._rest, self._go_on = pieces, rest, go_on

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for piece in self._pieces:
            yield piece
        await self._go_on.wait()
        for piece in self._rest:
            yield piece


@asynccontextmanager
async def _answering(
    tmp_path: Path, pieces: list[bytes], rest: list[bytes], go_on: asyncio.Event
) -> AsyncIterator[Session]:
    """A chat whose model gives *pieces*, and *rest* when it may *go_on*."""

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers=_SSE, stream=_Slowly(pieces, rest, go_on))

    client = ProviderClient(
        "http://gateway.test/v1",
        "test-key",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    config = make_config()
    session = Session(str(tmp_path))
    dispatcher = ToolDispatcher(ToolRegistry())

    async def factory(*_args: object) -> ProviderClient:
        return client

    async def loop_fn(sess: Session) -> None:
        await agent_loop(sess, TierRouter(), factory, config, tool_dispatcher=dispatcher)

    runner = SessionRunner(session, loop_fn)
    await runner.start()
    try:
        yield session
    finally:
        await runner.cancel()


async def _until(session: Session, kind: type[DaemonEvent]) -> None:
    seen = 0
    while not any(isinstance(event, kind) for event in session.event_log.all_events):
        seen = await asyncio.wait_for(session.event_log.wait_for_new_event(seen), 5)


def _answer_of(session: Session) -> str:
    events = session.event_log.all_events
    return "".join(e.delta for e in events if isinstance(e, AssistantDelta))


@pytest.mark.parametrize("end", ["whole", "stop", "cancel"])
async def test_an_answer_that_is_cut_off_keeps_every_letter_that_came(
    tmp_path: Path, end: str
) -> None:
    words = [f"w{n} " for n in range(40)]
    thought = _event({"id": "c1", "choices": [{"index": 0, "delta": {"reasoning": "Hm. "}}]})
    go_on = asyncio.Event()
    pieces = [_ROLE, thought, thought, *map(_text, words)]
    rest = [_text("The end."), _text("", finish="stop"), _DONE]
    async with (
        _others(ONE_BY_ONE),
        _answering(tmp_path, pieces, rest, go_on) as session,
    ):
        await session.add_user_message("Count")
        await _until(session, AssistantReasoning)
        # The model says nothing more for now: all it said is read, and waits.
        await asyncio.sleep(JOIN_S / 3)
        assert _answer_of(session) == ""
        if end == "whole":
            await asyncio.sleep(2 * JOIN_S)
            assert _answer_of(session) == "".join(words)
            go_on.set()
        elif end == "stop":
            await session.stop_turn()
        else:
            await session.cancel()
        if end != "cancel":
            await _until(session, TurnComplete)
        assert _answer_of(session) == "".join(words) + ("The end." if end == "whole" else "")
        events = session.event_log.all_events
        kinds = [event.type for event in events]
        last = len(kinds) - 1 - kinds[::-1].index("assistant_delta")
        if end == "cancel":
            states = [e for e in events if isinstance(e, SessionState)]
            assert states[-1].state == "cancelled"
            assert last < events.index(states[-1])
        else:
            assert last < kinds.index("turn_complete")
            assert kinds.count("assistant_delta") < 5
