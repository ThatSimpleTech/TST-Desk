"""What a look at a project finds, and what it leaves out (TD-5585)."""

from __future__ import annotations

import os
import shutil
import socket
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.undo_kit import Project, fill
from tstd import undo_scan
from tstd.undo_store import PointGone, close_all

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="a POSIX shell and its files")


@pytest.fixture
def project(tmp_path: Path) -> Iterator[Project]:
    p = Project(tmp_path)
    yield p
    close_all(p.data)
    for here, _folders, _names in os.walk(p.top):
        os.chmod(here, 0o700)


def test_what_a_tool_makes_again_is_left_out(project: Project) -> None:
    fill(project)
    project.write("node_modules/x/index.js", "x")
    project.write("target/CACHEDIR.TAG", "Signature: 8a477f597d28d172789f06886806bc55")
    project.write("target/debug/app", "app")
    project.write("venv/pyvenv.cfg", "")
    project.write("venv/lib/m.py", "m")
    project.write(".tst/scratch/x", "x")
    project.write(".tst/rules/r.md", "r")
    start = project.turn()

    def work() -> None:
        for path in ("node_modules/x/index.js", "target/debug/app", "venv/lib/m.py"):
            project.write(path, "other")
        project.write(".tst/scratch/x", "y")
        project.write(".tst/rules/r.md", "s")

    end = project.call(work)
    assert project.changes(start, end) == {".tst/rules/r.md": ("changed", "this")}
    left = project.store.not_covered()
    assert {p: w for p, w in left.items() if w == "tool"} == dict.fromkeys(
        ["node_modules", "target", "venv"], "tool"
    )


def test_only_what_the_app_writes_itself_in_tst_is_left_out(project: Project) -> None:
    """By the list that a chat's own copy goes by too (TD-5571), and the memory."""
    own = ["config.yaml", "memory/MEMORY.md", "attachments/a/p.png", "autonomy/DECISIONS.md"]
    others = ["plans/shop.md", "autonomy/CHARTER.md", "notes.md"]
    paths = [f"{top}.tst/{name}" for top in ("", "web/") for name in (*own, *others)]
    for path in paths:
        project.write(path, "one")
    start = project.turn()

    def work() -> None:
        for path in paths:
            project.write(path, "two")

    end = project.call(work)
    assert project.changes(start, end) == {
        f"{top}.tst/{name}": ("changed", "this") for top in ("", "web/") for name in others
    }


def test_a_file_tool_in_a_folder_that_is_left_out_is_covered(project: Project) -> None:
    project.write("node_modules/x/index.js", "one")
    start = project.turn()
    path = ["node_modules/x/index.js"]
    project.call(lambda: project.write(path[0], "patched"), paths=path)
    end = project.call(lambda: project.write("other.txt", "o"))
    assert project.changes(start, end) == {
        path[0]: ("changed", "this"),
        "other.txt": ("added", "this"),
    }
    project.store.put_back("A", 9, start, path)
    assert project.text(path[0]) == "one"


def test_a_folder_marked_as_a_cache_later_keeps_its_cover(project: Project) -> None:
    project.write("work/mine.txt", "mine")
    start = project.turn()

    def work() -> None:
        project.write("work/CACHEDIR.TAG", "")
        os.unlink(project.top / "work/mine.txt")

    end = project.call(work)
    assert project.changes(start, end) == {"work/mine.txt": ("removed", "this")}
    project.store.put_back("A", 9, start, ["work/mine.txt"])
    assert project.text("work/mine.txt") == "mine"


@posix_only
def test_odd_files(project: Project) -> None:
    fill(project)
    raw = os.fsencode(project.top) + b"/caf\xe9 \n name"
    try:
        with open(raw, "wb") as handle:
            handle.write(b"odd name")
    except OSError:
        pytest.skip("this disk takes no such name")
    os.mkfifo(project.top / "pipe")  # opening it would wait for ever
    server = socket.socket(socket.AF_UNIX)
    here = os.getcwd()
    os.chdir(project.top)  # a socket's path must be short
    try:
        server.bind("sock")
    finally:
        os.chdir(here)
    was = project.snapshot()
    start = project.turn()
    end = project.shell("rm -f caf* pipe sock; mkfifo other")
    server.close()
    changed = project.changed(start, end)
    assert [os.fsencode(c.path) for c in changed] == [b"caf\xe9 \n name"]
    project.store.put_back("A", 9, start, [changed[0].path])
    assert project.snapshot() == was


