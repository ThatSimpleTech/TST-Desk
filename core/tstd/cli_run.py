"""``tst run``: one turn through the window's own daemon (TD-3101, TD-5111).

By default the turn opens a new session in ``--workspace``. ``--session
<id>`` sends the message into that session instead, and ``--continue``
into the workspace's most recently used session that can still run
turns, the one the window's quick entry would open. The message comes
from ``--message``, or from stdin when ``--message`` is ``-`` or left
out. ``--output`` picks plain text, one JSON result, or the session's
protocol events as NDJSON. The exit code says how the turn ended (see
:mod:`tstd.cli_turn`).

``--allow`` and ``--deny`` add policy rules for this run's turn only, and
``--on-ask deny-and-continue`` makes every approval that turn would ask
for a refusal the model reads (TD-5118). The daemon applies them, beside
the workspace's own rules; see :func:`run_permissions`.

The turn does not wait for a model server that is down, as a turn from the
window does: after the normal tries it fails with the server's error.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from .cli import (
    CliError,
    _positive_seconds,
    _print_error,
    _recv_event,
    _send,
    hello_message,
    resolve_daemon,
)
from .cli_turn import EXIT_USAGE, OUTPUTS, Output, TurnOutcome, stream_turn, worktree_notice

_REPLY_SECS = 15.0

#: ``--on-ask`` choices, and the protocol value each one sends.
ON_ASK = {"prompt": "prompt", "deny-and-continue": "deny_and_continue"}

#: States a session never leaves: the daemon refuses their messages with
#: ``session_not_running``. The same set as ``tstd.session.TERMINAL_STATES``
#: (a test holds them equal), kept here so the CLI need not import the loop.
ENDED_STATES = frozenset({"complete", "failed", "cancelled", "interrupted"})


class UsageError(Exception):
    """A command line that cannot run. Exits ``EXIT_USAGE``."""


class RunError(Exception):
    """The run stopped before its turn began, with a typed code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def parse_rule(text: str) -> dict[str, str]:
    """One ``--allow`` / ``--deny`` value: ``TOOL`` or ``TOOL:ARGS``.

    The same globs as a ``policy.rules`` entry. ``TOOL`` alone is every
    call of the tool (``args: "**"``). A space after the colon is dropped,
    so a rule can be written as reasons print it (``shell: npm test*``).
    Tool names never hold a colon, so the first one splits.
    """
    tool, sep, args = text.partition(":")
    tool = tool.strip()
    args = args.lstrip() if sep else "**"
    if not tool or any(c.isspace() for c in tool):
        raise argparse.ArgumentTypeError(f"{text!r}: expected TOOL or TOOL:ARGS")
    if not args:
        raise argparse.ArgumentTypeError(f"{text!r}: nothing after the colon")
    return {"tool": tool, "args": args}


def run_permissions(
    allow: list[dict[str, str]],
    deny: list[dict[str, str]],
    on_ask: str,
    *,
    yolo: bool = False,
) -> dict[str, Any] | None:
    """The ``user_message``'s ``run_permissions``, or None when the run sets none.

    Left out entirely when nothing is set, so a plain ``tst run`` sends the
    message it always has.
    """
    if not allow and not deny and on_ask == "prompt" and not yolo:
        return None
    perms: dict[str, Any] = {"allow": list(allow), "deny": list(deny), "on_ask": ON_ASK[on_ask]}
    if yolo:
        perms["skip_all"] = True
    return perms


