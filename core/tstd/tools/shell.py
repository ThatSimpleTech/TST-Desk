"""Shell execution — run commands in the workspace (TD-605).

The shell tool runs a command through the system shell with the session's
workspace as the working directory.  Three safety rails surround it:

- **Environment sanitization.**  The child inherits a copy of the daemon's
  environment with secret-shaped names removed (``sanitized_env``).  API
  keys themselves live in the OS keychain and never in the daemon's
  environment by design (see ``keychain.py``); the filter covers the
  inherited-environment vector.
- **Process-group kill.**  The child starts a new session
  (``start_new_session``), so it leads its own process group.  On timeout
  or cancel the whole group is SIGKILLed — backgrounded children cannot
  outlive the command.  Windows has no ``killpg``: the child is spawned
  with ``CREATE_NEW_PROCESS_GROUP`` (and ``CREATE_NO_WINDOW``, so a
  console does not flash per command) and ``taskkill /T /F`` walks the
  tree (TD-1406).
- **Memory cap.**  Each command runs under ``caps.shell_memory_mb``
  (TD-5116): a systemd user scope where one works, else ``RLIMIT_AS``,
  and Podman's ``--memory`` in a container.  A command killed for going
  over says so in its result (``shell_memory.py``).
- **Sandbox.**  With ``sandbox.enabled`` in the workspace config, or the
  user-level ``sandbox.default`` (TD-5295), an interactive command runs under
  bubblewrap: writes fenced to the
  workspace and a private ``/tmp``, no network, keys unreadable
  (TD-5138, ``shell_sandbox.py``).
- **``allowed_commands`` allowlist.**  When configured, each top-level
  segment's leading binary is resolved with ``shutil.which`` and matched
  by basename.  Unresolvable binaries and unparseable commands are
  refused fail-closed.  On Windows, ``cmd.exe`` internals (``echo``,
  ``dir``, ``type``, …) have no file for ``which`` to find; they are
  matched by name because the tool always runs through ``cmd /c``.
  Only the leading binary of each segment is
  checked: wrappers such as ``sh -c``, ``sudo``, or ``env`` match as
  themselves, so list them deliberately — and know that listed binaries
  can re-exec others: ``find -exec``, ``xargs``, ``make``, and every
  interpreter walk straight through a basename match.  The allowlist is
  a policy rail, not a sandbox — real isolation for autonomous runs is
  the container (spec §12.5).

Output streams to the timeline as ``shell_output`` events while the
command runs, and the final result carries the exit code plus capped
stdout/stderr sections.  ``background: true`` instead returns a job id at
once, and ``on_timeout: "background"`` hands a command that outlives its
timeout to the session's jobs rather than killing it (TD-5137,
``shell_background.py``).  A non-zero exit is a normal result the model can
reason about, not an error.

Subprocess work uses the event loop's native subprocess support rather
than ``asyncio.to_thread``: streaming reads are already async (AGENTS.md
§6 reserves ``to_thread`` for blocking syscalls).
"""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import logging
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
from collections.abc import Awaitable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from .. import shell_sandbox
from ..autonomy.sandbox import WORKSPACE_DEST as _AUTONOMY_WORKSPACE
from ..proc_lifecycle import (
    kill_left_leader_running,
    reap_subprocess,
    retain_subprocess_transport,
)
from ..protocol import ShellOutput
from ..sandbox import Enforcement, current_status, egress, reprobe
from ..scratch import ensure_scratch
from ..session import Session
from ..shell_read_only import run_env
from . import shell_memory
from .shell_memory import ShellMemoryCap
from .shell_writes import SHELL_WRITE_NOTE, writes_workspace_files

if TYPE_CHECKING:
    from ..shell_jobs import ShellJob

OnTimeout = Literal["kill", "background"]

