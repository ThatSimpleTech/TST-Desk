"""The containers of an unattended run's commands (TD-5602): a test reaches the server that
runs in the background, and a command that is stopped does not go on in its container.

The container program is ``wholejobs/containers.py``; no real one is needed.
"""

from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.test_delegate_container import _unattended
from tstd.autonomy import containers
from tstd.autonomy.sandbox import container_argv
from tstd.session import Session
from tstd.tools import shell_background
from tstd.tools.shell import run_shell
from tstd.tools.shell_background import SERVES, start_job
from wholejobs.containers import PODMAN, calls, running

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the stand-in needs POSIX")

SERVER = (
    f"{sys.executable} -c \"import socket as s; l = s.create_server(('127.0.0.1', 8123));\n"
    "while True: c, _ = l.accept(); c.sendall(b'hello'); c.close()\""
)
ASK = (
    f'{sys.executable} -c "import socket as s; '
    "print(s.create_connection(('127.0.0.1', 8123), 3).recv(9).decode())\""
)


@pytest.fixture
async def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Session]:
    """An unattended run whose commands may go on in the background."""
    monkeypatch.setenv("HOME", str(tmp_path))
    # Until every kind of chat may hold a background command (TD-5602, point 2).
    monkeypatch.setattr(shell_background, "job_refusal", lambda _session: None, raising=False)
    (tmp_path / "ws").mkdir()
    podman = tmp_path / "bin" / "podman"
    podman.parent.mkdir()
    podman.write_text(PODMAN)
    podman.chmod(0o755)
    session = _unattended(tmp_path / "ws", podman, SimpleNamespace())
    yield session
    await session.shell_jobs.stop_all()


async def _until(true: Callable[[], object], what: str) -> None:
    for _ in range(300):
        if true():
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"never: {what}")


def _gone(pid_file: Path) -> bool:
    try:
        os.kill(int(pid_file.read_text()), 0)
    except ProcessLookupError:
        return True
    return False


def _networks(home: Path) -> list[str]:
    runs = [args for args in calls(home) if args[0] == "run"]
    return [next((a for a in args if a.startswith("--network")), "open") for args in runs]


def _names(home: Path) -> list[str]:
    runs = [args for args in calls(home) if args[0] == "run"]
    return [a.partition("=")[2] for args in runs for a in args if a.startswith("--name=")]


async def test_a_test_reaches_the_server_and_the_outside_stays_shut(
    run: Session, tmp_path: Path
) -> None:
    assert SERVES in await start_job(run, SERVER)
    for _ in range(50):
        if "hello" in (said := await run_shell(run, ASK)):
            break
        await asyncio.sleep(0.1)
    assert "hello" in said
    server, *asked = _names(tmp_path)
    networks = _networks(tmp_path)
    assert networks == ["--network=none", *[f"--network=container:{server}"] * len(asked)]
    # The two have one network, and it is not this computer's.
    if sys.platform == "linux":
        assert "exit code: 0" in await run_shell(run, "test $(wc -l < /proc/net/dev) = 3")