@posix_only
@pytest.mark.skipif(getattr(os, "geteuid", lambda: 1)() == 0, reason="root reads everything")
def test_a_file_that_cannot_be_read_is_named_and_left_alone(project: Project) -> None:
    project.write("secret", "s").chmod(0)
    project.write("open", "o")
    project.write("shut", "s")
    start = project.turn()
    end = project.shell("rm -f secret; echo new > open; chmod 0 open shut")
    changed = {c.path: c.lost for c in project.changed(start, end)}
    assert changed == {"secret": "read", "open": None, "shut": None}
    done = project.store.put_back("A", 9, start, ["secret", "open", "shut"])
    # The present state of "open" could not be kept, so it isn't written over.
    # "shut" holds what it held: only its rights come back.
    assert done.not_done == {"secret": "read", "open": "only_copy"}
    assert project.text("shut") == "s"


@posix_only
@pytest.mark.skipif(getattr(os, "geteuid", lambda: 1)() == 0, reason="root reads everything")
def test_a_folder_that_cannot_be_read_and_then_can(project: Project) -> None:
    """Its files were there all along: undo must not take them for new, nor for gone."""
    project.write("mine/a.txt", "a")
    project.write("theirs/b.txt", "b")
    (project.top / "theirs").chmod(0)
    start = project.turn()
    assert project.store.not_covered() == {"theirs": "read"}
    end = project.shell("chmod 700 theirs; chmod 0 mine; echo c > c.txt")
    rights = {name: ("changed", "this") for name in ("mine", "theirs")}
    assert project.changes(start, end) == {"c.txt": ("added", "this"), **rights}
    project.write("theirs/b.txt", "typed")
    later = project.shell("chmod 700 mine; rm mine/a.txt")
    assert project.changes(end, later) == {
        "mine": ("changed", "this"),
        "mine/a.txt": ("removed", "this"),
        "theirs/b.txt": ("changed", "hand"),
    }


@posix_only
def test_a_project_that_was_deleted_as_a_whole_comes_back(project: Project) -> None:
    fill(project)
    was = project.snapshot()
    start = project.turn()
    end = project.call(lambda: shutil.rmtree(project.top))
    paths = [c.path for c in project.changed(start, end)]
    done = project.store.put_back("A", 9, start, paths)
    assert not done.not_done and project.snapshot() == was


def test_reading_makes_nothing(project: Project) -> None:
    assert project.store.size() == 0 and project.store.free_up() == 0
    assert project.store.first_point("A", 0) is None
    project.store.forget()
    with pytest.raises(PointGone):
        project.store.changed(1, 2)
    assert not (project.data / "undo").exists()


def test_two_writes_within_one_tick_of_the_clock_are_both_seen(project: Project) -> None:
    path = project.write("a.txt", "1111")
    st = path.stat()
    start = project.turn()
    with open(path, "r+b") as handle:
        handle.write(b"2222")
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    end = project.call(lambda: None)
    if sys.platform != "win32":
        assert project.changes(start, end) == {"a.txt": ("changed", "hand")}


def test_a_racy_stamp_is_read_again(project: Project, monkeypatch: pytest.MonkeyPatch) -> None:
    """The stamp says "the same", the content doesn't: as when the clock ticked too coarsely."""
    monkeypatch.setattr(undo_scan, "RACY_NS", 10**12)
    monkeypatch.setattr("tstd.undo_look._stamp", lambda st: "the same stamp")
    monkeypatch.setattr("tstd.undo_look.stamp_of", lambda st: "the same stamp")
    path = project.write("a.txt", "1111")
    start = project.turn()
    path.write_text("2222")
    end = project.call(lambda: None)
    assert project.changes(start, end) == {"a.txt": ("changed", "hand")}


def test_a_file_that_changes_while_it_is_read(project: Project) -> None:
    """A log that is written all the time: every look ends, and the last word is kept."""
    path = project.write("server.log", "")
    stop = threading.Event()

    def write() -> None:
        # Without a brake the log outgrew the disk when the looks fell behind (40 GB once).
        with open(path, "ab", buffering=0) as log:
            while not stop.is_set():
                if log.write(b"line\n" * 100) and log.tell() > 32_000_000:
                    time.sleep(0.001)

    start = project.turn()
    writer = threading.Thread(target=write)
    writer.start()
    try:
        for _ in range(20):
            project.call(lambda: None)
    finally:
        stop.set()
        writer.join()
    end = project.turn()
    assert project.store.read(end, "server.log") == path.read_bytes()
    assert project.store.read(start, "server.log") == b""


def test_a_project_that_holds_the_apps_own_data(tmp_path: Path) -> None:
    """Somebody works in the home folder: the store must not take itself in."""
    p = Project(tmp_path, name=".")
    p.data = tmp_path / "share" / "app"
    p.write("a.txt", "one")
    try:
        start = p.turn()
        end = p.call(lambda: p.write("a.txt", "two"))
        assert p.changes(start, end) == {"a.txt": ("changed", "this")}
        assert p.store.not_covered() == {"share/app": "own"}
    finally:
        close_all(p.data)
