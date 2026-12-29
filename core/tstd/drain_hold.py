"""What holds the work on this computer's chats before TST Desk restarts (TD-5023, TD-5603).

There are two kinds of it. The plain one, of ``tst drain``, refuses every message that
begins a turn and lets the open turns finish. The one between steps, of an update, takes
messages and lets no turn begin another step: each waits where a restart goes on with it,
and so does the turn of a message that came meanwhile. When the restart doesn't come they
go on from there.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from .in_time import in_time


class DrainHold:
    """When new local turns are refused, or wait (TD-5023).

    A ``drain`` holds for a while and the hold ends by itself, so a drain
    nobody follows with a restart never leaves the daemon refusing
    messages. Shutdown closes it for good. The check runs on the
    monotonic clock; ``until`` is the wall-clock time the reply names.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._ends: float | None = None
        self._until: datetime | None = None
        self._between_steps = False
        self._closed = False
        self._generation = 0
        self._changed = asyncio.Event()

    @property
    def active(self) -> bool:
        return self._closed or (self._ends is not None and self._clock() < self._ends)

    @property
    def between_steps(self) -> bool:
        """No turn begins another step now. A quit holds them so too: it would cut the step."""
        return self._closed or (self._between_steps and self.active)

    @property
    def takes_messages(self) -> bool:
        """A message that comes now is taken, and its turn begins after the hold."""
        return self.between_steps and not self._closed

    @property
    def until(self) -> str | None:
        """ISO time the hold ends, or None when there is no timed hold."""
        if self._closed or self._until is None or not self.active:
            return None
        return self._until.isoformat()

    @property
    def generation(self) -> int:
        """Bumped by every :meth:`hold_for`, so a drain sees it was replaced."""
        return self._generation

    def hold_for(self, seconds: float, *, between_steps: bool = False) -> int:
        """Hold for *seconds* from now; 0 releases the hold.

        Returns the new :attr:`generation`.
        """
        self._generation += 1
        if seconds <= 0:
            self._ends = None
            self._until = None
        else:
            self._ends = self._clock() + seconds
            self._until = datetime.now(UTC) + timedelta(seconds=seconds)
        self._between_steps = between_steps
        self._tell()
        return self._generation

    def close(self) -> None:
        """Shutdown: refuse new turns until the process ends."""
        self._closed = True
        self._tell()

    def _tell(self) -> None:
        changed, self._changed = self._changed, asyncio.Event()
        changed.set()

    async def steps_go_on(self) -> None:
        """Wait until turns may begin their next step: the hold was let go, or its time is up."""
        while self.between_steps:
            left = None if self._closed or self._ends is None else self._ends - self._clock()
            with contextlib.suppress(TimeoutError):
                await in_time(self._changed.wait(), left)


__all__ = ["DrainHold"]
