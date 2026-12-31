"""Big files in the undo store: linked at once, copied behind the scenes (TD-5585)."""

from __future__ import annotations

import errno
import os
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from tests.undo_kit import Project
from tstd import undo_big, undo_clone
from tstd.undo_big import clone
from tstd.undo_store import close_all

SIZE = 200_000


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Project]:
    """A project in which 100 kB is big, on a disk with room and without clones."""
    monkeypatch.setattr(undo_big, "BIG_BYTES", 100_000)
    monkeypatch.setattr(undo_big, "room_for", lambda folder, size: True)
    monkeypatch.setattr(undo_big, "clone", lambda source, target: False)
    p = Project(tmp_path)
    p.write("film.mp4", os.urandom(SIZE))
    p.write("small.txt", "s")
    yield p
    close_all(p.data)


def bigs(p: Project) -> list[Path]:
    return sorted((p.store.room.folder / "packs" / p.store._pack / "big").iterdir())


def settle(p: Project) -> None:
    assert p.store.room.copier.settle(30)


@pytest.fixture
def no_copies(project: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    """The disk has less than a tenth free: links only."""
    monkeypatch.setattr(undo_big, "room_for", lambda folder, size: False)


@pytest.mark.parametrize("copied", [True, False], ids=["copied", "linked"])
@pytest.mark.parametrize("command", ["delete", "move", "replace"])
def test_a_big_file_comes_back(
    project: Project, monkeypatch: pytest.MonkeyPatch, copied: bool, command: str
) -> None:
    if not copied:
        monkeypatch.setattr(undo_big, "room_for", lambda folder, size: False)
    was = project.snapshot()
    start = project.turn()
    if copied:
        settle(project)
    film = project.top / "film.mp4"

    def work() -> None:
        if command == "delete":
            film.unlink()
        elif command == "move":
            (project.top / "films").mkdir()
            film.rename(project.top / "films" / "one.mp4")
        else:
            (project.top / "new").write_bytes(b"n" * SIZE)
            os.replace(project.top / "new", film)

    end = project.call(work)
    changed = project.changed(start, end)
    assert {c.path: c.lost for c in changed}["film.mp4"] is None
    done = project.store.put_back("A", 9, start, [c.path for c in changed])
    assert not done.not_done and project.snapshot() == was
    if command == "move":
        settle(project)
        assert len(bigs(project)) == 1  # the same file under another name: kept once


def test_a_copy_takes_the_links_place(project: Project) -> None:
    project.turn()
    settle(project)
    (kept,) = bigs(project)
    assert kept.stat().st_nlink == 1
    assert kept.stat().st_ino != (project.top / "film.mp4").stat().st_ino
    unchanged = project.call(lambda: None)
    assert project.changed(unchanged - 1, unchanged) == [] and len(bigs(project)) == 1


@pytest.mark.usefixtures("no_copies")
def test_written_over_before_its_copy_is_named_and_never_put_back(project: Project) -> None:
    start = project.turn()

    def in_place() -> None:
        with open(project.top / "film.mp4", "r+b") as film:
            film.write(b"other")

    end = project.call(in_place)
    (change,) = project.changed(start, end)
    assert (change.path, change.by, change.lost) == ("film.mp4", "this", "overwritten")
    assert project.store.read(start, "film.mp4") is None
    now = project.snapshot()
    done = project.store.put_back("A", 9, start, ["film.mp4"])
    assert done.not_done == {"film.mp4": "overwritten"} and project.snapshot() == now


def test_written_over_after_its_copy_comes_back(project: Project) -> None:
    was = project.snapshot()
    start = project.turn()
    settle(project)

    def in_place() -> None:
        with open(project.top / "film.mp4", "r+b") as film:
            film.write(b"other")

    project.call(in_place)
    project.store.put_back("A", 9, start, ["film.mp4"])
    assert project.snapshot() == was
    settle(project)
    project.call(in_place)  # what was put back is covered like any other file
    project.store.put_back("A", 9, start, ["film.mp4"])
    assert project.snapshot() == was


def test_a_file_that_changes_during_its_copy(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    copy, film = undo_big.full_copy, project.top / "film.mp4"

    def meanwhile(source: bytes, target: Path, st: os.stat_result, stopped: object) -> object:
        with open(film, "r+b") as handle:
            handle.write(b"other")
        return copy(source, target, st, lambda: False)

    monkeypatch.setattr(undo_big, "full_copy", meanwhile)
    start = project.turn()
    settle(project)
    end = project.call(lambda: None)
    (change,) = project.changed(start, end)
    assert change.lost == "overwritten"
    settle(project)
    assert not [p for p in bigs(project) if p.suffix == ".half"]


@pytest.mark.usefixtures("no_copies")
def test_without_room_and_without_links_a_big_file_is_named(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_links(*args: object, **kwargs: object) -> None:
        raise OSError(errno.EXDEV, "another disk")

    monkeypatch.setattr(os, "link", no_links)
    start = project.turn()
    end = project.call(lambda: (project.top / "film.mp4").unlink())
    (change,) = project.changed(start, end)
    assert change.lost == "room"
    kept = project.store.look(start, "film.mp4")
    assert kept is not None and kept.size == SIZE


def test_on_another_disk_it_is_copied_before_the_command(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_links(*args: object, **kwargs: object) -> None:
        raise OSError(errno.EXDEV, "another disk")

    monkeypatch.setattr(os, "link", no_links)
    was = project.snapshot()
    start = project.turn()
    project.call(lambda: (project.top / "film.mp4").unlink())
    project.store.put_back("A", 9, start, ["film.mp4"])
    assert project.snapshot() == was


@pytest.mark.usefixtures("no_copies")
def test_a_copy_is_made_once_there_is_room(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    project.turn()
    settle(project)
    assert bigs(project)[0].stat().st_nlink == 2
    monkeypatch.setattr(undo_big, "room_for", lambda folder, size: True)
    project.turn()
    settle(project)
    assert bigs(project)[0].stat().st_nlink == 1


def test_two_copies_of_a_repository_keep_a_big_file_once(project: Project, tmp_path: Path) -> None:
    for top in (project.top, tmp_path / "copy"):
        top.mkdir(exist_ok=True)
    (project.top / ".git").mkdir()
    (project.top / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    private = project.top / ".git" / "worktrees" / "copy"
    private.mkdir(parents=True)
    (private / "commondir").write_text("../..\n")
    (tmp_path / "copy" / ".git").write_text(f"gitdir: {private}\n")
    (tmp_path / "copy" / "film.mp4").write_bytes((project.top / "film.mp4").read_bytes())
    project.turn()
    settle(project)
    other = Project(tmp_path, "copy", "B")
    start = other.turn()
    settle(other)
    assert other.store._pack == project.store._pack and len(bigs(project)) == 1
    was = other.snapshot()
    other.call(lambda: (other.top / "film.mp4").unlink())
    other.store.put_back("B", 9, start, ["film.mp4"])
    assert other.snapshot() == was


def test_a_growing_file_becomes_big(project: Project) -> None:
    project.write("log", b"x" * 99_000)
    start = project.turn()

    def grow() -> None:
        with open(project.top / "log", "ab") as log:
            log.write(b"y" * 50_000)

    end = project.call(grow)
    kept = project.store.look(end, "log")
    assert kept is not None and kept.size == 149_000
    project.store.put_back("A", 9, start, ["log"])
    assert (project.top / "log").stat().st_size == 99_000


def test_closing_waits_for_a_copy_and_leaves_no_half(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(undo_clone, "_CHUNK", 1000)
    project.turn()
    folder = bigs(project)[0].parent
    close_all(project.data)
    assert not list(folder.glob("*.half"))
    project.turn()
    settle(project)
    assert bigs(project)[0].stat().st_nlink == 1


def test_freeing_up_stops_the_copy_of_what_goes(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    copy, begun, go_on, ended = undo_big.full_copy, threading.Event(), threading.Event(), []

    def slow(
        source: bytes, target: Path, st: os.stat_result, stopped: Callable[[], bool]
    ) -> bytes | None:
        def in_the_middle() -> bool:
            begun.set()
            go_on.wait(10)
            return stopped()

        ended.append(copy(source, target, st, in_the_middle))
        return ended[-1]

    monkeypatch.setattr(undo_big, "full_copy", slow)
    project.turn()
    assert begun.wait(10)
    project.store.free_up()
    go_on.set()
    settle(project)
    assert ended == [None] and bigs(project) == []


def test_a_clone_where_the_disk_can(tmp_path: Path) -> None:
    source, target = tmp_path / "a", tmp_path / "b"
    source.write_bytes(os.urandom(SIZE))
    if not clone(os.fsencode(source), os.fsencode(target)):
        assert not target.exists()
        pytest.skip("this disk makes no clones")
    was = source.read_bytes()
    source.write_bytes(b"other")
    assert target.read_bytes() == was


def test_a_cloned_file_is_safe_at_once(
    project: Project, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """With a stand-in for the disk's clone: this computer's disk may make none."""

    def stand_in(source: bytes, target: bytes) -> bool:
        with open(source, "rb") as a, open(target, "xb") as b:
            b.write(a.read())
        return True

    monkeypatch.setattr(undo_big, "clone", stand_in)
    was = project.snapshot()
    start = project.turn()
    assert bigs(project)[0].stat().st_nlink == 1

    def in_place() -> None:
        with open(project.top / "film.mp4", "r+b") as film:
            film.write(b"other")

    project.call(in_place)
    project.store.put_back("A", 9, start, ["film.mp4"])
    assert project.snapshot() == was


@pytest.mark.skipif(sys.platform == "win32", reason="a POSIX disk's numbers")
def test_the_tenth_that_stays_free(tmp_path: Path) -> None:
    usage = os.statvfs(tmp_path)
    free, total = usage.f_bavail * usage.f_frsize, usage.f_blocks * usage.f_frsize
    spare = free - total // 10
    assert undo_big.room_for(tmp_path, max(0, spare - total // 50)) == (spare > 0)
    assert not undo_big.room_for(tmp_path, max(0, spare) + total // 50)


def test_leftovers_of_a_kill_are_swept(project: Project) -> None:
    project.turn()
    settle(project)
    held = project.store._held
    assert held is not None
    folder = held.big.folder
    (folder / "77").write_bytes(b"never entered")
    (folder / "78.half").write_bytes(b"half a copy")
    close_all(project.data)
    project.turn()
    assert [p.name for p in bigs(project)] == ["1"]
