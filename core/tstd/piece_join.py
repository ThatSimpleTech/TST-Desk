"""The pieces of an answer, joined while many answers come at once (TD-5578).

Each piece a model sends is a message of the chat's log: scrubbed, written to
the disk and sent to every window, a millisecond of the engine's time. With 30
chats answering at 50 pieces a second that is more than the engine has: the
pieces came a second late and the ends of the answers two. While many answers
come at once, pieces of the same answer that follow each other closely go out as
one. With few answers each goes out as it comes.
"""

from __future__ import annotations

import asyncio
from typing import ClassVar

from .protocol import AssistantDelta, AssistantReasoning
from .session import SessionEventLog

#: As many answers at once are told piece by piece. Measured at 50 pieces a second
#: each: on a busy computer 95 of 100 pieces are there within 30 ms with 8 answers,
#: and within a tenth of a second or more with 12; on a quiet one that begins at 16.
ONE_BY_ONE = 10
#: With more, two messages of one answer are so many seconds apart for each answer
#: that comes. So the engine has some 330 of them to tell in a second, however many
#: answers there are, and a piece waits 33 ms with 11 of them.
APART_S = 0.003
#: The longest a piece waits, from 34 answers on.
JOIN_S = 0.1

Piece = AssistantDelta | AssistantReasoning


def _side(piece: Piece) -> tuple[str, bool]:
    """What *piece* is part of: the answer, the thinking, or what is for the app (TD-5607)."""
    return piece.type, isinstance(piece, AssistantReasoning) and piece.for_app


class PieceWriter:
    """Logs the pieces of one answer. ``close`` it when no more come."""

    #: The answers that come now, in the whole engine.
    _coming: ClassVar[set[PieceWriter]] = set()

    def __init__(self, log: SessionEventLog) -> None:
        self._log = log
        self._held: list[Piece] = []
        self._told_at = float("-inf")
        self._timer: asyncio.TimerHandle | None = None
        self._telling: asyncio.Task[None] | None = None

    async def write(self, piece: Piece) -> None:
        """Log *piece*, now or together with those that come right after it."""
        self._coming.add(self)
        await self._told()
        if self._held and _side(self._held[-1]) != _side(piece):
            await self._tell()
        loop = asyncio.get_running_loop()
        many = len(self._coming)
        apart = min(JOIN_S, many * APART_S) if many > ONE_BY_ONE else 0.0
        wait = self._told_at + apart - loop.time()
        may_wait = bool(self._held) or self._log.waiting is None
        self._held.append(piece)
        if wait <= 0 or not may_wait:
            await self._tell()
        elif self._timer is None:
            self._timer = loop.call_later(wait, self._due)
            self._log.waiting = self._take

    async def close(self) -> None:
        """Log what is still held: the answer is all there, or it was cut off."""
        self._coming.discard(self)
        await self._told()
        await self._tell()

    def _take(self) -> Piece | None:
        """What is held, as one piece; it is held no longer."""
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
            self._log.waiting = None
        held, self._held = self._held, []
        self._told_at = asyncio.get_running_loop().time()
        if len(held) <= 1:
            return held[0] if held else None
        return held[0].model_copy(update={"delta": "".join(piece.delta for piece in held)})

    async def _tell(self) -> None:
        if (piece := self._take()) is not None:
            await self._log.add(piece)

    def _due(self) -> None:
        self._telling = asyncio.create_task(self._tell())

    async def _told(self) -> None:
        """Until what the clock let go is logged: the next piece must not overtake it."""
        if (telling := self._telling) is not None:
            self._telling = None
            await telling
