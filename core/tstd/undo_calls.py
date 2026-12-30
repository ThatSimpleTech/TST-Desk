"""The undo store as one chat uses it: points at its messages and its calls (TD-5585).

:class:`ChatUndo` hangs on the chat's session. The person's message starts a
point of its own, beside the model's first answer; the first call that can
change a file waits for it. Such a call gets a point before it and one after
it, however it ends. A call that goes on as a background job gets its last
point when the job is over.

The chat's folder is the real one, found out once and kept with the chat: when
a command puts a link in its place, the folder that was there can still come
back.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from .data_writes import start_tracked, write_off_loop
from .logging import get_logger
from .protocol import CheckpointNotice, DaemonEvent, ToolProgress, ToolResult, UserTurn
from .undo_store import UndoStore

if TYPE_CHECKING:
    from .session import Session, SessionEventLog

log = get_logger("tstd.undo")

#: A call that waits longer than this for the message's point shows why.
SHOW_WAIT_S = 1.0
#: How often such a call looks whether the person pressed Stop.
_STOP_POLL_S = 0.1

_COPYING = "Keeping a copy of the project first, so that this can be undone"

NOTICES: Mapping[str, str] = {
    "undo_off": (
        "Undo is off here: {why}. The agent goes on. What its commands change now can't be "
        "put back."
    ),
    "undo_slow": (
        "This folder took too long to look through, so what commands change can't be undone "
        "until your next message. The agent's own file edits still can. If it takes too long "
        "then too, that holds until TST Desk starts again."
    ),
    "undo_copying": (
        "Keeping a copy of the project first, so that it can be undone. In a large folder "
        "this takes a while, once."
    ),
}


@dataclass(frozen=True)
class Folder:
    """A real folder the chat works in.

    ``since`` is the message from which on it does; None: from its next one.
    ``point`` is where a copy was merged back into the folder: how it was
    before stands for every message from before.
    """

    path: str
    since: int | None = None
    point: int | None = None

    def row(self) -> list[Any]:
        return [self.path, self.since, self.point]


def folders_of(rows: object) -> list[Folder]:
    """The folders as the chat's row keeps them; what isn't one is left out."""
    found = []
    for row in rows if isinstance(rows, list) else []:
        match row:
            case [str(path), int() | None as since, int() | None as point]:
                found.append(Folder(path, since, point))
    return found


def real_folder(workspace: str, last: str | None) -> str:
    """The folder that *workspace* leads to, *last* being where it led before.

    It is *last* still when something on the way to that was replaced by a
    link: the undo is for what was there.
    """
    now = os.path.realpath(workspace)
    if last is not None and now != last and os.path.realpath(last) != last:
        return last
    return now


class Anchor(NamedTuple):
    """How a message is found again: the point, and the store that has it."""

    store: UndoStore
    point: int


class ChatUndo:
    """The points of one chat. Every method belongs to the event loop, but :meth:`store_at`."""

    def __init__(
        self,
        session: Session,
        data_dir: Path,
        folders: Sequence[Folder] = (),
        keep: Callable[[list[Any]], Awaitable[object]] | None = None,
    ) -> None:
        self._session = session
        self._data_dir = data_dir
        self.folders = list(folders)
        self._keep = keep
        self.seq = 0
        self._workspace: str | None = None
        self._turn: asyncio.Task[None] | None = None
        self._ends: dict[str, asyncio.Task[int | None]] = {}
        self._going_on: set[str] = set()
        self._told: set[str] = set()
        self._closed = False

    def close(self) -> None:
        """The engine ends: no more points. What runs now is booked at the next start."""
        self._closed = True

    @property
    def closed(self) -> bool:
        return self._closed

    # ── The person's messages ────────────────────────────────────────────

    async def noticed(self, event: DaemonEvent, log: SessionEventLog) -> None:
        """A subscriber of the chat's log: each message of the person's gets its point."""
        if isinstance(event, UserTurn):
            self.seq = event.seq
            self._turn = start_tracked(self._message(event.seq, self._turn))

    async def _message(self, seq: int, before: asyncio.Task[None] | None) -> None:
        if before is not None:
            await asyncio.wait([before])
        await self._ended_calls()
        await self._find_folder(seq)
        await self._point("turn", "", seq=seq)

    async def _find_folder(self, seq: int) -> None:
        """Where the chat works now, kept with it before the first point there."""
        workspace = self._session.workspace_path
        last = self.folders[-1] if self.folders else None
        path = await asyncio.to_thread(real_folder, workspace, last.path if last else None)
        self._workspace = workspace
        if last is None or last.path != path:
            self.folders.append(Folder(path, seq))
        elif last.since is None:
            self.folders[-1] = replace(last, since=seq)
        else:
            return
        await self._keep_folders()

    async def _keep_folders(self) -> None:
        if self._keep is None:
            return
        try:
            await self._keep([folder.row() for folder in self.folders])
        except OSError as e:  # a full disk: the undo goes on, until a restart
            log.warning("undo folders not kept", extra={"extra_fields": {"error": str(e)}})

    async def _go_on(self) -> None:
        """After a restart in the middle of a turn: its message has its point, or gets it now.

        Not in a turn that began before the app knew this undo, and not when
        something ran in it already: a point from now would hide what that did.
        """
        events = self._session.event_log.all_events
        turn = next((e for e in reversed(events) if isinstance(e, UserTurn)), None)
        self.seq = turn.seq if turn is not None else 0
        known = bool(self.folders)
        ran = any(isinstance(e, ToolResult) and e.seq > self.seq for e in events)
        await self._find_folder(self.seq)
        if turn is None or not known or ran:
            return
        store = await asyncio.to_thread(self.store_at, self.folders[-1])
        if await asyncio.to_thread(store.turn_point, self._session.id, self.seq) is None:
            await self._point("turn", "", seq=self.seq)

    async def ready(self, call_id: str = "", events: SessionEventLog | None = None) -> bool:
        """Wait for the message's point. A wait that lasts is shown at the call it holds up.

        False when the person pressed Stop meanwhile: then the call isn't to begin.
        """
        if self._turn is None:
            self._turn = start_tracked(self._go_on())
        if await self._waited(self._turn, SHOW_WAIT_S):
            return True
        if events is None:
            await self._say("undo_copying")
        else:
            wait = ToolProgress(
                session_id=self._session.id,
                tool_call_id=call_id,
                progress=0,
                message=_COPYING,
                seq=1,
            )
            await events.add(wait)
        while not await self._waited(self._turn, _STOP_POLL_S):
            if self._session.stop_turn_requested or self._session.cancel_requested:
                return False
        return True

    @staticmethod
    async def _waited(task: asyncio.Task[None], seconds: float) -> bool:
        done, _ = await asyncio.wait([task], timeout=seconds)
        return bool(done)

    # ── Its calls ────────────────────────────────────────────────────────

    async def begins(self, call_id: str, paths: Sequence[str] | None = None) -> None:
        """Before a call that can change files; *paths* for one that names them all."""
        if not await self.ready():
            return
        if self._session.workspace_path != self._workspace:  # moved while the turn runs
            await self._find_folder(self.seq)
        await self._ended_calls()
        await self._point("before", call_id, paths)

    def ended(
        self,
        call_id: str,
        paths: Sequence[str] | None = None,
        wrote: Mapping[str, bytes] | None = None,
        *,
        goes_on: bool = False,
    ) -> None:
        """The call returned, failed, ran out of time or was stopped.

        Its point is taken beside what follows: the chat's next call waits for
        it. *goes_on*: something of it still runs, until :meth:`job_ended`.
        """
        if goes_on:
            self._going_on.add(call_id)
        kind = "background" if goes_on else "after"
        self._ends[call_id] = start_tracked(self._point(kind, call_id, paths, wrote))

    def job_ended(self, call_id: str) -> None:
        """The background job that a call left behind is over."""
        if call_id not in self._going_on:
            return  # it ended before the call returned
        self._going_on.discard(call_id)
        self._ends[call_id] = start_tracked(self._job_ended(call_id, self._ends.get(call_id)))

    async def _job_ended(self, call_id: str, before: asyncio.Task[Any] | None) -> int | None:
        if before is not None:
            await asyncio.wait([before])
        return await self._point("job_end", call_id)

    async def _ended_calls(self) -> None:
        ends = dict(self._ends)
        if ends:
            await asyncio.wait(ends.values())
        for call_id, end in ends.items():
            if self._ends.get(call_id) is end:
                del self._ends[call_id]

    async def settle(self) -> None:
        """Wait for every point that is being taken."""
        if self._turn is not None:
            await asyncio.wait([self._turn])
        await self._ended_calls()

    # ── The store ────────────────────────────────────────────────────────

    def store_at(self, folder: Folder) -> UndoStore:
        """Blocks: call it off the loop, as the store's own methods."""
        return UndoStore.for_project(self._data_dir, Path(folder.path), as_is=True)

    async def _point(
        self,
        kind: str,
        call_id: str,
        paths: Sequence[str] | None = None,
        wrote: Mapping[str, bytes] | None = None,
        seq: int | None = None,
        folder: Folder | None = None,
    ) -> int | None:
        if self._closed:
            return None
        there, chat = folder or self.folders[-1], self._session.id
        at = self.seq if seq is None else seq

        def take() -> tuple[int | None, str | None, bool]:
            store = self.store_at(there)
            number = store.point(chat, at, kind, call_id, paths, wrote)
            return number, store.why_off(), store.slow

        try:
            number, why, slow = await write_off_loop(take)
        except Exception as e:  # an undo that breaks must not stop the work
            log.exception("undo point failed", extra={"extra_fields": {"session_id": chat}})
            number, why, slow = None, f"it failed ({type(e).__name__})", False
        if self._closed:
            return number
        if number is None:
            await self._say("undo_off", why or "it failed")
        else:
            self._told.discard("undo_off")  # the next time is news again
            if slow and not self._said_before("undo_slow"):
                await self._say("undo_slow")
        return number

    async def _say(self, code: str, why: str = "") -> None:
        if code in self._told:
            return
        self._told.add(code)
        message = NOTICES[code].format(why=why)
        await self._session.event_log.add(
            CheckpointNotice(session_id=self._session.id, code=code, message=message, seq=1)
        )

    def _said_before(self, code: str) -> bool:
        """Also before a restart: this holds for the folder, and is said once in a chat."""
        return code in self._told or any(
            isinstance(e, CheckpointNotice) and e.code == code
            for e in self._session.event_log.all_events
        )

    async def is_off(self) -> bool:
        """Whether the last point could not be taken."""
        if not self.folders:
            return True
        folder = self.folders[-1]
        return await asyncio.to_thread(lambda: self.store_at(folder).why_off() is not None)

    async def anchor(self, seq: int) -> Anchor | None:
        """How the files were at the message *seq*; None when the undo doesn't know it."""
        await self.settle()
        at = [f for f in self.folders if f.since is not None and f.since <= seq]
        if not at:
            return None
        chat, last = self._session.id, self.folders[-1]

        def find() -> Anchor | None:
            workspace = self._session.workspace_path
            if at[-1] == last or real_folder(workspace, at[-1].path) == at[-1].path:
                store = self.store_at(at[-1])
                point = store.turn_point(chat, seq)
                return Anchor(store, point) if point is not None else None
            return Anchor(self.store_at(last), last.point) if last.point is not None else None

        return await asyncio.to_thread(find)

    def had(self, seq: int) -> bool:
        """Whether a point was taken at the message *seq*, though it may be gone since."""
        return any(f.since is not None and f.since <= seq for f in self.folders)

    async def anchor_at(self, path: str, point: int) -> Anchor | None:
        """A point that was taken in one of the chat's folders, as one before a putting back."""
        await self.settle()
        folder = next((f for f in reversed(self.folders) if f.path == path), None)
        if folder is None:
            return None
        return Anchor(await asyncio.to_thread(self.store_at, folder), point)

    async def before_calls(self, calls: Collection[str]) -> Anchor | None:
        """How the files were before the first of these calls that can have changed one."""
        await self.settle()
        if not self.folders:
            return None
        chat, folder = self._session.id, self.folders[-1]

        def find() -> Anchor | None:
            store = self.store_at(folder)
            point = store.before_calls(chat, calls)
            return Anchor(store, point) if point is not None else None

        return await asyncio.to_thread(find)

    @contextlib.asynccontextmanager
    async def merging_into(self, project: str) -> AsyncIterator[None]:
        """The chat's own copy is merged into *project*, where the chat goes on afterwards."""
        await self.settle()
        folder = Folder(await asyncio.to_thread(os.path.realpath, project))
        call_id = f"merge {uuid.uuid4().hex}"
        point, merged = await self._point("before", call_id, folder=folder), False
        try:
            yield
            merged = True
        finally:
            await self._point("after", call_id, folder=folder)
            if merged:
                self.folders.append(replace(folder, point=point))
                await self._keep_folders()


class GrokTurn:
    """Grok's own tools don't pass through the app, so its whole turn is one call (TD-5585)."""

    def __init__(self, session: Session) -> None:
        self._undo = session.undo
        self._call_id = f"grok {uuid.uuid4().hex}"
        self._begun = False

    async def begins(self) -> None:
        if self._undo is not None and await self._undo.ready():
            self._begun = True
            await self._undo.begins(self._call_id)

    def over(self) -> None:
        """Once, whichever way the turn ended."""
        if self._undo is not None and self._begun:
            self._begun = False
            self._undo.ended(self._call_id)


__all__ = ["Anchor", "ChatUndo", "Folder", "GrokTurn", "folders_of", "real_folder"]