def add_run_command(
    sub: Any, add_data_dir: Callable[[argparse.ArgumentParser], None]
) -> argparse.ArgumentParser:
    """Register ``run`` on the ``tst`` parser and return its subparser."""
    run_p: argparse.ArgumentParser = sub.add_parser(
        "run",
        help="send one message to a new or existing session and print the reply",
    )
    run_p.add_argument(
        "--workspace",
        type=Path,
        default=None,
        help="workspace directory (required unless --session is given)",
    )
    run_p.add_argument(
        "--message",
        default=None,
        help="user message for this turn; '-' or leaving it out reads stdin",
    )
    target = run_p.add_mutually_exclusive_group()
    target.add_argument(
        "--session",
        default=None,
        metavar="ID",
        help="send the message into this existing session",
    )
    target.add_argument(
        "--continue",
        dest="continue_last",
        action="store_true",
        help="send the message into the workspace's most recently used session",
    )
    run_p.add_argument(
        "--output",
        choices=OUTPUTS,
        default="text",
        help="text (default), json (one result object) or ndjson (protocol events)",
    )
    run_p.add_argument(
        "--allow",
        type=parse_rule,
        action="append",
        default=[],
        metavar="RULE",
        help=(
            "run calls matching TOOL or TOOL:ARGS without asking, for this run only "
            "(repeatable; never a Class C call, and the workspace's ask and never rules win)"
        ),
    )
    run_p.add_argument(
        "--deny",
        type=parse_rule,
        action="append",
        default=[],
        metavar="RULE",
        help="refuse calls matching TOOL or TOOL:ARGS, for this run only (repeatable)",
    )
    run_p.add_argument(
        "--on-ask",
        choices=tuple(ON_ASK),
        default="prompt",
        help=(
            "prompt (default): a TTY answers an approval, otherwise the run stops with "
            "exit 4; deny-and-continue: refuse it, tell the model, and let the turn go on"
        ),
    )
    run_p.add_argument(
        "--trust",
        action="store_true",
        help=(
            "trust --workspace before running so its AGENTS.md, skills, rules, "
            "and .tst/config.yaml load"
        ),
    )
    run_p.add_argument(
        "--yolo",
        action="store_true",
        help="skip approval prompts for this turn (equivalent to Skip All for one run)",
    )
    run_p.add_argument(
        "--preset",
        default=None,
        metavar="NAME",
        help="use this configured model preset for the session",
    )
    run_p.add_argument(
        "--effort",
        choices=("low", "medium", "high", "max"),
        default=None,
        help="set reasoning effort for the session",
    )
    run_p.add_argument(
        "--no-worktree",
        action="store_true",
        help="open the session directly in the workspace without creating a git worktree",
    )
    run_p.add_argument(
        "--host",
        default=None,
        metavar="URL",
        help="remote daemon host:port or ws(s)://host:port instead of the local port file",
    )
    run_p.add_argument(
        "--token",
        default=None,
        metavar="TOKEN",
        help="auth token for --host (defaults to TST_REMOTE_TOKEN env or {data_dir}/remote-token)",
    )
    run_p.add_argument(
        "--timeout",
        type=_positive_seconds,
        default=None,
        metavar="SECONDS",
        help=(
            "base seconds to wait for the turn "
            "(default: scheduler.max_run_seconds); provider retries are added"
        ),
    )
    add_data_dir(run_p)
    return run_p


