"""The computer stays awake while work runs (TD-5598).

A computer nobody touches goes to sleep after a while, and the work stops with
it. So the engine holds the system's own "do not sleep by yourself" lock while a
turn, a helper, a review or a background command runs, also while a turn waits
for its model server. What the person does still counts: a closed lid, Sleep in
the menu and the screen's own switching off are left alone. Work that only waits
for the person holds nothing.

``power.stay_awake`` in config.yaml says when: ``mains`` (the default) or
``always``, on battery too.

The lock never outlives the engine. On Linux and macOS a small program of the
system holds it. On Linux that program is wrapped around a ``cat`` that reads a
pipe from the engine, and macOS's watches the engine's process id, so a kill
frees it too. On Windows it belongs to the engine's own thread.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

import yaml

from .config_editor import apply_edit
from .config_editor_checks import ConfigEditRefused
from .logging import get_logger

if TYPE_CHECKING:
    from .session import Session

log = get_logger("tstd.stay_awake")

WHY = "An agent is working"
#: How often held work is looked at again, and with it where the power comes from.
LOOK_SECONDS = 15.0
#: The lock stays this long after the last work. A computer that nobody touched for an
#: hour goes to sleep the moment it is let go, and between two rounds of an unattended
#: run, or before an alert is sent, that is too early.
LINGER_SECONDS = 30.0
#: How long a program that holds the lock may take to end once it is told to.
_END_SECONDS = 5.0

POWER_SUPPLY = Path("/sys/class/power_supply")

_ES_CONTINUOUS = 0x80000000
_ES_SYSTEM_REQUIRED = 0x00000001


def is_working(session: Session) -> bool:
    """Whether the computer should stay awake for this chat.

    A turn that waits for its model server counts: it goes on by itself. One
    that waits for the person does not, unless a helper or a command still runs.
    """
    if session.shell_jobs.running or session.review_in_flight or session.side_work_in_flight:
        return True
    if not session.turn_in_flight:
        return False
    return session.state == "running" or session.workers.at_work


def on_mains(supplies: Path | None = None) -> bool:
    """Whether the computer runs on mains power, by systemd's own rule.

    Not on mains when no charger is on and either one is there or a battery
    drains. A battery of a mouse or a headset says nothing. A computer without
    any of them has a plug.
    """
    if sys.platform == "win32":
        return _windows_on_mains()
    unplugged = False
    with contextlib.suppress(OSError):
        for supply in sorted((supplies or POWER_SUPPLY).iterdir()):
            if _read(supply / "scope") == "Device":
                continue
            if _read(supply / "type") == "Battery":
                unplugged = unplugged or _read(supply / "status") == "Discharging"
            elif _read(supply / "online") in ("", "0"):
                unplugged = True
            else:
                return True
    return not unplugged


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="ascii", errors="replace").strip()
    except OSError:
        return ""


def _windows_kernel() -> Any:
    import ctypes

    # Exists on Windows only, and mypy's stubs do not have it on Linux.
    return getattr(ctypes, "windll").kernel32  # noqa: B009


def _windows_on_mains() -> bool:
    import ctypes

    # SYSTEM_POWER_STATUS: ACLineStatus is its first byte, 0 on battery, 255 not known.
    status = (ctypes.c_ubyte * 12)()
    return not _windows_kernel().GetSystemPowerStatus(status) or status[0] != 0


def lock_commands(always: bool, pid: int) -> list[list[str]]:
    """The programs of this system that keep it awake, each with its words.

    On Linux every one that is installed: which of them the desktop listens to
    differs. Their ``sleep`` and lid locks are not taken, those are the person's.
    """
    if sys.platform == "darwin":
        # -s holds on mains only, by itself; -i on battery too.
        return [["caffeinate", "-s", *(["-i"] if always else []), "-w", str(pid)]]
    known = (
        ["gnome-session-inhibit", "--inhibit", "suspend", "--reason", WHY, "cat"],
        ["kde-inhibit", "--power", "cat"],
        [
            "systemd-inhibit",
            "--what=idle",
            "--mode=block",
            "--no-ask-password",
            "--who=TST Desk",
            f"--why={WHY}",
            "cat",
        ],
    )
    return [words for words in known if shutil.which(words[0]) is not None]


class Lock(Protocol):
    """The system's lock: taken again and again while held, and let go once."""

    async def take(self, always: bool) -> None: ...

    async def let_go(self) -> None: ...


