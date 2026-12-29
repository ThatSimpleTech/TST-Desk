"""One lasting closed-off space for a chat (TD-5592): real bubblewrap runs.

A command in the box has the face of any other command, what one command
leaves there is there for the next, a port in it can be reached from outside,
and nothing of it is left when it ends, whoever ends it. Its walls are in
``test_chat_box_walls.py``. Skipped where bubblewrap cannot run
(``needs_bwrap``).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shlex
import signal
import socket
import sys
import uuid
from asyncio.subprocess import Process
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest

from tests.test_shell_sandbox import needs_bwrap
from tstd.sandbox.chat_box import BoxEnded, ChatBox, Walls
from tstd.session import Session
from tstd.shell_sandbox import SandboxPlan, SandboxSection, build_plan
from tstd.tools import run_shell
from tstd.tools import shell as shell_tool

pytestmark = needs_bwrap

PY = sys.executable
ENV = {"PATH": os.environ.get("PATH", os.defpath)}
ON = SandboxSection(enabled=True)


def _walls(ws: Path, section: SandboxSection = ON) -> Walls:
    def walls(command: str, bridge: Any, fds: tuple[int, ...]) -> SandboxPlan:
        return build_plan(str(ws), command, section, bridge=bridge, pass_fds=fds)

    return walls


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    folder = tmp_path / "ws"
    folder.mkdir()
    return folder


@pytest.fixture
async def box(ws: Path) -> AsyncIterator[ChatBox]:
    opened = await ChatBox.open(str(ws), _walls(ws))
    try:
        yield opened
    finally:
        await opened.close()


async def _run(box: ChatBox, command: str, env: dict[str, str] | None = None) -> tuple[int, str]:
    """*command* to its end: the code, and all it said."""
    proc = await box.start(command, {**ENV, **(env or {})})
    out, err = await proc.communicate()
    assert proc.returncode is not None
    return proc.returncode, (out + err).decode()


def _python(code: str, *args: object) -> str:
    return shlex.join([PY, "-c", code, *map(str, args)])


_SERVER = """
import http.server, socket, sys
class Page(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b"It runs")
    def do_POST(self):
        size = int(self.headers["Content-Length"]); body = self.rfile.read(size)
        self.send_response(200); self.end_headers(); self.wfile.write(body[::-1])
class Server(http.server.ThreadingHTTPServer):
    address_family = socket.AF_INET6 if ":" in sys.argv[1] else socket.AF_INET
Server((sys.argv[1], int(sys.argv[2])), Page).serve_forever()
"""
_ASK = """
import sys, time, urllib.request
for _ in range(100):
    try:
        print(urllib.request.urlopen(sys.argv[1], timeout=5).read().decode()); break
    except OSError as e:
        said = e; time.sleep(0.05)
else:
    sys.exit(f"nobody: {said}")
