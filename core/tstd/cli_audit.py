"""`tst audit export` (TD-5421): the audit log's rows, filtered, as JSONL or CSV.

Talks to the daemon over loopback with the port-file token (``export_audit``
is loopback-only), which writes the export owner-only to its exports
folder; this copies it to ``--output`` or stdout. The first line(s) carry
the hash chain check; a broken chain still exports, and the CLI says so on
stderr. ``--since`` and ``--until`` take a date or a date and time, in local
time unless an offset is given.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import shutil
import stat
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from .cli import CliError, _print_error, _recv_event, _send
from .cli_pairing import _with_daemon
from .logging import redact_secrets

# The daemon reads every file of the folder and checks the chain first.
_EXPORT_WAIT_SECS = 300.0


def _when(text: str) -> float:
    try:
        moment = datetime.fromisoformat(text.strip())
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"{text!r} is not a date: give 2026-11-30 or 2026-11-30T09:00"
        ) from None
    # A naive time is local, as the Audit view shows it.
    return moment.timestamp()


def add_audit_commands(sub: Any, add_data_dir: Callable[[argparse.ArgumentParser], None]) -> None:
    """Register ``audit export`` on the ``tst`` parser."""
    audit_p = sub.add_parser("audit", help="export the audit log")
    audit_sub = audit_p.add_subparsers(dest="audit_command", required=True)
    export_p = audit_sub.add_parser(
        "export", help="write the audit rows, with the chain check first, as JSONL or CSV"
    )
    export_p.add_argument("--format", choices=("jsonl", "csv"), default="jsonl")
    export_p.add_argument("--since", type=_when, help="from this date or time (inclusive)")
    export_p.add_argument("--until", type=_when, help="before this date or time")
    export_p.add_argument("--session", help="only this session id")
    export_p.add_argument("--tool", help="only this tool (or judgment connector)")
    export_p.add_argument("--class", dest="decision_class", choices=("A", "B", "C"))
    export_p.add_argument("--decision", help="only this outcome (success, refused, deny, ...)")
    export_p.add_argument(
        "--approver",
        help="only approvals (and the calls they decided) by this device kind or name"
        " (window, os_notification, cli, phone, paired_computer, telegram, or part of a"
        " device name)",
    )
    export_p.add_argument(
        "--allowed-by", help="only calls the shell allow list let run, by an entry with this text"
    )
    export_p.add_argument(
        "--output",
        "-o",
        type=Path,
        help="write here instead of stdout (a regular file is made owner-only)",
    )
    add_data_dir(export_p)


def export_frame(args: argparse.Namespace) -> dict[str, Any]:
    """The ``export_audit`` message for the parsed arguments."""
    filters = {
        "since": args.since,
        "until": args.until,
        "session_id": args.session,
        "tool": args.tool,
        "decision_class": args.decision_class,
        "decision": args.decision,
        "approver": args.approver,
        "allowed_by": args.allowed_by,
    }
    return {
        "type": "export_audit",
        "format": args.format,
        "filters": {k: v for k, v in filters.items() if v is not None},
    }


def _copy(source: Path, output: Path | None) -> None:
    try:
        with source.open("rb") as src:
            if output is None:
                shutil.copyfileobj(src, sys.stdout.buffer)
                sys.stdout.buffer.flush()
                return
            fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            # The mode is only applied to a new file: one already there keeps
            # its own (0644) unless narrowed before a byte is written (round 1).
            _owner_only(fd, output)
            with open(fd, "wb") as dst:
                shutil.copyfileobj(src, dst)
    except OSError as e:
        raise CliError(f"could not copy the export: {e}") from e


def _owner_only(fd: int, path: Path) -> None:
    # Only a regular file is narrowed: -o /dev/null or a pipe is not the
    # export's file, and its mode is not ours to change (review round 5).
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        return
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        else:  # Windows: no fchmod; the path is the file just opened.
            os.chmod(path, 0o600)
    except OSError:
        os.close(fd)
        raise


async def _export(ws: Any, args: argparse.Namespace) -> int:
    await _send(ws, export_frame(args))
    while True:
        event = await _recv_event(ws, _EXPORT_WAIT_SECS)
        kind = event.get("type")
        if kind == "error" and event.get("in_reply_to") in (None, "export_audit"):
            _print_error(event)
            return 1
        if kind == "audit_exported":
            break
    _copy(Path(str(event.get("path"))), args.output)
    raw = event.get("chain")
    chain: dict[str, Any] = raw if isinstance(raw, dict) else {}
    status = chain.get("status", "unchecked")
    where = str(args.output) if args.output is not None else "stdout"
    # Scrubbed: the daemon's reply was, but the CLI says it again here.
    line = f"{event.get('rows', 0)} audit rows to {where}; chain: {status}"
    print(redact_secrets(line), file=sys.stderr)
    if status != "ok":
        print(redact_secrets(f"chain check: {chain.get('detail', '')}"), file=sys.stderr)
    return 0


def run_audit_command(args: argparse.Namespace, data_dir: Path) -> int:
    """``tst audit export``."""
    return asyncio.run(_with_daemon(data_dir, lambda ws: _export(ws, args)))
