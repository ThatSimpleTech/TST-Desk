"""TD-5495: a long output shows its end, and all of it is in a file.

The end of a test run or a build is where the answer is. A long result keeps
the start and the end of each stream and names a file in the chat's scratch
folder that the file tools open.
"""

from __future__ import annotations

import asyncio
import re
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from tests.test_shell_sandbox import needs_bwrap
from tests.test_shell_tools import make_shell_dispatcher
from tstd import shell_sandbox
from tstd.boundary_config import BoundaryConfig
from tstd.full_output import FullOutput
from tstd.session import Session
from tstd.shell_sandbox import SandboxSection
from tstd.tools import ToolDispatcher
from tstd.tools.results import DEFAULT_MAX_RESULT_CHARS
from tstd.tools.search import MAX_FILE_BYTES

SMALL_WINDOW = 4_000  # RESULT_CHAR_FLOOR: what the smallest window leaves
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths and links")


@pytest.fixture
def session(tmp_path: Path) -> Session:
    ws = (tmp_path / "ws").resolve()
    ws.mkdir()
    return Session(str(ws))


def _dispatcher(session: Session, cap: int = DEFAULT_MAX_RESULT_CHARS) -> ToolDispatcher:
    dispatcher = make_shell_dispatcher(Path(session.workspace_path))
    dispatcher.max_result_chars = cap
    return dispatcher


def _script(session: Session, text: str) -> str:
    """A command that runs *text* as a Python file, so nothing needs quoting."""
    path = Path(session.workspace_path) / "script.py"
    path.write_text("import sys, time\n" + text)
    return f'"{sys.executable}" script.py'


async def _shell(session: Session, dispatcher: ToolDispatcher, command: str, **more: Any) -> str:
    result = await dispatcher.dispatch("c1", "shell", {"command": command, **more}, session)
    assert result.status == "success", result.output
    assert len(result.output) <= dispatcher.max_result_chars
    return result.output


def _files(output: str) -> list[Path]:
    """The files the output names."""
    return [Path(p) for p in re.findall(r"output is in (.+?\.txt)", output)]


LONG_RUN = """
for n in range(4000):
    print(f"test {n:05d} ............................... ok")
    print(f"warning {n:05d} ............................. slow", file=sys.stderr)
print("FAILED tests/test_a.py::test_last")
print("the last line of stderr", file=sys.stderr)
sys.exit(1)
"""


@pytest.mark.parametrize("cap", [DEFAULT_MAX_RESULT_CHARS, SMALL_WINDOW])
async def test_a_long_run_shows_both_ends_and_the_exit_code(session: Session, cap: int) -> None:
    dispatcher = _dispatcher(session, cap)
    output = await _shell(session, dispatcher, _script(session, LONG_RUN))

    assert "exit code: 1" in output
    stdout, stderr = output.split("── stdout ──\n")[1].split("── stderr ──\n")
    assert stdout.startswith("test 00000 ")
    assert "FAILED tests/test_a.py::test_last" in stdout
    assert stderr.rstrip().endswith("the last line of stderr")

    out_file, err_file = _files(output)
    assert out_file.parent == err_file.parent == session.scratch_path
    assert len(out_file.read_text().splitlines()) == 4001
    assert len(err_file.read_text().splitlines()) == 4001


async def test_the_file_tools_open_the_saved_output_without_asking(session: Session) -> None:
    dispatcher = _dispatcher(session, SMALL_WINDOW)
    output = await _shell(session, dispatcher, _script(session, LONG_RUN))
    saved = str(_files(output)[0])

    async def never_asked(*_: Any) -> Any:
        raise AssertionError("reading the saved output must not ask")

    dispatcher.approval_handler = never_asked
    read = await dispatcher.dispatch(
        "c2", "fs_read", {"path": saved, "offset": 2000, "limit": 1}, session
    )
    assert "2000: test 01999 " in read.output
    found = await dispatcher.dispatch(
        "c3",
        "fs_grep",
        {"path": saved, "pattern": "test 02345", "output_mode": "content"},
        session,
    )
    assert ":2346: test 02345 " in found.output


async def test_a_short_stderr_is_kept_whole_beside_a_long_stdout(session: Session) -> None:
    command = _script(session, "print('x\\n' * 60000)\nprint('E' * 1500, file=sys.stderr)")
    output = await _shell(session, _dispatcher(session, SMALL_WINDOW), command)
    assert "E" * 1500 in output
    assert len(_files(output)) == 1


async def test_an_output_that_fits_is_left_alone_and_saved_nowhere(session: Session) -> None:
    output = await _shell(session, _dispatcher(session), _script(session, "print('x' * 40000)"))
    assert "x" * 40000 in output and "truncated" not in output
    assert list(session.scratch_path.iterdir()) == []