# Read chunk size for draining stdout/stderr.
_READ_CHUNK = 4096
# How much of a stream's end is kept past the capture cap (for OOM notes and tail preservation).
_TAIL_CHARS = 16_000
# How long to wait for drains to settle after killing the process group.
_KILL_GRACE_SECS = 5.0
# Cap on how long the Windows taskkill helper may stall the event loop.
_TASKKILL_TIMEOUT_SECS = 2.0
# taskkill's "the process is not running" exit code (common, not documented).
_TASKKILL_NOT_FOUND = 128
# Stderr phrases that also mean the PID is already gone. Exit code 1 plus
# "not found" is what some Windows builds return; treating that as a
# refusal would skip the grandchild-gone assertion via `_KILL_REFUSED`.
_TASKKILL_GONE_MARKERS = ("not found", "no running instance")
# Windows-only creation flags, absent from `subprocess` on other platforms.
# 0 means "no extra flags", which is what Popen requires off Windows.
_CREATE_NEW_PROCESS_GROUP: int = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
_CREATE_NO_WINDOW: int = getattr(subprocess, "CREATE_NO_WINDOW", 0)
# cmd.exe internals are not files. ``shutil.which`` misses them on a
# stock Windows PATH (no Git ``usr/bin/echo.exe``), but
# ``create_subprocess_shell`` always runs through ``cmd /c``, so the
# name is available. Path-shaped tokens are never internals.
_CMD_INTERNALS = frozenset(
    {
        "assoc",
        "break",
        "call",
        "cd",
        "chdir",
        "cls",
        "color",
        "copy",
        "date",
        "del",
        "dir",
        "dpath",
        "echo",
        "endlocal",
        "erase",
        "exit",
        "for",
        "ftype",
        "goto",
        "if",
        "keys",
        "md",
        "mkdir",
        "mklink",
        "move",
        "path",
        "pause",
        "popd",
        "prompt",
        "pushd",
        "rd",
        "rem",
        "ren",
        "rename",
        "rmdir",
        "set",
        "setlocal",
        "shift",
        "start",
        "time",
        "title",
        "type",
        "ver",
        "verify",
        "vol",
    }
)

_log = logging.getLogger(__name__)

# Env var names that look like secrets.  Matched case-insensitively as a
# substring of the variable name, so OPENAI_API_KEY, GITHUB_TOKEN,
# AWS_SECRET_ACCESS_KEY, DB_PASSWORD, MYSQL_PWD, etc. are all dropped.
# (PWD and OLDPWD go too — the child shell re-derives them from its cwd.)
_SECRET_NAME_RE = re.compile(r"(KEY|SECRET|TOKEN|PASSW|PWD|CREDENTIAL|KEYCHAIN)", re.IGNORECASE)
# AUTH as a word, not a substring: DOCKER_AUTH_CONFIG and SOME_AUTH drop,
# but GIT_AUTHOR_NAME / GIT_AUTHOR_EMAIL must survive or the child cannot
# commit as the user.
_AUTH_NAME_RE = re.compile(r"(^|_)AUTH($|_)", re.IGNORECASE)
# SSH_AUTH_SOCK names a capability (the agent socket), not a secret value;
# dropping it would silently break every git-over-ssh command the user
# approves.  The filter's job is secret values, not sandboxing.
_AUTH_NAME_EXEMPT = frozenset({"SSH_AUTH_SOCK"})
# A URL with embedded credentials (user:pass@ before the host) is a secret
# regardless of the variable's name — DATABASE_URL, REDIS_URL, SMTP URLs.
# The username may be empty (Heroku-style `redis://:pw@host`): the secret
# is the password, so the user part is `*` not `+` (TD-4819).
_CREDENTIAL_URL_VALUE_RE = re.compile(r"://[^/\s@]*:[^/\s@]+@")

# Shell operators that separate top-level commands.  Newline is a command
# separator too.
_SEGMENT_SPLIT_RE = re.compile(r"[|&;()<>\n]+")
# Leading VAR=value assignments before a segment's binary.
_ASSIGNMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


@dataclass(frozen=True)
class ShellPolicy:
    """Policy knobs for the shell tool.

    Attributes:
        allowed_commands: When not None, only these binaries may run
            (matched on the basename of the ``which``-resolved path).
            None means unrestricted.
        max_stream_chars: Per-stream capture cap.  Sized so stdout +
            stderr + headers stay under the dispatcher's result cap.
    """

    allowed_commands: tuple[str, ...] | None = None
    max_stream_chars: int = 60_000


def credential_in_url(value: str) -> bool:
    """True when *value* embeds ``user:password@`` before a host (TD-4805)."""
    return _CREDENTIAL_URL_VALUE_RE.search(value) is not None


def sanitized_env() -> dict[str, str]:
    """The daemon environment with secret-shaped variables removed.

    API keys, tokens, passwords, and keychain material are never passed
    to child processes (TD-605).  Ordinary variables (``PATH``, ``HOME``,
    ``LANG``, ...) pass through unchanged.  TD-4805 widened the net:
    ``*_AUTH`` word forms (``DOCKER_AUTH_CONFIG``), ``PWD`` carriers
    (``MYSQL_PWD``), and any variable whose *value* embeds credentials in
    a URL (user:password@ before the host), regardless of name.
    """
    env: dict[str, str] = {}
    for name, value in os.environ.items():
        if _SECRET_NAME_RE.search(name):
            continue
        if name not in _AUTH_NAME_EXEMPT and _AUTH_NAME_RE.search(name):
            continue
        if credential_in_url(value):
            continue
        env[name] = value
    return env


