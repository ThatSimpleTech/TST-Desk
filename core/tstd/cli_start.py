"""How ``tst`` starts the daemon and waits for it (TD-3101, TD-5477).

``tst`` gave up on a daemon that had not written ``port.json`` within 15
seconds. Six runs started together on a busy machine all failed that way
while their daemons were still starting. It now waits for one of two
things: a live port file, or the daemon it started exiting. An exit fails
at once with the exit code and the end of the daemon's error output. Only
a daemon that does neither for ``DAEMON_START_LIMIT_SECS`` is given up on;
that limit is a safety net, not the wait.

A daemon that finds another one already owns the data dir exits too
(TD-5022). That is how runs started together on one data dir end up
sharing a daemon, so while the data dir's lock is held by someone else
the wait goes on for that daemon instead.

The daemon's stderr goes to ``logs/tstd.stderr.log``, where the window's
host puts it: a file, not a pipe, so the daemon can still write it after
this CLI has gone.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .cli import CliError, live_port_info
from .data_dir_lock import held_by_another
from .logging import LOG_FILE_NAME, STDERR_LOG_NAME, log_directory, redact_secrets

#: Five minutes: a safety net for a daemon that neither opens its port
#: nor exits. A slow start is waited on for as long as it is alive.
DAEMON_START_LIMIT_SECS = 300.0
_POLL_SECS = 0.05
#: How much of the daemon's error output a failed start shows.
_TAIL_LINES = 12
_TAIL_BYTES = 64 * 1024
#: The host rolls the same file over at this size (shell/src/daemon/log_files.rs).
_ROLL_BYTES = 5 * 1024 * 1024


@dataclass(frozen=True)
class SpawnedDaemon:
    """A daemon this CLI started, and where its error output begins."""

    process: subprocess.Popen[bytes]
    stderr_log: Path | None
    stderr_start: int = 0


def start_daemon(argv: list[str], data_dir: Path) -> SpawnedDaemon:
    """Start the daemon in its own session and return at once.

    A stderr log that cannot be opened must not stop the daemon from
    starting, so that case discards its error output, as before.
    """
    data_dir.mkdir(parents=True, exist_ok=True)
    opened = _open_stderr_log(data_dir)
    if opened is None:
        process = subprocess.Popen(
            argv,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return SpawnedDaemon(process, None)
    path, fd, start = opened
    try:
        process = subprocess.Popen(
            argv,
            stdout=subprocess.DEVNULL,
            stderr=fd,
            start_new_session=True,
        )
    finally:
        os.close(fd)
    return SpawnedDaemon(process, path, start)


def _open_stderr_log(data_dir: Path) -> tuple[Path, int, int] | None:
    """``(path, fd, size)`` of the daemon's stderr file, appended, owner-only."""
    path = log_directory(data_dir) / STDERR_LOG_NAME
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            if path.stat().st_size > _ROLL_BYTES:
                os.replace(path, path.with_name(f"{path.name}.1"))
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    except OSError:
        return None
    # The mode only applies when the file is created.
    with contextlib.suppress(OSError):
        os.chmod(path, 0o600)
    try:
        size = os.fstat(fd).st_size
    except OSError:
        size = 0
    return path, fd, size


async def wait_for_start(
    data_dir: Path, spawned: SpawnedDaemon, *, limit_secs: float = DAEMON_START_LIMIT_SECS
) -> dict[str, Any]:
    """The live port file, once a daemon on *data_dir* has written it.

    Raises:
        CliError: The daemon exited first (its code and the end of its
            error output), or *limit_secs* passed with neither.
    """
    deadline = time.monotonic() + limit_secs
    while True:
        code = spawned.process.poll()
        # Looked at before the port file, so a daemon that wins the data dir
        # and writes the file in between is still found below.
        other = code is not None and await asyncio.to_thread(held_by_another, data_dir)
        info = await asyncio.to_thread(live_port_info, data_dir)
        if info is not None:
            return info
        if code is not None and not other:
            raise CliError(await asyncio.to_thread(exited_message, spawned, code, data_dir))
        if time.monotonic() >= deadline:
            raise CliError(still_starting_message(spawned, data_dir, limit_secs))
        await asyncio.sleep(_POLL_SECS)


def exited_message(spawned: SpawnedDaemon, code: int, data_dir: Path) -> str:
    """Why the run stops: how the daemon ended, and the end of its error output."""
    how = f"was stopped by signal {-code}" if code < 0 else f"exited with code {code}"
    head = f"the TST Desk daemon {how} before it opened its port"
    lines = _stderr_tail(spawned)
    if not lines:
        log = log_directory(data_dir) / LOG_FILE_NAME
        return f"{head}, and wrote no error output. Check {log}."
    shown = "\n".join(f"  {line}" for line in lines)
    return f"{head}. The end of its error output ({spawned.stderr_log}):\n{shown}"


def still_starting_message(spawned: SpawnedDaemon, data_dir: Path, limit_secs: float) -> str:
    """The safety net's message: the daemon is alive but never opened its port."""
    waited = f"{limit_secs / 60:g} minutes" if limit_secs >= 60 else f"{limit_secs:g} seconds"
    logs = log_directory(data_dir)
    return (
        f"the TST Desk daemon (pid {spawned.process.pid}) is still running but has not "
        f"opened its port after {waited}. Check {logs / LOG_FILE_NAME} and "
        f"{logs / STDERR_LOG_NAME} for what it is doing, or stop it and run again."
    )


def _stderr_tail(spawned: SpawnedDaemon) -> list[str]:
    """The last lines this daemon wrote to its stderr file, secrets masked."""
    path = spawned.stderr_log
    if path is None:
        return []
    try:
        with path.open("rb") as f:
            size = f.seek(0, os.SEEK_END)
            # Smaller than at spawn: the file was rolled over meanwhile.
            start = spawned.stderr_start if size >= spawned.stderr_start else 0
            f.seek(max(start, size - _TAIL_BYTES))
            raw = f.read()
    except OSError:
        return []
    text = redact_secrets(raw.decode("utf-8", errors="replace"))
    lines = [line.rstrip() for line in text.splitlines()]
    while lines and not lines[-1]:
        lines.pop()
    return lines[-_TAIL_LINES:]
