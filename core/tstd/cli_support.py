"""`tst support-bundle` (TD-5425): a zip a helper can read, shown before it is saved.

Talks to the daemon over loopback with the port-file token (both verbs are
loopback-only). It asks what the bundle will hold (``plan_support_bundle``),
prints each entry, and asks before saving, unless ``--yes``; with no
terminal to ask on it refuses rather than guess. The daemon writes the zip
owner-only to its exports folder; ``--output`` copies it there too.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .cli import CliError, _print_error, _recv_event, _send
from .cli_audit import _copy
from .cli_pairing import _with_daemon
from .logging import redact_secrets

# The plan runs Doctor first, whose provider check can take its full timeout.
_PLAN_WAIT_SECS = 300.0

NO_TTY = (
    "tst support-bundle asks before it saves; there is no terminal to ask on. "
    "Read the list above and run it again with --yes to save it."
)


def add_support_command(sub: Any, add_data_dir: Callable[[argparse.ArgumentParser], None]) -> None:
    """Register ``support-bundle`` on the ``tst`` parser."""
    p = sub.add_parser(
        "support-bundle",
        help="save a zip for support: Doctor, versions, redacted settings and logs; "
        "it lists what it holds first",
    )
    p.add_argument("--yes", "-y", action="store_true", help="save without asking")
    p.add_argument(
        "--output",
        "-o",
        type=Path,
        help="also copy the zip here (a regular file is made owner-only)",
    )
    add_data_dir(p)


def _size(n: int) -> str:
    units = ("bytes", "KB", "MB", "GB")
    value = float(n)
    unit = 0
    while value >= 1024 and unit < len(units) - 1:
        value /= 1024
        unit += 1
    return f"{n} bytes" if unit == 0 else f"{value:.1f} {units[unit]}"


def plan_lines(plan: dict[str, Any]) -> list[str]:
    """The plan as the CLI prints it: one line per entry, then the total."""
    entries = plan.get("entries") or []
    lines = ["The support bundle will hold:"]
    for entry in entries:
        size = _size(int(entry.get("size_bytes", 0)))
        lines.append(f"  {entry.get('name')}  ({size})  {entry.get('what')}")
    total = sum(int(e.get("size_bytes", 0)) for e in entries)
    lines.append(
        f"{len(entries)} files, {_size(total)} before compression. No chats, audit log, "
        "keys or memory."
    )
    return lines


async def _reply(ws: Any, kind: str, want: str) -> dict[str, Any] | None:
    while True:
        event = await _recv_event(ws, _PLAN_WAIT_SECS)
        if event.get("type") == "error" and event.get("in_reply_to") in (None, kind):
            _print_error(event)
            return None
        if event.get("type") == want:
            return event


def _confirmed() -> bool:
    try:
        answer = input("Save this support bundle? [y/N] ")
    except EOFError:
        return False
    return answer.strip().lower() in ("y", "yes")


async def _support_bundle(ws: Any, args: argparse.Namespace) -> int:
    await _send(ws, {"type": "plan_support_bundle"})
    plan = await _reply(ws, "plan_support_bundle", "support_bundle_plan")
    if plan is None:
        return 1
    for line in plan_lines(plan):
        print(redact_secrets(line))
    if not args.yes:
        if not sys.stdin.isatty():
            raise CliError(NO_TTY)
        # On a worker thread, so the connection keeps answering pings meanwhile.
        if not await asyncio.to_thread(_confirmed):
            print("Nothing was saved.", file=sys.stderr)
            return 1
    await _send(ws, {"type": "save_support_bundle", "plan_id": plan.get("plan_id")})
    saved = await _reply(ws, "save_support_bundle", "support_bundle_saved")
    if saved is None:
        return 1
    path = Path(str(saved.get("path")))
    size = _size(int(saved.get("size_bytes", 0)))
    if args.output is not None:
        try:
            _copy(path, args.output)
        except CliError as e:
            # The zip is saved all the same: say where, then that the copy failed.
            print(redact_secrets(f"Support bundle saved ({size}) to {path}"))
            print(redact_secrets(f"{e} to {args.output}"), file=sys.stderr)
            return 1
    where = f"{path} and {args.output}" if args.output is not None else str(path)
    print(redact_secrets(f"Support bundle saved ({size}) to {where}"))
    return 0


def run_support_command(args: argparse.Namespace, data_dir: Path) -> int:
    """``tst support-bundle``."""
    return asyncio.run(_with_daemon(data_dir, lambda ws: _support_bundle(ws, args)))