def check_run_args(run_p: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Usage errors argparse cannot express on its own."""
    if args.workspace is None and args.session is None:
        run_p.error("--workspace is required unless --session is given")


def read_message(message: str | None, stdin: TextIO | None) -> str:
    """``--message``, or all of stdin for ``-`` or no ``--message``.

    A terminal is only read when ``-`` asks for it: a script that forgot
    ``--message`` must not sit waiting on a keyboard. One trailing line
    break from ``echo`` or a file is dropped.
    """
    if message is not None and message != "-":
        return message
    if stdin is None:
        raise UsageError("pass --message; there is no stdin to read")
    if message is None and _isatty(stdin):
        raise UsageError("pass --message, or pipe the message on stdin")
    text = stdin.read()
    if text.endswith("\n"):
        text = text[:-1]
    if text.endswith("\r"):
        text = text[:-1]
    if not text.strip():
        raise UsageError("the message on stdin is empty")
    return text


def _isatty(stream: Any) -> bool:
    check = getattr(stream, "isatty", None)
    return bool(check()) if callable(check) else False


def _when(row: dict[str, Any], key: str) -> datetime:
    try:
        when = datetime.fromisoformat(str(row.get(key)))
    except ValueError:
        return datetime.min.replace(tzinfo=UTC)
    return when if when.tzinfo is not None else when.replace(tzinfo=UTC)


def _same_dir(recorded: str, workspace: Path) -> bool:
    return Path(recorded).expanduser().resolve() == workspace


def pick_session(
    rows: list[dict[str, Any]],
    *,
    session_id: str | None,
    workspace: Path | None,
) -> dict[str, Any]:
    """The ``session_list`` row this run sends into.

    ``session_id`` names it; otherwise it is the local, unarchived session
    of ``workspace`` that can still run turns and was used last (the
    daemon moves ``updated_at`` when a turn starts), as the window's quick
    entry picks. A session with a turn in flight is refused rather than
    queued behind: that turn may be waiting on a person. Blocking (it
    resolves paths); call it off the event loop.
    """
    if session_id is not None:
        row = next((r for r in rows if r.get("session_id") == session_id), None)
        if row is None:
            raise RunError("session_not_found", f"Session {session_id!r} not found")
        if workspace is not None and not _same_dir(str(row.get("workspace_path")), workspace):
            raise RunError(
                "workspace_mismatch",
                f"Session {session_id} is in {row.get('workspace_path')}, not {workspace}",
            )
    else:
        assert workspace is not None
        mine = [
            r
            for r in rows
            if r.get("machine") is None
            and not r.get("archived")
            and r.get("state") not in ENDED_STATES
            and _same_dir(str(r.get("workspace_path")), workspace)
        ]
        if not mine:
            raise RunError(
                "no_session_to_continue",
                f"No session to continue in {workspace}; run without --continue to start one",
            )
        row = max(mine, key=lambda r: (_when(r, "updated_at"), _when(r, "created_at")))
    if row.get("busy"):
        raise RunError(
            "session_busy",
            f"Session {row.get('session_id')} is running a turn. Let it finish, or answer "
            "its approval in the TST Desk window, then send again.",
        )
    return row


async def _reply_of(ws: Any, wanted: str) -> dict[str, Any]:
    """The next event of type *wanted*; a daemon ``error`` stops the run."""
    deadline = time.monotonic() + _REPLY_SECS
    while time.monotonic() < deadline:
        event = await _recv_event(ws, max(0.1, deadline - time.monotonic()))
        if event.get("type") == wanted:
            return event
        if event.get("type") == "error":
            code = str(event.get("code") or "error")
            raise RunError(code, str(event.get("message") or code))
    raise TimeoutError


async def _open_new(
    ws: Any,
    workspace: Path,
    *,
    preset: str | None = None,
    no_worktree: bool = False,
) -> str:
    msg: dict[str, Any] = {"type": "open_workspace", "path": str(workspace)}
    if preset is not None:
        msg["preset"] = preset
    if no_worktree:
        msg["worktree"] = False
    await _send(ws, msg)
    opened = await _reply_of(ws, "session_state")
    if not opened.get("session_id"):
        raise RunError("no_session", "open_workspace did not return a session")
    session_id = str(opened["session_id"])
    await _send(ws, {"type": "attach", "session_id": session_id, "from_seq": 1})
    return session_id


async def _open_existing(ws: Any, session_id: str | None, workspace: Path | None) -> str:
    """Choose the session and attach after its last event, so no old turn replays."""
    await _send(ws, {"type": "list_sessions"})
    listed = await _reply_of(ws, "session_list")
    rows = [r for r in listed.get("sessions") or [] if isinstance(r, dict)]
    row = await asyncio.to_thread(pick_session, rows, session_id=session_id, workspace=workspace)
    chosen = str(row["session_id"])
    notice = worktree_notice(row.get("worktree"), str(row.get("workspace_path") or "") or None)
    if notice is not None:
        # TD-5126: attaching after the last event skips the session's own note.
        print(notice, file=sys.stderr)
    from_seq = int(row.get("event_count") or 0) + 1
    await _send(ws, {"type": "attach", "session_id": chosen, "from_seq": from_seq})
    return chosen


def _remote_endpoint(host: str, token: str | None, data_dir: Path) -> tuple[str, str]:
    """Normalize ``--host`` to a ws(s):// URL and resolve its auth token."""
    raw = host.strip()
    ws_url = raw if raw.startswith(("ws://", "wss://")) else f"ws://{raw}"
    resolved = token or os.environ.get("TST_REMOTE_TOKEN", "").strip()
    if not resolved:
        token_file = data_dir / "remote-token"
        if token_file.is_file():
            resolved = token_file.read_text(encoding="utf-8").strip()
    if not resolved:
        raise CliError(
            "remote --host requires --token, TST_REMOTE_TOKEN, or {data_dir}/remote-token"
        )
    return ws_url, resolved


async def _turn(
    ws: Any,
    workspace: Path | None,
    message: str,
    data_dir: Path,
    budget: float | None,
    session_id: str | None,
    continue_last: bool,
    output: Output,
    permissions: dict[str, Any] | None,
    *,
    preset: str | None = None,
    effort: str | None = None,
    no_worktree: bool = False,
) -> TurnOutcome:
    ack = await _recv_event(ws, 10.0)
    if ack.get("type") != "hello_ack":
        if ack.get("type") == "error":
            code = str(ack.get("code") or "error")
            raise RunError(code, str(ack.get("message") or code))
        raise RunError("handshake_failed", "handshake failed")
    existing = session_id is not None or continue_last
    if existing:
        sid = await _open_existing(ws, session_id, workspace)
        if preset is not None:
            await _send(ws, {"type": "set_session_preset", "session_id": sid, "name": preset})
    else:
        assert workspace is not None
        sid = await _open_new(ws, workspace, preset=preset, no_worktree=no_worktree)
    if effort is not None:
        await _send(ws, {"type": "set_effort", "session_id": sid, "effort": effort})
    if workspace is not None:
        notice = await asyncio.to_thread(withheld_notice, data_dir, workspace)
        if notice is not None:
            print(notice, file=sys.stderr)
    sent: dict[str, Any] = {"type": "user_message", "session_id": sid, "content": message}
    # Somebody waits for this command: a server that is down is its answer.
    sent["wait_for_server"] = False
    if permissions is not None:
        sent["run_permissions"] = permissions
    if existing:
        # pick_session read a snapshot; the daemon re-checks as it queues,
        # so a run started alongside this one cannot slip in behind it.
        sent["only_if_idle"] = True
    await _send(ws, sent)
    deny_and_continue = permissions is not None and permissions.get("on_ask") == "deny_and_continue"
    return await stream_turn(
        ws,
        sid,
        data_dir,
        budget,
        output=output,
        content=message if existing else None,
        run_permissions=permissions is not None,
        folder=None if workspace is None else str(workspace),
        deny_and_continue=deny_and_continue,
    )


async def _outcome(
    workspace: Path | None,
    message: str,
    data_dir: Path,
    budget: float | None,
    session_id: str | None,
    continue_last: bool,
    output: Output,
    permissions: dict[str, Any] | None,
    *,
    preset: str | None = None,
    effort: str | None = None,
    no_worktree: bool = False,
    host: str | None = None,
    token: str | None = None,
) -> TurnOutcome:
    if host is not None:
        ws_url, auth_token = _remote_endpoint(host, token, data_dir)
    else:
        info = await resolve_daemon(data_dir)
        ws_url = f"ws://127.0.0.1:{info['port']}"
        auth_token = str(info["token"])
    try:
        async with connect(ws_url, max_size=None) as ws:
            await _send(ws, hello_message(auth_token))
            return await _turn(
                ws,
                workspace,
                message,
                data_dir,
                budget,
                session_id,
                continue_last,
                output,
                permissions,
                preset=preset,
                effort=effort,
                no_worktree=no_worktree,
            )
    except RunError as e:
        _print_error({"code": e.code, "message": e.message})
        return TurnOutcome(
            status="error", session_id=session_id, error_code=e.code, error_message=e.message
        )
    except OSError as e:
        raise CliError(f"could not connect to daemon: {e}") from e
    except TimeoutError as e:
        raise CliError("timed out talking to the daemon") from e
    except ConnectionClosed as e:
        raise CliError("the daemon closed the connection") from e


async def run_turn(
    workspace: Path | None,
    message: str,
    data_dir: Path,
    *,
    budget: float | None = None,
    session_id: str | None = None,
    continue_last: bool = False,
    output: Output = "text",
    permissions: dict[str, Any] | None = None,
    preset: str | None = None,
    effort: str | None = None,
    no_worktree: bool = False,
    host: str | None = None,
    token: str | None = None,
) -> int:
    """Run one turn and print it in *output* form. Returns the exit code.

    In ``json`` mode a failure to reach the daemon is still one object, so
    a script always has something to parse; the other modes leave that
    message to ``main``.
    """
    try:
        outcome = await _outcome(
            workspace,
            message,
            data_dir,
            budget,
            session_id,
            continue_last,
            output,
            permissions,
            preset=preset,
            effort=effort,
            no_worktree=no_worktree,
            host=host,
            token=token,
        )
    except CliError as e:
        if output != "json":
            raise
        print(str(e), file=sys.stderr)
        outcome = TurnOutcome(
            status="error",
            session_id=session_id,
            error_code="connection_error",
            error_message=str(e),
        )
    if output == "json":
        sys.stdout.write(json.dumps(outcome.as_json()) + "\n")
        sys.stdout.flush()
    return outcome.exit_code


def run_command(args: argparse.Namespace, data_dir: Path) -> int:
    """``tst run`` after parsing: read the message, then run the turn."""
    try:
        message = read_message(args.message, sys.stdin)
    except UsageError as e:
        print(f"tst run: {e}", file=sys.stderr)
        return EXIT_USAGE
    workspace = None if args.workspace is None else args.workspace.expanduser().resolve()
    if getattr(args, "trust", False) and workspace is not None and workspace.is_dir():
        from .folder_trust import FolderTrustStore
        from .workspace_trust import TrustStore

        FolderTrustStore(data_dir).decide(workspace, True)
        TrustStore(data_dir).trust_workspace(workspace)
    return asyncio.run(
        run_turn(
            workspace,
            message,
            data_dir,
            budget=args.timeout,
            session_id=args.session,
            continue_last=args.continue_last,
            output=args.output,
            permissions=run_permissions(
                args.allow, args.deny, args.on_ask, yolo=getattr(args, "yolo", False)
            ),
            preset=getattr(args, "preset", None),
            effort=getattr(args, "effort", None),
            no_worktree=getattr(args, "no_worktree", False),
            host=getattr(args, "host", None),
            token=getattr(args, "token", None),
        )
    )


def withheld_notice(data_dir: Path, workspace: Path) -> str | None:
    """One line when the project's own files are held back, else None.

    An untrusted folder's AGENTS.md, rules and skills never reach the
    model, and a headless run has no trust card to show, so without this
    the run silently loses the project's guidance (SECUX2-01 says so on a
    scheduled run's receipt; this is the same note for ``tst run``).
    """
    from .folder_trust import FolderTrustStore, kinds_label

    try:
        view = FolderTrustStore(data_dir).view(workspace)
    except OSError:
        return None
    if view.state not in ("pending", "declined") or not view.files:
        return None
    return (
        f"tst run: project instructions not loaded ({kinds_label(view.files)}): "
        "folder not trusted. Run `tst trust` or pass `--trust` to load them."
    )
