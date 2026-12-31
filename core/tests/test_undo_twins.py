"""Big files that are one on the disk, or pass for each other (TD-5585)."""

from __future__ import annotations

import mmap
import os
import shutil
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.test_undo_git import commit, git
from tests.undo_kit import Project
from tstd import undo_big
from tstd.undo_store import close_all

SIZE = 200_000
FILM = os.urandom(SIZE)

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="needs inodes")


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Project]:
    """A project in which 100 kB is big, on a disk with room and without clones."""
    monkeypatch.setattr(undo_big, "BIG_BYTES", 100_000)
    monkeypatch.setattr(undo_big, "room_for", lambda folder, size: True)
    monkeypatch.setattr(undo_big, "clone", lambda source, target: False)
    p = Project(tmp_path)
    p.write("film.mp4", FILM)
    yield p
    close_all(p.data)


@pytest.fixture
def no_room(monkeypatch: pytest.MonkeyPatch, project: Project) -> None:
    """The disk has less than a tenth free: links only."""
    monkeypatch.setattr(undo_big, "room_for", lambda folder, size: False)


def settle(p: Project) -> None:
    assert p.store.room.copier.settle(30)


def write_into(path: Path) -> None:
    with open(path, "r+b") as handle:
        handle.write(b"edited")


def test_a_moved_film_and_the_one_put_back_are_two_files(project: Project, no_room: None) -> None:
    start = project.turn()
    project.shell("mv film.mp4 old.mp4")
    done = project.store.put_back("A", 9, start, ["film.mp4"])
    assert done.written == ("film.mp4",)
    write_into(project.top / "film.mp4")
    assert (project.top / "old.mp4").read_bytes() == FILM


@pytest.mark.parametrize("copied", [True, False], ids=["copied", "linked"])
def test_two_equal_films_come_back_as_two_files(
    project: Project, monkeypatch: pytest.MonkeyPatch, copied: bool
) -> None:
    monkeypatch.setattr(undo_big, "room_for", lambda folder, size: copied)
    project.write("sub/b.mp4", FILM)
    start = project.turn()
    settle(project)
    project.shell("rm film.mp4 sub/b.mp4")
    done = project.store.put_back("A", 9, start, ["film.mp4", "sub/b.mp4"])
    assert not done.not_done
    settle(project)
    write_into(project.top / "film.mp4")
    assert (project.top / "sub/b.mp4").read_bytes() == FILM
    assert project.store.read(start, "sub/b.mp4") == FILM


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_a_film_in_two_copies_of_a_repository_stays_two_files(
    project: Project, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The store keeps it once for both; the disk has no room for more copies by then."""
    git(project.top, "init", "-q", "-b", "main")
    commit(project, "a.txt", "a")
    git(project.top, "worktree", "add", "-q", "-b", "side", str(tmp_path / "copy"))
    other = Project(tmp_path, "copy", chat="B")
    starts = []
    for p in (project, other):
        starts.append(p.turn())
        settle(p)
    monkeypatch.setattr(undo_big, "room_for", lambda folder, size: False)
    for p, start in zip((project, other), starts, strict=True):
        p.shell("rm film.mp4")
        assert p.store.put_back(p.chat, 9, start, ["film.mp4"]).written == ("film.mp4",)
    write_into(project.top / "film.mp4")
    assert (other.top / "film.mp4").read_bytes() == FILM


@pytest.mark.parametrize("copied", [True, False], ids=["copied", "linked"])
def test_what_was_put_back_is_known_again(
    project: Project, monkeypatch: pytest.MonkeyPatch, copied: bool
) -> None:
    """It is the older content, whichever way it came: nothing differs, and nobody did it."""
    monkeypatch.setattr(undo_big, "room_for", lambda folder, size: copied)
    start = project.turn()
    settle(project)
    project.shell("mv film.mp4 old.mp4")
    done = project.store.put_back("A", 9, start, ["film.mp4", "old.mp4"])
    assert done.after is not None and project.changes(start, done.after) == {}
    settle(project)
    assert project.changes(done.after, project.turn()) == {}


def test_another_file_with_the_same_number_size_and_time(project: Project) -> None:
    """The disk gives a new file the number of one that is gone. ext4 does so at once."""
    film = project.top / "film.mp4"
    st = film.stat()
    start = project.turn()
    settle(project)

    def work() -> None:
        for _ in range(3000):
            film.unlink()
            film.touch()
            if film.stat().st_ino == st.st_ino:
                break
        else:
            pytest.skip("this disk doesn't use a number again")
        film.write_bytes(b"n" * SIZE)
        os.utime(film, ns=(st.st_atime_ns, st.st_mtime_ns))

    end = project.call(work)
    assert project.changes(start, end) == {"film.mp4": ("changed", "this")}
    project.store.put_back("A", 9, start, ["film.mp4"])
    assert film.read_bytes() == FILM


@pytest.mark.parametrize("copied", [True, False], ids=["copied", "linked"])
def test_a_program_that_still_writes_into_a_deleted_file(
    project: Project, monkeypatch: pytest.MonkeyPatch, copied: bool
) -> None:
    """Its bytes are never given for the older ones: those come back, or are named."""
    monkeypatch.setattr(undo_big, "room_for", lambda folder, size: copied)
    start = project.turn()
    with open(project.top / "film.mp4", "r+b", buffering=0) as handle:
        end = project.shell("rm film.mp4")
        settle(project)
        time.sleep(0.05)
        handle.write(b"later bytes")
    (change,) = project.changed(start, end)
    assert change.lost == (None if copied else "overwritten")
    assert project.store.read(start, "film.mp4") == (FILM if copied else None)
    done = project.store.put_back("A", 9, start, ["film.mp4"])
    assert dict(done.not_done) == ({} if copied else {"film.mp4": "overwritten"})


def _writes_out(path: Path) -> bool:
    with open(path, "r+b") as handle, mmap.mmap(handle.fileno(), 0) as mapped:
        mapped[:1] = b"1"
        os.fsync(handle.fileno())
        before = os.stat(path).st_mtime_ns
        time.sleep(0.05)
        mapped[:1] = b"2"
        return os.stat(path).st_mtime_ns != before


@pytest.mark.skipif(sys.platform != "linux", reason="only Linux can be asked to write it out")
@pytest.mark.parametrize("name", ["film.mp4", "small.db"])
def test_writes_through_a_memory_map(project: Project, no_room: None, name: str) -> None:
    """The second write into a page moves no time by itself, as long as the page waits."""
    if not _writes_out(project.write("probe", bytes(5000))):
        pytest.skip("this disk is none: what is written stays in memory")
    project.write(name, bytes(SIZE if name == "film.mp4" else 50_000))
    with open(project.top / name, "r+b") as handle, mmap.mmap(handle.fileno(), 0) as mapped:
        mapped[:6] = b"first "
        project.turn()
        time.sleep(0.05)  # so that the first write is no young one
        start = project.turn()
        time.sleep(0.05)
        end = project.call(lambda: mapped.__setitem__(slice(0, 6), b"second"))
    (change,) = project.changed(start, end)
    assert (change.path, change.by) == (name, "this")
    kept = project.store.read(start, name)
    assert kept is None if name == "film.mp4" else (kept or b"")[:6] == b"first "
    assert change.lost == ("overwritten" if name == "film.mp4" else None)
