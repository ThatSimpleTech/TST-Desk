"""What a chat's lasting closed-off space keeps in and out (TD-5592).

Its walls, its way to the listed websites, the memory cap of a command, and
the packaged app as its runner. Real bubblewrap runs, skipped where it cannot
run. What a command does in the box is in ``test_chat_box.py``.
"""

from __future__ import annotations

import asyncio
import functools
import os
import shutil
import socket
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from tests.test_chat_box import _ASK, ENV, PY, _python, _run, _serve, _wait_for, _walls
from tests.test_chat_box import box as box
from tests.test_chat_box import ws as ws
from tests.test_shell_sandbox import needs_bwrap
from tstd.boundary_config import BoundaryConfig, CapsSection
from tstd.sandbox import box_plan, chat_box, egress
from tstd.sandbox.box_wire import sealed
from tstd.sandbox.chat_box import ChatBox
from tstd.sandbox.proxy import EgressDecision, EgressProxy
from tstd.session import Session
from tstd.shell_sandbox import SandboxSection
from tstd.tools import shell as shell_tool
from tstd.tools import shell_memory

pytestmark = needs_bwrap


def _read(path: str) -> bytes:
    return Path(path).read_bytes()


class TestWalls:
    async def test_no_write_beside_the_folder_and_none_to_steering_files(
        self, ws: Path, tmp_path: Path
    ) -> None:
        (ws / "AGENTS.md").write_text("rules\n")
        box = await ChatBox.open(str(ws), _walls(ws))
        # Not under /tmp, which is the box's own.
        beside = Path.home() / f"beside-{uuid.uuid4().hex}"
        try:
            assert (await _run(box, f"echo x > {beside}"))[0] != 0
            assert (await _run(box, "echo x >> AGENTS.md"))[0] != 0
            assert (await _run(box, "mv AGENTS.md other"))[0] != 0
            assert (await _run(box, "echo x > made.txt"))[0] == 0
        finally:
            await box.close()
        assert (ws / "AGENTS.md").read_text() == "rules\n"
        assert not beside.exists() and (ws / "made.txt").exists()

    async def test_git_reads_no_settings_that_a_command_left(self, ws: Path) -> None:
        """Git outside runs what ``config`` and the hooks say. ``commondir``
        would have it read them elsewhere, and so would another ``.git``."""
        for name in ("hooks", "objects"):
            (ws / ".git" / name).mkdir(parents=True)
        (ws / ".git" / "config").write_text("[core]\n")
        box = await ChatBox.open(str(ws), _walls(ws))
        try:
            for command in (
                "mkdir other && mv .git old && mv other .git",
                "mv -T .git old",
                "echo ../other > .git/commondir",
                "echo x > .git/config.worktree",
                "echo x >> .git/config",
                "echo x > .git/hooks/pre-commit",
                "rm -r .git/hooks",
            ):
                code, said = await _run(box, command)
                assert code != 0, (command, said)
        finally:
            await box.close()
        assert sorted(p.name for p in (ws / ".git").iterdir()) == ["config", "hooks", "objects"]
        assert (ws / ".git" / "config").read_text() == "[core]\n"
        assert list((ws / ".git" / "hooks").iterdir()) == []

    async def test_no_socket_of_this_computer(
        self, box: ChatBox, ws: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(ws)  # a socket's whole path may be too long for Linux
        with socket.socket(socket.AF_UNIX) as local, socket.socket() as port:
            local.bind("s")
            local.listen()
            port.bind(("127.0.0.1", 0))
            port.listen()
            code = "import socket; socket.socket(socket.AF_UNIX).connect('s')"
            assert "PermissionError" in (await _run(box, _python(code)))[1]
            code = f"import socket; socket.create_connection({port.getsockname()!r}, 3)"
            assert "ConnectionRefusedError" in (await _run(box, _python(code)))[1]

    async def test_a_command_gets_nothing_of_the_runners(self, box: ChatBox) -> None:
        said = await _run(box, _python("import os; print(sorted(map(int, os.listdir('/dev/fd'))))"))
        assert said == (0, "[0, 1, 2, 3]\n")  # 3 is the listing itself
        # The runner is the parent of every command. pidfd_getfd (438) would
        # take the engine's socket out of it, where ptrace is open to all.
        code = (
            "import ctypes, os\n"
            "runner = os.getppid()\n"
            "libc = ctypes.CDLL(None, use_errno=True)\n"
            "print(libc.syscall(438, os.pidfd_open(runner), 0, 0), ctypes.get_errno())\n"
            "os.listdir(f'/proc/{runner}/fd')\n"
        )
        # No shell in between: it would be the parent.
        code_, text = await _run(box, "exec " + _python(code))
        assert code_ != 0 and text.startswith("-1 1\n") and "PermissionError" in text, text

    async def test_no_file_of_the_engine_is_lent_to_the_box(self, box: ChatBox) -> None:
        """An open file is a way past the read-only mounts: ``>> /proc/1/fd/0``
        changed the engine's own runner, and the next engine ran it outside."""
        program = box_plan.runner()[1]
        before = _read(program)
        scan = (
            "for f in /proc/[0-9]*/fd/*; do n=$(readlink $f); "
            "case $n in /dev/*|/proc/*|'') ;; /*) : 2>/dev/null >> $f && echo $n;; esac; done; "
            "echo '# planted' >> /proc/1/fd/0"
        )
        code, said = await _run(box, f"{{ {scan}; }} 2>/dev/null")
        assert _read(program) == before
        assert code != 0 and said == ""
        assert box._proc is not None
        assert os.readlink(f"/proc/{box._proc.pid}/fd/0").startswith("/memfd:")
        with sealed(b"as it was") as file, pytest.raises(PermissionError):
            os.close(os.open(f"/proc/self/fd/{file.fileno()}", os.O_WRONLY | os.O_TRUNC))

    async def test_nothing_of_the_engines_environment_is_in_the_box(
        self, ws: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Not in the command, and not in what stands beside it in there."""
        monkeypatch.setenv("STANDIN_SECRET", "stand-in-key-1")
        channel = egress.open_channel("chat", "box", ["allowed.test:80"])
        box = await ChatBox.open(str(ws), _walls(ws), channel)
        try:
            said = await _run(box, "cat /proc/[0-9]*/environ 2>/dev/null | tr '\\0' '\\n'")
            assert "PATH=" in said[1] and "stand-in-key-1" not in said[1]
            # The runner's own can't be read in there; it got this one's.
            assert box._proc is not None
            given = _read(f"/proc/{box._proc.pid}/environ")
            assert b"PATH=" in given and b"stand-in-key-1" not in given
        finally:
            await box.close()

    async def test_it_fits_until_a_wall_would_stand_elsewhere(self, ws: Path) -> None:
        (ws / "CLAUDE.md").write_text("rules\n")
        box = await ChatBox.open(str(ws), _walls(ws))
        secrets = ws.parent / "secrets"
        section = SandboxSection(enabled=True, hidden_paths=[str(secrets)])
        try:
            (ws / "ordinary.txt").write_text("x")
            assert box.fits(_walls(ws), ()) and box.fits(_walls(ws, section), ())
            # Another plan with every wall on the same files.
            other = SandboxSection(enabled=True, hidden_paths=[str(ws / "CLAUDE.md")])
            assert not box.fits(_walls(ws, other), ())
            secrets.mkdir()
            assert box.fits(_walls(ws), ()) and not box.fits(_walls(ws, section), ())
            # An editor saves so: the shut file is another one now.
            (ws / "new").write_text("more rules\n")
            (ws / "new").replace(ws / "CLAUDE.md")
            assert not box.fits(_walls(ws), ())
        finally:
            await box.close()
        assert not box.fits(_walls(ws), ())

    async def test_a_name_that_came_after_the_box(self, box: ChatBox, ws: Path) -> None:
        assert box.fits(_walls(ws), ())
        (ws / "AGENTS.md").write_text("rules\n")
        assert not box.fits(_walls(ws), ())


async def test_the_packaged_app_is_its_own_runner(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``tstd --box-runner``: the entry of the packed engine leads to the runner."""
    entry = Path(__file__).parents[1] / "scripts" / "tstd_sidecar_entry.py"
    code = (
        f"import runpy, sys; sys.path[:0] = {[p for p in sys.path if p]!r}; "
        f"runpy.run_path({str(entry)!r}, run_name='__main__')"
    )
    argv = [PY, "-c", code, "--box-runner"]
    monkeypatch.setattr(chat_box, "runner", lambda: (argv, os.devnull))
    box = await ChatBox.open(str(ws), _walls(ws))
    try:
        assert await _run(box, "echo hi") == (0, "hi\n")
    finally:
        await box.close()


def test_a_packed_engine_is_in_sight_in_the_box(ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An AppImage lies under ``/tmp``, and the box has a ``/tmp`` of its own."""
    folder = Path("/tmp/.mount_App/engine")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(folder / "tstd"))
    assert box_plan.runner() == ([str(folder / "tstd"), "--box-runner"], os.devnull)
    argv = box_plan.with_app(_walls(ws)("true", (), ())).argv
    at = argv.index(str(folder))
    assert argv[at - 1 : at + 2] == ["--ro-bind", str(folder), str(folder)]
    assert argv.index("/tmp") < at < argv.index("--")


class TestNetwork:
    """The way to the listed websites stays the caller's; the box only carries it."""

    async def test_a_listed_host_is_reached_and_localhost_is_the_box(self, ws: Path) -> None:
        seen: list[EgressDecision] = []

        async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 12\r\n\r\nfrom-outside")
            await writer.drain()
            writer.close()

        async def note(decision: EgressDecision) -> None:
            seen.append(decision)

        async def resolve(host: str, port: int) -> list[str]:
            return ["203.0.113.5"]

        server = await asyncio.start_server(answer, "127.0.0.1", 0)

        async def connect(address: str, port: int) -> Any:
            return await asyncio.open_connection(*server.sockets[0].getsockname())

        proxy = EgressProxy(note, resolve=resolve, connect=connect, own=())
        egress.set_proxy(proxy)
        try:
            channel = egress.open_channel("chat", "box", ["allowed.test:80"])
            assert channel is not None
            box = await ChatBox.open(str(ws), _walls(ws), channel)
            try:
                ask = _ASK.replace("range(100)", "range(1)")
                for _ in range(2):
                    said = await _run(box, _python(ask, "http://allowed.test/"))
                    assert said == (0, "from-outside\n")
                assert "403" in (await _run(box, _python(ask, "http://elsewhere.test/")))[1]
                await _serve(box)
                assert [d.verdict for d in seen] == ["allow", "allow", "deny"]
                assert proxy.live_grants() == 1
            finally:
                await box.close()
            await _wait_for(lambda: proxy.live_grants() == 0)
        finally:
            egress.set_proxy(None)
            server.close()

    async def test_it_fits_only_the_websites_it_was_opened_with(self, ws: Path) -> None:
        listed = ["one.test:80", "two.test:80"]
        with_list = await ChatBox.open(
            str(ws), _walls(ws), egress.open_channel("chat", "box", listed)
        )
        without = await ChatBox.open(str(ws), _walls(ws))
        try:
            assert with_list.fits(_walls(ws), listed[::-1]) and without.fits(_walls(ws), ())
            for hosts in ((), listed[:1], [*listed, "three.test:80"]):
                assert not with_list.fits(_walls(ws), hosts), hosts
            assert not without.fits(_walls(ws), listed)
        finally:
            await with_list.close()
            await without.close()

    async def test_without_a_python_for_the_relay_there_is_no_way_out_to_miss(
        self, box: ChatBox, ws: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(egress, "bridge_python", lambda: None)
        assert egress.open_channel("chat", "box", ["one.test:80"]) is None
        assert box.fits(_walls(ws), ["one.test:80"])

    async def test_the_relay_holds_nothing_of_the_runners(self, ws: Path) -> None:
        """Where ptrace is open to all, a command could take the engine's socket
        out of the relay and answer in the runner's place."""
        channel = egress.open_channel("chat", "box", ["one.test:80"])
        box = await ChatBox.open(str(ws), _walls(ws), channel)
        try:
            code = (
                "import glob, os; "
                "print(*sorted(os.readlink(f)[:7] for f in glob.glob('/proc/2/fd/*')))"
            )
            # Its three standard ones, where it listens, and its own channel.
            said = await _run(box, _python(code))
            assert said == (0, "/dev/nu /dev/nu /dev/nu socket: socket:\n")
        finally:
            await box.close()

    async def test_its_way_out_is_closed_both_ways(self, ws: Path) -> None:
        """The engine's copy at the start, so that the end of the box ends it,
        and all of it at the end."""
        channel = egress.open_channel("chat", "box", ["one.test:80"])
        assert channel is not None
        closed: list[str] = []
        real = channel.close

        def close() -> None:
            closed.append("closed")
            real()

        channel.close = close  # type: ignore[method-assign]
        box = await ChatBox.open(str(ws), _walls(ws), channel)
        assert channel._child.fileno() == -1 and not closed
        await box.close()
        assert closed == ["closed"]


_HOG = _python("x = bytearray(400 << 20); print('survived', len(x))")


class TestMemory:
    """Each command keeps the cap it has outside; the box has none of its own."""

    @pytest.fixture
    async def caps(self) -> AsyncIterator[functools.partial[Any]]:
        env = shell_tool.sanitized_env()
        shell_memory.reset_scope_probe()
        if await shell_memory._probe_scope_tools(env) is None or not shutil.which("busctl"):
            pytest.skip("no systemd user scope with the memory controller here")
        session = Session(".")
        session.boundary_config = BoundaryConfig(caps=CapsSection(shell_memory_mb=64))
        yield functools.partial(shell_memory.plan_cap, session, env)
        shell_memory.reset_scope_probe()

    async def test_a_command_over_its_cap_is_killed_and_the_rest_stays(
        self, box: ChatBox, caps: Any
    ) -> None:
        await _serve(box)
        cap = await caps()
        proc = await box.start(_HOG, ENV, cap)
        out, err = await proc.communicate()
        assert proc.returncode != 0 and b"survived" not in out
        said = await shell_memory.cap_note(cap, proc.returncode or 0, err.decode())
        assert "64 MB memory cap" in said
        assert await _run(box, _python(_ASK, "http://127.0.0.1:8123/")) == (0, "It runs\n")

    async def test_it_holds_from_the_first_step_of_the_command(
        self, box: ChatBox, caps: Any
    ) -> None:
        cap = await caps()
        proc = await box.start("cat /proc/self/cgroup", ENV, cap)
        out, _ = await proc.communicate()
        assert cap.unit in out.decode()
        assert await shell_memory.cap_note(cap, 0, "") == ""

    async def test_a_scope_that_cannot_be_made_stops_the_command(
        self, box: ChatBox, caps: Any, ws: Path
    ) -> None:
        cap = await caps()
        first = await box.start("sleep 30", ENV, cap)
        with pytest.raises(OSError, match="memory-capped scope"):
            await box.start("touch ran", ENV, cap)  # the unit's name is taken
        assert not (ws / "ran").exists() and not shell_memory._probe.done
        box.kill(first)
        await first.wait()


def test_the_runner_needs_nothing_but_python(tmp_path: Path) -> None:
    """It is read from outside the box and run with no site packages."""
    done = subprocess.run(
        [PY, "-I", "-S", "-c", f"import runpy; runpy.run_path({box_plan.runner()[1]!r})"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert (done.returncode, done.stderr) == (0, "")
