"""A call of the agent's between its two points of the undo (TD-5585).

Which calls get them: a command that isn't on the read-only list, a file tool,
an outside tool that doesn't say it only reads, ``github_git``, and what can
save a file by hand on the desktop. ``delegate`` and ``workflow`` get none:
their workers' calls have their own.

A file tool names what it writes, so only that is looked at, and the hash of
what it wrote (:func:`note_written`) tells its own edit from what another
program did to the same file meanwhile.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING

from ..undo_pack import digest

if TYPE_CHECKING:
    from ..undo_calls import ChatUndo
    from .registry import Tool

#: Tools that name no file and may change some. A click or a typed key can save one.
_NAMES_NONE = frozenset(
    {
        "github_git",
        "desktop_act",
        "desktop_click",
        "desktop_launch",
        "desktop_press_keys",
        "desktop_type",
    }
)

_RUNNING: ContextVar[CoveredCall | None] = ContextVar("tstd_covered_call", default=None)


def note_written(path: str | os.PathLike[str], data: bytes) -> None:
    """The file tool that runs wrote *data*, and nothing else, into *path*."""
    call = _RUNNING.get()
    if call is not None:
        call.written[os.fspath(path)] = digest(data)


def running_call() -> str:
    """The call that runs here, as the undo knows it; "" outside of one."""
    call = _RUNNING.get()
    return call.key if call is not None else ""


def changes_files(tool: Tool, reads_only: bool) -> bool:
    """Whether a call of *tool* can change the project's files by itself.

    *reads_only*: the command stands on the read-only list.
    """
    if tool.provenance is not None:
        return not tool.read_only
    if tool.name == "shell":
        return not reads_only
    return tool.name in _NAMES_NONE or (tool.mutates and _names_files(tool))


def _names_files(tool: Tool) -> bool:
    return tool.provenance is None and bool(tool.path_fields)


class CoveredCall:
    """One call; without an undo of the chat's (:class:`ChatUndo`) it does nothing.

    It has a name of its own for the undo: some model servers begin their
    calls' numbers anew with every answer, and a worker's may be its chat's.
    The name begins with the chat's call that this is, or that a helper runs for.
    """

    def __init__(self, session: object, call_id: str) -> None:
        helper = getattr(session, "worker_tag", None)
        of_chat = getattr(helper, "parent_call_id", None) or call_id
        self.key = f"{of_chat} {uuid.uuid4().hex}"
        self.written: dict[str, bytes] = {}
        self._session = session
        self._undo: ChatUndo | None = getattr(session, "undo", None)
        self._call_id = call_id
        self._paths: list[str] | None = None
        self._begun = False

    async def begins(self, tool: Tool, reads_only: bool, targets: Mapping[str, Path]) -> bool:
        """The point before the call, when it needs one: then True.

        *targets* are the files that it names.
        """
        if self._undo is None or not changes_files(tool, reads_only):
            return False
        if targets and _names_files(tool):
            self._paths = [str(path) for path in targets.values()]
        log = getattr(self._session, "event_log", None)
        if await self._undo.ready(self._call_id, log):
            self._begun = True
            await self._undo.begins(self.key, self._paths)
        return True

    @contextmanager
    def runs(self) -> Iterator[None]:
        """Around the tool itself: what it writes and leaves running is this call's."""
        token = _RUNNING.set(self)
        try:
            yield
        finally:
            _RUNNING.reset(token)

    def over(self) -> None:
        """The point after the call, once, whichever way it ended."""
        if self._undo is None or not self._begun:
            return
        self._begun = False
        jobs = getattr(self._session, "shell_jobs", None)
        goes_on = jobs is not None and jobs.runs_for(self.key)
        self._undo.ended(self.key, self._paths, self.written, goes_on=goes_on)


__all__ = ["CoveredCall", "changes_files", "note_written", "running_call"]