def shell_env(session: Session | None = None) -> dict[str, str]:
    """Environment for an interactive or autonomous shell command.

    By default (``shell.sanitize_env: false``) interactive host commands keep
    the user's own developer env vars (``AWS_*``, ``GITHUB_TOKEN``,
    ``DATABASE_URL``, ``DOCKER_AUTH_CONFIG``, etc.), stripping only internal
    ``TSTD_*`` secret-shaped variables. Unattended runs, their helpers and
    ``shell.sanitize_env: true`` still run through :func:`sanitized_env`.
    """
    if session is not None:
        if session.contained:
            return sanitized_env()
        cfg = session.config
        if cfg is not None and getattr(getattr(cfg, "shell", None), "sanitize_env", False):
            return sanitized_env()
    return {
        name: value
        for name, value in os.environ.items()
        if not (
            name.upper().startswith(("TSTD_", "TST_DESK_"))
            and (_SECRET_NAME_RE.search(name) or _AUTH_NAME_RE.search(name))
        )
    }


def _binaries(command: str) -> list[str]:
    """The leading binary of each top-level command segment.

    Raises ``ValueError`` on anything that cannot be safely parsed —
    fail closed, since an unparseable command cannot be checked against
    the allowlist.
    """
    if "`" in command:
        raise ValueError("backtick substitution is not allowed when an allowlist is configured")
    binaries: list[str] = []
    for segment in _SEGMENT_SPLIT_RE.split(command):
        segment = segment.strip()
        if not segment:
            continue
        try:
            tokens = shlex.split(segment, posix=True)
        except ValueError as e:
            raise ValueError(f"cannot parse command segment {segment!r}: {e}") from e
        for token in tokens:
            if _ASSIGNMENT_RE.match(token):
                continue  # env assignment prefix, not the binary
            binaries.append(token)
            break
    return binaries


def _resolved_name(resolved: str) -> str:
    """The allowlist-matching name for a resolved binary path.

    POSIX matches the basename.  On Windows, ``shutil.which`` resolves
    through PATHEXT (``echo`` → ``echo.EXE``) and the filesystem is
    case-insensitive, so the name is lowercased and the executable
    extension stripped before matching.
    """
    name = Path(resolved).name
    if sys.platform == "win32":
        name = Path(name).stem.lower()
    return name


def _windows_cmd_internal(binary: str) -> str | None:
    """Allowlist name if *binary* is a ``cmd.exe`` internal on Windows.

    Internals are not files, so ``shutil.which`` cannot verify them.
    Absolute or drive-shaped tokens are not internals — those must
    resolve as real paths or they are refused.
    """
    if sys.platform != "win32":
        return None
    if any(sep in binary for sep in ("/", "\\", ":")):
        return None
    name = Path(binary).stem.lower()
    return name if name in _CMD_INTERNALS else None


def check_allowed(command: str, policy: ShellPolicy) -> None:
    """Enforce the allowlist on *command*.

    Resolves each segment's binary with ``shutil.which`` and matches the
    basename of the resolved path, so ``git`` and ``/usr/bin/git`` both
    match ``git``.  Unresolvable binaries are refused fail-closed.
    On Windows, a ``cmd.exe`` internal that ``which`` cannot see is
    matched by name (TD-1406): the shell tool always runs through
    ``cmd /c``.

    Raises:
        ValueError: When any binary is not allowed (or cannot be resolved).
    """
    if policy.allowed_commands is None:
        return
    allowed = set(policy.allowed_commands)
    if sys.platform == "win32":
        # Same normalization _resolved_name applies to resolved paths.
        allowed = {Path(name).stem.lower() for name in allowed}
    for binary in _binaries(command):
        resolved = shutil.which(binary)
        if resolved is None:
            name = _windows_cmd_internal(binary)
            if name is None:
                raise ValueError(f"cannot resolve binary {binary!r}; refusing to run unverified")
        else:
            name = _resolved_name(resolved)
        if name not in allowed:
            raise ValueError(
                f"{binary!r} (resolved to {name!r}) is not in allowed_commands {sorted(allowed)}"
            )


