"""The computer stays awake while work runs (TD-5598).

A computer nobody touches goes to sleep after a while, and the work stops with
it. So the engine holds the system's own "do not sleep by yourself" lock while a
turn, a helper, a review or a background command runs, also while a turn waits
for its model server. What the person does still counts: a closed lid, Sleep in
the menu and the screen's own switching off are left alone. Work that only waits
for the person holds nothing, unless a paired phone can bring the answer: a
computer that sleeps never hears the press.

``power.stay_awake`` in config.yaml says when: ``mains`` (the default) or
``always``, on battery too. A question holds on mains only.

The lock never outlives the engine. On Linux and macOS a small program of the
system holds it. On Linux that program is wrapped around a ``cat`` that reads a
pipe from the engine, and macOS's watches the engine's process id, so a kill
frees it too. On Windows it belongs to the engine's own thread.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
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
from .in_time import in_time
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

    A turn that waits for its model server counts: it goes on by itself, as an
    unattended run does that checks its goal between two turns (TD-5603). One
    that waits for the person does not, unless a helper, a command or another
    call of the same reply goes on meanwhile.
    """
    if session.shell_jobs.running or session.review_in_flight or session.side_work_in_flight:
        return True
    if not session.at_work:
        return False
    return session.state == "running" or session.workers.at_work or session.works_beside_question


def is_asking(session: Session) -> bool:
    """Whether a turn of this chat waits for the person's answer. A pause is no question."""
    return session.turn_in_flight and session.state == "awaiting_approval"


def on_mains(supplies: Path | None = None) -> bool:
    """Whether the computer runs on mains power, by systemd's own rule.

    On mains as soon as one supply that is no battery is on, and on battery only
    when none is and a battery drains. A supply that is off, or does not say, is
    no sign by itself: a computer without a battery has them too. A USB-C port
    that gives power to something else does not count.
    """
    if sys.platform == "win32":
        return _windows_on_mains()
    drains = False
    with contextlib.suppress(OSError):
        for supply in (supplies or POWER_SUPPLY).iterdir():
            kind = _read(supply / "type")
            if kind == "Battery":
                drains = drains or _drains(supply)
            elif kind and not (kind == "USB" and _gives_power(supply)):
                online = _read(supply / "online") or ""
                if online.isdecimal() and int(online) > 0:
                    return True
    return not drains


def _drains(battery: Path) -> bool:
    """A battery of the computer's own, not one of a mouse, that is in use."""
    if _read(battery / "scope") == "Device" or _read(battery / "present") == "0":
        return False
    return _read(battery / "status") in ("Discharging", None)


def _gives_power(supply: Path) -> bool:
    """Every USB-C port of this supply's device that names its role gives power."""
    ports = (supply.resolve().parents[1] / "typec").glob("*/power_role")
    roles = [role for port in ports if (role := _read(port)) and "[" in role]
    return bool(roles) and all("[source]" in role for role in roles)


def _read(path: Path) -> str | None:
    """What the file says, or None when it cannot be read."""
    try:
        return path.read_text(encoding="ascii", errors="replace").strip()
    except OSError:
        return None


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
                await in_time(process.wait(), _END_SECONDS)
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
    """Holds the lock while *working* says that something runs, and on mains also
    while *asking* says that somebody away from the computer can answer a question.

    :meth:`look` is called whenever one of them may have begun. From then on the
    holder looks for itself, so their end needs no call of its own.
    """

    def __init__(
        self,
        working: Callable[[], bool],
        always: Callable[[], bool],
        asking: Callable[[], bool] = lambda: False,
    ) -> None:
        self._working = working
        self._always = always
        self._asking = asking
        self._lock = system_lock()
        self._task: asyncio.Task[None] | None = None
        self._again = asyncio.Event()
        self._closed = False

    @property
    def watching(self) -> bool:
        """There is a reason to stay awake, or was a moment ago."""
        return self._task is not None

    def look(self) -> None:
        """Work may have begun, or somebody may have come who can answer."""
        if self._task is None and not self._closed and (self._working() or self._asking()):
            self._task = asyncio.create_task(self._hold(), name="stay-awake")

    def setting_changed(self) -> None:
        """Do what the setting says now, not at the next look."""
        self._again.set()

    async def _hold(self) -> None:
        last, last_work = time.monotonic(), -math.inf
        try:
            while True:
                now = time.monotonic()
                if self._working():
                    last = last_work = now
                elif self._asking():
                    last = now
                elif now - last >= LINGER_SECONDS:
                    return
                always = self._always() and now - last_work < LINGER_SECONDS
                if always or sys.platform == "darwin" or await asyncio.to_thread(on_mains):
                    await self._lock.take(always)
                else:
                    await self._lock.let_go()
                self._again.clear()
                with contextlib.suppress(TimeoutError):
                    await in_time(self._again.wait(), LOOK_SECONDS)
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
