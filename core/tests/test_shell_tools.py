"""Tests for the shell tool (TD-605).

Covers the acceptance criteria:

1. Commands run with the workspace as working directory.
2. Configurable timeout; process group killed on timeout or cancel.
3. stdout and stderr streamed to the timeline as they arrive, not
   buffered to the end.
4. Output capped with truncation markers.
5. Exit code returned; non-zero is a normal result the model can reason
   about, not an error.
6. Environment sanitized: no API keys, no keychain material, no tokens
   passed to child processes — asserted by test.
7. ``allowed_commands`` allowlist enforced when configured, matching on
   the resolved binary.
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.test_dispatch import (
    attach_auto_approver,
    make_config,
    start_loop,
    wait_for_turn,
)
from tstd.autonomy import AmbiguousClassifier, Boundary, DecisionClassifier
from tstd.mock import MockProvider, Script
from tstd.protocol import ShellOutput
from tstd.protocol import ToolCall as ToolCallEvent
from tstd.protocol import ToolResult as ToolResultEvent
from tstd.router import TierRouter
from tstd.session import Session
from tstd.tools import (
    ShellPolicy,
    ToolDispatcher,
    create_registry,
    register_builtin_handlers,
    run_shell,
)
from tstd.tools.boundary import PathGuard
from tstd.tools.shell import check_allowed, sanitized_env

# A command that names its own process group, then parks an escapee in it:
# the shell (the group leader) writes its pid — the test's spawn-ack and
# probe handle — then backgrounds a subshell that writes a marker only if
# it is still alive when the test *releases* it.  The writer is gated on
# ``release.txt``, not on ``sleep N`` (TD-1409): a delayed kill cannot
# lose a race against a wall clock, because the grandchild never writes
# unless the test says so — and the test never says so until the group
# is gone (or the kill was refused).
_ESCAPE_PROBE_CMD = (
    "echo $$ > pgid.txt; "
    "{ while [ ! -f release.txt ]; do sleep 0.05; done; touch kicked.txt; } & "
    "wait"
)

# cmd.exe is the CREATE_NEW_PROCESS_GROUP leader (create_subprocess_shell).
# This script is that cmd's powershell child. It records its own pid plus
# a parked grandchild, then waits on the grandchild. The grandchild writes
# kicked.txt only after release.txt exists — same release gate as POSIX
# (TD-1409). Checking both pids is the Windows stand-in for killpg(0).
# Do not look up the cmd parent via CIM: that WMI round-trip is slow and
# flaky on hosted runners, and taskkill /T from the cmd pid already walks
# this powershell and the Start-Process child.
_WINDOWS_ESCAPE_PROBE_PS1 = """
$child = Start-Process -PassThru -WindowStyle Hidden -FilePath powershell -ArgumentList @(
    '-NoProfile', '-File', 'escape_grandchild.ps1'
)
Set-Content -Path pgid.txt -Value "$PID`n$($child.Id)"
Wait-Process -Id $child.Id
"""

_WINDOWS_GRANDCHILD_PS1 = """
while (-not (Test-Path release.txt)) { Start-Sleep -Milliseconds 50 }
Set-Content kicked.txt x
"""


def _escape_probe(tmp_path: Path) -> str:
    """Platform escape probe. Workspace is *tmp_path* (the shell cwd)."""
    if sys.platform != "win32":
        return _ESCAPE_PROBE_CMD
    (tmp_path / "escape_probe.ps1").write_text(_WINDOWS_ESCAPE_PROBE_PS1, encoding="utf-8")
    (tmp_path / "escape_grandchild.ps1").write_text(_WINDOWS_GRANDCHILD_PS1, encoding="utf-8")
    return "powershell -NoProfile -File escape_probe.ps1"


# macOS intermittently vetoes same-uid process-group kills with EPERM:
# the refusal attaches to the group and no userspace retry or external
# kill breaks it, so the command survives the whole test.  The product
# reports the refusal (result header or log) instead of claiming the
# kill; only then are group-death assertions vacuous.
_KILL_REFUSED = "kill refused"

# Kill-refusal tests patch ``os.killpg``, which does not exist as a
# Windows tree-kill seam. Those stay POSIX-only. Live group-kill tests
# use ``_escape_probe`` and run on Windows (TD-1406).
requires_posix_killpg = pytest.mark.skipif(
    sys.platform == "win32",
    reason="TD-1406: kill-refusal tests patch os.killpg; Windows uses taskkill",
)


def _leader_state(pid: int) -> str:
    """Process state. ``Z`` is a zombie, which ``os.kill(pid, 0)`` still accepts."""
    try:
        out = subprocess.check_output(
            ["ps", "-o", "state=", "-p", str(pid)],
            text=True,
        )
    except (subprocess.CalledProcessError, FileNotFoundError):
        return ""
    return out.strip()


async def _join_transport_closers() -> None:
    """Cancel the shell's exit-close watcher the way loop shutdown does.

    Unraisable collection runs before the asyncio fixture tears the loop
    down, so a transport still open here is the leak TD-4851 closes.
    """
    closers = [task for task in asyncio.all_tasks() if task.get_name() == "shell-transport-close"]
    for task in closers:
        if not task.done():
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    gc.collect()


def _stop_probe(tmp_path: Path) -> None:
    """SIGKILL a probe group the refusal tests deliberately left alive."""
    path = tmp_path / "pgid.txt"
    if not path.is_file():
        return
    text = path.read_text(encoding="utf-8").strip().split()
    if not text:
        return
    with contextlib.suppress(ProcessLookupError, PermissionError, ValueError):
        os.killpg(int(text[0]), signal.SIGKILL)


async def _wait_for_file(path: Path, seconds: float | None = None) -> None:
    """Poll for *path* to appear — the condition a fixed sleep approximates.

    Failing to appear within *seconds* means the command never started:
    a product failure worth failing the test for, not a flake to absorb.
    Windows probes spawn a nested powershell; hosted runners need more
    than the POSIX 5s for that to write pgid.txt (TD-1406).
    """
    if seconds is None:
        seconds = 15.0 if sys.platform == "win32" else 5.0
    deadline = asyncio.get_running_loop().time() + seconds
    while not await asyncio.to_thread(path.exists):
        if asyncio.get_running_loop().time() > deadline:
            pytest.fail(f"{path.name} never appeared — the command did not start")
        await asyncio.sleep(0.02)


async def _assert_group_gone(tmp_path: Path, seconds: float | None = None) -> None:
    """Assert the killed process group is gone (TD-1407).

    The condition the old kicked.txt + ``sleep 2`` marker approximated: a
    surviving group IS the escaped grandchild this battery exists to
    catch, so the probe cannot become a test that cannot fail.  Only ever
    called after the product reported the kill delivered — a veto round
    (refusal reported) returns before probing, because the vetoed group
    outlives the test.

    A kill landing before the leader's first write leaves no pgid file;
    nothing was ever forked, so nothing could escape — the assertion is
    vacuous and passes by waiting the file out.
    """
    if seconds is None:
        seconds = 15.0 if sys.platform == "win32" else 5.0
    pgid_file = tmp_path / "pgid.txt"
    deadline = asyncio.get_running_loop().time() + seconds
    while not await asyncio.to_thread(pgid_file.exists):
        if asyncio.get_running_loop().time() > deadline:
            return
        await asyncio.sleep(0.02)
    raw = await asyncio.to_thread(pgid_file.read_text)
    pids = [int(token) for token in raw.split() if token.strip()]
    deadline = asyncio.get_running_loop().time() + seconds
    while True:
        survivors = [pid for pid in pids if _pid_alive(pid)]
        if not survivors:
            return
        if asyncio.get_running_loop().time() > deadline:
            pytest.fail(
                f"process group {pids} survived the reported kill — still alive: {survivors}"
            )
        await asyncio.sleep(0.02)


def _pid_alive(pid: int) -> bool:
    """True when *pid* (POSIX pgid / Windows PID) still exists."""
    if sys.platform == "win32":
        return _windows_pid_alive(pid)
    try:
        os.killpg(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        # Probing is still kill(2): a vetoed group reads alive.  We
        # only probe on a reported-delivered kill, so this is out of
        # model — treat it as alive and let the deadline decide.
        return True
    return True


def _windows_pid_alive(pid: int) -> bool:
    """OpenProcess + STILL_ACTIVE. Import-safe off Windows."""
    import ctypes

    process_query_limited = 0x1000
    still_active = 259
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.OpenProcess(process_query_limited, False, pid)
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return int(code.value) == still_active
    finally:
        kernel32.CloseHandle(handle)


def _python(code: str) -> str:
    """A shell command running *code* under this interpreter, cross-platform.

    *code* must use single quotes only: the command line is wrapped in
    double quotes, which both cmd.exe and POSIX sh accept.
    """
    return f'"{sys.executable}" -c "{code}"'


async def _stub_worker(prompt: str) -> str:
    return "B"


def make_session(workspace: Path) -> Session:
    return Session(str(workspace))


class _Pipe:
    def __init__(self) -> None:
        self._done = asyncio.Event()

    def release(self) -> None:
        self._done.set()

    async def read(self, _n: int) -> bytes:
        await self._done.wait()
        return b""


class _ReapProc:
    """Stand-in child. ``wait`` records which task reaped it."""

    def __init__(self) -> None:
        self.pid = 1
        self.returncode: int | None = None
        self.stdout = _Pipe()
        self.stderr = _Pipe()
        self.stdin = None
        self.completed_by: list[asyncio.Task[object]] = []
        self._waiters: list[asyncio.Future[int]] = []

    def release(self) -> None:
        self.returncode = -9
        self.stdout.release()
        self.stderr.release()
        for fut in self._waiters:
            if not fut.done():
                fut.set_result(-9)

    def kill(self) -> None:
        self.release()

    async def wait(self) -> int:
        caller = asyncio.current_task()
        if self.returncode is not None:
            if caller is not None:
                self.completed_by.append(caller)
            return self.returncode
        fut: asyncio.Future[int] = asyncio.get_running_loop().create_future()
        self._waiters.append(fut)
        rc = await fut
        if caller is not None:
            self.completed_by.append(caller)
        return rc


def make_shell_dispatcher(
    workspace: Path, allowed_commands: tuple[str, ...] | None = None
) -> ToolDispatcher:
    """A dispatcher with classifier + path guard + builtin handlers."""
    boundary = Boundary(workspace_root=workspace)
    dispatcher = attach_auto_approver(  # TD-802: mechanics tests auto-approve
        ToolDispatcher(
            create_registry(),
            classifier=AmbiguousClassifier(
                static=DecisionClassifier(boundary),
                call_worker=_stub_worker,
            ),
            path_guard=PathGuard(boundary),
        )
    )
    register_builtin_handlers(dispatcher, allowed_commands=allowed_commands)
    return dispatcher


# ── AC1: workspace as working directory ────────────────────────────────


class TestWorkspaceCwd:
    async def test_pwd_is_the_workspace(self, tmp_path: Path) -> None:
        session = make_session(tmp_path)
        dispatcher = make_shell_dispatcher(tmp_path)
        result = await dispatcher.dispatch(
            "c1",
            "shell",
            {"command": _python("import os; print(os.path.realpath(os.getcwd()))")},
            session,
        )
        assert result.status == "success"
        # Normalize both sides: on Windows the child's getcwd may differ
        # from pytest's tmp_path string in case or 8.3 form.  (tmp_path
        # is already symlink-resolved; normcase is a pure string op.)
        expected = os.path.normcase(str(tmp_path))
        assert expected in os.path.normcase(result.output)

    async def test_relative_paths_resolve_in_workspace(self, tmp_path: Path) -> None:
        (tmp_path / "marker.txt").write_text("found it\n")
        session = make_session(tmp_path)
        dispatcher = make_shell_dispatcher(tmp_path)
        result = await dispatcher.dispatch("c1", "shell", {"command": "cat marker.txt"}, session)
        assert result.status == "success"
        assert "found it" in result.output


# ── AC2: timeout + process-group kill ───────────────────────────────────


class TestTimeoutAndGroupKill:
    async def test_timeout_kills_process_group(self, tmp_path: Path) -> None:
        session = make_session(tmp_path)
        dispatcher = make_shell_dispatcher(tmp_path)
        start = asyncio.get_running_loop().time()
        result = await dispatcher.dispatch(
            "c1",
            "shell",
            {"command": _escape_probe(tmp_path), "timeout_secs": 1, "on_timeout": "kill"},
            session,
        )
        elapsed = asyncio.get_running_loop().time() - start
        assert result.status == "success"
        if _KILL_REFUSED in result.output:
            # The OS vetoed the kill; the refusal is reported and the
            # command ran out — timing and group assertions are vacuous.
            return
        assert "timed out after 1s — process group killed" in result.output
        # The timeout fired long before the command's natural 30s end; a
        # generous bound, because the loop's own stalls count toward it.
        assert elapsed < 25
        # The kill was reported delivered: the whole group — the parked
        # subshell included — must be gone (TD-1407).
        await _assert_group_gone(tmp_path)

    @pytest.mark.parametrize("bad_timeout", [0, -5])
    async def test_nonpositive_timeout_refused(self, tmp_path: Path, bad_timeout: int) -> None:
        session = make_session(tmp_path)
        dispatcher = make_shell_dispatcher(tmp_path)
        result = await dispatcher.dispatch(
            "c1", "shell", {"command": "echo hi", "timeout_secs": bad_timeout}, session
        )
        assert result.status == "error"
        assert "positive integer" in result.output

    async def test_missing_workspace_refused(self, tmp_path: Path) -> None:
        session = Session(str(tmp_path / "no-such-dir"))
        dispatcher = make_shell_dispatcher(tmp_path)
        result = await dispatcher.dispatch("c1", "shell", {"command": "echo hi"}, session)
        assert result.status == "error"
        assert "does not exist" in result.output


class TestCancel:
    async def test_cancel_kills_process_group(self, tmp_path: Path) -> None:
        session = make_session(tmp_path)
        dispatcher = make_shell_dispatcher(tmp_path)
        task = asyncio.create_task(
            dispatcher.dispatch("c1", "shell", {"command": _escape_probe(tmp_path)}, session)
        )
        # Cancel only once the group provably exists — its leader wrote
        # its pgid — so this always exercises the mid-run cancel path.
        await _wait_for_file(tmp_path / "pgid.txt")
        await session.cancel()
        result = await task
        assert result.status == "success"
        if _KILL_REFUSED in result.output:
            # The OS vetoed the kill; the refusal is reported and the
            # command ran out — the group assertion is vacuous.
            return
        assert "cancelled — process group killed" in result.output
        await _assert_group_gone(tmp_path)

    async def test_stop_kills_process_group(self, tmp_path: Path) -> None:
        session = make_session(tmp_path)
        await session.set_state("running")
        await session.add_user_message("go")
        dispatcher = make_shell_dispatcher(tmp_path)
        task = asyncio.create_task(
            dispatcher.dispatch("c1", "shell", {"command": _escape_probe(tmp_path)}, session)
        )
        await _wait_for_file(tmp_path / "pgid.txt")
        await session.stop_turn()
        result = await task
        assert result.status == "success"
        if _KILL_REFUSED in result.output:
            return
        assert "stopped — process group killed" in result.output
        assert session.state == "running"
        assert session.cancel_requested is False
        await _assert_group_gone(tmp_path)

    async def test_cancel_before_start_does_not_run(self, tmp_path: Path) -> None:
        session = make_session(tmp_path)
        dispatcher = make_shell_dispatcher(tmp_path)
        await session.cancel()
        result = await dispatcher.dispatch("c1", "shell", {"command": "echo hi"}, session)
        assert result.status == "success"
        assert result.output == "cancelled — command not started"

    async def test_cancelled_error_path_kills_group(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        # SessionRunner.cancel() cancels the loop task outright; the
        # handler's CancelledError path must kill the group before the
        # cancellation propagates.
        session = make_session(tmp_path)
        dispatcher = make_shell_dispatcher(tmp_path)
        task = asyncio.create_task(
            dispatcher.dispatch("c1", "shell", {"command": _escape_probe(tmp_path)}, session)
        )
        # Cancel only once the group provably exists — never mid-spawn,
        # which is the next test's window.
        await _wait_for_file(tmp_path / "pgid.txt")
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        if any(_KILL_REFUSED in r.getMessage() for r in caplog.records):
            return  # the OS vetoed the kill; the command ran out
        await _assert_group_gone(tmp_path)

    async def test_task_cancel_reaps_on_the_shell_task(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The CancelledError path must ``wait`` itself.

        Killing the group and then cancelling the work task cancels that
        task's ``proc.wait()``. The transport stays open until ``__del__``
        if this task never waits (TD-4835).
        """
        proc = _ReapProc()
        spawned = asyncio.Event()

        async def fake_shell(*_args: object, **_kwargs: object) -> _ReapProc:
            spawned.set()
            return proc

        def fake_kill(target: _ReapProc) -> None:
            target.release()
            return None

        monkeypatch.setattr(asyncio, "create_subprocess_shell", fake_shell)
        monkeypatch.setattr("tstd.tools.shell._kill_process_group", fake_kill)
        session = make_session(tmp_path)
        task = asyncio.create_task(run_shell(session, "sleep 30", timeout_secs=30))
        await spawned.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert task in proc.completed_by

    async def test_escape_writer_does_not_fire_on_a_clock(self, tmp_path: Path) -> None:
        """TD-1409: a ``sleep 2; touch kicked`` writer would produce the
        marker during a 3s delayed kill.  The release-gated writer must
        not — this is the reproduction the old arithmetic lost to."""
        session = make_session(tmp_path)
        dispatcher = make_shell_dispatcher(tmp_path)
        task = asyncio.create_task(
            dispatcher.dispatch("c1", "shell", {"command": _escape_probe(tmp_path)}, session)
        )
        await _wait_for_file(tmp_path / "pgid.txt")
        # The old race window, plus margin.  If the writer is still a
        # sleep, kicked.txt appears here and this assertion is the red.
        await asyncio.sleep(3.0)
        assert not (tmp_path / "kicked.txt").exists(), (
            "escapee wrote kicked.txt without release.txt — the writer "
            "is still a wall clock (TD-1409)"
        )
        await session.cancel()
        result = await task
        if _KILL_REFUSED in result.output:
            return
        await _assert_group_gone(tmp_path)
        # Releasing after the group is gone cannot raise the dead.
        (tmp_path / "release.txt").write_text("", encoding="utf-8")
        await asyncio.sleep(0.2)
        assert not (tmp_path / "kicked.txt").exists()

    async def test_cancel_during_spawn_kills_group(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        # A cancellation landing mid-spawn must still kill the group: the
        # spawn is shielded, the handler waits for it to settle, and the
        # child dies instead of escaping as an orphan (the flake family
        # above traced to this window).
        entered = asyncio.Event()
        real_spawn = asyncio.create_subprocess_shell

        async def _spy(*args: Any, **kwargs: Any) -> asyncio.subprocess.Process:
            entered.set()
            return await real_spawn(*args, **kwargs)

        monkeypatch.setattr(asyncio, "create_subprocess_shell", _spy)
        session = make_session(tmp_path)
        dispatcher = make_shell_dispatcher(tmp_path)
        task = asyncio.create_task(
            dispatcher.dispatch("c1", "shell", {"command": _escape_probe(tmp_path)}, session)
        )
        # Cancel only once the handler is provably inside the spawn.
        await entered.wait()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        if any(_KILL_REFUSED in r.getMessage() for r in caplog.records):
            return  # the OS vetoed the kill; the command ran out
        await _assert_group_gone(tmp_path)

    @requires_posix_killpg
    async def test_kill_refusal_reported_in_result(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # When the OS vetoes the group kill (EPERM), the result must say
        # so instead of claiming the group died.
        def _refusing_killpg(pgid: int, sig: int) -> None:
            raise PermissionError(1, "Operation not permitted")

        monkeypatch.setattr(os, "killpg", _refusing_killpg)
        session = make_session(tmp_path)
        dispatcher = make_shell_dispatcher(tmp_path)
        task = asyncio.create_task(
            dispatcher.dispatch("c1", "shell", {"command": _ESCAPE_PROBE_CMD}, session)
        )
        await _wait_for_file(tmp_path / "pgid.txt")
        try:
            await session.cancel()
            result = await task
            assert result.status == "success"
            assert _KILL_REFUSED in result.output
            assert "process group killed" not in result.output
            pid = int((tmp_path / "pgid.txt").read_text(encoding="utf-8").strip().split()[0])
            os.kill(pid, 0)
            state = _leader_state(pid)
            assert state and not state.startswith("Z")
        finally:
            monkeypatch.undo()
            _stop_probe(tmp_path)
            await _join_transport_closers()

    @requires_posix_killpg
    async def test_kill_refusal_on_task_cancel_logged(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        # The CancelledError path has no result to carry the refusal, so
        # it is logged instead.
        def _refusing_killpg(pgid: int, sig: int) -> None:
            raise PermissionError(1, "Operation not permitted")

        monkeypatch.setattr(os, "killpg", _refusing_killpg)
        session = make_session(tmp_path)
        dispatcher = make_shell_dispatcher(tmp_path)
        task = asyncio.create_task(
            dispatcher.dispatch("c1", "shell", {"command": _ESCAPE_PROBE_CMD}, session)
        )
        await _wait_for_file(tmp_path / "pgid.txt")
        pid = int((tmp_path / "pgid.txt").read_text(encoding="utf-8").strip())
        try:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            assert any(_KILL_REFUSED in r.getMessage() for r in caplog.records)
            # Refusal leaves the leader alive. SIGKILL of only that pid
            # orphans the grandchild and strands the pipe transports.
            # ``os.kill(pid, 0)`` is true for a zombie, so the state has
            # to show the process is still running.
            os.kill(pid, 0)
            state = _leader_state(pid)
            assert state and not state.startswith("Z")
            assert any(task.get_name() == "shell-transport-close" for task in asyncio.all_tasks())
        finally:
            monkeypatch.undo()
            _stop_probe(tmp_path)
            await _join_transport_closers()


# ── AC3: streamed to the timeline as it arrives ────────────────────────


class TestStreaming:
    async def test_output_arrives_while_command_runs(self, tmp_path: Path) -> None:
        session = make_session(tmp_path)
        dispatcher = make_shell_dispatcher(tmp_path)
        command = _python(
            "import time; print('first', flush=True); time.sleep(0.6); print('second')"
        )
        task = asyncio.create_task(
            dispatcher.dispatch("call_stream", "shell", {"command": command}, session)
        )
        # The first chunk lands in the event log while the task is still
        # pending — streamed, not buffered to the end.
        deadline = asyncio.get_running_loop().time() + 5.0
        streamed_live = False
        while asyncio.get_running_loop().time() < deadline:
            events = [e for e in session.event_log.all_events if isinstance(e, ShellOutput)]
            if events and not task.done():
                streamed_live = True
                break
            await asyncio.sleep(0.02)
        assert streamed_live

        result = await task
        assert result.status == "success"
        chunks = [e for e in session.event_log.all_events if isinstance(e, ShellOutput)]
        stdout = "".join(e.chunk for e in chunks if e.stream == "stdout")
        # Line endings are the child's platform's (\r\n on Windows).
        assert stdout.replace("\r\n", "\n") == "first\nsecond\n"
        assert all(e.tool_call_id == "call_stream" for e in chunks)
        assert all(e.session_id == session.id for e in chunks)

    async def test_stderr_streams_in_its_own_lane(self, tmp_path: Path) -> None:
        session = make_session(tmp_path)
        dispatcher = make_shell_dispatcher(tmp_path)
        result = await dispatcher.dispatch(
            "c1",
            "shell",
            {"command": _python("import sys; print('oops', file=sys.stderr)")},
            session,
        )
        assert result.status == "success"
        err_chunks = [
            e
            for e in session.event_log.all_events
            if isinstance(e, ShellOutput) and e.stream == "stderr"
        ]
        assert "".join(e.chunk for e in err_chunks).replace("\r\n", "\n") == "oops\n"
        assert "── stdout ──\n(empty)" in result.output


# ── AC4: capped with truncation markers ────────────────────────────────


class TestOutputCap:
    async def test_stream_capped_with_marker(self, tmp_path: Path) -> None:
        session = make_session(tmp_path)
        result = await run_shell(
            session,
            _python("print('HEAD_' + 'a' * 980 + '_TAIL', end='')"),
            timeout_secs=10,
            tool_call_id="tc-cap",
            policy=ShellPolicy(max_stream_chars=200),
        )
        assert "exit code: 0" in result
        stdout_section = result.split("── stdout ──\n")[1].split("\n── stderr ──")[0]
        assert "HEAD_" in stdout_section
        assert "_TAIL" in stdout_section
        assert "… [truncated:" in stdout_section
        # Nothing is emitted to the timeline past the cap either.
        events = [e for e in session.event_log.all_events if isinstance(e, ShellOutput)]
        assert sum(len(e.chunk) for e in events) <= 200


# ── AC5: exit code is a result, not an error ───────────────────────────


class TestExitCode:
    async def test_nonzero_exit_is_a_normal_result(self, tmp_path: Path) -> None:
        session = make_session(tmp_path)
        dispatcher = make_shell_dispatcher(tmp_path)
        result = await dispatcher.dispatch("c1", "shell", {"command": "exit 3"}, session)
        assert result.status == "success"
        assert "exit code: 3" in result.output

    async def test_zero_exit(self, tmp_path: Path) -> None:
        session = make_session(tmp_path)
        dispatcher = make_shell_dispatcher(tmp_path)
        result = await dispatcher.dispatch("c1", "shell", {"command": "exit 0"}, session)
        assert result.status == "success"
        assert "exit code: 0" in result.output

    async def test_stderr_lands_in_its_section(self, tmp_path: Path) -> None:
        session = make_session(tmp_path)
        dispatcher = make_shell_dispatcher(tmp_path)
        result = await dispatcher.dispatch(
            "c1",
            "shell",
            {"command": _python("import sys; print('oops', file=sys.stderr); sys.exit(2)")},
            session,
        )
        assert result.status == "success"
        assert "exit code: 2" in result.output
        assert "── stderr ──\noops" in result.output


# ── AC6: environment sanitized ─────────────────────────────────────────


class TestEnvSanitized:
    async def test_child_env_keeps_dev_vars_by_default_and_strips_when_opted_in(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        from tstd.config import ModelConfig, ShellConfig

        monkeypatch.setenv("TSTD_INTERNAL_API_KEY", "sk-internal-secret-999")  # tst-secret-ok
        monkeypatch.setenv("GITHUB_TOKEN", "ghp_dev_token_value")
        monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "aws-dev-secret-value")
        monkeypatch.setenv("TST_NORMAL_VAR", "visible-value")

        session = make_session(tmp_path)
        dispatcher = make_shell_dispatcher(tmp_path)
        # Default (sanitize_env=False): user dev env vars pass through; TSTD_* secrets strip.
        default_res = await dispatcher.dispatch("c1", "shell", {"command": "env"}, session)
        assert default_res.status == "success"
        assert "TSTD_INTERNAL_API_KEY" not in default_res.output
        assert "sk-internal-secret-999" not in default_res.output
        assert "GITHUB_TOKEN=ghp_dev_token_value" in default_res.output
        assert "AWS_SECRET_ACCESS_KEY=aws-dev-secret-value" in default_res.output
        assert "TST_NORMAL_VAR=visible-value" in default_res.output

        # Opt-in (shell.sanitize_env=True): all secret-shaped env vars are stripped.
        session.config = ModelConfig(shell=ShellConfig(sanitize_env=True))
        strict_res = await dispatcher.dispatch("c2", "shell", {"command": "env"}, session)
        assert strict_res.status == "success"
        for leaked in (
            "TSTD_INTERNAL_API_KEY",
            "GITHUB_TOKEN",
            "AWS_SECRET_ACCESS_KEY",
            "ghp_dev_token_value",
            "aws-dev-secret-value",
        ):
            assert leaked not in strict_res.output
        assert "TST_NORMAL_VAR=visible-value" in strict_res.output
        assert "PATH=" in strict_res.output

    def test_sanitized_env_filters_secret_shapes(self, monkeypatch) -> None:
        monkeypatch.setenv("OPENAI_API_KEY", "sk-x")
        monkeypatch.setenv("MY_TOKEN", "t")
        monkeypatch.setenv("SOME_CREDENTIAL", "c")
        monkeypatch.setenv("PLAIN_VAR", "keep")
        env = sanitized_env()
        assert "OPENAI_API_KEY" not in env
        assert "MY_TOKEN" not in env
        assert "SOME_CREDENTIAL" not in env
        assert env["PLAIN_VAR"] == "keep"
        assert "PATH" in env


# ── AC7: allowed_commands allowlist ────────────────────────────────────


class TestAllowlist:
    async def test_allowed_binary_runs(self, tmp_path: Path) -> None:
        session = make_session(tmp_path)
        dispatcher = make_shell_dispatcher(tmp_path, allowed_commands=("echo", "cat"))
        result = await dispatcher.dispatch("c1", "shell", {"command": "echo hi"}, session)
        assert result.status == "success"
        assert "hi" in result.output

    async def test_pipeline_of_allowed_binaries_runs(self, tmp_path: Path) -> None:
        session = make_session(tmp_path)
        dispatcher = make_shell_dispatcher(tmp_path, allowed_commands=("echo", "cat"))
        result = await dispatcher.dispatch("c1", "shell", {"command": "echo hi | cat"}, session)
        assert result.status == "success"
        assert "hi" in result.output

    async def test_disallowed_binary_refused(self, tmp_path: Path) -> None:
        session = make_session(tmp_path)
        dispatcher = make_shell_dispatcher(tmp_path, allowed_commands=("echo", "cat"))
        result = await dispatcher.dispatch("c1", "shell", {"command": "ls"}, session)
        assert result.status == "error"
        assert "not in allowed_commands" in result.output

    async def test_every_segment_is_checked(self, tmp_path: Path) -> None:
        session = make_session(tmp_path)
        dispatcher = make_shell_dispatcher(tmp_path, allowed_commands=("echo", "cat"))
        result = await dispatcher.dispatch("c1", "shell", {"command": "echo a && ls"}, session)
        assert result.status == "error"
        assert "not in allowed_commands" in result.output

    async def test_unresolvable_binary_refused(self, tmp_path: Path) -> None:
        session = make_session(tmp_path)
        dispatcher = make_shell_dispatcher(tmp_path, allowed_commands=("echo",))
        result = await dispatcher.dispatch(
            "c1", "shell", {"command": "definitely_not_a_real_binary_605"}, session
        )
        assert result.status == "error"
        assert "cannot resolve" in result.output

    async def test_wrapper_matched_as_itself(self, tmp_path: Path) -> None:
        # Wrappers are not pierced: `sh` is the segment's binary and is
        # not on the list, so the call is refused.
        session = make_session(tmp_path)
        dispatcher = make_shell_dispatcher(tmp_path, allowed_commands=("echo",))
        result = await dispatcher.dispatch("c1", "shell", {"command": "sh -c 'echo hi'"}, session)
        assert result.status == "error"
        assert "not in allowed_commands" in result.output

    async def test_backtick_substitution_refused(self, tmp_path: Path) -> None:
        session = make_session(tmp_path)
        dispatcher = make_shell_dispatcher(tmp_path, allowed_commands=("echo",))
        result = await dispatcher.dispatch("c1", "shell", {"command": "echo `ls`"}, session)
        assert result.status == "error"
        assert "backtick" in result.output

    async def test_absolute_path_resolves_to_basename(self, tmp_path: Path) -> None:
        session = make_session(tmp_path)
        # This interpreter is an absolute path that exists on every
        # platform; the allowlist entry is the basename it must resolve
        # to (extension-stripped and lowercased on Windows, matching
        # check_allowed).  "-c pass" keeps the command free of the shell
        # metacharacters the allowlist parser splits segments on.
        binary = sys.executable
        name = Path(binary).stem.lower() if sys.platform == "win32" else Path(binary).name
        dispatcher = make_shell_dispatcher(tmp_path, allowed_commands=(name,))
        result = await dispatcher.dispatch(
            "c1", "shell", {"command": f'"{binary}" -c pass'}, session
        )
        assert result.status == "success"
        assert "exit code: 0" in result.output

    @pytest.mark.skipif(
        sys.platform == "win32",
        reason=(
            "TD-1406: VAR=value assignment prefixes are POSIX shell syntax; "
            "the daemon's shell on Windows is cmd.exe"
        ),
    )
    async def test_env_assignment_prefix_skipped(self, tmp_path: Path) -> None:
        session = make_session(tmp_path)
        dispatcher = make_shell_dispatcher(tmp_path, allowed_commands=("echo",))
        result = await dispatcher.dispatch("c1", "shell", {"command": "FOO=1 echo hi"}, session)
        assert result.status == "success"
        assert "hi" in result.output

    async def test_unrestricted_by_default(self, tmp_path: Path) -> None:
        session = make_session(tmp_path)
        dispatcher = make_shell_dispatcher(tmp_path)
        result = await dispatcher.dispatch("c1", "shell", {"command": "ls"}, session)
        assert result.status == "success"

    # ── Handler-level guards ───────────────────────────────────────────────

    def test_cmd_internal_is_allowed_when_which_misses(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setattr("tstd.tools.shell.shutil.which", lambda _name: None)
        check_allowed("echo hi", ShellPolicy(allowed_commands=("echo",)))

    def test_cmd_internal_must_still_be_listed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setattr("tstd.tools.shell.shutil.which", lambda _name: None)
        with pytest.raises(ValueError, match="not in allowed_commands"):
            check_allowed("dir", ShellPolicy(allowed_commands=("echo",)))

    def test_unknown_unresolvable_still_refused_on_windows(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setattr("tstd.tools.shell.shutil.which", lambda _name: None)
        with pytest.raises(ValueError, match="cannot resolve"):
            check_allowed(
                "definitely_not_a_real_binary_605", ShellPolicy(allowed_commands=("echo",))
            )

    def test_path_shaped_echo_is_not_an_internal(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setattr("tstd.tools.shell.shutil.which", lambda _name: None)
        with pytest.raises(ValueError, match="cannot resolve"):
            check_allowed("C:/evil/echo hi", ShellPolicy(allowed_commands=("echo",)))


# ── TD-1406: Windows spawn flags and taskkill "already gone" (every host) ──


class TestWindowsSpawnAndGone:
    async def test_spawn_ors_new_process_group_and_no_window(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """CREATE_NEW_PROCESS_GROUP is the walk's edge; CREATE_NO_WINDOW
        stops a console flash. Both must reach the spawn (TD-1406)."""
        from tstd.tools import shell as shell_mod

        captured: dict[str, object] = {}
        real = asyncio.create_subprocess_shell

        async def _spy(*args: object, **kwargs: object) -> object:
            captured.update(kwargs)
            safe = dict(kwargs)
            # POSIX Popen ignores creationflags; keep the real spawn at 0
            # so this contract still runs on Linux.
            safe["creationflags"] = 0
            return await real(*args, **safe)

        monkeypatch.setattr(shell_mod, "_CREATE_NEW_PROCESS_GROUP", 0x200)
        monkeypatch.setattr(shell_mod, "_CREATE_NO_WINDOW", 0x08000000)
        monkeypatch.setattr(asyncio, "create_subprocess_shell", _spy)
        session = make_session(tmp_path)
        await run_shell(session, "echo hi")
        assert captured["creationflags"] == 0x200 | 0x08000000
        assert captured["start_new_session"] is True

    @pytest.mark.parametrize(
        ("code", "stderr", "gone"),
        [
            (128, b"", True),
            (1, b'ERROR: The process "cmd.exe" (PID 9) not found.', True),
            (1, b"There is no running instance of the task.", True),
            (1, b"Access denied", False),
            (0, b"", False),
        ],
    )
    def test_already_gone_is_not_a_veto(self, code: int, stderr: bytes, gone: bool) -> None:
        from tstd.tools import shell as shell_mod

        assert shell_mod._taskkill_already_gone(code, stderr) is gone


class TestGuards:
    async def test_requires_a_session(self) -> None:
        with pytest.raises(ValueError, match="active session"):
            await run_shell(None, "echo hi")

    async def test_rejects_nonpositive_timeout_directly(self, tmp_path: Path) -> None:
        session = make_session(tmp_path)
        with pytest.raises(ValueError, match="positive integer"):
            await run_shell(session, "echo hi", timeout_secs=0)


# ── Loop integration ───────────────────────────────────────────────────


class TestLoopIntegration:
    async def test_shell_call_streams_and_reports_through_the_loop(self, tmp_path: Path) -> None:
        session = make_session(tmp_path)
        router = TierRouter(lead_turns=3)
        config = make_config()
        registry = create_registry()
        dispatcher = make_shell_dispatcher(tmp_path)

        mock = MockProvider(
            sequences={
                "test-brain": [
                    Script(
                        kind="tool_call",
                        tool_name="shell",
                        tool_arguments='{"command": "echo hello"}',
                    ),
                    Script(kind="stream", content="Done"),
                ]
            }
        )

        runner = await start_loop(session, router, mock, config, registry, dispatcher)
        await session.add_user_message("Run the echo command")
        await wait_for_turn(session, 1)

        events = session.event_log.all_events
        tool_calls = [e for e in events if isinstance(e, ToolCallEvent) and e.name == "shell"]
        outputs = [e for e in events if isinstance(e, ShellOutput)]
        results = [e for e in events if isinstance(e, ToolResultEvent)]
        assert len(tool_calls) == 1
        assert outputs, "shell output must stream to the timeline"
        assert len(results) == 1
        # Timeline order: the call, then its streamed output, then the result.
        assert tool_calls[0].seq < outputs[0].seq < results[0].seq
        assert results[0].status == "success"
        assert "hello" in results[0].output

        await runner.cancel()
