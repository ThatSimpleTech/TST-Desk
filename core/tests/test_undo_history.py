"""A repository's history in the undo store: whatever ruined it, it comes back whole, and what
other copies need stays (TD-5585)."""

from __future__ import annotations

import errno
import os
import shutil
import sys
import zlib
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from tests.test_undo_git import commit, git, whole
from tests.undo_kit import Project
from tstd import undo_big
from tstd.undo_index import Index
from tstd.undo_store import close_all

pytestmark = [
    pytest.mark.skipif(shutil.which("git") is None, reason="needs git"),
    pytest.mark.skipif(sys.platform == "win32", reason="a POSIX shell and its files"),
]


@pytest.fixture
def project(tmp_path: Path) -> Iterator[Project]:
    p = Project(tmp_path)
    git(p.top, "init", "-q", "-b", "main", "--template=")
    p.write("noise", os.urandom(5000))
    for i in range(3):
        commit(p, "a.txt", f"{i}\n")
    git(p.top, "gc", "-q")
    commit(p, "b.txt", "loose\n")
    yield p
    close_all(p.data)


@pytest.fixture
def other_disk(monkeypatch: pytest.MonkeyPatch) -> Callable[[bool], None]:
    """The store lies on another disk than the project, with room for copies or without."""

    def refuse(source: bytes, target: bytes) -> None:
        raise OSError(errno.EXDEV, "Invalid cross-device link")

    def set_room(enough: bool) -> None:
        monkeypatch.setattr(undo_big, "BIG_BYTES", 4000)
        monkeypatch.setattr(undo_big, "room_for", lambda folder, size: enough)
        monkeypatch.setattr(undo_big, "second_name", refuse)
        monkeypatch.setattr(undo_big, "clone", lambda source, target: False)

    return set_room


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf .git/objects",
        "rm -rf .git/objects/*",
        "rm -f .git/objects/pack/*",
        "find .git/objects -type f | xargs sed -i 's/x/y/g'",
        "find . -type f | xargs sed -i 's/e/E/g'",
        "chmod -R u+w .git/objects; for f in $(find .git/objects -type f); do echo no > $f.n; "
        "mv -f $f.n $f; done",
    ],
)
def test_ruined_objects_are_seen_and_come_back(project: Project, command: str) -> None:
    was = whole(project)
    start = project.turn()
    end = project.shell(command)
    (state,) = project.store.git_states(start, end)
    assert (state.folder, state.by) == ("", "this")
    done = project.store.put_back("A", 9, start, list(project.changes(start, end)), git=[""])
    assert (done.git, dict(done.not_done)) == (("",), {})
    assert project.store.git_states(done.after or 0, project.turn()) == []
    assert whole(project) == was


def test_a_repository_that_is_not_all_back_is_not_called_back(project: Project) -> None:
    start = project.turn()
    project.shell("rm .git/HEAD; echo '#' >> .git/config; chmod 0 .git/config")
    done = project.store.put_back("A", 9, start, [], git=[""])
    assert (done.git, dict(done.not_done)) == ((), {".git/config": "only_copy"})
    assert project.text(".git/HEAD") == "ref: refs/heads/main\n"