"""


async def _serve(box: ChatBox, port: int = 8123, host: str = "127.0.0.1") -> Process:
    server = await box.start(_python(_SERVER, host, port), ENV)
    url = f"http://{'[::1]' if ':' in host else host}:{port}/"
    assert await _run(box, _python(_ASK, url)) == (0, "It runs\n")
    return server


def _get(host: str, port: int, data: bytes | None = None) -> bytes:
    import urllib.request

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(f"http://{host}:{port}/", data=data, timeout=10) as answer:
        body: bytes = answer.read()
        return body


def _alive(mark: str) -> list[str]:
    """The processes on this computer with *mark* in their command line."""
    found = []
    for entry in Path("/proc").glob("[0-9]*/cmdline"):
        with contextlib.suppress(OSError):
            if mark in entry.read_bytes().decode(errors="replace"):
                found.append(entry.parent.name)
    return found


async def _wait_for(true: Callable[[], bool]) -> None:
    for _ in range(200):
        if true():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("it did not come true in 10 s")


class TestFace:
    """What the shell tool sees is what it sees of any command."""

    async def test_output_errors_and_the_exit_code(self, box: ChatBox) -> None:
        proc = await box.start("echo out; echo err >&2; exit 3", ENV)
        assert isinstance(proc, Process)
        out, err = await proc.communicate()
        assert (out, err, proc.returncode, await proc.wait()) == (b"out\n", b"err\n", 3, 3)

    async def test_its_number_is_real_out_here_and_leads_its_group(self, box: ChatBox) -> None:
        proc = await box.start("sleep 30 & sleep 30", ENV)
        assert os.getpgid(proc.pid) == proc.pid
        # The tool's own way to end a command.
        assert shell_tool._kill_process_group(proc) is None
        assert await proc.communicate() == (b"", b"")
        assert proc.returncode == -signal.SIGKILL

    async def test_a_signal_and_a_kill_through_the_process(self, box: ChatBox) -> None:
        for end, code in ((Process.terminate, -signal.SIGTERM), (Process.kill, -signal.SIGKILL)):
            proc = await box.start("exec sleep 30", ENV)
            end(proc)
            assert await proc.wait() == code

    async def test_a_killed_command_leaves_the_others_alone(self, box: ChatBox) -> None:
        server = await _serve(box)
        proc = await box.start("sleep 30 & sleep 30", ENV)
        box.kill(proc)
        assert await proc.wait() == -signal.SIGKILL
        assert await _run(box, _python(_ASK, "http://127.0.0.1:8123/")) == (0, "It runs\n")
        assert server.returncode is None

    async def test_many_at_once_each_keep_their_own(self, box: ChatBox) -> None:
        done = await asyncio.gather(
            *(_run(box, f"sleep 0.0{n % 7}; echo {n}; exit {n}") for n in range(40))
        )
        assert done == [(n, f"{n}\n") for n in range(40)]

    async def test_a_command_too_long_for_the_system_is_an_error(self, box: ChatBox) -> None:
        with pytest.raises(OSError, match="Argument list too long"):
            await box.start("true " + "x" * 200_000, ENV)
        with pytest.raises(ValueError, match="null byte"):
            await box.start("echo a\0b", ENV)
        assert await _run(box, "echo still here") == (0, "still here\n")

    async def test_the_environment_is_the_callers_and_nothing_of_the_engines(
        self, box: ChatBox, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        odd = os.fsdecode(b"\xff\xfe")
        given = {"MINE": "a b", "ODD": odd, "SSH_AUTH_SOCK": "/run/agent", "BIG": "x" * 100_000}
        code = (
            "import os, signal; e = os.environb; print(sorted(k for k in e if k != b'LC_CTYPE'), "
            "e[b'MINE'], e[b'ODD'], len(e[b'BIG']), signal.getsignal(signal.SIGPIPE).name)"
        )
        # -I: Python itself says nothing of a changed SIGPIPE.
        said = await _run(box, f"exec {PY} -c {shlex.quote(code)}", given)
        assert said[1].startswith("[b'BIG', b'MINE', b'ODD', b'PATH'")
        assert "b'a b' b'\\xff\\xfe' 100000" in said[1] and "SSH_AUTH_SOCK" not in said[1]
        # A writer whose reader has gone ends by SIGPIPE, as in any shell.
        assert await _run(box, "yes | head -n 1") == (0, "y\n")

    async def test_no_input_and_the_folder_of_the_chat(self, box: ChatBox, ws: Path) -> None:
        assert await _run(box, "cat; pwd") == (0, f"{ws}\n")


class TestShellTool:
    """The real tool with its commands in the box, as the join will wire it."""

    @pytest.fixture
    def session(self, box: ChatBox, ws: Path, monkeypatch: pytest.MonkeyPatch) -> Session:
        def in_the_box(session: Session, command: str, cap: Any = None, *_: object) -> Any:
            return box.start(command, shell_tool.shell_env(session), cap)

        monkeypatch.setattr(shell_tool, "_open_shell_process", in_the_box)
        return Session(str(ws))

    async def test_a_command_and_one_over_its_time(self, session: Session, box: ChatBox) -> None:
        said = await run_shell(session, "echo hello; exit 4")
        assert "exit code: 4" in said and "hello" in said
        said = await run_shell(session, "echo before; sleep 30", timeout_secs=1)
        assert "timed out after 1s — process group killed" in said and "before" in said
        assert "back" in await run_shell(session, "echo back")

    async def test_a_background_job_is_read_and_stopped(
        self, session: Session, box: ChatBox
    ) -> None:
        mark = f"30.{uuid.uuid4().int}"
        await run_shell(session, f"echo up; sleep {mark}", background=True)
        job = session.shell_jobs.get("job-1")
        assert job is not None
        await _wait_for(lambda: "up" in job.output.read()[0])
        assert _alive(mark)
        await session.shell_jobs.stop_all()
        await _wait_for(lambda: not _alive(mark))
        assert box.ended is None

    async def test_a_command_over_its_time_goes_on_as_a_job(self, session: Session) -> None:
        said = await run_shell(
            session, "sleep 1.3; echo late", timeout_secs=1, on_timeout="background"
        )
        assert "moved to background job job-1" in said
        job = session.shell_jobs.get("job-1")
        assert job is not None
        await _wait_for(lambda: job.status == "exited")
        assert "late" in job.output.read()[0]


class TestLasting:
    async def test_tmp_and_a_server_are_there_for_the_next_command(self, box: ChatBox) -> None:
        await _serve(box)
        name = uuid.uuid4().hex
        assert await _run(box, f"echo 1 > /tmp/{name}") == (0, "")
        assert await _run(box, f"cat /tmp/{name}") == (0, "1\n")
        assert name not in os.listdir("/tmp")

    async def test_two_chats_do_not_see_each_other(self, box: ChatBox, ws: Path) -> None:
        await _serve(box)
        await _run(box, "echo 1 > /tmp/x")
        other = await ChatBox.open(str(ws), _walls(ws))
        try:
            assert (await _run(other, "cat /tmp/x"))[0] != 0
            ask = _python(_ASK.replace("range(100)", "range(1)"), "http://127.0.0.1:8123/")
            assert "refused" in (await _run(other, ask))[1]
        finally:
            await other.close()


class TestForward:
    async def test_the_same_number_on_both_addresses_of_localhost(self, box: ChatBox) -> None:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        await _serve(box, port)
        assert await box.forward(port) == port
        assert await box.forward(port) == port
        for host in ("127.0.0.1", "[::1]", "localhost"):
            assert await asyncio.to_thread(_get, host, port) == b"It runs"
        listening = {
            sock.getsockname()[0]
            for passage, _ in box._passages.values()
            for server in passage._servers
            for sock in server.sockets
        }
        assert listening == {"127.0.0.1", "::1"}

    @pytest.mark.parametrize("address", ["127.0.0.1", "::1"])
    async def test_a_number_in_use_out_here_gets_another(self, box: ChatBox, address: str) -> None:
        with socket.socket(socket.AF_INET6 if ":" in address else socket.AF_INET) as taken:
            taken.bind((address, 0))
            taken.listen()
            port = taken.getsockname()[1]
            await _serve(box, port)
            other = await box.forward(port)
            assert other != port
            assert await asyncio.to_thread(_get, "localhost", other) == b"It runs"

    async def test_a_server_that_listens_on_ipv6_only(self, box: ChatBox) -> None:
        await _serve(box, 8125, "::1")
        port = await box.forward(8125)
        assert await asyncio.to_thread(_get, "127.0.0.1", port) == b"It runs"

    async def test_much_goes_both_ways_whole(self, box: ChatBox) -> None:
        await _serve(box)
        port = await box.forward(8123)
        body = os.urandom(3_000_000)
        answers = await asyncio.gather(
            *(asyncio.to_thread(_get, "localhost", port, body) for _ in range(4))
        )
        assert answers == [body[::-1]] * 4

    async def test_a_server_that_comes_later_and_one_that_never_does(self, box: ChatBox) -> None:
        port = await box.forward(8123)
        with pytest.raises(OSError):
            await asyncio.wait_for(asyncio.to_thread(_get, "localhost", port), 5)
        await _serve(box)
        assert await asyncio.to_thread(_get, "localhost", port) == b"It runs"

    async def test_the_way_in_closes_with_the_box(self, box: ChatBox) -> None:
        await _serve(box)
        port = await box.forward(8123)
        await box.close()
        with pytest.raises(OSError):
            await asyncio.to_thread(_get, "localhost", port)
        with pytest.raises(BoxEnded):
            await box.forward(8124)


class TestEnd:
    async def test_closing_ends_everything_in_it(self, box: ChatBox) -> None:
        mark = f"30.{uuid.uuid4().int}"
        assert (await _run(box, f"setsid sleep {mark} > /dev/null 2>&1 &"))[0] == 0
        proc = await box.start(f"sleep {mark}", ENV)
        await _wait_for(lambda: len(_alive(mark)) >= 2)
        await box.close()
        assert _alive(mark) == []
        assert await proc.communicate() == (b"", b"")
        assert proc.returncode == -signal.SIGKILL
        assert box.ended == "the closed-off space has ended: closed"
        with pytest.raises(BoxEnded):
            await box.start("true", ENV)
        await box.close()  # a second time changes nothing

    async def test_a_command_that_ends_the_runner_ends_the_box(self, box: ChatBox) -> None:
        other = await box.start("sleep 30", ENV)
        killer = await box.start("kill -9 $PPID; sleep 30", ENV)
        assert await other.wait() == await killer.wait() == -signal.SIGKILL
        assert box.ended is not None and "exit" in box.ended
        with pytest.raises(BoxEnded, match="has ended"):
            await box.start("true", ENV)

    async def test_nothing_is_left_of_a_killed_engine(self, ws: Path) -> None:
        mark = f"30.{uuid.uuid4().int}"
        engine = (
            "import asyncio, sys\n"
            f"sys.path[:0] = {[p for p in sys.path if p]!r}\n"
            "from pathlib import Path\n"
            "from tests.test_chat_box import ENV, ChatBox, _walls\n"
            "async def main():\n"
            f"    ws = Path({str(ws)!r})\n"
            "    box = await ChatBox.open(str(ws), _walls(ws))\n"
            f"    await box.start('setsid sleep {mark} & sleep {mark}', ENV)\n"
            "    print('up', flush=True)\n"
            "    await asyncio.sleep(60)\n"
            "asyncio.run(main())\n"
        )
        proc = await asyncio.create_subprocess_exec(
            PY, "-c", engine, stdout=asyncio.subprocess.PIPE, cwd=Path(__file__).parents[1]
        )
        assert proc.stdout is not None
        assert await proc.stdout.readline() == b"up\n"
        await _wait_for(lambda: len(_alive(mark)) >= 2)
        proc.kill()
        await proc.communicate()
        await _wait_for(lambda: not _alive(mark))

    async def test_giving_up_on_a_start_leaves_nothing(self, box: ChatBox, ws: Path) -> None:
        """However far it had come."""
        mark = f"30.{uuid.uuid4().int}"
        opened = set(os.listdir("/proc/self/fd"))
        for steps in range(12):
            task = asyncio.create_task(box.start(f"touch ran-{steps}; exec sleep {mark}", ENV))
            for _ in range(steps):
                await asyncio.sleep(0.0005)
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                box.kill(await task)
        await _wait_for(lambda: not _alive(mark))
        assert await _run(box, "echo on") == (0, "on\n")
        await asyncio.sleep(0.1)
        assert len(set(os.listdir("/proc/self/fd")) - opened) == 0

    async def test_giving_up_on_the_opening_leaves_nothing(self, ws: Path) -> None:
        def ours() -> list[str]:
            return _alive(f"--bind\0{ws}\0{ws}")

        for pause in (0, 0.001, 0.005, 0.02, 0.04):
            task = asyncio.create_task(ChatBox.open(str(ws), _walls(ws)))
            await asyncio.sleep(pause)
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await (await task).close()
            await _wait_for(lambda: not ours())

    async def test_a_box_that_cannot_start_says_what_bubblewrap_said(self, ws: Path) -> None:
        def walls(command: str, bridge: Any, fds: tuple[int, ...]) -> SandboxPlan:
            plan = _walls(ws)(command, bridge, fds)
            at = plan.argv.index("--chdir")
            missing = ["--ro-bind", "/no/such/place", "/tmp/x"]
            return SandboxPlan([*plan.argv[:at], *missing, *plan.argv[at:]], pass_fds=fds)

        with pytest.raises(BoxEnded, match="bwrap: "):
            await ChatBox.open(str(ws), walls)
