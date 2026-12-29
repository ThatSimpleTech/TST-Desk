"""A chat with the app's own tools, its undo wired in, for the tests of TD-5585."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from tests.test_dispatch import attach_auto_approver
from tests.undo_kit import Snapshot, snapshot_of
from tstd.autonomy import AmbiguousClassifier, Boundary, Checkpointer, DecisionClassifier
from tstd.protocol import (
    CheckpointNotice,
    FilesRestored,
    PreviewRestoreFiles,
    RestoreFiles,
    ToolProgress,
    UserTurn,
)
from tstd.rewind_handlers import preview_restore, restore_files
from tstd.session import Session
from tstd.shell_read_only import READ_ONLY_ENTRIES
from tstd.tools import ToolDispatcher, create_registry, register_builtin_handlers
from tstd.tools.boundary import PathGuard
from tstd.tools.results import ToolResult
from tstd.undo_calls import Anchor, ChatUndo, Folder
from tstd.undo_store import UndoStore


async def _worker(_prompt: str) -> str:
    return "B"


def attach_undo(session: Session, data: Path) -> ChatUndo:
    """The undo of a session that a test runs through the real agent loop."""
    session.undo = ChatUndo(session, data)
    session.event_log.subscribe(session.undo.noticed)
    return session.undo


class Chat:
    """What the engine attaches to a session, without a model and without a window."""

    def __init__(self, top: Path, data: Path, folders: list[Folder] | None = None) -> None:
        self.top, self.data = top, data
        self.session = Session(str(top))
        self.kept: list[Any] = []

        async def keep(rows: list[Any]) -> None:
            self.kept = rows

        self.undo = ChatUndo(self.session, data, folders or [], keep)
        self.session.undo = self.undo
        self.session.event_log.subscribe(self.undo.noticed)
        self.dispatcher = self._dispatcher()
        self._calls = 0

    def _dispatcher(self) -> ToolDispatcher:
        registry = create_registry()
        boundary = Boundary(
            workspace_root=self.top, shell_read_only=frozenset({*READ_ONLY_ENTRIES})
        )
        dispatcher = attach_auto_approver(
            ToolDispatcher(
                registry,
                classifier=AmbiguousClassifier(
                    static=DecisionClassifier(boundary), call_worker=_worker
                ),
                path_guard=PathGuard(boundary),
                workspace=self.top,
            )
        )
        register_builtin_handlers(dispatcher)
        if (self.top / ".git").exists():
            log = self.session.event_log
            dispatcher.checkpointer = Checkpointer(
                self.top, self.session.id, log_seq=lambda: log.last_seq
            )
        return dispatcher

    @property
    def store(self) -> UndoStore:
        return self.undo.store_at(self.undo.folders[-1])

    async def says(self, text: str = "go on") -> int:
        """The person's next message; its number in the log."""
        turn = UserTurn(session_id=self.session.id, turn_id=text, content=text, seq=1)
        return (await self.session.event_log.add(turn)).seq

    async def calls(self, name: str, **arguments: Any) -> ToolResult:
        self._calls += 1
        return await self.dispatcher.dispatch(
            f"call_{self._calls}", name, arguments, session=self.session
        )

    async def shell(self, command: str, **more: Any) -> ToolResult:
        return await self.calls("shell", command=command, **more)

    async def anchor(self, seq: int) -> Anchor:
        found = await self.undo.anchor(seq)
        assert found is not None
        return found

    async def changed(self, seq: int) -> dict[str, tuple[str, str]]:
        """What the chat's undo knows to have changed since the message *seq*."""
        store, start = await self.anchor(seq)

        def look() -> dict[str, tuple[str, str]]:
            end = store.point(self.session.id, self.undo.seq, "look", "")
            assert end is not None
            return {c.path: (c.how, c.by) for c in store.changed(start, end)}

        return await asyncio.to_thread(look)

    async def back_to(self, seq: int, *, git: bool = False) -> None:
        """Everything as at the message *seq*, whoever changed it."""
        store, start = await self.anchor(seq)

        def put_back() -> None:
            end = store.point(self.session.id, self.undo.seq, "look", "")
            assert end is not None
            paths = [c.path for c in store.changed(start, end)]
            repositories = [g.folder for g in store.git_states(start, end)] if git else []
            done = store.put_back(self.session.id, self.undo.seq, start, paths, git=repositories)
            assert not done.not_done

        await asyncio.to_thread(put_back)

    async def asks(self, turn: str, **more: Any) -> dict[str, Any]:
        """What the window gets for "Restore files to here" at the message *turn*."""
        msg = PreviewRestoreFiles(session_id=self.session.id, turn_id=turn, **more)
        reply: dict[str, Any] = json.loads(await preview_restore(self.session, msg))
        return reply

    async def restores(self, preview: dict[str, Any], *ticked: str, **more: Any) -> FilesRestored:
        """What the person saw in *preview*, and ticked, goes back."""
        msg = RestoreFiles(
            session_id=self.session.id,
            turn_id=preview["turn_id"],
            plan_id=preview["plan_id"],
            include_hand_edited=list(ticked),
            undoes=preview["undoes"],
            **more,
        )
        refused = await restore_files(self.session, msg)
        assert refused is None, refused
        last = self.session.event_log.all_events[-1]
        assert isinstance(last, FilesRestored)
        return last

    def snapshot(self, git: bool = False) -> Snapshot:
        """The project's own files: the app keeps the chat's scratch folder in ``.tst``."""
        found = snapshot_of(self.top, git)
        return {path: what for path, what in found.items() if path.split("/")[0] != ".tst"}

    def notices(self) -> list[str]:
        events = self.session.event_log.all_events
        return [e.code for e in events if isinstance(e, CheckpointNotice)]

    def steps(self) -> list[str | None]:
        events = self.session.event_log.all_events
        return [e.message for e in events if isinstance(e, ToolProgress)]
