"""The closed-off space of one chat, from its first command to the chat's end (TD-5592).

``sandbox/chat_box.py`` is one space; this keeps a chat supplied with one. It opens when a
command needs it, and another opens in its place when it has ended, when a setting, the
folder or the list of websites changed, or when a file that is shut or hidden in there was
replaced from outside, which takes the wall off it. What was running in the old one is gone
then, and the next command's result says so. ``/tmp`` stays (``sandbox/space_folders.py``).

At the end of a turn a space with nothing alive in it closes by itself: nobody can tell,
and nothing is held in the project while the chat is quiet.

The helpers of a chat that work in its folder work in its space.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import shutil
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from .data_version import read_only
from .logging import get_logger
from .sandbox import egress, git_outside, reprobe
from .sandbox.chat_box import BoxEnded, ChatBox
from .sandbox.space_folders import (
    CACHE_ENV,
    FOLDER_NAME,
    chat_tmp,
    project_folder,
    space_folders,
    take_away,
)
from .shell_sandbox import SandboxPlan, SpaceFolders, build_plan, network_allowed

if TYPE_CHECKING:
    from asyncio.subprocess import Process
    from collections.abc import Sequence

    from .sandbox.box_plan import Walls
    from .session import Session
    from .tools.shell_memory import ShellMemoryCap

log = get_logger("tstd.closed_space")

#: A space that has not begun a command after this long counts as ended.
START_SECS = 30.0
_NOT_LISTED = (
    "the closed-off space did not let it reach {hosts}: not on the list of websites. "
    "If it has to, call it again with outside: true"
)


class ClosedSpace:
    """Opens, replaces and closes the space of one chat."""

    def __init__(self, session: Session) -> None:
        self._session = session
        self._box: ChatBox | None = None
        self._folder = ""
        self._opening = asyncio.Lock()
        self._news: list[str] = []
        self._own: Path | None = None  # in place of a data folder, where there is none
        self._over = False

    @property
    def open(self) -> bool:
        """Whether a space is there now."""
        return self._box is not None and self._box.ended is None

    # ── Its walls ─────────────────────────────────────────────────────────

    def _data_dir(self) -> Path:
        persist = self._session.persist_dir
        if persist is not None and read_only() is None:  # <data>/sessions/<id>
            return persist.parent.parent
        if self._own is None:
            self._own = Path(tempfile.mkdtemp(prefix="tstd-space-"))
        return self._own

    def folders(self) -> SpaceFolders:
        """Its ``/tmp`` and its caches on this computer's disk, made if missing. Blocking.

        Raises:
            OSError: They can't be made.
        """
        session = self._session
        return space_folders(
            self._data_dir(), Path(session.workspace_path), session.scratch_id, Path.home()
        )

    def git(self, workspace: str) -> Path | None:
        """The folder with the ``git`` for commands that run outside in *workspace*, None where
        the computer's own will do. Blocking.

        Raises:
            OSError: It can't be made.
        """
        if not git_outside.has_walls(workspace):
            return None
        folder = project_folder(self._data_dir(), Path(workspace))
        name = hashlib.sha256(os.fsencode(workspace)).hexdigest()[:12]
        return git_outside.shim_folder(workspace, folder / "git" / name, folder / "caches")

    def _hosts(self) -> frozenset[str]:
        """The websites it reaches: the person's list, and the project's own."""
        session = self._session
        if not network_allowed(session.boundary_config.sandbox):
            return frozenset()
        return frozenset(session.space_websites) | frozenset(session.boundary_config.allowed_hosts)

    def _walls(self) -> Walls:
        session = self._session
        workspace, section = session.workspace_path, session.boundary_config.sandbox
        scratch, data, own = session.scratch_path, self._data_dir(), self.folders()
        git_outside.opens(data / FOLDER_NAME, workspace)

        def walls(command: str, bridge: Sequence[str], fds: tuple[int, ...]) -> SandboxPlan:
            return build_plan(
                workspace,
                command,
                section,
                extra_hidden=[data],
                writable=[scratch],
                bridge=bridge,
                pass_fds=fds,
                lasting=own,
            )

        return walls

    # ── Commands ──────────────────────────────────────────────────────────

    async def start(
        self,
        command: str,
        env: Mapping[str, str],
        cap: ShellMemoryCap | None = None,
        tool_call_id: str = "",
    ) -> Process:
        """Start *command* in the chat's space, in a new one if need be.

        Raises:
            OSError: It could not be started, for the reason in the text.
        """
        for last in (False, True):
            box = await self._ready(tool_call_id)
            try:
                async with asyncio.timeout(START_SECS):
                    return await box.start(command, {**env, **CACHE_ENV}, cap)
            except (BoxEnded, TimeoutError) as e:
                # It ended just now, or whoever could answer in there has been stopped.
                if last:
                    raise OSError("the closed-off space ended before the command began") from e
                async with self._opening:
                    if self._box is box:
                        await self._leave("it had ended")
        raise AssertionError("unreachable")

    async def _ready(self, tool_call_id: str) -> ChatBox:
        """The space as it has to be now."""
        async with self._opening:
            if self._over:
                raise OSError("the chat has ended")
            walls, hosts = await asyncio.to_thread(self._walls), self._hosts()
            box = self._box
            if box is not None and not await asyncio.to_thread(box.fits, walls, hosts):
                await self._leave(self._why(box))
                box = None
            if box is None:
                box = await self._opened(walls, hosts, tool_call_id)
            if box.channel is not None:
                box.channel.used_by(tool_call_id)
            return box

    async def _opened(self, walls: Walls, hosts: frozenset[str], tool_call_id: str) -> ChatBox:
        session = self._session
        channel = egress.open_channel(session.id, tool_call_id, hosts)
        try:
            self._box = await ChatBox.open(session.workspace_path, walls, channel)
        except BoxEnded as e:
            # What bubblewrap can do here may have changed: the next card and Doctor say so.
            await asyncio.to_thread(reprobe)
            said = str(e).partition(": ")[2] or "no reason given"
            raise OSError(f"the closed-off space could not be opened: {said}") from e
        self._folder = session.workspace_path
        return self._box

    def _why(self, box: ChatBox) -> str:
        if box.ended is not None:
            return "it had ended"
        if self._folder != self._session.workspace_path:
            return "the chat's folder changed"
        if isinstance(box.changed, str):
            return "its settings changed"
        some = ", ".join(box.changed[:3]) + (", …" if len(box.changed) > 3 else "")
        return f"what is shut in it was changed from outside ({some})"

    async def _leave(self, why: str) -> None:
        """Close the space that is there, and keep what the next command's result says of it."""
        box, self._box = self._box, None
        if box is None:
            return
        lost = [job.command for job in self._session.shell_jobs.list() if job.status == "running"]
        await box.close()
        self._news += box.look()
        if box.busy:
            what = f" ({'; '.join(lost)})" if lost else ""
            self._news.append(
                f"the closed-off space was opened anew, because {why}. What was running in it "
                f"has ended{what}: start it again if you need it. /tmp is as it was"
            )

    def news(self) -> list[str]:
        """What became of the space itself since this was last asked: the agent has to know."""
        news, self._news = self._news, []
        return news

    def look(self) -> list[str]:
        """What a command did that it may not, for its result: asked when it has ended."""
        box = self._box
        if box is None:
            return []
        notes = box.look()
        channel = box.channel
        if channel is not None and channel.grant.refused:
            hosts = ", ".join(sorted(channel.grant.refused))
            channel.grant.refused.clear()
            notes.append(_NOT_LISTED.format(hosts=hosts))
        return notes

    # ── Ways in ───────────────────────────────────────────────────────────

    async def way_to(self, port: int) -> int | None:
        """The port of this computer that leads to a server at *port* in the space.

        None when no server listens there: then this computer's own is meant. The space's other
        servers get their way too, where their number is free here, since a page often talks to
        a second one.
        """
        box = self._box
        if box is None:
            return None
        ports = box.ports()
        if port not in ports:
            return None
        with contextlib.suppress(OSError):
            for other in ports - {port}:
                if await box.forward(other) != other:
                    await box.unforward(other)
            return await box.forward(port)
        return None

    async def _close_ways(self, box: ChatBox) -> None:
        """A server that has ended gives its port back to this computer."""
        ports = box.ports()
        for port in box.ways - ports:
            await box.unforward(port)

    # ── The end ───────────────────────────────────────────────────────────

    async def turn_ended(self) -> None:
        """The agent rests: a space with nothing alive in it isn't needed until the next turn."""
        async with self._opening:
            if self._box is None:
                return
            if self._box.busy:
                await self._close_ways(self._box)
            else:
                await self._leave("")

    async def settings_changed(self) -> None:
        """A setting or the folder changed: what runs in there must not keep the old walls."""
        async with self._opening:
            if self._box is None:
                return
            fits = False
            if self._session.boundary_config.sandbox.enabled:
                walls = await asyncio.to_thread(self._walls)
                fits = await asyncio.to_thread(self._box.fits, walls, self._hosts())
            if not fits:
                await self._leave(self._why(self._box))

    async def close(self) -> None:
        """The chat or the engine ends: the space goes, with its ``/tmp``."""
        self._over = True
        async with self._opening:
            await self._leave("")
        with contextlib.suppress(OSError):
            if self._own is not None:
                await asyncio.to_thread(shutil.rmtree, self._own, True)
            elif self._folder:
                await asyncio.to_thread(self._clear_tmp)

    def _clear_tmp(self) -> None:
        chat = self._session
        take_away(chat_tmp(self._data_dir(), Path(chat.workspace_path), chat.scratch_id))


__all__ = ["ClosedSpace"]
