"""The containers that the commands of one unattended run work in (TD-4301, TD-5602).

Each command has a container of its own, which ends with it. It also has a name, for the
two things that the ``podman run`` which started it cannot do:

- **Reach a server.** While a background command runs, the later commands share its network
  (``--network=container:<name>``), so a test finds on localhost the server that the agent
  started. The outside stays as shut as the charter has it: the network they share is one
  that the same charter made.
- **End.** A killed ``podman run`` leaves its container running. So a command that is
  stopped has its container removed too (``podman rm --force``).
"""

from __future__ import annotations

import asyncio
import subprocess
import threading
import time
import uuid
import weakref
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from ..clip_text import keep_start
from ..config import AutonomyConfig
from ..logging import get_logger
from ..proc_lifecycle import finish_subprocess
from .sandbox import autonomy_shell_argv

log = get_logger(__name__)

_PREFIX = "tst-desk-"
#: How long one call of the runtime may take: to look at a container, or to remove it.
_CALL_SECONDS = 15.0
#: How long a command waits for the container whose network it is to share, and how often
#: it looks. One that takes longer is not waited for: the command gets a network of its own.
_UP_SECONDS = 10.0
_LOOK_SECONDS = 0.2

_of: weakref.WeakKeyDictionary[asyncio.subprocess.Process, Container] = weakref.WeakKeyDictionary()


@dataclass(eq=False)
class Container:
    """One command's container, and the ``podman run`` that waits for it."""

    runtime: str
    name: str
    proc: asyncio.subprocess.Process
    #: The charter's network, as the container has it.
    network: str | list[str]
    #: Whose network it shares; None for one with a network of its own.
    joined: Container | None = None
    #: A background command runs in it, which later commands can join.
    background: bool = False
    up: bool = False
    #: What removes it, once its command is to end, and why that failed.
    ending: threading.Thread | None = None
    trouble: str | None = None

    @property
    def over(self) -> bool:
        return self.proc.returncode is not None

    async def starts(self) -> None:
        """Wait until it is up, its command ended, or it takes too long."""
        until = time.monotonic() + _UP_SECONDS
        look = ("container", "inspect", "--format", "{{.State.Running}}", self.name)
        while not self.up and not self.over and time.monotonic() < until:
            self.up = await _asked(self.runtime, *look) == "true"
            if not self.up:
                await asyncio.sleep(_LOOK_SECONDS)

    def remove(self) -> None:
        """End what still runs in it, and remove it. Blocks."""
        # Never waits for the command to end by itself (``--stop-timeout`` below).
        self.trouble = _told(self.runtime, "rm", "--force", "--ignore", self.name)
        if self.trouble is not None:
            # One whose network another still shares is kept until that one ends
            # (``Containers._see_out``). Its command ends now all the same.
            self.trouble = _told(self.runtime, "kill", self.name)


