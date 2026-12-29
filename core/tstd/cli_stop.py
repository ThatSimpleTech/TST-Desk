"""`tst stop` (TD-5603): end all work, and the engine with it.

An engine goes on with its work when the app is gone, so there has to be a way to end it from
a terminal, too. Every open turn ends as the person's Stop ends it, background commands end,
and nothing goes on after the next start. Messages that waited behind a turn wait for Send.
Talks to the running engine over loopback with the port-file token, and never starts one.

Exit 0 when the engine has ended, or none was running; 1 when it could not be reached, did not
end, or the app is open: it starts an engine again, which then has nothing to do.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from .cli import CliError, _print_error, _recv_event, _send, hello_message, live_port_info
from .data_dir_lock import app_is_open, held_by_another
from .port_file import read_port_pid

#: An answer to a list, as other commands wait for theirs.
_REPLY_SECS = 10.0
#: The engine ends itself after 5 s at the latest (``shutdown_budget.py``).
_END_SECS = 15.0


def add_stop_command(sub: Any, add_data_dir: Callable[[argparse.ArgumentParser], None]) -> None:
    """Register ``stop`` on the ``tst`` parser."""
    stop_p = sub.add_parser("stop", help="stop all work and the TST Desk engine")
    add_data_dir(stop_p)


async def _ask(ws: Any, kind: str, answer: str) -> dict[str, Any]:
    await _send(ws, {"type": kind})
    while True:
        event = await _recv_event(ws, _REPLY_SECS)
        if event.get("type") == answer:
            return event
        if event.get("type") == "error" and event.get("in_reply_to") == kind:
            return {}


def _rows(event: dict[str, Any], key: str) -> list[dict[str, Any]]:
    rows = event.get(key)
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


async def _end_engine(info: dict[str, Any]) -> tuple[list[str], int] | None:
    """Ask the engine to end. The names of the chats at work and the number of planned jobs."""
    async with connect(f"ws://127.0.0.1:{info['port']}", max_size=None) as ws:
        await _send(ws, hello_message(str(info["token"])))
        ack = await _recv_event(ws, _REPLY_SECS)
        if ack.get("type") != "hello_ack":
            _print_error(ack)
            return None
        chats = _rows(await _ask(ws, "list_sessions", "session_list"), "sessions")
        jobs = _rows(await _ask(ws, "list_jobs", "job_list"), "jobs")
        await _send(ws, {"type": "shutdown", "stop_work": True})
        with contextlib.suppress(ConnectionClosed, TimeoutError):
            while True:  # until it closes the connection
                await _recv_event(ws, _END_SECS)
    names = [str(chat.get("title") or chat.get("session_id")) for chat in chats if chat.get("busy")]
    return names, sum(1 for job in jobs if job.get("next_run") and not job.get("paused"))


async def _ended(data_dir: Path, pid: int) -> bool:
    """Wait for the engine's end: it holds the folder's lock for as long as it lives."""
    deadline = time.monotonic() + _END_SECS
    while await asyncio.to_thread(held_by_another, data_dir):
        if await asyncio.to_thread(read_port_pid, data_dir) not in (None, pid):
            return True  # another one runs already
        if time.monotonic() >= deadline:
            return False
        await asyncio.sleep(0.1)
    return True


def _report(names: list[str], jobs: int) -> None:
    if not names:
        print("TST Desk's engine has ended. No chat was at work.")
    else:
        print(f"TST Desk's engine has ended. Stopped {_count(len(names), 'chat')}:")
        for name in names:
            print(f"  {name}")
    if jobs:
        it = "It does" if jobs == 1 else "They do"
        print(f"{_count(jobs, 'job')} on a schedule. {it} not run until TST Desk is started.")


def _count(number: int, what: str) -> str:
    return f"{number} {what}" if number == 1 else f"{number} {what}s"


async def stop(data_dir: Path) -> int:
    """``tst stop``. Never starts an engine."""
    info = await asyncio.to_thread(live_port_info, data_dir)
    if info is None:
        print(f"No TST Desk engine is running for {data_dir}.")
        return 0
    pid = int(info["pid"])
    try:
        said = await _end_engine(info)
    except OSError as e:
        raise CliError(f"could not connect to the engine: {e}") from e
    except (TimeoutError, ConnectionClosed) as e:
        raise CliError("the engine did not answer") from e
    if said is None:
        return 1
    if not await _ended(data_dir, pid):
        raise CliError(f"the engine (process {pid}) has not ended")
    _report(*said)
    if await asyncio.to_thread(app_is_open, data_dir):
        print("TST Desk is open and starts its engine again. Quit it there.", file=sys.stderr)
        return 1
    return 0


def run_stop_command(args: argparse.Namespace, data_dir: Path) -> int:
    """Dispatch ``stop`` from :func:`tstd.cli.main`."""
    return asyncio.run(stop(data_dir))