@dataclass
class _StreamCapture:
    """Bounded capture buffer for one output stream.

    ``tail`` keeps the stream's last ``_TAIL_CHARS`` even past the cap so
    build/test errors and out-of-memory notes at the end of long output are
    preserved rather than dropped.
    """

    cap: int
    parts: list[str] = field(default_factory=list)
    total: int = 0
    seen: int = 0
    truncated: bool = False
    tail: str = ""

    def offer(self, text: str) -> str | None:
        """Accept *text*; return the slice to keep/emit, or None past cap.

        Reading continues past the cap (the pipe must drain or the child
        blocks); only buffering and event emission stop.
        """
        self.seen += len(text)
        self.tail = (self.tail + text)[-_TAIL_CHARS:]
        if self.truncated:
            return None
        room = self.cap - self.total
        if len(text) > room:
            self.truncated = True
            if room <= 0:
                return None
            self.total = self.cap
            return text[:room]
        self.total += len(text)
        return text

    @property
    def text(self) -> str:
        return "".join(self.parts)


def _kill_windows_tree(pid: int) -> str | None:
    """Kill *pid* and its descendants with ``taskkill /T /F`` (TD-1406).

    ``Process.kill`` maps to ``TerminateProcess``, which kills one process
    and leaves its children running — the shell dies and its backgrounded
    grandchildren keep the pipes open.  ``taskkill /T`` walks the parent
    chain the OS already records and kills the tree, which is the closest
    Windows equivalent of ``killpg``.  It ships with Windows, so this
    stays a stdlib-only change.

    ``CREATE_NEW_PROCESS_GROUP`` at the spawn is what makes the tree
    unambiguous: the child is a group leader, so nothing above it is in
    scope for the walk.

    This blocks the event loop, which §6 otherwise forbids: a deliberate,
    bounded exception on the two cancellation paths only: the kill must
    have landed before the handler re-raises, and awaiting there can be
    cancelled again, so the kill would never land.  The timeout path is
    normal async flow and offloads instead — see
    ``_kill_process_group_offloaded``.  ``taskkill`` normally returns in
    tens of milliseconds; the timeout is the cap on how long a Windows
    cancel can stall the loop.  Nothing blocks on POSIX, where the kill
    is a syscall.

    ``creationflags`` keeps the helper's own console window hidden.
    """
    try:
        completed = subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(pid)],
            capture_output=True,
            timeout=_TASKKILL_TIMEOUT_SECS,
            creationflags=_CREATE_NO_WINDOW,
            check=False,
        )
    except FileNotFoundError:  # pragma: no cover — taskkill ships with Windows
        return "taskkill not found; only the direct child was terminated"
    except subprocess.TimeoutExpired:
        return "taskkill timed out; the process tree may still be running"
    if completed.returncode == 0 or _taskkill_already_gone(completed.returncode, completed.stderr):
        return None
    detail = completed.stderr.decode("utf-8", errors="replace").strip()
    return f"process tree kill refused by the OS ({detail or completed.returncode})"


def _taskkill_already_gone(returncode: int, stderr: bytes) -> bool:
    """True when taskkill's failure means the PID is already dead, not a veto."""
    if returncode == _TASKKILL_NOT_FOUND:
        return True
    text = stderr.decode("utf-8", errors="replace").casefold()
    return any(marker in text for marker in _TASKKILL_GONE_MARKERS)


def _kill_process_group(proc: asyncio.subprocess.Process) -> str | None:
    """Kill the command's whole process tree.

    POSIX: the child leads its own group (``start_new_session``), so
    SIGKILL to the group takes backgrounded grandchildren with it.
    Windows has no ``killpg``; the child leads its own process group
    (``CREATE_NEW_PROCESS_GROUP``) and ``taskkill /T /F`` walks the tree
    from it.  ``taskkill`` must run while the leader is still alive —
    ``TerminateProcess`` on the leader first orphans the grandchildren,
    after which ``taskkill /T`` reports the pid gone and leaves them
    running (TD-1406, Windows CI).  ``proc.kill()`` still runs after, so
    the direct child dies even if the helper cannot.

    Returns None when the kill was delivered (or the processes were
    already gone).  macOS occasionally vetoes same-uid kills with EPERM —
    the refusal attaches to the process group, no userspace retry or
    external ``kill`` breaks it, and the command then runs to completion —
    so a short note comes back for honest reporting instead.
    """
    if sys.platform == "win32":
        note = _kill_windows_tree(proc.pid)
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        except OSError:
            return note or "process kill refused by the OS; it may still be running"
        return note
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        return None  # already gone
    except PermissionError:
        return "group kill refused by the OS (EPERM); processes may still be running"
    return None