async def test_a_command_waits_until_the_container_it_joins_is_up(
    run: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    podman = tmp_path / "bin" / "podman"
    podman.write_text(PODMAN.replace('os.environ.get("SLOW_PODMAN", "0")', "1"))
    await start_job(run, "sleep 30")
    await run_shell(run, "true")
    assert _networks(tmp_path)[1] == f"--network=container:{_names(tmp_path)[0]}"


async def test_one_that_does_not_come_up_is_not_waited_for(
    run: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(containers, "_UP_SECONDS", 0.5)
    podman = tmp_path / "bin" / "podman"
    podman.write_text(PODMAN.replace('print("true" if', 'print("false" if'))
    await start_job(run, "sleep 30")
    assert "exit code: 0" in await run_shell(run, "true")
    assert _networks(tmp_path) == ["--network=none"] * 2


async def test_once_the_server_is_stopped_a_command_has_its_own_network(
    run: Session, tmp_path: Path
) -> None:
    await start_job(run, "echo $$ > pid; sleep 60")
    pid = tmp_path / "ws" / "pid"
    await _until(lambda: pid.exists() and pid.read_text().strip(), "the server runs")
    (job,) = run.shell_jobs.list()
    assert await run.shell_jobs.stop(job) is None
    assert _gone(pid)
    assert running(tmp_path) == []
    assert "exit code: 0" in await run_shell(run, "true")
    assert _networks(tmp_path) == ["--network=none"] * 2


async def test_a_command_that_ran_out_of_time_does_not_go_on_in_its_container(
    run: Session, tmp_path: Path
) -> None:
    result = await run_shell(run, "echo $$ > pid; sleep 60", timeout_secs=2, on_timeout="kill")
    assert "timed out after 2s" in result
    assert _gone(tmp_path / "ws" / "pid")
    assert running(tmp_path) == []


async def test_a_cancelled_command_does_not_go_on_in_its_container(
    run: Session, tmp_path: Path
) -> None:
    pid = tmp_path / "ws" / "pid"
    command = asyncio.create_task(run_shell(run, "echo $$ > pid; sleep 60"))
    await _until(lambda: pid.exists() and pid.read_text().strip(), "the command runs")
    command.cancel()
    with pytest.raises(asyncio.CancelledError):
        await command
    await _until(lambda: _gone(pid), "the command ended")
    await _until(lambda: running(tmp_path) == [], "the container went")


async def test_a_stopped_server_whose_network_is_in_use_ends_and_goes_with_the_other(
    run: Session, tmp_path: Path
) -> None:
    """Podman keeps a container while another uses its network."""
    await start_job(run, "echo $$ > pid; sleep 60")
    await start_job(run, "sleep 61")
    pid = tmp_path / "ws" / "pid"
    await _until(lambda: pid.exists() and pid.read_text().strip(), "the server runs")
    await _until(lambda: len(running(tmp_path)) == 2, "both run")
    server, other = run.shell_jobs.list()
    assert await run.shell_jobs.stop(server) is None
    assert _gone(pid)
    assert running(tmp_path)
    # The next command shares the network with the one that still runs.
    await run_shell(run, "true")
    assert _networks(tmp_path)[2] == f"--network=container:{_names(tmp_path)[1]}"
    await run.shell_jobs.stop(other)
    await _until(lambda: running(tmp_path) == [], "both containers went")


async def test_a_server_that_ended_by_itself_goes_with_the_other(
    run: Session, tmp_path: Path
) -> None:
    await start_job(run, "while [ ! -e over ]; do sleep 0.1; done")
    await start_job(run, "while [ ! -e over2 ]; do sleep 0.1; done")
    await _until(lambda: len(running(tmp_path)) == 2, "both run")
    first, second = run.shell_jobs.list()
    (tmp_path / "ws" / "over").touch()
    await _until(lambda: first.status == "exited", "the first ended")
    (tmp_path / "ws" / "over2").touch()
    await _until(lambda: second.status == "exited", "the second ended")
    await _until(lambda: running(tmp_path) == [], "both containers went")


async def test_a_container_that_cannot_be_removed_is_told(run: Session, tmp_path: Path) -> None:
    podman = tmp_path / "bin" / "podman"
    broken = 'if args[0] in ("rm", "kill"):\n    sys.exit("Error: the store is locked")\n'
    podman.write_text(PODMAN.replace('if args[0] == "info":', broken + 'if args[0] == "info":'))
    result = await run_shell(run, "sleep 2", timeout_secs=1, on_timeout="kill")
    assert "may still be running (Error: the store is locked)" in result


async def test_a_command_with_another_wall_does_not_join(run: Session, tmp_path: Path) -> None:
    await start_job(run, "sleep 60")
    config = run.config.autonomy if run.config is not None else None
    assert config is not None
    await run.containers.ready()
    proc = await run.containers.run(
        tmp_path / "ws", "true", config, network=["example.com"], memory_mb=None, env=os.environ
    )
    await proc.wait()
    assert _networks(tmp_path) == ["--network=none", "open"]


def test_a_container_has_its_name_and_at_most_one_network(tmp_path: Path) -> None:
    def argv(**given: str) -> list[str]:
        return container_argv(tmp_path, runtime="podman", image="a", inner=["true"], **given)

    assert not [a for a in argv() if a.startswith(("--name", "--stop-timeout"))]
    assert argv(name="tst-desk-1")[3:6] == [
        "--network=none",
        "--name=tst-desk-1",
        "--stop-timeout=0",
    ]
    joined = [a for a in argv(name="tst-desk-2", join="tst-desk-1") if "network" in a]
    assert joined == ["--network=container:tst-desk-1"]


async def test_a_container_that_a_crash_left_running_is_removed(
    run: Session, tmp_path: Path
) -> None:
    """The next start ends the command's process, and that alone would leave its container."""
    kept: list[object] = []

    async def keep(row: object) -> None:
        kept.append(row)

    run.shell_jobs.keep = keep
    await start_job(run, "echo $$ > pid; sleep 60")
    pid = tmp_path / "ws" / "pid"
    await _until(lambda: pid.exists() and pid.read_text().strip(), "the server runs")
    after = Session(run.workspace_path)
    await after.shell_jobs.restore([], kept[-1])
    assert _gone(pid)
    assert running(tmp_path) == []
