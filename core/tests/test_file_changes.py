"""Which calls changed files, by what the files hold (TD-5561)."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tstd import file_changes
from tstd.file_changes import FileChanges
from tstd.session import Session
from tstd.shell_edits import line_writes
from tstd.step_checks import StepChecks
from tstd.tools.results import ToolResult
from tstd.work_checks import WorkChecks

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX command lines")

Call = tuple[str, dict[str, Any]]


def _sh(command: str) -> Call:
    return "shell", {"command": command}


@pytest.fixture
def work(tmp_path: Path) -> Path:
    root = tmp_path / "work"
    (root / "src").mkdir(parents=True)
    (root / "src/a.py").write_text("a")
    (root / "b.txt").write_text("a")
    (root / "old.log").write_text("old")
    return root


async def _seen(root: Path, calls: list[Call], run: Callable[[], Any]) -> FileChanges:
    changes = FileChanges()
    await changes.before(calls, root)
    run()
    await changes.after(calls)
    return changes


#: A command line, the files it leaves with a new content, and whether it changed the work.
LINES = {
    "redirect": ("echo x > out.txt", ["out.txt"], True),
    "redirect-of-the-same": ("echo x > out.txt", [], False),
    "in-its-own-folder": ("cd src && echo x > a.py", ["src/a.py"], True),
    "another-file": ("cd src && echo x > a.py", ["b.txt"], False),
    "copy": ("cp src/a.py c.py", ["c.py"], True),
    "copy-into-a-folder": ("cp b.txt src", ["src/b.txt"], True),
    "copy-of-the-same": ("cp src/a.py b.txt", [], False),
    "sed": ("sed -i s/a/b/ src/a.py", ["src/a.py"], True),
    "sed-with-a-glob": ("sed -i s/a/b/ src/*.py", ["src/a.py"], True),
    "sed-that-finds-nothing": ("sed -i s/q/b/ src/a.py", [], False),
    "tee": ("echo x | tee out.txt", ["out.txt"], True),
    "scratch": ("echo x > .tst/scratch/out.txt", [".tst/scratch/out.txt"], False),
    "temp-folder": ('echo x > "$TMPDIR/out.txt"', [], False),
    "made-temp-folder": ('out=$(mktemp); echo x > "$out"', [], False),
    "inline-code": ("python3 -c \"open('b.txt', 'w').write('x')\"", ["b.txt"], True),
    # It does not say which files, so it counts each time.
    "git-checkout": ("git checkout .", [], True),
    "unpacks": ("tar xf a.tar", [], True),
    "copies-a-folder": ("cp -r src copy", [], True),
    "its-name-is-not-known": ('echo x > "$out"', [], True),
    # What a check or a server prints is no edit.
    "log-of-a-check": ("pytest -q > out.txt", ["out.txt"], False),
    "pipe-after-a-check": ("pytest -q | tee out.txt", ["out.txt"], False),
}


@pytest.mark.parametrize(("command", "written", "changed"), LINES.values(), ids=LINES)
async def test_a_command_changed_the_work(
    work: Path, command: str, written: list[str], changed: bool
) -> None:
    def run() -> None:
        for name in written:
            (work / name).parent.mkdir(parents=True, exist_ok=True)
            (work / name).write_text("new")

    changes = await _seen(work, [_sh(command)], run)
    assert changes.by_command(command, work).changes is changed


async def test_a_file_taken_away_is_a_change_and_one_made_again_is_none(work: Path) -> None:
    command = "rm -f old.log none.log"
    gone = await _seen(work, [_sh(command)], (work / "old.log").unlink)
    assert gone.by_command(command, work).changes
    again = await _seen(work, [_sh(command)], lambda: None)
    assert not again.by_command(command, work).changes
    (work / "old.log").write_text("old")
    made = await _seen(work, [_sh(command)], lambda: (work / "old.log").write_text("new"))
    assert not made.by_command(command, work).changes


def _git(root: Path, *args: str) -> None:
    who = ("-c", "user.name=T", "-c", "user.email=t@example.com")
    subprocess.run(["git", *who, *args], cwd=root, check=True, capture_output=True)


#: Each takes away `src/a.py`, which git keeps, and does not say so.
TAKES = [
    "find . -name a.py -delete",
    "ls src/a.py | xargs rm",
    "python3 -c 'import os; os.remove(\"src/a.py\")'",
    "bash clean.sh",
    "make clean",
    "for f in src/*.py; do rm $f; done",
    "pytest -q && bash clean.sh",
    "pytest -q; find src -type f -delete",
]


@pytest.mark.parametrize("command", TAKES)
async def test_a_kept_file_that_a_command_takes_away_without_a_word(
    work: Path, command: str
) -> None:
    """TD-5605: only `rm`, `git rm` and `mv` were seen to take a file away."""
    _git(work, "init", "-q")
    _git(work, "add", "-A")
    gone = await _seen(work, [_sh(command)], (work / "src/a.py").unlink)
    edits = gone.by_command(command, work)
    assert edits.after == (str(work / "src/a.py"),)
    assert edits.changes and all(name[0] != "pytest" for name in edits.untouched)
    # It was gone before: the command did nothing to it.
    again = await _seen(work, [_sh(command)], lambda: None)
    assert not again.by_command(command, work).after
    # Of a file that git does not keep nobody says anything.
    other = await _seen(work, [_sh(command)], (work / "new.txt").touch)
    assert not other.by_command(command, work).after


async def test_a_kept_file_is_named_once_and_only_when_it_is_gone(work: Path) -> None:
    _git(work, "init", "-q")
    _git(work, "add", "-A")
    folder = "rm -rf src; echo $?"
    gone = await _seen(work, [_sh(folder)], lambda: shutil.rmtree(work / "src"))
    assert gone.by_command(folder, work).after == ("src",)
    # git forgets it, and the file stays.
    script = "bash forget.sh"
    kept = await _seen(work, [_sh(script)], lambda: _git(work, "rm", "-q", "--cached", "b.txt"))
    assert not kept.by_command(script, work).changes
    # A line that only looks or that checks asks git for nothing.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("tstd.file_changes._there", None)
        for line in ("ls src", "pytest -q", "git status && git add -A", "mkdir -p a; cp b.txt a"):
            await _seen(work, [_sh(line)], lambda: None)


async def test_a_tool_that_writes_the_same_changes_nothing(work: Path) -> None:
    call: Call = ("fs_write", {"path": "b.txt", "content": "a"})
    same = await _seen(work, [call], lambda: (work / "b.txt").write_text("a"))
    assert not same.by_tool("b.txt", work)
    other = await _seen(work, [call], lambda: (work / "b.txt").write_text("b"))
    assert other.by_tool("b.txt", work)
    # With nothing read before it, a write counts.
    assert FileChanges().by_tool("b.txt", work)


async def test_a_file_is_new_when_nothing_was_there_before(work: Path) -> None:
    def run() -> None:
        for file in ("b.txt", "c.txt", "d.txt"):
            (work / file).write_text("new")

    calls = [_sh("echo new > c.txt"), ("fs_write", {"path": "b.txt"}), _sh("echo new > b.txt")]
    changes = await _seen(work, calls, run)
    assert changes.made("c.txt", work) and changes.made(str(work / "c.txt"), work)
    assert not changes.made("b.txt", work)
    assert not changes.made("d.txt", work)  # no call named it, so nobody read what was there


async def test_a_script_that_changes_an_edited_file_is_found_out(work: Path) -> None:
    changes = FileChanges()
    changes.by_tool("b.txt", work)
    script = _sh("python3 build.py")
    for text, found in (("b", True), ("b", False)):
        await changes.before([script], work)
        (work / "b.txt").write_text(text)
        await changes.after([script])
        assert changes.by_command("python3 build.py", work).changes is found
        assert changes.unsaid(script[1]) == ((str(work / "b.txt"),) if found else ())
    # The file tool in the same reply says that it writes it, unless it came back unrun.
    write: Call = ("fs_write", {"path": "b.txt"})
    for text, ran in (("c", [script, write]), ("d", [script])):
        await changes.before([script, write], work)
        (work / "b.txt").write_text(text)
        await changes.after(ran)
        assert bool(changes.unsaid(script[1])) is (write not in ran)


async def test_a_file_that_is_gone_or_unreadable_stops_nothing(work: Path) -> None:
    (work / "loop").symlink_to("loop")
    command = "cp b.txt loop; cp none.txt 'a\\0b'; echo x > src"
    changes = await _seen(work, [_sh(command)], lambda: None)
    assert not changes.by_command(command, work).changes


# ── What is read again ───────────────────────────────────────────────────


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, bool]]:
    """Each file read, and whether that held up the thread that serves all chats."""
    found: list[tuple[str, bool]] = []
    read_bytes = Path.read_bytes

    def read(path: Path) -> bytes:
        found.append((path.name, threading.current_thread() is threading.main_thread()))
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", read)
    return found


def _later(monkeypatch: pytest.MonkeyPatch) -> None:
    """Three seconds pass."""
    now = time.time_ns
    monkeypatch.setattr(file_changes.time, "time_ns", lambda: now() + 3_000_000_000)


async def test_a_file_that_did_not_change_is_not_read_again(
    work: Path, monkeypatch: pytest.MonkeyPatch, reads: list[tuple[str, bool]]
) -> None:
    changes = FileChanges()
    changes.by_tool("b.txt", work)

    async def batch(command: str) -> list[tuple[str, bool]]:
        reads.clear()
        await changes.before([_sh(command)], work)
        await changes.after([_sh(command)])
        return list(reads)

    just_written = await batch("true")
    assert just_written == [("b.txt", False)] * 2  # the next write may leave the same times
    _later(monkeypatch)
    assert await batch("true") == [("b.txt", False)]
    assert await batch("true") == []


async def test_a_change_that_keeps_size_and_time_is_seen(
    work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file, script = work / "b.txt", _sh("python3 build.py")
    changes = FileChanges()
    changes.by_tool("b.txt", work)
    _later(monkeypatch)
    for text in ("b", "c"):
        await changes.before([script], work)
        was = file.stat()
        await asyncio.sleep(0.05)  # longer than a tick of the disk's clock
        file.write_text(text)
        os.utime(file, ns=(was.st_atime_ns, was.st_mtime_ns))
        await changes.after([script])
        assert (file.stat().st_size, file.stat().st_mtime_ns) == (was.st_size, was.st_mtime_ns)
        assert changes.changed(file)


async def test_a_file_just_written_is_read_though_its_stamp_is_the_same(
    work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = time.time_ns()
    monkeypatch.setattr(file_changes, "_stamp", lambda found: (1, 1, found.st_size, now, now))
    script = _sh("python3 build.py")
    changes = FileChanges()
    changes.by_tool("b.txt", work)
    await changes.before([script], work)
    (work / "b.txt").write_text("b")
    await changes.after([script])
    assert changes.changed(work / "b.txt")


async def test_what_a_command_wrote_is_read_beside_the_chats(
    work: Path, reads: list[tuple[str, bool]]
) -> None:
    changes = FileChanges()
    checks = StepChecks(Session(str(work)), changes)
    name, arguments = _sh("sed -i s/a/b/ src/*.py b.txt")
    await changes.before([(name, arguments)], work)
    for file in (work / "src/a.py", work / "b.txt"):
        file.write_text("b")
    await changes.after([(name, arguments)])
    checks.track([(name, arguments, ToolResult("1", name, "success", "exit code: 0"))], work)
    assert checks.unchecked and checks.changes
    assert sorted(reads) == [("a.py", False)] * 2 + [("b.txt", False)] * 2


def test_the_words_of_a_line_say_what_it_writes(tmp_path: Path) -> None:
    line = "cd web && cp a b && npm test > log.txt; rm log.txt"
    written = line_writes(line, tmp_path)
    # What the test prints is no edit.
    assert [(w.at, w.file, w.gone) for w in written.writes] == [
        (1, "web/b", False),
        (3, "web/log.txt", True),
    ]
    assert list(written.checks) == [2]
    several = line_writes("cat a > b 2>&1; ls 2> /dev/null; tee c >> d", tmp_path)
    assert [(w.at, w.file) for w in several.writes] == [(0, "b"), (2, "d"), (2, "c")]
    assert not line_writes("npm run dev > dev.log 2>&1 &", tmp_path).writes


async def test_what_a_script_changed_is_looked_up_beside_the_chats(
    work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TD-5574: after 5,000 changed files every chat stood still for half a second."""
    names = [f"src/{n}.txt" for n in range(20)]
    checks = WorkChecks(Session(str(work)))
    for name in names:
        (work / name).write_text("a")
        checks.files.by_tool(name, work)
    call, on_the_loop = _sh("python change_all.py"), []
    real = os.path.realpath

    def realpath(path: Any, **more: Any) -> Any:
        if threading.current_thread() is threading.main_thread():
            on_the_loop.append(str(path))
        return real(path, **more)

    await checks.files.before([call], work)
    for name in names:
        (work / name).write_text("b")
    monkeypatch.setattr(file_changes.os.path, "realpath", realpath)
    await checks.files.after([call])
    checks.track([(*call, ToolResult("c", "shell", "success", "exit code: 0"))], work)
    assert (checks.edits, on_the_loop) == (20, [])
