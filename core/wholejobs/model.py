"""The stand-in model server: speaks the provider's interface, answers what the job wrote.

``GET /v1/models`` lists the models, ``POST /v1/chat/completions`` gives the next
answer, as a stream or whole. Every request is kept as the bytes that came in.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections import deque
from collections.abc import AsyncIterator, Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from . import wire
from .answers import Answer, Cut, Pause, Piece, Raw, Tool, Wait, say, wait
from .record import Recording
from .request import Request
from .steady import steady_text

#: The model a job's person picks, as the server lists it.
MODEL: dict[str, Any] = {"id": "stand-in-1", "object": "model", "context_length": 200_000}
#: Where the first server listens; the box has a network of its own, so it is always free.
#: Not one of the ports at which the engine looks for a model server by itself.
FIRST_PORT = 4141

#: What the usual answer about the memory waits for.
_WHILE_IT_RUNS = "while the engine runs"
Match = Callable[[Request], bool]


@dataclass(eq=False)
class _Lane:
    """Answers for the requests that fit; the main lane takes the rest."""

    #: Starts the ids of its answers, so that helpers side by side keep theirs.
    name: str
    fits: Match
    answers: deque[Answer] = field(default_factory=deque)
    #: Given again and again, not used up.
    always: bool = False
    given: int = 0


def _tries_the_model(request: Request) -> bool:
    return not request.tools and "to say you are working" in request.new


def _keeps_memory(request: Request) -> bool:
    return not request.tools and "session into workspace memory files" in request.system


class _HungUp(Exception):
    """The engine closed the connection before the answer was whole."""


class StandIn:
    """A model server of a job; most jobs have one."""

    def __init__(
        self, recording: Recording, trouble: Callable[[str], None], number: int = 1
    ) -> None:
        #: The address a person types for this server.
        self.url = f"http://127.0.0.1:{FIRST_PORT + number - 1}/v1"
        #: What the server lists; a job may add to it before the person looks.
        self.models: list[dict[str, Any]] = [dict(MODEL)]
        #: Every request, in the order in which they came.
        self.requests: list[Request] = []
        #: The same without what the app asks in every job: the try of a new model
        #: and, when the app is quit, what to remember of the chat.
        self.calls: list[Request] = []
        self._port = FIRST_PORT + number - 1
        self._name = "" if number == 1 else f"s{number}"
        self._recording = recording
        self._trouble = trouble
        self._main = _Lane("", lambda _r: True)
        self._sides: list[_Lane] = []
        memory = say(wait(_WHILE_IT_RUNS), '{"changes": []}')
        self._usual = [
            _Lane("try", _tries_the_model, deque([say("I am working.")]), always=True),
            _Lane("memory", _keeps_memory, deque([memory]), always=True),
        ]
        self._gates: dict[str, asyncio.Event] = {}
        self._reached: dict[str, asyncio.Event] = {}
        self._came = asyncio.Condition()
        self._last = ""
        self._server: asyncio.Server | None = None
        self._open: set[asyncio.Task[Any]] = set()
        self.engine_quits(False)

    # -- what a job says ------------------------------------------------

    def will(self, *answers: Answer) -> None:
        """The next answers, in the order in which they are asked for."""
        self._main.answers.extend(answers)

    def when(self, fits: Match, *answers: Answer, always: bool = False) -> None:
        """Answers for the requests that fit, beside the others: a helper, a side question."""
        name = chr(ord("a") + len(self._sides))
        self._sides.append(_Lane(name, fits, deque(answers), always))

    def go_on(self, name: str) -> None:
        """Let the answer that waits at ``wait(name)`` go on."""
        self._gate(self._gates, name).set()

    def engine_quits(self, quits: bool) -> None:
        """While the engine is quit, the question what to remember is not answered.

        The engine asks it beside the rest of its end and hangs up when that is done, long
        before a real model has answered. An answer at once would leave it to the clock
        whether the engine still books the call.
        """
        running = self._gate(self._gates, _WHILE_IT_RUNS)
        if quits:
            running.clear()
        else:
            running.set()

    async def waits(self, name: str, seconds: float = 60) -> None:
        """Until an answer stands at ``wait(name)``: all before it has been sent."""
        await asyncio.wait_for(self._gate(self._reached, name).wait(), seconds)

    async def asked(self, count: int, seconds: float = 60) -> None:
        """Until the engine has asked so many times."""
        async with self._came:
            await asyncio.wait_for(self._came.wait_for(lambda: len(self.calls) >= count), seconds)

    def left(self) -> int:
        """Answers nobody asked for."""
        return sum(len(lane.answers) for lane in [self._main, *self._sides] if not lane.always)

    # -- the server -----------------------------------------------------

    async def start(self) -> None:
        """Listen, at first or again after ``stop``."""
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", self._port)

    async def stop(self) -> None:
        """Go away, in the middle of an answer too: nobody answers at the address."""
        if self._server is not None:
            self._server.close()
        for task in list(self._open):
            task.cancel()
        await asyncio.gather(*self._open, return_exceptions=True)
        self._server = None

    @staticmethod
    def _gate(gates: dict[str, asyncio.Event], name: str) -> asyncio.Event:
        return gates.setdefault(name, asyncio.Event())

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task is not None
        self._open.add(task)
        try:
            while await self._one(reader, writer):
                pass
        except (ConnectionError, asyncio.IncompleteReadError, asyncio.CancelledError, _HungUp):
            pass
        finally:
            self._open.discard(task)
            writer.close()

    async def _one(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> bool:
        """One request and its answer; False when the connection is done with."""
        method, path, headers, raw = await wire.request(reader)
        if method == "GET":
            found = {"object": "list", "data": self.models} if path == "/v1/models" else None
            self._recording.asked_list(path, headers, found is not None)
            wire.reply(
                writer, 200 if found else 404, json.dumps(found or {"error": "none"}).encode()
            )
            await writer.drain()
            return True
        request = Request(self._recording.next_request(), path, headers, raw)
        self.requests.append(request)
        note = self._recording.asked(request)
        name, answer = self._answer(request)
        note["answer"] = name
        async with self._came:
            self._came.notify_all()
        gone = asyncio.ensure_future(reader.read(1))
        try:
            whole = await self._send(name, request, answer, writer, gone, note)
        except _HungUp:
            note["hung_up"] = True
            raise
        finally:
            if not gone.done():
                gone.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await gone
            self._recording.answered(request, note)
        return whole

    def _answer(self, request: Request) -> tuple[str, Answer]:
        """The next answer for this request, and its id."""
        lanes = [*(s for s in self._sides if s.answers), *self._usual]
        lane = next((s for s in lanes if s.fits(request)), self._main)
        if lane not in self._usual:
            self.calls.append(request)
        if not lane.answers:
            self._trouble(
                f"the engine asked the model once more than the job has answers for "
                f"(request {request.number}, new in it: {request.new[-300:]!r})"
            )
            return "", Answer(status=400, body=b'{"error": {"message": "the job has no answer"}}')
        answer = lane.answers[0] if lane.always else lane.answers.popleft()
        for question in answer.asked:
            self._look(request, question)
        lane.given += 1
        return f"{self._name}{lane.name}{lane.given}", answer

    def _look(self, request: Request, question: object) -> None:
        if isinstance(question, str):
            if question not in request.new:
                self._trouble(
                    f"request {request.number} does not say {question!r}; "
                    f"new in it: {request.new[-600:]!r}"
                )
        elif callable(question):
            try:
                good = question(request)
            except Exception as e:  # any failure of the job's own check is its answer
                good, question = False, f"{question}: {e!r}"
            if good is False:
                self._trouble(f"request {request.number} is not the expected one: {question}")

    def _usage(self, request: Request, answer: Answer) -> dict[str, Any]:
        """Tokens as a server would count them, from the request in its fixed form."""
        if answer.usage is not None:
            asked, said, cached = answer.usage
        else:
            text = steady_text(request.raw.decode("utf-8", "replace"))
            same = next((i for i, (a, b) in enumerate(zip(text, self._last, strict=False))
                         if a != b), min(len(text), len(self._last)))  # fmt: skip
            self._last = text
            said = sum(len(str(getattr(p, "text", getattr(p, "pieces", ""))))
                       for p in answer.pieces) // 4 + 1  # fmt: skip
            asked, cached = len(text) // 4, same // 4
        return {
            "prompt_tokens": asked,
            "completion_tokens": said,
            "total_tokens": asked + said,
            "prompt_tokens_details": {"cached_tokens": cached},
        }

    async def _send(
        self,
        name: str,
        request: Request,
        answer: Answer,
        writer: asyncio.StreamWriter,
        gone: asyncio.Future[bytes],
        note: dict[str, Any],
    ) -> bool:
        note["status"] = answer.status
        if answer.status != 200:
            wire.reply(writer, answer.status, answer.body, answer.headers)
            await writer.drain()
            return True
        usage = self._usage(request, answer)
        note["usage"] = usage
        if not request.body.get("stream"):
            async for _piece in self._pieces(answer.pieces, gone):
                pass
            wire.reply(
                writer, 200, json.dumps(wire.whole(name, request.model, answer, usage)).encode()
            )
            await writer.drain()
            return True
        writer.write(wire.STREAM)
        index = 0
        plain = any(isinstance(p, Raw) for p in answer.pieces)
        async for piece in self._pieces(answer.pieces, gone):
            if isinstance(piece, Cut):
                writer.transport.abort()
                note["cut"] = True
                return False
            if isinstance(piece, Raw):
                wire.chunk(writer, piece.data)
            for delta in wire.deltas(piece, index, name):
                wire.event(writer, name, request.model, delta)
            index += isinstance(piece, Tool)
            await writer.drain()
        if not plain:
            wire.event(writer, name, request.model, {}, answer.finish_reason)
            wire.event(writer, name, request.model, None, usage=usage)
            wire.chunk(writer, b"data: [DONE]\n\n")
        writer.write(b"0\r\n\r\n")
        await writer.drain()
        return True

    async def _pieces(
        self, pieces: Iterable[Piece], gone: asyncio.Future[bytes]
    ) -> AsyncIterator[Piece]:
        """The pieces to send, each when its time has come; raises when the engine hung up."""
        for piece in pieces:
            if isinstance(piece, Wait):
                self._gate(self._reached, piece.name).set()
                await _or_gone(self._gate(self._gates, piece.name).wait(), gone)
            elif isinstance(piece, Pause):
                await _or_gone(asyncio.sleep(piece.seconds), gone)
            else:
                yield piece


async def _or_gone(what: Any, gone: asyncio.Future[bytes]) -> None:
    waiting = asyncio.ensure_future(what)
    await asyncio.wait({waiting, gone}, return_when=asyncio.FIRST_COMPLETED)
    if not waiting.done():
        waiting.cancel()
        raise _HungUp
