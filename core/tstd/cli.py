"""`tst` — a second door to the same daemon (TD-3101, TD-3102, TD-3103).

The window and this CLI share one rendezvous (``port.json``) and one
handshake (``hello`` + the port-file token). This process never binds a
socket. If no live daemon is at the data dir it starts ``tstd`` and
leaves it running; it is not the host, so it does not pass
``--parent-pid``.

``run`` (TD-5111, in ``cli_run``) sends one message to a new or existing
session and prints the turn. ``attach`` follows a
session the daemon already owns: replay + live text, detach on SIGINT.
A TTY can answer ``approval_request`` and ``question_request`` (TD-5121);
a non-TTY does not hang on stdin.
``pair`` and ``devices`` (TD-5014) live in ``cli_pairing``; ``machines``
(TD-5015) in ``cli_machines``; ``audit export`` (TD-5421) in ``cli_audit``; ``support-bundle``
(TD-5425) in ``cli_support``.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import math
import os
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed
from websockets.frames import CloseCode

from .cli_approvals import prompt_approval
from .cli_questions import prompt_questions
from .config import DEFAULT_MAX_RUN_SECONDS
from .credit import CREDIT_CODES, QUOTA_EXHAUSTED
from .goal_end import FOR_THE_APP
from .in_time import in_time
from .logging import user_data_dir
from .protocol import PROTOCOL_VERSION
from .provider import RetryConfig, worst_case_retry_seconds
from .turn_card import card_line
from .turn_report import CORRECTED
from .ws import read_port_file

if TYPE_CHECKING:
    from .cli_start import SpawnedDaemon


class CliError(Exception):
    """User-visible failure. The message is printed to stderr."""


def _add_data_dir(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="daemon data directory (default: the same as tstd / the host)",
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse ``tst`` argv: ``run``, ``attach``, ``pair``, ``devices``, ``machines``, ``drain``,
    ``audit``, ``support-bundle``."""
    # Function-local: cli_pairing, cli_machines, cli_drain and cli_run
    # import this module's helpers.
    from .cli_audit import add_audit_commands
    from .cli_drain import add_drain_command
    from .cli_machines import add_machine_commands
    from .cli_pairing import add_pairing_commands
    from .cli_run import add_run_command, check_run_args
    from .cli_stop import add_stop_command
    from .cli_support import add_support_command

    parser = argparse.ArgumentParser(
        prog="tst",
        description="TST Desk CLI — same daemon as the window, different door.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    run_p = add_run_command(sub, _add_data_dir)
    attach_p = sub.add_parser(
        "attach",
        help="replay a session from from_seq and stream live events as text",
    )
    attach_p.add_argument("session_id", help="session to follow")
    attach_p.add_argument(
        "--from-seq",
        type=int,
        default=1,
        metavar="N",
        help="replay from this event seq (default: 1)",
    )
    _add_data_dir(attach_p)
    add_pairing_commands(sub, _add_data_dir)
    add_machine_commands(sub, _add_data_dir)
    add_drain_command(sub, _add_data_dir)
    add_stop_command(sub, _add_data_dir)
    add_audit_commands(sub, _add_data_dir)
    add_support_command(sub, _add_data_dir)
    trust_p = sub.add_parser(
        "trust",
        help="trust (or revoke trust for) a workspace folder in one step",
    )
    trust_p.add_argument(
        "workspace",
        type=Path,
        nargs="?",
        default=Path("."),
        help="workspace directory to trust (default: current directory)",
    )
    trust_p.add_argument(
        "--revoke",
        action="store_true",
        help="revoke trust for this workspace instead of trusting it",
    )
    _add_data_dir(trust_p)
    args = parser.parse_args(argv)
    if args.command == "run":
        check_run_args(run_p, args)
    return args


def _positive_seconds(raw: str) -> float:
    """``--timeout`` value. Non-finite and non-positive are a usage error."""
    try:
        value = float(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("timeout must be a number of seconds") from exc
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError("timeout must be a number of seconds greater than zero")
    return value


def hello_message(token: str) -> dict[str, Any]:
    """The same ``hello`` the window sends."""
    return {"type": "hello", "token": token, "version": PROTOCOL_VERSION}


def daemon_argv(data_dir: Path) -> list[str]:
    """Argv that starts the daemon without claiming to be the host.

    ``python -m tstd.daemon`` so the port-file pid is this interpreter,
    not a console-script trampoline (TD-1406). No ``--parent-pid``.
    ``--data-dir`` is the directory this process and ``tstd`` share,
    including ``logs/``.
    """
    return [sys.executable, "-m", "tstd.daemon", "--data-dir", str(data_dir)]


def spawn_daemon(data_dir: Path) -> SpawnedDaemon:
    """Start ``tstd`` and return immediately. The daemon outlives this CLI.

    Its stderr goes to ``logs/tstd.stderr.log``, as the host's does, so a
    start that fails can say why (TD-5477).
    """
    from .cli_start import start_daemon

    return start_daemon(daemon_argv(data_dir), data_dir)


def _pid_is_alive(pid: int) -> bool:
    """Port-file liveness. Windows cannot use ``os.kill(pid, 0)``."""
    if pid <= 0:
        return False
    if os.name == "nt":
        from .daemon import _parent_alive

        return _parent_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def live_port_info(data_dir: Path) -> dict[str, Any] | None:
    """Return the port file only when the pid is live and the token is set."""
    info = read_port_file(data_dir)
    if info is None:
        return None
    token = info.get("token")
    port = info.get("port")
    pid = info.get("pid")
    if not isinstance(token, str) or not token:
        return None
    if not isinstance(port, int) or port <= 0:
        return None
    if not isinstance(pid, int) or not _pid_is_alive(pid):
        return None
    return info


async def resolve_daemon(data_dir: Path) -> dict[str, Any]:
    """Attach to a running daemon, or start one and wait until it is up.

    Every command that needs a daemon comes through here (``run``,
    ``attach``, ``pair``, ``devices``, ``machines``, ``audit``,
    ``support-bundle``). The wait lasts until the port file is live or the
    daemon exits, not a fixed time (TD-5477, ``cli_start``).
    """
    info = await asyncio.to_thread(live_port_info, data_dir)
    if info is not None:
        return info
    from .cli_start import wait_for_start

    return await wait_for_start(data_dir, spawn_daemon(data_dir))


async def _send(ws: Any, message: dict[str, Any]) -> None:
    await ws.send(json.dumps(message))


async def _recv_event(ws: Any, timeout_secs: float | None) -> dict[str, Any]:
    """Next JSON object, skipping application pings (TD-1716)."""
    deadline = None if timeout_secs is None else time.monotonic() + timeout_secs
    while True:
        if deadline is None:
            raw = await ws.recv()
        else:
            remaining = max(0.1, deadline - time.monotonic())
            raw = await in_time(ws.recv(), timeout=remaining)
        if isinstance(raw, bytes):
            raw = raw.decode()
        if not isinstance(raw, str):
            raise CliError("daemon sent a non-text frame")
        try:
            event = json.loads(raw)
        except json.JSONDecodeError as e:
            raise CliError("daemon sent invalid JSON") from e
        if not isinstance(event, dict):
            raise CliError("daemon sent a non-object frame")
        if event.get("type") == "ping":
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError
            continue
        return event


def _print_error(event: dict[str, Any]) -> None:
    """Print a daemon ``error`` to stderr, including its typed ``code``."""
    code = event.get("code")
    message = event.get("message")
    if isinstance(code, str) and code:
        if isinstance(message, str) and message and message != code:
            print(f"{code}: {message}", file=sys.stderr)
        else:
            print(code, file=sys.stderr)
        return
    print(str(message or "error"), file=sys.stderr)


# A stalled response was withdrawn and is being asked again (TD-5159).
# Streamed text cannot be taken back off a terminal, so this says why the
# reply starts over below it.
RETRACT_NOTICE = "(the provider went quiet; the reply above was withdrawn and is being asked again)"
SPENT_NOTICE = "(the account ran out of credit; the reply above was withdrawn)"


def retract_notice(event: dict[str, Any]) -> str | None:
    """Why the reply starts over below; the next line names the backup, if one has it.

    None when only a line for the app went: no server failed, and nothing is asked again.
    """
    if event.get("reason") in FOR_THE_APP:
        return None
    return SPENT_NOTICE if event.get("reason") in CREDIT_CODES else RETRACT_NOTICE


def steering_written_notice(event: dict[str, Any]) -> str:
    """The files the agent wrote that steer later chats, in one line (TD-5579)."""
    names = ", ".join(str(file.get("path")) for file in event.get("files") or [])
    more = f" and {event['more']} more" if event.get("more") else ""
    return f"(this text will steer later chats in this project: {names}{more})"


def fallback_notice(event: dict[str, Any]) -> str:
    """One line for a turn that moved to a backup endpoint (TD-5120)."""
    tier = event.get("tier") or "tier"
    reason = event.get("reason") or "an error"
    to_model = event.get("to_model") or "its backup"
    to_host = event.get("to_host")
    where = f"{to_model} on {to_host}" if to_host else str(to_model)
    why = f"{tier} endpoint failed: {reason}"
    if reason in CREDIT_CODES:
        spent = "quota or credit" if reason == QUOTA_EXHAUSTED else "credit"
        why = f"the account for {event.get('from_model') or tier} is out of {spent}"
    return f"({why}; asking backup {event.get('fallback', 1)}, {where})"


def stop_check_notice(event: dict[str, Any]) -> str:
    """One line for a done-check on a turn the model ended (TD-5124)."""
    outcome = event.get("outcome")
    items = [i for i in event.get("items") or [] if isinstance(i, dict)]
    open_items = "; ".join(str(i.get("item")) for i in items if not i.get("passed"))
    tries = event.get("max_retries", 0)
    if outcome == "passed":
        return "(done-check passed)"
    if outcome == "retry":
        return (
            f"(done-check failed, try {event.get('attempt', 1)} of {tries}: "
            f"{open_items}; the agent keeps working)"
        )
    if outcome == "failed":
        return f"(done-check still failing after {tries} tries: {open_items})"
    return f"(done-check could not run: {open_items})"


#: A plan waits on the card, where it can be edited (TD-5123); a terminal
#: only says so.
PLAN_WAITING = "the agent's plan is waiting for review; approve, edit or reject it in TST Desk"


def _visible_event_line(event: dict[str, Any]) -> str | None:
    """One-line TTY form of a user-visible event. Not a JSON dump."""
    typ = event.get("type")
    if typ == "assistant_retract":
        return retract_notice(event)
    if typ == "model_fallback":
        return fallback_notice(event)
    if typ == "stop_check":
        return stop_check_notice(event)
    if typ == "steering_written":
        return steering_written_notice(event)
    if typ == "plan_review":
        # TD-5123: a plan is reviewed (approved, edited or rejected) on the card.
        return PLAN_WAITING
    if typ == "turn_complete":
        if event.get("failed"):
            detail = (event.get("failure") or {}).get("detail")
            code = f"turn failed: {event.get('error_code') or 'turn_failed'}"
            return f"{code}: {detail}" if detail else code
        return card_line(event) or "turn complete"
    return None


def folder_trust_notice(event: dict[str, Any]) -> str | None:
    """SECUX2-01: the one line a headless run prints when the project's files did not load."""
    trust = event.get("folder_trust")
    if not isinstance(trust, dict) or trust.get("state") not in ("pending", "declined"):
        return None
    return "note: project instructions not loaded: folder not trusted. Review it in TST Desk."


def config_trust_notice(event: dict[str, Any]) -> str | None:
    """A stderr line when the workspace config is not in force (TD-5113).

    Headless runs cannot show the trust card, so they say why the repo's
    settings are not applying instead of leaving the user to guess.
    """
    trust = event.get("config_trust")
    if not isinstance(trust, dict) or trust.get("state") not in ("pending", "declined"):
        return None
    count = len(trust.get("loosened") or [])
    why = "was declined" if trust.get("state") == "declined" else "is not trusted yet"
    return (
        f"note: .tst/config.yaml loosens {count} setting{'s' if count != 1 else ''} and {why}; "
        "running on the packaged defaults. Review it in TST Desk."
    )


def gap(shown: str, text: str) -> str:
    """What stands between *shown* and *text*, the next reply of the turn (TD-5605)."""
    return "" if not shown or shown[-1].isspace() or text[:1].isspace() else "\n\n"


def _finish_assistant_line(printed: bool) -> None:
    if printed:
        sys.stdout.write("\n")
        sys.stdout.flush()


def _turn_timeout_secs(data_dir: Path | None = None, budget: float | None = None) -> float:
    """How long to wait on a turn, given what the daemon may spend retrying.

    The base is ``--timeout`` when the command passed one, otherwise
    ``scheduler.max_run_seconds``. On top of it goes the daemon's whole
    retry budget: raising ``provider_retry.max_retries`` moves the moment
    a turn can legitimately still be working, and a fixed deadline here
    would report "timed out" while the daemon was mid-backoff. A config
    that cannot be read falls back to the base without that add-on rather
    than failing the command.
    """
    base = budget
    try:
        from .config import config_yaml_path, load_config

        loaded = load_config(config_yaml_path(data_dir))
        if base is None:
            base = float(loaded.scheduler.max_run_seconds)
        retry = loaded.provider_retry
        return base + worst_case_retry_seconds(
            RetryConfig(
                max_retries=retry.max_retries,
                initial_delay=retry.initial_delay,
                max_delay=retry.max_delay,
            )
        )
    except Exception:  # a bad config must not break the command outright
        if base is None:
            base = float(DEFAULT_MAX_RUN_SECONDS)
        return base


def _is_fatal_attach_error(event: dict[str, Any], session_id: str) -> bool:
    """Unknown-session and other connection-scoped errors end the command."""
    if event.get("code") == "session_not_found":
        return True
    sid = event.get("session_id")
    return sid is None or sid != session_id


def _closed_on_a_fault(closed: ConnectionClosed) -> str | None:
    """Why this end closed the socket on a fault, or None for an ordinary end.

    The daemon going away (a stop, a restart, the network) ends the stream
    as it always has. This end closing it, say for a frame over the size
    limit, is an error: it used to end ``tst attach`` with status 0 and
    nothing printed (TD-5201).
    """
    sent = closed.sent
    if sent is None or sent.code in (CloseCode.NORMAL_CLOSURE, CloseCode.GOING_AWAY):
        return None
    return f"{int(sent.code)} {sent.reason}".strip()


#: Printed by ``tst attach`` where the chat's log no longer has what came next.
MESSAGES_MISSING = "(some messages are missing here)"


async def _stream_attached(ws: Any, session_id: str) -> int:
    """Replay + live. Stays on the socket until detach or the daemon drops."""
    printed = False
    # The reply on the open line: its response and its last piece, whether another one
    # begins, and whether the next response goes on from it.
    response: Any = None
    last, apart, continues = "", False, False
    seen = 0  # the number of the last event; a frame outside the log has 1
    try:
        while True:
            event = await _recv_event(ws, None)
            typ = event.get("type")
            if typ == "error":
                if _is_fatal_attach_error(event, session_id):
                    _finish_assistant_line(printed)
                    _print_error(event)
                    return 1
                _print_error(event)
                continue
            if event.get("session_id") != session_id:
                continue
            seq = event.get("seq")
            if typ == "log_trimmed" or (isinstance(seq, int) and 0 < seen < seq - 1):
                # TD-5574: a piece was missing in the text, and nothing said so.
                _finish_assistant_line(printed)
                printed = False
                print(MESSAGES_MISSING)
            if typ == "log_trimmed":
                seen = 0  # what comes next is where the log begins now
                continue
            if isinstance(seq, int):
                seen = max(seen, seq)
            if typ == "approval_request":
                _finish_assistant_line(printed)
                printed = False
                reply = await prompt_approval(event, session_id)
                if reply is not None:
                    await _send(ws, reply)
                continue
            if typ == "question_request":
                _finish_assistant_line(printed)
                printed = False
                answer = await prompt_questions(event, session_id)
                if answer is not None:
                    await _send(ws, answer)
                continue
            if typ == "assistant_model":
                continues = bool(event.get("continues"))
                if event.get("corrects"):
                    _finish_assistant_line(printed)
                    printed = False
                    print(CORRECTED)
            if typ == "assistant_delta":
                text = str(event.get("delta") or "")
                apart = (apart or event.get("response_id") != response) and not continues
                if text and apart and printed:
                    text = gap(last, text) + text
                response, last, apart = event.get("response_id"), text or last, apart and not text
                sys.stdout.write(text)
                sys.stdout.flush()
                printed = True
                continue
            line = _visible_event_line(event)
            if line is None:
                apart = apart or typ == "tool_call"
                continue
            _finish_assistant_line(printed)
            printed = False
            print(line)
    except ConnectionClosed as closed:
        _finish_assistant_line(printed)
        fault = _closed_on_a_fault(closed)
        if fault is None:
            return 0
        print(f"the connection to the daemon failed: {fault}", file=sys.stderr)
        return 1


async def _follow_session(ws: Any, session_id: str, from_seq: int) -> int:
    ack = await _recv_event(ws, 10.0)
    if ack.get("type") != "hello_ack":
        if ack.get("type") == "error":
            _print_error(ack)
            return 1
        print("handshake failed", file=sys.stderr)
        return 1

    await _send(ws, {"type": "attach", "session_id": session_id, "from_seq": from_seq})
    try:
        return await _stream_attached(ws, session_id)
    except (asyncio.CancelledError, KeyboardInterrupt):
        # Detach is a viewer unsubscribe (TD-206). Never send cancel.
        with contextlib.suppress(OSError, ConnectionClosed):
            await asyncio.shield(_send(ws, {"type": "detach", "session_id": session_id}))
        raise


async def attach_session(session_id: str, data_dir: Path, from_seq: int = 1) -> int:
    """Connect, attach, replay from ``from_seq``, stream until detach."""
    info = await resolve_daemon(data_dir)
    try:
        async with connect(f"ws://127.0.0.1:{info['port']}", max_size=None) as ws:
            await _send(ws, hello_message(str(info["token"])))
            return await _follow_session(ws, session_id, from_seq)
    except OSError as e:
        raise CliError(f"could not connect to daemon: {e}") from e
    except TimeoutError as e:
        raise CliError("timed out talking to the daemon") from e


def _resolved_data_dir(args: argparse.Namespace) -> Path:
    if args.data_dir is not None:
        return Path(args.data_dir).expanduser().resolve()
    return user_data_dir()


def _run_trust_command(workspace: Path, data_dir: Path, *, revoke: bool) -> int:
    """One-touch workspace trust from the CLI: trusts both folder files and .tst/config.yaml."""
    from .folder_trust import FolderTrustStore
    from .workspace_trust import TrustStore

    target = workspace.expanduser().resolve()
    if not revoke and not target.is_dir():
        raise CliError(f"workspace directory does not exist: {target}")
    folder_store = FolderTrustStore(data_dir)
    config_store = TrustStore(data_dir)
    if revoke:
        folder_store.revoke(target)
        config_store.revoke(target)
        print(f"Revoked trust for {target}")
    else:
        folder_store.decide(target, True)
        config_store.trust_workspace(target)
        print(f"Trusted {target}")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Console-script entry point. Returns a process exit code."""
    args = parse_args(argv)
    data_dir = _resolved_data_dir(args)
    try:
        if args.command == "run":
            from .cli_run import run_command

            return run_command(args, data_dir)
        if args.command == "attach":
            return asyncio.run(attach_session(args.session_id, data_dir, args.from_seq))
        if args.command == "trust":
            return _run_trust_command(args.workspace, data_dir, revoke=bool(args.revoke))
        if args.command in ("pair", "devices"):
            from .cli_pairing import run_pairing_command

            return run_pairing_command(args, data_dir)
        if args.command == "machines":
            from .cli_machines import run_machines_command

            return run_machines_command(args, data_dir)
        if args.command == "drain":
            from .cli_drain import run_drain_command

            return run_drain_command(args, data_dir)
        if args.command == "stop":
            from .cli_stop import run_stop_command

            return run_stop_command(args, data_dir)
        if args.command == "audit":
            from .cli_audit import run_audit_command

            return run_audit_command(args, data_dir)
        if args.command == "support-bundle":
            from .cli_support import run_support_command

            return run_support_command(args, data_dir)
        print(f"unknown command: {args.command}", file=sys.stderr)
        return 2
    except CliError as e:
        print(str(e), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
