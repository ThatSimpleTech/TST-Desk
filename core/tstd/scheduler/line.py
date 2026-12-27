"""Due jobs work one at a time, and one that waits for its model server lets the next work.

A due job stands in line from the moment it fires until it ends, and the
first in line works. A job whose turn, or every helper the turn runs, waits
for a model server (server_wait.py) steps out. Before the next try it stands
in line again: behind the job that works, ahead of those yet to begin. Its
own time limit goes on all the while.

Run now is not in the line: somebody asked for that job at once.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Self

from ..abortable import Abortable, TurnAborted, call_until_abort
from ..server_wait import FirstToWait


class JobLine:
    """The due jobs that work or want to. The daemon's ticks share one."""

    def __init__(self) -> None:
        self._line: list[JobTurn] = []

    @property
    def empty(self) -> bool:
        """No due job is at work. One may be waiting for a model server."""
        return not self._line

    def join(self, turn: JobTurn) -> None:
        begun = sum(other.begun for other in self._line)
        self._line.insert(begun if turn.begun else len(self._line), turn)
        self._call()

    def leave(self, turn: JobTurn) -> None:
        turn.comes.clear()
        if turn in self._line:
            self._line.remove(turn)
        self._call()

    def _call(self) -> None:
        if self._line:
            self._line[0].begun = True
            self._line[0].comes.set()


class JobTurn:
    """One due job's place in the line. *first* is that of its pass."""

    def __init__(self, line: JobLine, first: FirstToWait) -> None:
        self.first = first
        self.comes = asyncio.Event()
        self.begun = False
        self._line = line
        self._in_line = False
        self._over = False
        self._beside = 0  # calls that run at the same time
        self._waiting = 0  # those of them that wait, or the turn itself

    async def __aenter__(self) -> Self:
        self._stand()
        try:
            await self.comes.wait()
        except asyncio.CancelledError:
            await self.__aexit__()
            raise
        return self

    async def __aexit__(self, *_exc: object) -> None:
        """The job ended. A chat it left open goes on outside the line."""
        self._over = True
        self._line.leave(self)
        self.comes.set()

    def _stand(self) -> None:
        """In line, unless all that the job does is wait."""
        works = not self._waiting or self._waiting < self._beside
        if self._over or works is self._in_line:
            return
        self._in_line = works
        (self._line.join if works else self._line.leave)(self)

    async def _comes(self, session: Abortable) -> None:
        """Until the job may work, or its turn is stopped and has no work left."""
        with suppress(TurnAborted):
            await call_until_abort(self.comes.wait(), session)

    @asynccontextmanager
    async def waits(self, session: Abortable) -> AsyncIterator[None]:
        """While one of the job's calls waits for a model server."""
        self._waiting += 1
        self._stand()
        try:
            yield
        finally:
            self._waiting -= 1
            self._stand()
        await self._comes(session)

    @asynccontextmanager
    async def beside(self, session: Abortable) -> AsyncIterator[None]:
        """One of the job's calls that run at the same time."""
        self._beside += 1
        self._stand()
        try:
            await self._comes(session)
            yield
        finally:
            self._beside -= 1
            self._stand()
