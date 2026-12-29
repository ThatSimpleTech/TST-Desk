"""The undo store after ``kill -9`` and on a full disk (TD-5585).

``tests.undo_kill`` kills at every step; a few of them run here each time, the
whole row was run when this was built.
"""

from __future__ import annotations

import errno
import os
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.undo_kit import Project
from tstd.undo_store import CannotPutBack, close_all

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="needs fork and kill -9")
CORE = Path(__file__).parents[1]


@pytest.fixture
def project(tmp_path: Path) -> Iterator[Project]:
    p = Project(tmp_path)
    yield p
    close_all(p.data)


@posix_only
@pytest.mark.parametrize(
    ("scenario", "stride"),
    [("first", 211), ("call", 257), ("copy", 83), ("back", 307), ("free", 23)],
)
def test_killed_at_any_step(tmp_path: Path, scenario: str, stride: int) -> None:
    first = 1 + os.getpid() % stride
    run = subprocess.run(
        [sys.executable, "-m", "tests.undo_kill", scenario, str(tmp_path), str(first), str(stride)],
        cwd=CORE,
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stderr[-3000:]


@posix_only
def test_killed_while_putting_back_five_thousand_files(project: Project) -> None:
    """The case the critic asked for, by a real kill from outside, and then the same call again."""
    for i in range(5_000):
        project.write(f"d{i % 50}/f{i}", f"content {i}\n")
    was = project.snapshot()
    start = project.turn()
    end = project.shell("rm -rf d*")
    paths = [c.path for c in project.changed(start, end)]
    assert len(paths) == 5_000
    close_all(project.data)
    script = (
        "import sys; from pathlib import Path; from tstd.undo_store import UndoStore\n"
        "s = UndoStore.for_project(Path(sys.argv[1]), Path(sys.argv[2])); a = int(sys.argv[3])\n"
        "s.put_back('A', 9, a, [c.path for c in s.changed(a, a + 2)])"
    )
    child = subprocess.Popen(
        [sys.executable, "-c", script, str(project.data), str(project.top), str(start)], cwd=CORE
    )
    until = time.monotonic() + 60
    while not (project.top / "d2").exists() and child.poll() is None:
        assert time.monotonic() < until
    child.send_signal(signal.SIGKILL)
    assert child.wait() == -signal.SIGKILL
    assert 0 < len(project.snapshot()) < len(was)

    done = project.store.put_back("A", 10, start, paths)
    assert not done.not_done and project.snapshot() == was
    assert project.changed(start, done.after or 0) == []
    assert {c.by for c in project.changed(end, done.after or 0)} == {"this"}


# ── A full disk ──────────────────────────────────────────────────────────


@posix_only
def test_a_full_disk_stops_nothing_and_loses_nothing(project: Project) -> None:
    """A real limit on how long a file may get stands in for the disk's end."""
    import resource

    project.write("a.txt", "one\n")
    start = project.turn()
    held = project.store._held
    assert held is not None
    small = held.folder / "small" / "000001"
    was = small.stat().st_size
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    before = signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    project.write("b.bin", os.urandom(1_500_000).hex())  # packed, and too long all the same
    resource.setrlimit(resource.RLIMIT_FSIZE, (1_000_000, hard))
    try:
        assert project.store.point("A", 2, "before", "c") is None
        assert project.store.why_off()
        with pytest.raises(CannotPutBack):
            project.store.put_back("A", 3, start, ["a.txt"])
        assert small.stat().st_size == was  # what was written halfway is cut off
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))
        signal.signal(signal.SIGXFSZ, before)
    end = project.point("after", "c")
    assert project.store.why_off() is None
    assert project.changes(start, end) == {"b.bin": ("added", "unsure")}
    assert project.store.read(start, "a.txt") == b"one\n"


