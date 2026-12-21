"""Which messages a session has accepted, by the ids their senders made (TD-5504).

A window makes an id for each message and sends it again after a reconnect
when no confirmation came. It cannot tell whether the engine died before or
after saving the message, so the engine has to know its own. The id is the
message's own from then on: ``queued.json``, ``queued_messages`` and the
turn's ``user_turn`` all carry it. None of those keeps it for good (a held
message is removed, the log drops its oldest events), so each id is also a
line in the session's ``accepted_ids.txt``.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable

from .logging import get_logger

log = get_logger("tstd.message_ids")


class AcceptedMessages:
    """One session's accepted ids, and the copies of a message being judged now."""

    def __init__(self) -> None:
        self._ids: set[str] = set()
        self._arriving: dict[str, asyncio.Event] = {}
        # Appends one id to the session's file; the daemon sets it.
        self.save_hook: Callable[[str], Awaitable[None]] | None = None

    def __contains__(self, message_id: str) -> bool:
        return message_id in self._ids

    def restore(self, ids: Iterable[str]) -> None:
        """Ids a restart found on disk."""
        self._ids.update(ids)

    @contextlib.asynccontextmanager
    async def arriving(self, message_id: str) -> AsyncIterator[None]:
        """Hold *message_id* while one copy is accepted or refused.

        A dropped socket leaves the first copy's handler running (it may be
        reading a PDF), and the window sends another on its new one. The
        second waits here, then is judged with the first's outcome known.
        """
        while (first := self._arriving.get(message_id)) is not None:
            await first.wait()
        done = self._arriving[message_id] = asyncio.Event()
        try:
            yield
        finally:
            del self._arriving[message_id]
            done.set()

    async def add(self, message_id: str) -> None:
        """*message_id* is saved in the queue file: a later copy is a duplicate.

        A failed append is only logged. The message itself is on disk, and
        the restore also takes ids from the queue file and the event log.
        """
        self._ids.add(message_id)
        if self.save_hook is None:
            return
        try:
            await self.save_hook(message_id)
        except OSError as e:
            log.warning("accepted message id not saved", extra={"extra_fields": {"error": str(e)}})
