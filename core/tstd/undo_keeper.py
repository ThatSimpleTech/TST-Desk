"""The undo store and the chats of this computer: which chat uses it, and what goes (TD-5585).

Every chat gets its points (:mod:`tstd.undo_calls`). What is kept for a folder
goes with the last chat that worked there, archived chats counted; what is
older than 30 days goes by itself while no chat is at work; and "Free up" in
Settings takes all of it.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .data_version import read_only
from .data_writes import write_off_loop
from .in_time import in_time
from .logging import get_logger
from .undo_calls import ChatUndo, folders_of
from .undo_store import UndoStore
from .undo_upkeep import expire, free_up_all, size_of_all
from .worktree import SessionWorktree

if TYPE_CHECKING:
    from .session import Session
    from .session_store import SessionRecord, SessionStore

log = get_logger("tstd.undo")

#: How often a quiet moment is looked for, and how long after one the next is due.
_LOOK_S = 600.0
_DAY_S = 86_400.0


class UndoKeeper:
    """The daemon's hands on the undo store. *at_work* says whether any chat has a turn."""

    def __init__(self, data_dir: Path, chats: SessionStore, at_work: Callable[[], bool]) -> None:
        self._data_dir = data_dir
        self._chats = chats
        self._at_work = at_work

    def attach(self, session: Session) -> None:
        """The chat's points, from its next message on. A newer version's data stays as it is."""
        if read_only() is not None:
            return
        record = self._chats.get(session.id)

        async def keep(folders: list[Any]) -> None:
            await self._chats.set_undo_folders(session.id, folders)

        folders = folders_of(record.undo_folders if record is not None else None)
        session.undo = ChatUndo(session, self._data_dir, folders, keep)
        session.event_log.subscribe(session.undo.noticed)

    @staticmethod
    def of_merge(
        session: Session | None, action: str | None, project: str
    ) -> contextlib.AbstractAsyncContextManager[None]:
        """What a chat's own copy brings into the *project* can be taken back there."""
        if action != "merge" or session is None or session.undo is None:
            return contextlib.nullcontext()
        return session.undo.merging_into(project)

    async def chat_deleted(self, record: SessionRecord, undo: ChatUndo | None = None) -> None:
        """What is kept for its folders goes, where no other chat works or worked."""
        if undo is not None:
            await undo.settle()
            undo.close()

        def forget() -> int:
            others: set[str] = set()
            for other in self._chats.records():
                if other.session_id != record.session_id:
                    others |= _folders(other)
            alone = _folders(record) - others
            for folder in alone:
                UndoStore.for_project(self._data_dir, Path(folder), as_is=True).forget()
            return len(alone)

        try:
            await write_off_loop(forget)
        except Exception:  # the chat is gone even so; what is left goes after 30 days
            log.exception("undo of a deleted chat not emptied")

    async def size(self) -> int:
        """Bytes on the disk for all projects together."""
        return await asyncio.to_thread(size_of_all, self._data_dir)

    async def free_up(self) -> int:
        """Forget everything. How many bytes that gave back."""
        freed = await write_off_loop(free_up_all, self._data_dir)
        log.info("undo freed up", extra={"extra_fields": {"bytes": freed}})
        return freed

    async def expire_daily(self, ended: asyncio.Event) -> None:
        """Once a day, in a quiet moment, until *ended*: what is older than 30 days goes."""
        due = 0.0
        while not await _is_set_within(ended, _LOOK_S):
            if time.monotonic() < due or self._at_work() or read_only() is not None:
                continue
            due = time.monotonic() + _DAY_S
            try:
                freed = await write_off_loop(expire, self._data_dir)
            except Exception:
                log.exception("old undo points not freed")
                continue
            if freed:
                log.info("old undo points freed", extra={"extra_fields": {"bytes": freed}})


async def _is_set_within(event: asyncio.Event, seconds: float) -> bool:
    with contextlib.suppress(TimeoutError):
        await in_time(event.wait(), timeout=seconds)
    return event.is_set()


def _folders(record: SessionRecord) -> set[str]:
    """Where a chat works and worked: what its row says, and what its folders are now."""
    copy = SessionWorktree.from_record(record.worktree)
    now = {os.path.realpath(record.workspace_path)}
    if copy is not None:
        now.add(os.path.realpath(copy.root))
    return now | {folder.path for folder in folders_of(record.undo_folders)}


__all__ = ["UndoKeeper"]