@pytest.mark.parametrize("how", ["plain", "a tick behind", "set back"])
def test_an_object_written_over_in_place_is_named(
    project: Project, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """The kept one is the same file: it went too, and nobody says that it came back.

    Also when the disk's clock ticks a moment behind the wall clock, or a program sets
    the modification time back to before the point.
    """
    objects = (project.top / ".git/objects").glob("??/*")
    (loose,) = [p for p in objects if zlib.decompress(p.read_bytes()) == b"blob 6\0loose\n"]
    was = loose.stat()
    start = project.turn()

    def work() -> None:
        shutil.rmtree(project.top / ".git/refs")
        loose.chmod(0o644)
        loose.write_bytes(b"no object")
        if how == "set back":
            os.utime(loose, (was.st_atime - 60, was.st_mtime - 60))

    project.call(work)
    if how == "a tick behind":
        now = loose.stat()
        ahead = max(now.st_mtime, now.st_ctime) + 0.005
        monkeypatch.setattr(Index, "time_of", lambda _self, _point: ahead)
    done = project.store.put_back("A", 9, start, [], git=[""])
    assert (done.git, dict(done.not_done)) == ((), {".git": "overwritten"})


def test_git_tidying_up_is_no_ruin(project: Project) -> None:
    was = whole(project)
    start = project.turn()
    project.call(lambda: git(project.top, "gc", "-q", "--prune=now"))
    done = project.store.put_back("A", 9, start, [], git=[""])
    assert not done.not_done and whole(project) == was


def test_the_only_copy_of_a_history_is_not_taken_away(
    tmp_path: Path, other_disk: Callable[[bool], None]
) -> None:
    """There was no room to keep the objects of a repository that was made since."""
    p = Project(tmp_path)
    p.write("a.txt", "one\n")
    start = p.turn()
    other_disk(False)

    def work() -> None:
        git(p.top, "init", "-q", "-b", "main", "--template=")
        commit(p, "noise", os.urandom(9000).hex())
        (p.top / "noise").unlink()
        commit(p, "a.txt", "two\n")

    end = p.call(work)
    assert p.store.not_covered() == {".git/objects": "room"}
    done = p.store.put_back("A", 9, start, list(p.changes(start, end)), git=[""])
    assert (done.git, dict(done.not_done)) == ((), {".git": "room"})
    assert p.text("a.txt") == "one\n"
    git(p.top, "fsck", "--strict")
    assert git(p.top, "show", "HEAD:a.txt") == "two"
    close_all(p.data)


def test_a_history_that_was_not_kept_is_not_called_back(
    project: Project, other_disk: Callable[[bool], None]
) -> None:
    other_disk(False)
    start = project.turn()
    project.call(lambda: shutil.rmtree(project.top / ".git"))
    done = project.store.put_back("A", 9, start, [], git=[""])
    assert (done.git, dict(done.not_done)) == ((), {".git": "room"})


def test_a_history_comes_back_to_a_disk_that_is_nearly_full(
    project: Project, other_disk: Callable[[bool], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tenth that stays free is for what is kept, not for what a person asks back."""
    was, files = whole(project), project.snapshot()
    other_disk(True)
    start = project.turn()
    end = project.shell("rm -rf .git a.txt")
    monkeypatch.setattr(undo_big, "room_for", lambda folder, size: False)
    done = project.store.put_back("A", 9, start, list(project.changes(start, end)), git=[""])
    assert (done.written, done.git, dict(done.not_done)) == (("a.txt",), ("",), {})
    assert whole(project) == was and project.snapshot() == files


@pytest.mark.parametrize("place", [".git", ".git/objects"])
def test_a_link_where_the_repository_was(project: Project, tmp_path: Path, place: str) -> None:
    was = whole(project)
    outside = tmp_path / "outside"
    outside.mkdir()
    start = project.turn()
    project.shell(f"rm -rf {place}; ln -s {outside} {place}")
    done = project.store.put_back("A", 9, start, [], git=[""])
    assert (done.git, dict(done.not_done)) == (("",), {})
    assert os.listdir(outside) == []
    assert not (project.top / place).is_symlink() and whole(project) == was


@pytest.mark.parametrize("command", ["rm -rf .git", "rm -rf .git/worktrees .git/refs .git/logs"])
def test_another_copys_branch_outlives_the_loss_of_the_repository(
    project: Project, tmp_path: Path, command: str
) -> None:
    """B has committed in its own copy when A's command deletes the repository; A goes back to
    before both."""
    other = tmp_path / "copy"
    git(project.top, "worktree", "add", "-q", "-b", "side", str(other))
    start = project.turn("A")
    (other / "work.txt").write_text("work of B\n")
    git(other, "add", "-A")
    git(other, "commit", "-qm", "work of B")
    head, log = git(other, "rev-parse", "HEAD"), git(other, "reflog", "--format=%H")
    assert git(other, "status", "--porcelain") == ""
    project.shell(command)
    done = project.store.put_back("A", 9, start, [], git=[""])
    assert (done.git, dict(done.not_done)) == (("",), {})
    assert git(other, "rev-parse", "HEAD") == git(other, "rev-parse", "side") == head
    assert git(other, "reflog", "--format=%H") == log
    assert git(other, "reflog", "show", "side", "--format=%H").startswith(head)
    assert git(other, "status", "--porcelain") == ""
    git(project.top, "fsck", "--strict")


def test_a_copy_that_was_given_up_is_no_other_copy(project: Project, tmp_path: Path) -> None:
    other = tmp_path / "copy"
    git(project.top, "worktree", "add", "-q", "-b", "side", str(other))
    start = project.turn("A")
    was = git(project.top, "rev-parse", "side")
    project.call(lambda: git(project.top, "worktree", "remove", str(other)))
    project.call(lambda: git(project.top, "branch", "-D", "side"))
    project.store.put_back("A", 9, start, [], git=[""])
    assert git(project.top, "rev-parse", "side") == was