@dataclass(eq=False)
class Containers:
    """Those of one unattended run and of its helpers."""

    _known: list[Container] = field(default_factory=list)
    _tasks: set[asyncio.Task[None]] = field(default_factory=set)

    async def ready(self) -> None:
        """Wait until later commands can join the background ones, before :meth:`run`."""
        for container in list(self._known):
            if container.background:
                await container.starts()

    async def run(
        self,
        workspace: Path,
        command: str,
        config: AutonomyConfig,
        *,
        network: str | list[str],
        memory_mb: int | None,
        env: Mapping[str, str],
        creationflags: int = 0,
    ) -> asyncio.subprocess.Process:
        """Start *command* in a container of its own; see the module.

        Raises :class:`~tstd.autonomy.sandbox.SandboxError` when it cannot be built.
        """
        name = f"{_PREFIX}{uuid.uuid4().hex[:16]}"
        joined = self._to_join(network)
        argv = autonomy_shell_argv(
            workspace,
            command,
            runtime=config.runtime,
            image=config.image,
            network=network,
            memory_mb=memory_mb,
            name=name,
            join=joined.name if joined is not None else None,
        )
        proc = await asyncio.create_subprocess_exec(
            *argv,
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
            creationflags=creationflags,
        )
        container = Container(argv[0], name, proc, network, joined)
        _of[proc] = container
        self._known = [c for c in self._known if not c.over] + [container]
        if joined is not None:
            seen_out = asyncio.create_task(self._see_out(container), name=f"see out {name}")
            self._tasks.add(seen_out)
            seen_out.add_done_callback(self._tasks.discard)
        return proc

    def _to_join(self, network: str | list[str]) -> Container | None:
        """The background command that ran first of those that still run."""
        for container in self._known:
            joinable = container.background and container.up and not container.over
            if joinable and container.network == network:
                return container
        return None

    async def _see_out(self, container: Container) -> None:
        """Once *container* is over: remove those whose network it shared, if they are over
        too. The runtime kept them until now, because this one still used them."""
        await container.proc.wait()
        for holder in _shared(container):
            in_use = any(holder in _shared(c) for c in self._known if not c.over)
            if in_use or not holder.over:
                return
            await asyncio.to_thread(holder.remove)


def _shared(container: Container) -> Iterator[Container]:
    """Whose network *container* shares, and whose that one shared."""
    holder = container.joined
    while holder is not None:
        yield holder
        holder = holder.joined


def stays(proc: asyncio.subprocess.Process) -> None:
    """*proc* is a background command from now on: later ones may share its network."""
    if (container := _of.get(proc)) is not None:
        container.background = True


def end(proc: asyncio.subprocess.Process) -> None:
    """Remove the container of *proc*, if it has one, once *proc* itself was killed.

    It returns at once, also for a caller that is being cancelled and may not wait;
    :func:`ended` waits.
    """
    container = _of.get(proc)
    if container is None or container.ending is not None:
        return
    container.ending = threading.Thread(target=container.remove, name=f"end {container.name}")
    container.ending.start()


async def ended(proc: asyncio.subprocess.Process) -> str | None:
    """Wait for :func:`end`; why the container may still run, or None."""
    container = _of.get(proc)
    if container is None or container.ending is None:
        return None
    await asyncio.to_thread(container.ending.join)
    if container.trouble is None:
        return None
    return f"its container {container.name} may still be running ({container.trouble})"


def row(proc: asyncio.subprocess.Process) -> dict[str, str] | None:
    """The container of *proc*, if it has one, for a start after a crash."""
    container = _of.get(proc)
    return {"runtime": container.runtime, "name": container.name} if container else None


def remove_left(kept: object) -> None:
    """Remove the container that :func:`row` was written for: a crash left it. Blocks."""
    if not isinstance(kept, dict):
        return
    runtime, name = kept.get("runtime"), kept.get("name")
    if isinstance(runtime, str) and isinstance(name, str) and name.startswith(_PREFIX):
        _told(runtime, "rm", "--force", "--ignore", name)


async def _asked(runtime: str, *args: str) -> str:
    """What the runtime answers; empty when it answers nothing in its time."""
    try:
        proc = await asyncio.create_subprocess_exec(
            runtime,
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await finish_subprocess(proc, timeout=_CALL_SECONDS)
    except (OSError, TimeoutError):
        return ""
    return out.decode("utf-8", errors="replace").strip()


def _told(runtime: str, *args: str) -> str | None:
    """Have the runtime do this; what it said when it did not."""
    try:
        done = subprocess.run(
            [runtime, *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=_CALL_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        log.warning("container runtime failed", extra={"extra_fields": {"error": str(e)}})
        return "the container runtime did not answer"
    if done.returncode == 0:
        return None
    said = done.stderr.decode("utf-8", errors="replace").strip()
    log.warning("container runtime refused", extra={"extra_fields": {"args": args, "said": said}})
    return keep_start(said, 200, "") or f"exit {done.returncode}"
