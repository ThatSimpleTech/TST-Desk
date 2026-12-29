"""The memory cap of a command in the closed-off space (TD-5592, TD-5116).

On the computer itself ``systemd-run --scope`` starts a command in a scope
that holds its cap. From inside the box the user's systemd can't be reached,
so the engine asks for the same scope from outside and names the command's
process, which waits for that before it starts. ``shell_memory.cap_note`` then
finds the scope as it finds any other.
"""

from __future__ import annotations

import asyncio
import errno
import logging
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

from ..host_memory import MIB
from ..proc_lifecycle import finish_subprocess

if TYPE_CHECKING:
    from ..tools.shell_memory import ShellMemoryCap

_log = logging.getLogger(__name__)

# As ``shell_memory`` asks for its scope: fixed text, never the command.
_DESCRIPTION = "tstd shell command"
# What ``shell_memory`` gives its probe, for the question and for the scope.
_ASK_SECS = 5.0
_LOOK_SECS = 0.002
_LOOKS = int(_ASK_SECS / _LOOK_SECS)
_MANAGER = (
    "org.freedesktop.systemd1",
    "/org/freedesktop/systemd1",
    "org.freedesktop.systemd1.Manager",
)


def _request(pid: int, cap: ShellMemoryCap) -> list[str]:
    properties = [
        ("PIDs", "au", "1", str(pid)),
        ("Description", "s", _DESCRIPTION),
        ("MemoryMax", "t", str(cap.mb * MIB)),
        ("MemorySwapMax", "t", "0"),
    ]
    if cap.tools is not None and cap.tools.oom_policy:
        properties.append(("OOMPolicy", "s", "stop"))
    values = [part for entry in properties for part in entry]
    return [
        *("--user", "--quiet", "call", *_MANAGER, "StartTransientUnit", "ssa(sv)a(sa(sv))"),
        *(cap.unit, "fail", str(len(properties)), *values, "0"),
    ]


def _held(pid: int, unit: str) -> bool:
    return unit in Path(f"/proc/{pid}/cgroup").read_text()


async def hold(pid: int, cap: ShellMemoryCap | None) -> None:
    """Put the waiting process *pid* under *cap*.

    Raises:
        OSError: The scope could not be made, and the command must not start.
            The next one has systemd looked at again (TD-5160).
    """
    if cap is None or cap.method != "scope":
        return
    busctl = shutil.which("busctl")
    if busctl is None:
        _log.info("shell memory cap: no busctl on PATH; running uncapped")
        return
    asked = await asyncio.create_subprocess_exec(
        busctl,
        *_request(pid, cap),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, said = await finish_subprocess(asked, timeout=_ASK_SECS)
        if asked.returncode != 0:
            raise OSError(errno.EIO, said.decode(errors="replace").strip()[:200])
        # The answer says that the scope is being made, not that it holds.
        for _ in range(_LOOKS):
            if _held(pid, cap.unit):
                return
            await asyncio.sleep(_LOOK_SECS)
        raise TimeoutError
    except OSError as e:  # TimeoutError is one
        from ..tools.shell_memory import reset_scope_probe

        reset_scope_probe()
        why = e.strerror or "no answer"
        raise OSError(f"systemd did not make its memory-capped scope: {why}") from e