async def test_the_saved_output_has_its_secrets_scrubbed(session: Session) -> None:
    """Also one on the line where a block of the file ends, and a key over two blocks."""
    body = "MIIEpAIBAAKCAQEA" + "Ab3dEf7hIj1lMn0p" * 3
    text = f"""
key = ["-----BEGIN RSA PRIVATE KEY-----"] + ["{body}"] * 24 + ["-----END RSA PRIVATE KEY-----"]
for n in range(3000):
    print(f"{{n}} " + "." * 60)
    print("GITHUB_TOKEN=ghp_" + "a1B2c3D4e5F6g7H8i9J0" * 2)
    if n % 50 == 0:
        print("\\n".join(key))
print("done")
"""
    output = await _shell(session, _dispatcher(session), _script(session, text))
    saved = _files(output)[0].read_text()
    assert saved.rstrip().endswith("done")
    assert "2999 ...." in saved
    assert "ghp_" not in saved
    assert "Ab3dEf7hIj1lMn0p" not in saved
    assert "[REDACTED]" in saved


async def test_an_output_with_nul_bytes_can_still_be_read(session: Session) -> None:
    dispatcher = _dispatcher(session, SMALL_WINDOW)
    command = _script(session, "print('\\0'.join(f'name {n}' for n in range(3000)))")
    saved = _files(await _shell(session, dispatcher, command))[0]
    read = await dispatcher.dispatch("c2", "fs_read", {"path": str(saved)}, session)
    assert "name 0" in read.output


@needs_bwrap
async def test_a_sandboxed_command_saves_its_output_too(session: Session) -> None:
    """The sandbox keeps ``.tst`` read-only for the command, not for the engine."""
    session.boundary_config = BoundaryConfig(sandbox=SandboxSection(enabled=True))
    output = await _shell(session, _dispatcher(session), _script(session, LONG_RUN))
    assert shell_sandbox.note() in output
    assert [len(p.read_text().splitlines()) for p in _files(output)] == [4001, 4001]


async def test_a_big_file_can_be_searched_by_its_name(session: Session) -> None:
    """fs_grep passes over a big file it comes across, not one it is asked for."""
    command = _script(session, "print(('z' * 99 + '\\n') * 25000 + 'the needle')")
    dispatcher = _dispatcher(session)
    (saved,) = _files(await _shell(session, dispatcher, command))
    assert saved.stat().st_size > MAX_FILE_BYTES
    found = await dispatcher.dispatch(
        "c2", "fs_grep", {"pattern": "needle", "path": str(saved)}, session
    )
    assert found.status == "success"
    assert saved.name in found.output


_KEY = "sk-ant-api03-" + "Ab3dE5fG7h" * 9


