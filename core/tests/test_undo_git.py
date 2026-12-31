"""The project's own ``.git`` in the undo store, and stores of a repository's copies (TD-5585)."""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.undo_kit import Project
from tstd.own_files import leave_out_of_commits
from tstd.undo_git import repository_of
from tstd.undo_store import close_all

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")


def git(top: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
        **{f"GIT_{who}_NAME": "t" for who in ("AUTHOR", "COMMITTER")},
        **{f"GIT_{who}_EMAIL": "t@example.invalid" for who in ("AUTHOR", "COMMITTER")},
    }
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        env.pop(name, None)
    done = subprocess.run(["git", *args], cwd=top, env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def commit(p: Project, name: str, text: str) -> str:
    p.write(name, text)
    git(p.top, "add", "-A")
    git(p.top, "commit", "-qm", f"{name} {text}")
    return git(p.top, "rev-parse", "HEAD")


@pytest.fixture
def project(tmp_path: Path) -> Iterator[Project]:
    p = Project(tmp_path)
    git(p.top, "init", "-q", "-b", "main")
    for i in range(3):
        commit(p, "a.txt", f"{i}\n")
    git(p.top, "gc", "-q")  # packed branches and objects
    commit(p, "b.txt", "loose\n")
    git(p.top, "tag", "v1")
    yield p
    close_all(p.data)


def whole(p: Project) -> tuple[str, ...]:
    git(p.top, "fsck", "--strict")
    return (
        git(p.top, "rev-parse", "HEAD"),
        git(p.top, "symbolic-ref", "HEAD"),
        git(p.top, "for-each-ref"),
        git(p.top, "status", "--porcelain"),
        git(p.top, "log", "--format=%H %s"),
        git(p.top, "config", "--local", "--list"),
    )


def test_a_ruined_git_folder_comes_back(project: Project) -> None:
    was = whole(project)
    start = project.turn()
    end = project.call(lambda: shutil.rmtree(project.top / ".git"))
    assert project.changed(start, end) == []  # no file of the person's changed
    (state,) = project.store.git_states(start, end)
    assert (state.folder, state.by) == ("", "this")
    assert state.branch == ("main", None) and state.commit == (was[0], None)

    done = project.store.put_back("A", 9, start, [], git=[""])
    assert done.git == ("",) and not done.not_done
    assert whole(project) == was
    commit(project, "c.txt", "life goes on\n")


def test_commits_and_branches_go_back_with_the_tick_only(project: Project) -> None:
    was = whole(project)
    start = project.turn()

    def work() -> None:
        git(project.top, "checkout", "-qb", "feature")
        commit(project, "a.txt", "agent\n")
        commit(project, "new.txt", "agent\n")

    end = project.call(work)
    head = git(project.top, "rev-parse", "HEAD")
    changed = [c.path for c in project.changed(start, end)]
    assert changed == ["a.txt", "new.txt"]
    (state,) = project.store.git_states(start, end)
    assert state.branch == ("main", "feature") and state.commit == (was[0], head)
    assert git(project.top, "rev-list", "--count", f"{state.commit[0]}..{head}") == "2"

    project.store.put_back("A", 9, start, changed)
    assert git(project.top, "rev-parse", "HEAD") == head
    done = project.store.put_back("A", 10, start, [], git=[""])
    assert whole(project) == was
    project.store.put_back("A", 11, done.before, changed, git=[""])
    assert git(project.top, "rev-parse", "HEAD") == head
    assert git(project.top, "symbolic-ref", "HEAD") == "refs/heads/feature"


def test_a_reset_and_a_clean_up_are_undone(project: Project) -> None:
    """The commit is gone from every branch and from the disk; the store has it still."""
    was = whole(project)
    start = project.turn()

    def work() -> None:
        git(project.top, "tag", "-d", "v1")
        git(project.top, "reset", "-q", "--hard", "HEAD~1")
        git(project.top, "reflog", "expire", "--expire=now", "--all")
        git(project.top, "gc", "-q", "--prune=now")

    end = project.call(work)
    with pytest.raises(AssertionError):
        git(project.top, "cat-file", "-e", was[0])
    paths = [c.path for c in project.changed(start, end)]
    assert paths == ["b.txt"]
    project.store.put_back("A", 9, start, paths, git=[""])
    assert whole(project) == was


def test_a_repository_that_a_command_made_goes(tmp_path: Path) -> None:
    p = Project(tmp_path)
    p.write("a.txt", "a")
    was = p.snapshot(git=True)
    start = p.turn()

    def work() -> None:
        git(p.top, "init", "-q")
        commit(p, "a.txt", "b")
        git(p.top, "clone", "-q", ".", "lib/copy")

    end = p.call(work)
    states = p.store.git_states(start, end)
    assert [s.folder for s in states] == ["", "lib/copy"]
    paths = [c.path for c in p.changed(start, end)]
    p.store.put_back("A", 9, start, paths, git=[s.folder for s in states])
    assert p.snapshot(git=True) == was
    close_all(p.data)


def test_a_repository_inside_the_project(project: Project) -> None:
    inner = Project(project.top, "vendor-lib")
    git(inner.top, "init", "-q", "-b", "trunk")
    commit(inner, "x.txt", "x\n")
    was, files = whole(inner), project.snapshot()
    start = project.turn()
    end = project.call(lambda: shutil.rmtree(inner.top))
    (state,) = project.store.git_states(start, end)
    assert state.folder == "vendor-lib" and state.branch == ("trunk", None)
    paths = [c.path for c in project.changed(start, end)]
    assert paths == ["vendor-lib/x.txt"]
    project.store.put_back("A", 9, start, paths, git=["vendor-lib"])
    assert whole(inner) == was and project.snapshot() == files


def test_objects_take_no_room_while_git_has_them(project: Project) -> None:
    project.turn()
    held = project.store._held
    assert held is not None
    objects = [p for p in held.git.folder.rglob("*") if p.is_file() and p.suffix != ".path"]
    assert len(objects) > 5 and all(p.stat().st_nlink == 2 for p in objects)


def test_what_stands_in_git_folders_is_no_change_of_files(project: Project) -> None:
    start = project.turn()
    end = project.call(lambda: git(project.top, "branch", "objects"))
    assert project.changed(start, end) == []
    assert len(project.store.git_states(start, end)) == 1
    project.store.put_back("A", 9, start, [], git=[""])
    assert git(project.top, "branch", "--format=%(refname:short)") == "main"


# ── A chat with its own copy ─────────────────────────────────────────────


@pytest.fixture
def copy(project: Project, tmp_path: Path) -> Project:
    git(project.top, "worktree", "add", "-q", "-b", "chat", str(tmp_path / "copy"))
    return Project(tmp_path, "copy", "B")


def test_a_copy_shares_the_repositorys_pack(project: Project, copy: Project) -> None:
    for i in range(200):
        project.write(f"src/f{i}", os.urandom(500))
    git(project.top, "add", "-A")
    git(project.top, "commit", "-qm", "many")
    git(copy.top, "merge", "-q", "main")
    project.turn()
    held = project.store._held
    assert held is not None
    before = sum(p.stat().st_size for p in (held.folder / "small").iterdir())
    copy.turn()
    assert copy.store._pack == project.store._pack
    after = sum(p.stat().st_size for p in (held.folder / "small").iterdir())
    assert before > 100_000 and after - before < 2_000


def test_two_copies_are_two_places(project: Project, copy: Project) -> None:
    start, start_copy = project.turn(), copy.turn()
    project.point("before", "a1")
    end_copy = copy.call(lambda: copy.write("a.txt", "in the copy\n"))
    project.write("b.txt", "in the project\n")
    end = project.point("after", "a1")
    assert project.changes(start, end) == {"b.txt": ("changed", "this")}
    assert copy.changes(start_copy, end_copy) == {"a.txt": ("changed", "this")}


def test_a_commit_in_a_copy_is_not_the_other_chats(project: Project, copy: Project) -> None:
    """They share the branches: a commit made in the copy shows in the project's ``.git``."""
    start = project.turn()
    copy.turn()
    project.point("before", "a1")
    copy.call(lambda: commit(copy, "a.txt", "in the copy\n"))
    end = project.point("after", "a1")
    assert [s.by for s in project.store.git_states(start, end)] == ["unsure"]
    later = project.turn()
    copy.call(lambda: commit(copy, "a.txt", "again\n"))
    last = project.turn()
    assert [s.by for s in project.store.git_states(later, last)] == ["other_chat"]


def test_the_apps_own_lines_in_gits_list_say_nothing(project: Project) -> None:
    """TST Desk names its files in ``.git/info/exclude`` when it writes the first of them. That
    is no reason to doubt who made the commit."""
    start = project.turn()
    leave_out_of_commits(project.top)
    assert "/.tst/" in (project.top / ".git/info/exclude").read_text()
    assert project.store.git_states(start, project.turn()) == []
    end = project.call(lambda: commit(project, "a.txt", "by a command\n"))
    assert [s.by for s in project.store.git_states(start, end)] == ["this"]


def test_a_persons_line_in_gits_list_is_theirs(project: Project) -> None:
    """Also when the app's lines came in the same moment."""
    start = project.turn()
    leave_out_of_commits(project.top)
    with (project.top / ".git/info/exclude").open("a") as exclude:
        exclude.write("mine/\n")
    end = project.call(lambda: commit(project, "a.txt", "by a command\n"))
    assert [s.by for s in project.store.git_states(start, end)] == ["unsure"]


@pytest.mark.parametrize("packed", [False, True], ids=["loose", "packed"])
def test_putting_the_repository_back_leaves_other_copies_alone(
    project: Project, copy: Project, tmp_path: Path, packed: bool
) -> None:
    """Another chat commits in its copy meanwhile, a third copy is made: both stay whole."""
    was = git(project.top, "rev-parse", "HEAD")
    start = project.turn()
    copy.turn()
    copy.call(lambda: commit(copy, "a.txt", "of the other chat\n"))
    git(project.top, "worktree", "add", "-q", "-b", "third", str(tmp_path / "third"))
    if packed:
        git(project.top, "pack-refs", "--all")
    theirs = git(copy.top, "rev-parse", "HEAD")
    project.call(lambda: commit(project, "b.txt", "of this chat\n"))
    done = project.store.put_back("A", 9, start, ["b.txt"], git=[""])
    assert not done.not_done and git(project.top, "rev-parse", "HEAD") == was
    assert git(project.top, "status", "--porcelain") == ""
    for top, commit_ in ((copy.top, theirs), (tmp_path / "third", was)):
        assert git(top, "rev-parse", "HEAD") == commit_
        assert git(top, "status", "--porcelain") == ""
    git(project.top, "fsck", "--strict")
    git(project.top, "worktree", "remove", str(tmp_path / "third"))


def test_a_new_repository_with_copies_stays(tmp_path: Path) -> None:
    p = Project(tmp_path)
    p.write("a.txt", "a")
    start = p.turn()
    p.call(lambda: (git(p.top, "init", "-q"), commit(p, "a.txt", "b")))
    git(p.top, "worktree", "add", "-q", "-b", "chat", str(tmp_path / "copy"))
    p.turn()
    done = p.store.put_back("A", 9, start, ["a.txt"], git=[""])
    assert done.not_done == {".git": "in_use"} and p.text("a.txt") == "a"
    assert git(tmp_path / "copy", "status", "--porcelain") == ""
    close_all(p.data)


def test_a_folder_keeps_its_history_when_it_becomes_a_repository(tmp_path: Path) -> None:
    p = Project(tmp_path)
    p.write("a.txt", "a")
    start = p.turn()
    end = p.call(lambda: (git(p.top, "init", "-q"), commit(p, "a.txt", "b")))
    close_all(p.data)
    assert p.changes(start, end) == {"a.txt": ("changed", "this")}
    git(p.top, "worktree", "add", "-q", "-b", "chat", str(tmp_path / "copy"))
    copy = Project(tmp_path, "copy")
    copy.turn()
    assert copy.store._pack == p.store._pack
    close_all(p.data)


def test_which_repository_a_folder_belongs_to(
    project: Project, copy: Project, tmp_path: Path
) -> None:
    common = (project.top / ".git").resolve()
    (project.top / "src").mkdir()
    assert repository_of(project.top) == common
    assert repository_of(project.top / "src") == common
    assert repository_of(copy.top) == common
    (tmp_path / "plain").mkdir()
    assert repository_of(tmp_path / "plain") == tmp_path / "plain"
