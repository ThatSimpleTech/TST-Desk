"""The processes of background commands that a crash of TST Desk left running (TD-5602).

A command's process group outlives an engine that was killed: a server goes on and holds
its port, and nobody reads or stops it any more. So the chat keeps the number of each
background command's process, and what tells that process from a later one that got the same
number: when it began. The next start ends exactly those that are still the same process.

Leaf module: it imports nothing from ``tstd`` but the logger, and what ends a container or
a Windows process when it is needed.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .logging import get_logger

log = get_logger(__name__)

_PS_SECS = 5.0


@dataclass(frozen=True)
class LeftProcess:
    """One process: its number, and when it began in the words of the system."""

    pid: int
    born: str

    @classmethod
    def of(cls, pid: int) -> LeftProcess | None:
        """The process that has this number now. Blocks: call it off the loop."""
        born = began(pid)
        return cls(pid, born) if born else None

    @classmethod
    def read(cls, row: object) -> LeftProcess | None:
        """It as :meth:`row` wrote it, or None."""
        if not isinstance(row, dict):
            return None
        pid, born = row.get("pid"), row.get("born")
        return cls(pid, born) if type(pid) is int and pid > 1 and isinstance(born, str) else None

    def row(self) -> dict[str, Any]:
        return asdict(self)

    def end(self) -> bool:
        """Kill it and what it started, if it is still the same process. Blocks."""
        if not self.born or began(self.pid) != self.born:
            return False
        if sys.platform == "win32":
            from .tools.shell import _kill_windows_tree

            _kill_windows_tree(self.pid)
            return True
        try:
            # It leads a group of its own, as every command does.
            if os.getpgid(self.pid) != self.pid:
                return False
            os.killpg(self.pid, signal.SIGKILL)
        except OSError as e:
            log.warning(
                "a background command left by a crash could not be ended",
                extra={"extra_fields": {"pid": self.pid, "error": str(e)}},
            )
            return False
        return True


def end_left(row: object) -> int:
    """End what ``jobs.json`` names; how many of them still ran. Blocks."""
    rows = row.get("jobs") if isinstance(row, dict) else None
    left = [LeftProcess.read(one) for one in (rows if isinstance(rows, list) else [])]
    ended = sum(one.end() for one in left if one is not None)
    for one in rows if isinstance(rows, list) else []:
        if isinstance(one, dict) and (container := one.get("container")) is not None:
            from .autonomy.containers import remove_left

            remove_left(container)  # an unattended run's: ending its process leaves it
    if ended:
        log.info("ended what a crash left running", extra={"extra_fields": {"commands": ended}})
    return ended


def began(pid: int) -> str:
    """When the process with this number began, or "" when there is none or nobody can say.

    Only good for comparing with what it said before on the same computer. Blocks.
    """
    if sys.platform == "win32":
        return _began_windows(pid)
    if sys.platform.startswith("linux"):
        return _began_linux(pid)
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        said = subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(pid)],
            env={**os.environ, "LC_ALL": "C", "TZ": "UTC"},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=_PS_SECS,
            check=False,
        )
        return said.stdout.strip()
    return ""


def _began_linux(pid: int) -> str:
    """The boot, and the ticks since then. A number is given anew after a restart too."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        boot = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    # The second field is the program's name in brackets, which may hold any letter.
    fields = stat.rpartition(")")[2].split()
    if len(fields) < 20 or fields[0] in ("Z", "X"):
        return ""  # it has ended, and only its parent has yet to look
    return f"{boot} {fields[19]}"


def _began_windows(pid: int) -> str:
    if sys.platform != "win32":  # pragma: no cover - only for the type check
        return ""
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE, *[ctypes.POINTER(wintypes.FILETIME)] * 4]
    kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        times = [wintypes.FILETIME() for _ in range(4)]
        code = wintypes.DWORD()
        if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 259:
            return ""  # it has ended, and somebody still holds it
        if not kernel.GetProcessTimes(handle, *[ctypes.byref(time) for time in times]):
            return ""
        return str((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime)
    finally:
        kernel.CloseHandle(handle)


__all__ = ["LeftProcess", "began", "end_left"]