@pytest.mark.parametrize("named", [False, True], ids=["a long line", "a file being read"])
async def test_a_key_is_not_split_where_a_line_is_cut(session: Session, named: bool) -> None:
    """TD-5495: the two halves of a key are not a key to the scrubber."""
    full = FullOutput(session.scratch_path, "shell-stdout")
    if named:
        await full.save(ended=False)
    before = "x " * ((10_000 if named else 1024 * 1024) // 2)
    await full.add(before + _KEY[:19])
    await full.add(_KEY[19:] + " and more")
    assert await full.save(ended=True) is None
    text = full.path.read_text()
    assert _KEY[19:] not in text and _KEY[:19] not in text
    assert text.startswith(before) and text.endswith(" and more")


async def test_a_line_that_never_ends_is_saved_as_it_grows(session: Session) -> None:
    full = FullOutput(session.scratch_path, "job-1")
    assert await full.save(ended=False) is None
    assert full.path.read_text() == ""  # its name was given out
    for _ in range(5):
        await full.add("." * 10_000)
    assert 40_000 < len(full.path.read_text()) < 50_000
    await full.finish()
    assert full.path.read_text() == "." * 50_000


async def test_a_file_named_before_its_first_line_ends_is_complete_later(
    session: Session,
) -> None:
    full = FullOutput(session.scratch_path, "job-1")
    await full.add("no line end yet")
    assert await full.save(ended=False) is None
    assert full.path.exists()
    await full.finish()
    assert full.path.read_text() == "no line end yet"


async def test_a_reader_that_is_cancelled_leaves_no_gap(session: Session) -> None:
    """Stopping a command cancels its readers, maybe while a block is written."""
    full = FullOutput(session.scratch_path, "shell-stdout")
    started, release = threading.Event(), threading.Event()

    def busy() -> None:
        started.set()
        release.wait(10)

    loop = asyncio.get_running_loop()
    pool = ThreadPoolExecutor(max_workers=1)
    loop.set_default_executor(pool)  # one thread, held: the write has to queue
    held = loop.run_in_executor(None, busy)
    assert started.wait(10)
    reader = asyncio.create_task(full.add("first\n" * 20_000))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    reader.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reader
    release.set()
    await held
    await full.add("second\n")
    assert await full.save(ended=True) is None
    assert full.path.read_text() == "first\n" * 20_000 + "second\n"


@posix_only
@pytest.mark.parametrize("part", [".tst/scratch", "the chat's folder"])
async def test_a_linked_folder_is_not_followed_out_of_the_workspace(
    session: Session, tmp_path: Path, part: str
) -> None:
    """A command can swap a folder for a link; the engine must not write through it."""
    outside = tmp_path / "outside"
    (outside / session.scratch_path.name).mkdir(parents=True)
    folder = session.scratch_path if part != ".tst/scratch" else session.scratch_path.parent
    swap = f"""
import os, shutil
shutil.rmtree({str(folder)!r})
os.symlink({str(outside)!r}, {str(folder)!r})
"""
    output = await _shell(session, _dispatcher(session), _script(session, swap + LONG_RUN))
    assert "could not be saved" in output
    assert "FAILED tests/test_a.py::test_last" in output
    assert [p for p in outside.rglob("*") if p.is_file()] == []


# ── Background jobs ──────────────────────────────────────────────────────


async def _job_output(session: Session, dispatcher: ToolDispatcher, **more: Any) -> str:
    more.setdefault("job_id", "job-1")
    result = await dispatcher.dispatch("r", "shell_job_output", more, session)
    assert result.status == "success", result.output
    assert len(result.output) <= dispatcher.max_result_chars
    return result.output


async def _ended(session: Session, job_id: str = "job-1") -> None:
    job = session.shell_jobs.get(job_id)
    assert job is not None and job.watcher is not None
    await asyncio.wait_for(asyncio.shield(job.watcher), timeout=30)


@pytest.mark.parametrize("cap", [DEFAULT_MAX_RESULT_CHARS, SMALL_WINDOW])
async def test_a_long_job_shows_its_end_and_names_the_file(session: Session, cap: int) -> None:
    dispatcher = _dispatcher(session, cap)
    await _shell(session, dispatcher, _script(session, LONG_RUN), background=True)
    await _ended(session)

    output = await _job_output(session, dispatcher)
    assert "job-1: exited with code 1" in output
    assert "FAILED tests/test_a.py::test_last" in output
    assert "the last line of stderr" in output
    (saved,) = _files(output)
    assert saved.parent == session.scratch_path
    assert len(saved.read_text().splitlines()) == 8002
    assert "(none)" in await _job_output(session, dispatcher)


@pytest.mark.parametrize("early", [True, False])
@pytest.mark.parametrize("buried", ["stdout", "stderr"])
async def test_the_end_of_a_buried_stream_is_shown_once(
    session: Session, buried: str, early: bool
) -> None:
    """A job's streams are one text, so a long end of one can push out the other's."""
    dispatcher = _dispatcher(session, SMALL_WINDOW)
    text = f"""
first, last = sys.{buried}, sys.{"stderr" if buried == "stdout" else "stdout"}
print({"''" if early else "'.' * 5000"} + "oh no", file=first, flush=True)
time.sleep(0.2)
print("fine\\n" * 5000, file=last)
"""
    await _shell(session, dispatcher, _script(session, text), background=True)
    await _ended(session)
    output = await _job_output(session, dispatcher)
    assert output.count("oh no") == 1, output
    assert (f"the end of {buried}" in output) is not early


async def test_a_small_window_loses_nothing_a_job_printed(session: Session) -> None:
    """A page over the cap used to be cut after the job had marked it read."""
    dispatcher = _dispatcher(session, SMALL_WINDOW)
    command = _script(session, "for n in range(500): print(f'line {n:04d} ..........')")
    await _shell(session, dispatcher, command, background=True)
    await _ended(session)
    output = await _job_output(session, dispatcher)
    assert "line 0000 " in output and "line 0499 " in output
    assert "line 0250 " in _files(output)[0].read_text()


async def test_a_jobs_file_keeps_up_once_it_was_named(session: Session) -> None:
    dispatcher = _dispatcher(session, SMALL_WINDOW)
    go = Path(session.workspace_path) / "go"
    text = """
import os
print("early\\n" * 5000, flush=True)
while not os.path.exists("go"): time.sleep(0.01)
print("later", flush=True)
while os.path.exists("go"): time.sleep(0.01)
print("the end", end="")
"""
    await _shell(session, dispatcher, _script(session, text), background=True)
    for _ in range(500):
        if session.shell_jobs.list()[0].output.unread > 25_000:
            break
        await asyncio.sleep(0.01)
    (saved,) = _files(await _job_output(session, dispatcher))
    go.touch()
    for _ in range(500):
        if saved.read_text().endswith("later\n"):
            break
        await asyncio.sleep(0.01)
    assert saved.read_text().endswith("later\n")
    go.unlink()
    await _ended(session)
    assert saved.read_text().endswith("the end")


async def test_a_command_moved_to_a_job_saves_what_it_printed_first(session: Session) -> None:
    dispatcher = _dispatcher(session, SMALL_WINDOW)
    command = _script(session, "print('first\\n' * 5000, flush=True)\ntime.sleep(60)")
    output = await _shell(session, dispatcher, command, timeout_secs=2, on_timeout="background")
    assert "moved to background job job-1" in output
    assert _files(output)[0].read_text().count("first") == 5000
    await session.shell_jobs.stop_all()
