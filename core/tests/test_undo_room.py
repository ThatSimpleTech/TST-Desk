"""What the undo stores take on the disk, and giving it back (TD-5585)."""

from __future__ import annotations

import os
import stat
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.undo_kit import Project
from tstd.undo_store import KEEP_DAYS, PointGone, UndoStore, close_all
from tstd.undo_upkeep import expire, free_up_all, size_of_all

DAY = 86_400


@pytest.fixture
def project(tmp_path: Path) -> Iterator[Project]:
    p = Project(tmp_path)
    yield p
    close_all(p.data)


def age(p: Project, days: float, until: int) -> None:
    """Make the points up to *until* that many days older."""
    index = p.store._open()[0]
    index.db.execute("update points set at = at - ? where id <= ?", (days * DAY, until))


def noise(size: int = 50_000) -> bytes:
    return os.urandom(size)


def test_size_says_what_is_kept_and_free_up_gives_it_back(project: Project) -> None:
    project.write("a", noise(300_000))
    start = project.turn()
    project.call(lambda: project.write("a", noise(300_000)))
    assert 600_000 < project.store.size() < 1_200_000
    back = project.store.free_up()
    assert back > 600_000 and project.store.size() < 250_000
    with pytest.raises(PointGone):
        project.store.changed(start, start)
    again = project.turn()
    assert again > start  # a number kept elsewhere never means another point
    end = project.call(lambda: project.write("a", b"x"))
    assert project.changes(again, end) == {"a": ("changed", "this")}


def test_points_older_than_thirty_days_go(project: Project) -> None:
    project.write("a", noise())
    old = project.turn()
    kept = project.call(lambda: project.write("a", noise()))
    middle = (project.top / "a").read_bytes()
    end = project.call(lambda: project.write("a", noise()))
    age(project, KEEP_DAYS + 1, kept - 1)
    before = project.store.size()
    assert expire(project.data) > 30_000
    assert project.store.size() < before - 30_000
    with pytest.raises(PointGone):
        project.store.read(old, "a")
    assert project.store.read(kept, "a") == middle
    assert project.changes(kept, end) == {"a": ("changed", "this")}
    assert expire(project.data) == 0


def test_a_project_nobody_opened_for_thirty_days_keeps_nothing(project: Project) -> None:
    """With the last point goes the copy of the files as they are."""
    project.write("a", noise(400_000))
    last = project.turn()
    age(project, KEEP_DAYS + 1, last)
    close_all(project.data)
    assert expire(project.data) > 300_000
    assert project.store.is_empty() and size_of_all(project.data) < 200_000


def test_deleting_the_last_chat_empties_the_store(project: Project) -> None:
    project.write("a", noise())
    project.turn()
    project.store.forget()
    assert not list((project.data / "undo" / "folders").iterdir())
    assert not list((project.data / "undo" / "packs").iterdir())
    start = project.turn()  # another chat begins there later
    end = project.call(lambda: project.write("a", b"x"))
    assert project.changes(start, end) == {"a": ("changed", "this")}


def test_free_up_leaves_other_projects_alone(project: Project, tmp_path: Path) -> None:
    project.write("a", noise())
    project.turn()
    other = Project(tmp_path, "other", "B")
    other.write("b", noise())
    start = other.turn()
    project.store.free_up()
    assert other.store.read(start, "b") == (other.top / "b").read_bytes()
    assert free_up_all(project.data) > 40_000
    with pytest.raises(PointGone):
        other.store.read(start, "b")


def test_a_project_whose_folder_is_gone_goes_with_its_last_point(tmp_path: Path) -> None:
    p = Project(tmp_path)
    p.write("a", noise())
    last = p.turn()
    (p.top / "a").unlink()
    p.top.rmdir()
    close_all(p.data)
    assert expire(p.data) == 0
    assert p.store.read(last, "a") is not None  # it can still be put back
    age(p, KEEP_DAYS + 1, last)
    close_all(p.data)
    expire(p.data)
    assert not list((p.data / "undo" / "folders").iterdir())
    close_all(p.data)


def test_copies_of_a_repository_free_up_only_what_no_other_names(
    project: Project, tmp_path: Path
) -> None:
    (project.top / ".git/worktrees/copy").mkdir(parents=True)
    project.write(".git/HEAD", "ref: refs/heads/main\n")
    project.write(".git/worktrees/copy/commondir", "../..\n")
    copy = Project(tmp_path, "copy", "B")
    copy.write(".git", f"gitdir: {project.top / '.git/worktrees/copy'}\n")
    both, mine, theirs = noise(), noise(), noise()
    for p, own in ((project, mine), (copy, theirs)):
        p.write("both", both)
        p.write("own", own)
    project.turn()
    start = copy.turn()
    assert copy.store._pack == project.store._pack
    held = copy.store._held
    assert held is not None

    def small() -> int:
        return sum(f.stat().st_size for f in (held.folder / "small").iterdir())

    assert small() < 160_000
    project.store.forget()
    assert 100_000 <= small() < 110_000
    assert copy.store.read(start, "both") == both and copy.store.read(start, "own") == theirs


def test_live_contents_of_a_half_dead_file_move(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("tstd.undo_pack.SEGMENT_BYTES", 120_000)
    texts = {f"f{i}": noise(20_000) for i in range(12)}
    for name, data in texts.items():
        project.write(name, data)
    old = project.turn()

    def all_but_three() -> None:
        for i in range(12):
            if i % 4:
                project.write(f"f{i}", b"small")

    project.call(all_but_three)
    keep = project.turn()
    age(project, 40, old)
    age(project, 40, keep - 1)
    assert project.store.free_up(30) > 100_000
    for i in range(0, 12, 4):
        assert project.store.read(keep, f"f{i}") == texts[f"f{i}"]
    pack = project.store._held
    assert pack is not None
    assert sum(f.stat().st_size for f in (pack.folder / "small").iterdir()) < 100_000


@pytest.mark.skipif(sys.platform == "win32", reason="Windows: the user folder's own rights")
def test_only_the_person_can_read_it(project: Project) -> None:
    project.write(".env", "NAME=value\n")
    project.turn()
    assert stat.S_IMODE((project.data / "undo").stat().st_mode) == 0o700
    files = [path for path in (project.data / "undo").rglob("*") if path.is_file()]
    assert {path.suffix for path in files} >= {".db", ".db-wal"}
    assert {path.name for path in files if path.stat().st_mode & 0o077} == set()


def test_free_up_waits_for_a_look_and_the_look_loses_nothing(
    project: Project, tmp_path: Path
) -> None:
    """Two folders that share a pack: one is freed up while the other is looked at."""
    import threading

    inner = UndoStore.for_project(project.data, project.top)
    assert inner is project.store
    names = [f"f{i}" for i in range(60)]
    failed: list[str] = []
    stop = threading.Event()

    def tidying() -> None:
        while not stop.is_set():
            project.store.free_up(30)
            held = project.store._held
            if held is not None:
                project.store.room.tidy(held, thorough=True)

    thread = threading.Thread(target=tidying)
    thread.start()
    try:
        for round_ in range(5):
            texts = {name: noise(2_000) for name in names}
            for name, data in texts.items():
                project.write(name, data)
            point = project.turn()
            failed += [f"{round_} {n}" for n in names if project.store.read(point, n) != texts[n]]
    finally:
        stop.set()
        thread.join()
    assert failed == []