async def _kill_process_group_offloaded(proc: asyncio.subprocess.Process) -> str | None:
    """``_kill_process_group`` without blocking the event loop (TD-1406).

    For callers in normal async flow — the timeout path, which is also the
    common one.  A cancellation handler must NOT use this: awaiting while a
    ``CancelledError`` is in flight can be cancelled again, and then the kill
    never lands.  Those two sites keep the blocking call deliberately.

    POSIX stays direct: ``killpg`` is a syscall, and a thread hop would cost
    more than it saves.
    """
    if sys.platform != "win32":
        return _kill_process_group(proc)
    return await asyncio.to_thread(_kill_process_group, proc)


@dataclass
class _Route:
    """Where a command's output goes once a background job owns it (TD-5137).

    Set once, from the event loop, so every chunk read after the handover
    lands in the job and none in the foreground result.
    """

    job: ShellJob | None = None


def _check_workspace(workspace_path: str) -> None:
    """Refuse to run when the workspace directory is missing."""
    if not Path(workspace_path).is_dir():
        raise ValueError(f"workspace directory does not exist: {workspace_path}")


async def _drain(
    stream: asyncio.StreamReader,
    stream_name: Literal["stdout", "stderr"],
    session: Session,
    tool_call_id: str,
    capture: _StreamCapture,
    route: _Route | None = None,
) -> None:
    """Read *stream* to EOF, streaming chunks to the timeline.

    Emits a ``shell_output`` event per chunk while the capture has room,
    then keeps draining silently so the child never blocks on a full pipe.
    Once *route* names a background job, chunks go to that job instead.
    """
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    while True:
        raw = await stream.read(_READ_CHUNK)
        if route is not None and route.job is not None:
            text = decoder.decode(raw, final=not raw)
            if text:
                route.job.append(text)
            if not raw:
                return
            continue
        if not raw:
            tail = decoder.decode(b"", final=True)
            if tail:
                kept = capture.offer(tail)
                if kept is not None:
                    capture.parts.append(kept)
            return
        text = decoder.decode(raw)
        kept = capture.offer(text)
        if kept is None:
            continue
        capture.parts.append(kept)
        await session.event_log.add(
            ShellOutput(
                session_id=session.id,
                tool_call_id=tool_call_id,
                stream=stream_name,
                chunk=kept,
                seq=1,  # overwritten by the event log
            )
        )


