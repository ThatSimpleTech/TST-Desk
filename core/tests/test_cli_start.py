"""``tst`` waits for the daemon it started, not a fixed clock (TD-5477).

The daemons here are tiny scripts: one that takes a while to write its
port file, one that exits at once with an error, one that never does
either. Each is a real child process, so the wait sees a real exit code
and real stderr in ``logs/tstd.stderr.log``.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from tstd import cli, cli_start
from tstd.data_dir_lock import DataDirLock
from tstd.logging import STDERR_LOG_NAME, log_directory
from tstd.ws import write_port_file

# Writes port.json with its own pid after DELAY seconds, then stays up.
_SLOW = """
import json, os, sys, time
data_dir, delay = sys.argv[1], float(sys.argv[2])
time.sleep(delay)
tmp = os.path.join(data_dir, "port.json.tmp")
with open(tmp, "w") as f:
    json.dump({"port": 4242, "token": "slow-token", "pid": os.getpid()}, f)
os.replace(tmp, os.path.join(data_dir, "port.json"))
time.sleep(60)
"""

_FAILS = """
import sys
sys.stderr.write("Traceback (most recent call last):\\n")
sys.stderr.write("ValueError: config.yaml: presets is not a mapping\\n")
sys.exit(7)
"""

_HANGS = "import time; time.sleep(60)"


@pytest.fixture
def started() -> Iterator[list[cli_start.SpawnedDaemon]]:
    """Every fake daemon a test starts is stopped and reaped afterwards."""
    spawned: list[cli_start.SpawnedDaemon] = []
    yield spawned
    for daemon in spawned:
        if daemon.process.poll() is None:
            daemon.process.kill()
        daemon.process.wait(timeout=10)


def _start(
    data_dir: Path, started: list[cli_start.SpawnedDaemon], *argv: str
) -> cli_start.SpawnedDaemon:
    daemon = cli_start.start_daemon([sys.executable, "-c", *argv], data_dir)
    started.append(daemon)
    return daemon


async def test_slow_starting_daemon_is_waited_for(
    tmp_path: Path, started: list[cli_start.SpawnedDaemon]
) -> None:
    daemon = _start(tmp_path, started, _SLOW, str(tmp_path), "1.5")
    info = await cli_start.wait_for_start(tmp_path, daemon)
    assert info["port"] == 4242
    assert info["pid"] == daemon.process.pid


async def test_daemon_that_exits_fails_at_once_with_its_code_and_stderr(
    tmp_path: Path, started: list[cli_start.SpawnedDaemon]
) -> None:
    log = log_directory(tmp_path) / STDERR_LOG_NAME
    log.parent.mkdir(parents=True)
    log.write_text("an older daemon's line\n", encoding="utf-8")
    daemon = _start(tmp_path, started, _FAILS)
    began = time.monotonic()
    with pytest.raises(cli.CliError) as caught:
        await cli_start.wait_for_start(tmp_path, daemon, limit_secs=60)
    assert time.monotonic() - began < 10
    message = str(caught.value)
    assert "exited with code 7" in message
    assert "ValueError: config.yaml: presets is not a mapping" in message
    assert "an older daemon's line" not in message
    assert str(log) in message
    if os.name != "nt":
        assert log.stat().st_mode & 0o777 == 0o600


async def test_daemon_that_never_starts_hits_the_safety_net(
    tmp_path: Path, started: list[cli_start.SpawnedDaemon]
) -> None:
    daemon = _start(tmp_path, started, _HANGS)
    with pytest.raises(cli.CliError) as caught:
        await cli_start.wait_for_start(tmp_path, daemon, limit_secs=0.5)
    message = str(caught.value)
    assert f"pid {daemon.process.pid}" in message
    assert "has not opened its port after 0.5 seconds" in message
    assert "tstd.log" in message
    assert daemon.process.poll() is None


async def test_exit_while_another_daemon_owns_the_data_dir_waits_for_that_one(
    tmp_path: Path, started: list[cli_start.SpawnedDaemon]
) -> None:
    """Runs started together on one data dir: the daemon that lost the lock exits 1."""
    owner = DataDirLock(tmp_path)
    assert owner.try_acquire()
    try:
        loser = _start(tmp_path, started, "import sys; sys.exit(1)")

        async def owner_comes_up() -> None:
            # The loser has exited before the owner's port opens.
            await asyncio.to_thread(loser.process.wait, 10)
            await asyncio.sleep(0.5)
            write_port_file(tmp_path, 5151, "owner-token", pid=os.getpid())

        writer = asyncio.create_task(owner_comes_up())
        info = await cli_start.wait_for_start(tmp_path, loser, limit_secs=20)
        await writer
    finally:
        owner.release()
    assert loser.process.returncode == 1
    assert info["port"] == 5151


async def test_resolve_daemon_reports_a_failed_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``run``, ``attach`` and the rest all start the daemon through here."""
    monkeypatch.setattr(cli, "daemon_argv", lambda _d: [sys.executable, "-c", _FAILS])
    began = time.monotonic()
    with pytest.raises(cli.CliError, match="exited with code 7"):
        await cli.resolve_daemon(tmp_path / "data")
    assert time.monotonic() - began < 10


def test_unopenable_stderr_log_still_starts_the_daemon(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, object] = {}

    def fake_popen(argv: list[str], **kwargs: object) -> object:
        seen.update(kwargs)
        return object()

    (tmp_path / "logs").write_text("a file where the folder goes", encoding="utf-8")
    monkeypatch.setattr(cli_start.subprocess, "Popen", fake_popen)
    daemon = cli_start.start_daemon(["tstd"], tmp_path)
    assert daemon.stderr_log is None
    assert seen["stderr"] is subprocess.DEVNULL
    assert seen["start_new_session"] is True


def test_exit_message_masks_secrets(tmp_path: Path) -> None:
    log = tmp_path / "stderr.log"
    log.write_text("boom: api_key=sk-live-0123456789abcdef0123\n", encoding="utf-8")

    class _Gone:
        pid = 1

    daemon = cli_start.SpawnedDaemon(_Gone(), log)  # type: ignore[arg-type]
    message = cli_start.exited_message(daemon, 1, tmp_path)
    assert "boom" in message
    assert "sk-live-0123456789abcdef0123" not in message