@pytest.mark.parametrize("where", ["pack", "index", "link", "copy"])
def test_the_disk_gets_full_at_each_place(
    project: Project, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    from tstd import undo_big, undo_pack
    from tstd.undo_index import Index

    def full(*args: object, **kwargs: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(undo_big, "BIG_BYTES", 100_000)
    monkeypatch.setattr(undo_big, "clone", lambda source, target: False)
    project.write("a.txt", "one\n")
    project.write("film", os.urandom(150_000))
    was = project.snapshot()
    start = project.turn()

    def work() -> None:
        project.write("a.txt", "two\n")
        os.replace(project.write("new", os.urandom(150_000)), project.top / "film")

    with monkeypatch.context() as patch:
        if where == "pack":
            patch.setattr(undo_pack.Pack, "_append", full)
        elif where == "index":
            patch.setattr(Index, "enter", full)
        else:
            patch.setattr(os, "link", full)
            patch.setattr(undo_big, "room_for", lambda folder, size: where == "copy")
            if where == "copy":
                patch.setattr(undo_big, "full_copy", full)
        project.store.point("A", 2, "before", "c")
        work()
        after = project.store.point("A", 3, "after", "c")
        assert (after is None) == (where != "link")
        assert project.store.why_off() == (None if where == "link" else "the disk is full")
    end = project.turn()
    paths = [c.path for c in project.changed(start, end)]
    assert paths == ["a.txt", "film"]
    done = project.store.put_back("A", 9, start, paths)
    if where == "link":  # the present film could not be kept, so it isn't written over
        assert set(done.not_done) <= {"film"}
    else:
        assert not done.not_done and project.snapshot() == was


def test_a_project_that_does_not_fit(project: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    """What was taken in goes again, and not every command fills the disk anew."""
    from tstd import undo_pack

    for i in range(20):
        project.write(f"photo{i}", os.urandom(10_000))
    monkeypatch.setattr(undo_pack, "BATCH_BYTES", 30_000)
    append, tries = undo_pack.Pack._append, [0]

    def fills_up(self: undo_pack.Pack, body: bytes) -> None:
        tries[0] += 1
        if self._end > 100_000:
            raise OSError(errno.ENOSPC, "No space left on device")
        append(self, body)

    free = [10**9]
    monkeypatch.setattr(undo_pack.Pack, "_append", fills_up)
    monkeypatch.setattr("tstd.undo_points.shutil.disk_usage", lambda folder: _Usage(free[0]))
    assert project.store.point("A", 1, "turn", "") is None
    held = project.store._held
    assert held is not None and not list((held.folder / "small").iterdir())
    first = tries[0]
    for n in range(5):
        assert project.store.point("A", n, "before", str(n)) is None
        assert project.store.why_off() == "the disk is full"
    assert tries[0] == first
    assert project.store.point("A", 1, "turn", "") is None and tries[0] > first
    monkeypatch.setattr(undo_pack.Pack, "_append", append)
    free[0] = 2 * 10**9
    assert project.store.point("A", 9, "before", "9") is not None


class _Usage:
    def __init__(self, free: int) -> None:
        self.free, self.total = free, 10**12


def test_a_disk_that_gets_full_while_putting_back(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tstd.undo_back import write_bytes

    for i in range(10):
        project.write(f"f{i}", f"one {i}")
    was = project.snapshot()
    start = project.turn()

    def work() -> None:
        for i in range(10):
            project.write(f"f{i}", f"two {i}")

    project.call(work)
    left = [4]

    def fills_up(data: bytes) -> object:
        left[0] -= 1
        if left[0] >= 0:
            return write_bytes(data)

        def full(target: bytes) -> bool:
            Path(os.fsdecode(target)).write_bytes(data[:2])
            raise OSError(errno.ENOSPC, "No space left on device")

        return full

    monkeypatch.setattr("tstd.undo_put_back.write_bytes", fills_up)
    done = project.store.put_back("A", 9, start, list(was))
    assert len(done.written) == 4 and len(done.not_done) == 6
    assert set(done.not_done.values()) == {"No space left on device"}
    texts = {project.text(f"f{i}") for i in range(10)}
    assert texts == {f"one {i}" for i in range(4)} | {f"two {i}" for i in range(4, 10)}
    monkeypatch.undo()
    project.store.put_back("A", 10, start, list(was))
    assert project.snapshot() == was