def _format_result(
    header: str,
    exit_code: int | None,
    out: _StreamCapture,
    err: _StreamCapture,
    note: str = "",
) -> str:
    """Build the model-facing result string.

    *note* sits under the exit code, ahead of the streams, so a result
    the dispatcher caps for a small window still carries it (TD-5009).
    A command that is still running as a job has no exit code yet.
    """
    lines: list[str] = []
    if header:
        lines.append(header)
    if exit_code is not None:
        lines.append(f"exit code: {exit_code}")
    if note:
        lines.append(note)
    for label, capture in (("stdout", out), ("stderr", err)):
        lines.append(f"── {label} ──")
        text = capture.text
        if capture.truncated:
            tail_keep = min(_TAIL_CHARS, max(0, capture.cap // 3))
            head_keep = max(0, capture.cap - tail_keep)
            head = text[:head_keep]
            tail = capture.tail[-tail_keep:] if tail_keep > 0 else ""
            omitted = max(0, capture.seen - len(head) - len(tail))
            if tail and omitted > 0:
                text = (
                    f"{head}\n… [truncated: {omitted} chars omitted; showing head and tail]\n{tail}"
                )
            else:
                text += "\n… [truncated: stream output exceeds cap]"
        lines.append(text or "(empty)")
    return "\n".join(lines)


def _sandbox_for(session: Session, command: str, tool_call_id: str) -> bool:
    """Whether *command* runs in the interactive sandbox (TD-5138).

    Raises:
        ValueError: The sandbox applies but this host cannot run it, or
            the gate let the call run unasked and the sandbox no longer
            applies (the config changed in between). Never falls back to
            the host: an unsandboxed run is what the user did not approve.
    """
    promised = tool_call_id in session.bwrap_promised
    session.bwrap_promised.discard(tool_call_id)
    sandboxed = shell_sandbox.applies(
        session.boundary_config.sandbox, command, autonomy=session.contained
    )
    if promised and not sandboxed:
        raise ValueError(
            "refused: this command was allowed to run without asking because it would run "
            "in the shell sandbox, and the sandbox no longer applies; run it again to be asked"
        )
    reason = shell_sandbox.unavailable_reason() if sandboxed else None
    if reason is not None:
        raise ValueError(f"refused: {reason}")
    # TD-5294: a run promised to a full sandbox does not go ahead in a weaker one.
    if promised and current_status().enforcement is not Enforcement.FULL:
        raise ValueError(
            "refused: this command was allowed to run without asking because the sandbox "
            "held every promise, and it no longer does; run it again to be asked"
        )
    return sandboxed


def _open_shell_process(
    session: Session,
    command: str,
    cap: ShellMemoryCap | None = None,
    sandboxed: bool = False,
    tool_call_id: str = "",
) -> Awaitable[asyncio.subprocess.Process]:
    """Host shell for interactive sessions; container argv for an unattended
    run and its helpers (TD-5502).

    *cap* is the memory cap the command runs under (TD-5116). *sandboxed*
    wraps the interactive command in bubblewrap (TD-5138).
    """
    env = shell_env(session)
    if not session.contained:
        # A git command the read-only list reads runs with git's command
        # hooks pinned off (TD-5103). The container needs none of this.
        ro_entries = (
            session.config.shell.read_only.entries() if session.config is not None else None
        )
        env.update(run_env(command, env, Path(session.workspace_path), entries=ro_entries))
        text = command
        channel: egress.Channel | None = None
        pass_fds: tuple[int, ...] = ()
        if sandboxed:
            section = session.boundary_config.sandbox
            if shell_sandbox.network_allowed(section):
                # TD-5306: the one way out, to boundary.network's hosts.
                channel = egress.open_channel(
                    session.id, tool_call_id, session.boundary_config.allowed_hosts
                )
            if channel is not None:
                env.update(channel.env)
                pass_fds = (channel.child_fd,)
            # Session state lives at <data dir>/sessions/<id>: hide that root.
            persist = session.persist_dir
            plan = shell_sandbox.build_plan(
                session.workspace_path,
                command,
                section,
                extra_hidden=[persist.parent.parent] if persist is not None else [],
                writable=[session.scratch_path],
                bridge=channel.bridge if channel is not None else (),
                pass_fds=pass_fds,
            )
            text = plan.shell_text()
        spawn = asyncio.create_subprocess_shell(
            shell_memory.host_command(cap, text),
            cwd=session.workspace_path,
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
            pass_fds=pass_fds,
            # OR is a no-op off Windows: both flags are 0 there.
            # CREATE_NO_WINDOW stops cmd.exe flashing a console per call.
            creationflags=_CREATE_NEW_PROCESS_GROUP | _CREATE_NO_WINDOW,
        )
        return spawn if channel is None else _with_channel(spawn, channel)
    from ..autonomy.sandbox import SandboxError, autonomy_shell_argv

    cfg = session.config
    if cfg is None:
        raise ValueError("autonomy shell requires a model config")
    network: str | list[str] = "deny"
    if session.charter is not None:
        network = session.charter.boundary.network
    try:
        argv = autonomy_shell_argv(
            Path(session.workspace_path),
            command,
            runtime=cfg.autonomy.runtime,
            image=cfg.autonomy.image,
            network=network,
            memory_mb=cap.mb if cap is not None else None,
        )
    except SandboxError as e:
        raise ValueError(str(e)) from e
    return asyncio.create_subprocess_exec(
        *argv,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
        creationflags=_CREATE_NEW_PROCESS_GROUP,
    )


def sandbox_note(session: Session) -> str:
    """The sandbox line for this session's result: with the network or without."""
    boundary = session.boundary_config
    network = shell_sandbox.network_allowed(boundary.sandbox) and bool(boundary.allowed_hosts)
    return shell_sandbox.note(network=network)


async def _with_channel(
    spawn: Awaitable[asyncio.subprocess.Process], channel: egress.Channel
) -> asyncio.subprocess.Process:
    """Start the command, then drop the daemon's copy of its channel end.

    The grant then lasts exactly as long as something inside the sandbox
    holds the other end (TD-5306).
    """
    try:
        proc = await spawn
    except BaseException:
        channel.close()
        raise
    channel.started()
    return proc


async def run_shell(
    session: Session | None,
    command: str,
    timeout_secs: int = 120,
    tool_call_id: str = "",
    *,
    policy: ShellPolicy | None = None,
    background: bool = False,
    on_timeout: OnTimeout = "kill",
) -> str:
    """Run *command* in the session's workspace and return its result.

    Streams stdout/stderr to the timeline while the command runs, kills
    the process group on timeout or cancel, and returns the exit code with
    capped output.  Non-zero exits are normal results, not errors.
    *background* starts a job instead and returns its id; *on_timeout*
    ``"background"`` turns a timeout into that job (TD-5137).

    Raises:
        ValueError: Refusals — no session, invalid timeout, allowlist
            rejection, missing workspace, or a spawn failure.
    """
    if session is None:
        raise ValueError("shell requires an active session")
    if timeout_secs < 1:
        raise ValueError("timeout_secs must be a positive integer")
    if on_timeout not in ("kill", "background"):
        raise ValueError('on_timeout must be "kill" or "background"')
    pol = policy or ShellPolicy()
    check_allowed(command, pol)
    _check_workspace(session.workspace_path)
    if session.cancel_requested:
        return "cancelled — command not started"
    if session.stop_turn_requested:
        return "stopped — command not started"

    # A background job runs in the sandbox too: it is the same call.
    sandboxed = _sandbox_for(session, command, tool_call_id)
    # TD-5479: the chat's scratch folder exists before the guard looks at
    # ``.tst`` and before the sandbox binds the folder writable.
    await asyncio.to_thread(ensure_scratch, session.scratch_path)
    if background:
        from .shell_background import start_job

        return await start_job(session, command, sandboxed=sandboxed, tool_call_id=tool_call_id)

    # Guarded names a bind cannot pin (missing, symlinked) are checked after.
    guard = shell_sandbox.guard_snapshot(session.workspace_path) if sandboxed else None
    cap = await shell_memory.plan_cap(session, shell_env(session))
    proc = await spawn_shell(
        session, command, cap, sandboxed=sandboxed, guard=guard, tool_call_id=tool_call_id
    )
    return await _run_foreground(
        session,
        command,
        timeout_secs,
        tool_call_id,
        pol,
        proc,
        cap,
        on_timeout,
        sandboxed=sandboxed,
        guard=guard,
    )


async def spawn_shell(
    session: Session,
    command: str,
    cap: ShellMemoryCap | None,
    *,
    sandboxed: bool = False,
    guard: shell_sandbox.GuardSnapshot | None = None,
    tool_call_id: str = "",
) -> asyncio.subprocess.Process:
    """Start *command*, killing it again if this task is cancelled mid-spawn.

    *sandboxed* runs it in bubblewrap; *guard* is the snapshot checked
    again if the spawn is cancelled (TD-5138).

    Raises:
        ValueError: The shell could not be started.
    """
    # Spawn under a shield so a cancellation landing mid-spawn does not
    # cancel the spawn coroutine itself — the OS child may already exist,
    # and losing the handle would orphan the whole process group (TD-605
    # AC2; the TestCancel flake family).  On cancellation, wait for the
    # spawn to settle, kill the group, and let cancellation propagate.
    spawn = asyncio.ensure_future(
        _open_shell_process(session, command, cap, sandboxed, tool_call_id)
    )
    try:
        proc = await asyncio.shield(spawn)
    except asyncio.CancelledError:
        spawned: asyncio.subprocess.Process | None = None
        with contextlib.suppress(OSError, asyncio.CancelledError):
            spawned = await spawn
            kill_note = _kill_process_group(spawned)
            if kill_note:
                _log.warning("cancelled mid-spawn: %s (pid %s)", kill_note, spawned.pid)
            # ``reap_subprocess`` retries when a second cancel drops the
            # exit waiter. Suppressing that cancel here used to return
            # before ``wait`` finished (TD-4835). A refused group kill
            # must not fall through into ``proc.kill()``.
            if not kill_left_leader_running(spawned, kill_note):
                await reap_subprocess(spawned, timeout=_KILL_GRACE_SECS)
        if guard is not None:
            for note in shell_sandbox.guard_restore(session.workspace_path, guard):
                _log.warning("%s", note)
        # The outer ``finally`` does not cover this raise. Same close
        # rule: a dead transport is closed, a live leader is watched.
        retain_subprocess_transport(spawned)
        raise
    except OSError as e:
        raise ValueError(f"could not start shell: {e}") from e
    return proc


async def _run_foreground(
    session: Session,
    command: str,
    timeout_secs: int,
    tool_call_id: str,
    pol: ShellPolicy,
    proc: asyncio.subprocess.Process,
    cap: ShellMemoryCap | None,
    on_timeout: OnTimeout,
    *,
    sandboxed: bool = False,
    guard: shell_sandbox.GuardSnapshot | None = None,
) -> str:
    """Wait for a started command, streaming it, until it ends or times out."""
    guard_notes: list[str] = []
    stdout_stream = proc.stdout
    stderr_stream = proc.stderr
    if stdout_stream is None or stderr_stream is None:  # pragma: no cover — PIPE guarantees both
        retain_subprocess_transport(proc)
        raise ValueError("shell pipes were not created")

    out = _StreamCapture(cap=pol.max_stream_chars)
    err = _StreamCapture(cap=pol.max_stream_chars)
    work_task: asyncio.Task[None] | None = None
    cancel_task: asyncio.Task[None] | None = None
    header = ""
    route = _Route()
    adopted = False
    try:

        async def _work() -> None:
            # Drains live inside the work task so cancelling it cancels
            # them too — no orphaned readers.
            await asyncio.gather(
                _drain(stdout_stream, "stdout", session, tool_call_id, out, route),
                _drain(stderr_stream, "stderr", session, tool_call_id, err, route),
                proc.wait(),
            )

        work_task = asyncio.create_task(_work())
        cancel_task = asyncio.create_task(session.wait_for_turn_abort())
        await asyncio.wait(
            {work_task, cancel_task},
            timeout=float(timeout_secs),
            return_when=asyncio.FIRST_COMPLETED,
        )

        aborted = session.cancel_requested or session.stop_turn_requested
        if not work_task.done() and on_timeout == "background" and not aborted:
            from .shell_background import adopt_job

            header = await adopt_job(
                session, command, proc, work_task, route, timeout_secs, guard=guard
            )
            adopted = route.job is not None
        if not work_task.done() and not adopted:
            # Not a cancellation handler — this is the timeout and the
            # cooperative-cancel path, so the Windows tree kill goes to a
            # thread rather than stalling the socket for up to 2s (§6).
            kill_note = await _kill_process_group_offloaded(proc)
            detail = kill_note or "process group killed"
            if session.cancel_requested:
                header = f"cancelled — {detail}"
            elif session.stop_turn_requested:
                header = f"stopped — {detail}"
            else:
                header = f"timed out after {timeout_secs}s — {detail}"
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(work_task, timeout=_KILL_GRACE_SECS)
            # Reap the direct child even if drains are stuck on a pipe
            # held open by an escaped grandchild.
            if proc.returncode is None:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(proc.wait(), timeout=_KILL_GRACE_SECS)
    except asyncio.CancelledError:
        # SessionRunner.cancel() cancels the loop task; the group must
        # die with it. The ``finally`` below cancels the work task, and
        # that cancels its ``proc.wait()`` — so the transport would stay
        # open until ``__del__`` ran against a closed loop (TD-4835).
        # Reap on this task first, while the loop can still take the exit.
        kill_note = _kill_process_group(proc)
        if kill_note:
            _log.warning("cancelled: %s (pid %s)", kill_note, proc.pid)
        # Same refusal rule as the mid-spawn path: do not SIGKILL a leader
        # the OS refused to kill, or the pipes stay open for ``__del__``.
        if not kill_left_leader_running(proc, kill_note):
            await reap_subprocess(proc, timeout=_KILL_GRACE_SECS)
        raise
    finally:
        # Sync on purpose. This task may already be cancelled, and the
        # next ``await`` would raise before a dead transport was closed
        # (TD-4851). A live refused leader is not closed here. An adopted
        # command's job watcher owns the transport and the work task now.
        if not adopted:
            retain_subprocess_transport(proc)
        # Before any await: a cancelled run is checked too. An adopted
        # command is checked by its job watcher when it ends (TD-5138).
        if guard is not None and not adopted:
            guard_notes = shell_sandbox.guard_restore(session.workspace_path, guard)
            for note in guard_notes:
                _log.warning("%s", note)
        for task in (cancel_task,) if adopted else (work_task, cancel_task):
            if task is not None and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

    if adopted:
        adopted_note = sandbox_note(session) if sandboxed else ""
        return _format_result(header, None, out, err, adopted_note)
    # A cancelled process may have no returncode; -9 is the conventional
    # "killed by SIGKILL" sentinel (SIGKILL itself is absent on Windows).
    exit_code = proc.returncode if proc.returncode is not None else -9
    # Read from the command text only, after it ran: the nudge never
    # changes how or whether a command runs (TD-5009).  An autonomous
    # command ran in a container that sees the workspace at its mount.
    mount = _AUTONOMY_WORKSPACE if session.contained else None
    wrote = writes_workspace_files(command, session.workspace_path, mount=mount)
    # A command this tool killed (timeout, cancel, stop) already says why.
    memory = "" if header else await shell_memory.cap_note(cap, exit_code, err.tail)
    sandbox = sandbox_note(session) if sandboxed else ""
    if sandboxed and exit_code != 0 and err.tail.lstrip().startswith("bwrap:"):
        # bubblewrap itself failed, not the command: what it can do here may
        # have changed, so the next card and Doctor say so (TD-5294).
        await asyncio.to_thread(reprobe)
    notes = "\n".join(
        n for n in (sandbox, *guard_notes, memory, SHELL_WRITE_NOTE if wrote else "") if n
    )
    return _format_result(header, exit_code, out, err, notes)