class ThreadLock:
    """Windows: the lock is a flag of the calling thread, the engine's own."""

    def __init__(self) -> None:
        self._held = False

    async def take(self, always: bool) -> None:
        if not self._held:
            self._held = True
            if not _windows_kernel().SetThreadExecutionState(_ES_CONTINUOUS | _ES_SYSTEM_REQUIRED):
                log.warning("the computer may sleep while an agent works: Windows refused")

    async def let_go(self) -> None:
        if self._held:
            self._held = False
            _windows_kernel().SetThreadExecutionState(_ES_CONTINUOUS)


class ProgramLock:
    """Linux and macOS: small programs of the system hold it while they run."""

    def __init__(self) -> None:
        self._running: dict[str, asyncio.subprocess.Process] = {}
        self._always: bool | None = None
        #: Ended by themselves: not tried again before the lock is let go.
        self._refused: set[str] = set()
        self._told: set[str] = set()

    async def take(self, always: bool) -> None:
        if self._always not in (None, always):
            await self.let_go()  # the words differ
        self._always = always
        for name, process in list(self._running.items()):
            if process.returncode is not None:
                del self._running[name]
                self._refuse(name, f"ended with {process.returncode}")
        for words in lock_commands(always, os.getpid()):
            if words[0] not in self._running and words[0] not in self._refused:
                await self._start(words)

    async def _start(self, words: Sequence[str]) -> None:
        from .tools.shell import sanitized_env

        try:
            self._running[words[0]] = await asyncio.create_subprocess_exec(
                *words,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                env=sanitized_env(),
                start_new_session=True,
            )
        except OSError as exc:
            self._refuse(words[0], type(exc).__name__)

    def _refuse(self, name: str, why: str) -> None:
        """One line for each program, however often work begins."""
        self._refused.add(name)
        if name not in self._told:
            self._told.add(name)
            log.info(
                "a program that keeps the computer awake did not stay",
                extra={"extra_fields": {"program": name, "why": why}},
            )

    async def let_go(self) -> None:
        running, self._running = self._running, {}
        self._always = None
        self._refused.clear()
        for process in running.values():
            if process.returncode is None:
                if process.stdin is not None:
                    process.stdin.close()
                if sys.platform == "darwin":  # reads no pipe
                    with contextlib.suppress(ProcessLookupError):
                        process.terminate()
        for name, process in running.items():
            try:
                await asyncio.wait_for(process.wait(), _END_SECONDS)
            except TimeoutError:
                log.warning(
                    "a program that keeps the computer awake was killed",
                    extra={"extra_fields": {"program": name}},
                )
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
                await process.wait()


def system_lock() -> Lock:
    return ThreadLock() if sys.platform == "win32" else ProgramLock()


class StayAwake:
    """Holds the lock while *working* says that something runs.

    :meth:`look` is called whenever work may have begun. From then on the holder
    looks for itself, so the end of work needs no call of its own.
    """

    def __init__(self, working: Callable[[], bool], always: Callable[[], bool]) -> None:
        self._working = working
        self._always = always
        self._lock = system_lock()
        self._task: asyncio.Task[None] | None = None
        self._again = asyncio.Event()
        self._closed = False

    @property
    def watching(self) -> bool:
        """Work runs, or ended a moment ago."""
        return self._task is not None

    def look(self) -> None:
        """Work may have begun."""
        if self._task is None and not self._closed and self._working():
            self._task = asyncio.create_task(self._hold(), name="stay-awake")

    def setting_changed(self) -> None:
        """Do what the setting says now, not at the next look."""
        self._again.set()

    async def _hold(self) -> None:
        last_work = time.monotonic()
        try:
            while True:
                now = time.monotonic()
                if self._working():
                    last_work = now
                elif now - last_work >= LINGER_SECONDS:
                    return
                always = self._always()
                if always or sys.platform == "darwin" or await asyncio.to_thread(on_mains):
                    await self._lock.take(always)
                else:
                    await self._lock.let_go()
                self._again.clear()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._again.wait(), LOOK_SECONDS)
        except Exception:
            # Work goes on without the lock; the next work tries again.
            log.exception("keeping the computer awake failed")
        finally:
            try:
                await self._lock.let_go()
            finally:
                self._task = None

    async def close(self) -> None:
        """The engine stops: let go now, and hold nothing any more."""
        self._closed = True
        task = self._task
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task


def write_setting(config_path: Path, on_battery: bool) -> None:
    """Set ``power.stay_awake``; :class:`ConfigEditRefused` leaves the file as it was."""
    try:
        apply_edit(config_path, "set", ["power", "stay_awake"], "always" if on_battery else "mains")
    except yaml.YAMLError as e:
        raise ConfigEditRefused(
            "write_failed", "config.yaml could not be read. Fix it by hand, then try again."
        ) from e
