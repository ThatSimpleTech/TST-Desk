"""What one turn does at the same time (TD-5598).

A reply's parallel calls run side by side, and so do the tasks of a workflow
inside one of them. The chat's state says only that something waits for the
person, not whether the rest goes on. So each of these strands is counted while
it runs, and what asks the person keeps the strand it asks from.
"""

from __future__ import annotations

import contextlib
from collections.abc import Collection, Iterator
from contextvars import ContextVar


class Strand:
    """One of them. The one it was begun in only waits for it and its neighbours."""

    def __init__(self, within: Strand | None) -> None:
        self.within = within


_HERE: ContextVar[Strand | None] = ContextVar("tstd_strand", default=None)


def here() -> Strand | None:
    """The strand this task runs in. None: nothing was begun beside it."""
    return _HERE.get()


@contextlib.contextmanager
def strand(running: set[Strand]) -> Iterator[None]:
    """One of the things done at the same time, among *running* until it ends."""
    within = here()
    mine = Strand(within)
    running.add(mine)
    _HERE.set(mine)
    try:
        yield
    finally:
        _HERE.set(within)
        running.discard(mine)


def one_works(running: Collection[Strand], asking: Collection[Strand | None]) -> bool:
    """Whether one of *running* neither asks the person nor only waits for others."""
    waits = {each.within for each in running}.union(asking)
    return any(each not in waits for each in running)
