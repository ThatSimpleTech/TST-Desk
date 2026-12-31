"""Undo for a whole project: points, what changed, and putting it back (TD-5585)."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.undo_kit import Project, fill
from tstd.undo_store import CannotPutBack, PointGone, UndoStore, close_all

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="a POSIX shell and its files")


@pytest.fixture
def project(tmp_path: Path) -> Iterator[Project]:
    p = Project(tmp_path)
    yield p
    close_all(p.data)
    for here, _folders, _names in os.walk(p.top):
        os.chmod(here, 0o700)


COMMANDS = {
    "rm -rf": "rm -rf src hollow data.bin",
    "mv": "mv src lib && mv readme.md README",
    "sed -i": "sed -i.bak s/one/two/ src/main.py",
    "a script": "for i in 1 2 3; do mkdir -p out/$i; echo $i > out/$i/f; done; rm .env",
    "over in place": "printf 'changed' > data.bin; printf x >> empty.txt",
    "a folder for a file": "rm readme.md; mkdir readme.md; echo x > readme.md/x",
    "a file for a folder": "rm -rf src; echo file > src",
    "links": "ln -s /etc/hosts l; rm readme.md; ln -s src/main.py readme.md",
    "rights": "chmod 755 src/main.py; chmod 600 readme.md",
    "a folder's rights": "chmod 500 src/deep; rmdir hollow; echo x >> readme.md",
    "nothing": "true",
}


@posix_only
@pytest.mark.parametrize("command", COMMANDS.values(), ids=COMMANDS.keys())
def test_what_a_command_did_is_undone(project: Project, command: str) -> None:
    fill(project)
    was = project.snapshot()
    start = project.turn()
    end = project.shell(command)
    became = project.snapshot()
    changed = project.changed(start, end)
    assert bool(changed) == (command != "true")
    assert {c.by for c in changed} <= {"this"}

    done = project.store.put_back("A", 9, start, [c.path for c in changed])
    assert not done.not_done
    assert project.snapshot() == was
    assert project.changed(start, done.after or 0) == []

    again = project.store.put_back("A", 10, done.before, [c.path for c in changed])
    assert not again.not_done
    assert project.snapshot() == became


def test_changes_name_what_happened(project: Project) -> None:
    fill(project)
    start = project.turn()

    def work() -> None:
        project.write("src/main.py", "print('two')\n")
        project.write("new.txt", "n")
        os.unlink(project.top / "readme.md")

    end = project.call(work)
    assert project.changes(start, end) == {
        "new.txt": ("added", "this"),
        "readme.md": ("removed", "this"),
        "src/main.py": ("changed", "this"),
    }
    assert project.store.read(start, "src/main.py") == b"print('one')\n"
    assert project.store.read(end, "src/main.py") == b"print('two')\n"
    assert project.store.read(end, "readme.md") is None
    assert project.store.read(start, "new.txt") is None
    kept = project.store.look(start, "readme.md")
    assert kept is not None and (kept.kind, kept.size, kept.lost) == ("file", 6, None)
    assert project.store.look(start, "new.txt") is None


def test_put_in_and_taken_out_again_is_no_change(project: Project) -> None:
    fill(project)
    start = project.turn()
    project.call(lambda: project.write("src/main.py", "worse\n"))
    end = project.call(lambda: project.write("src/main.py", "print('one')\n"))
    assert project.changed(start, end) == []


def test_file_tools_look_at_their_paths_only(project: Project) -> None:
    fill(project)
    start = project.turn()
    project.write("readme.md", "typed by hand\n")
    end = project.call(
        lambda: project.write("made/new.py", "n = 1\n"),
        paths=[str(project.top / "made/new.py"), "/somewhere/else.txt"],
    )
    assert project.changes(start, end) == {"made/new.py": ("added", "this")}
    later = project.turn()
    assert project.changes(start, later) == {
        "made/new.py": ("added", "this"),
        "readme.md": ("changed", "hand"),
    }
    done = project.store.put_back("A", 9, start, ["made/new.py"])
    assert not (project.top / "made").exists() and not done.not_done
    assert project.text("readme.md") == "typed by hand\n"


@posix_only
def test_a_file_tool_writing_through_a_link_is_seen(project: Project) -> None:
    fill(project)
    (project.top / "short.py").symlink_to("src/main.py")
    start = project.turn()
    end = project.call(lambda: project.write("short.py", "via link\n"), paths=["short.py"])
    assert project.changes(start, end) == {"src/main.py": ("changed", "this")}


def test_the_persons_words_stay_when_steps_are_taken_out(project: Project) -> None:
    lines = [f"line {i}\n" for i in range(9)]
    project.write("notes.md", "".join(lines))
    start = project.turn()
    lines[1] = "agent\n"
    project.call(lambda: project.write("notes.md", "".join(lines)))
    lines[7] = "mine\n"
    project.write("notes.md", "".join(lines))
    end = project.turn("B")
    assert project.changes(start, end) == {"notes.md": ("changed", "unsure")}
    assert project.changed(start, end)[0].parts == ("this", "hand")
    steps = project.store.steps(start, end, "notes.md")
    assert [s.by for s in steps] == ["this", "hand"]
    assert all(s.before is not None and s.after is not None for s in steps)
    assert steps[0].after == steps[1].before and b"mine" in (steps[1].after or b"")

    lines[1] = "line 1\n"
    done = project.store.put_back("A", 9, start, [], merged={"notes.md": "".join(lines).encode()})
    assert done.written == ("notes.md",)
    assert project.text("notes.md") == "".join(lines)


def test_what_is_typed_before_a_putting_back_is_kept(project: Project) -> None:
    project.write("a.txt", "one\n")
    start = project.turn()
    project.call(lambda: project.write("a.txt", "agent\n"))
    project.write("a.txt", "agent, and an hour of my own words\n")
    done = project.store.put_back("A", 9, start, ["a.txt"])
    assert project.text("a.txt") == "one\n"
    project.store.put_back("A", 10, done.before, ["a.txt"])
    assert project.text("a.txt") == "agent, and an hour of my own words\n"


def test_a_file_that_changes_during_the_putting_back_stays(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tstd.undo_put_back import Putting

    project.write("a.txt", "one\n")
    project.write("b.txt", "one\n")
    start = project.turn()

    def work() -> None:
        project.write("a.txt", "two\n")
        project.write("b.txt", "two\n")

    project.call(work)
    run = Putting.run

    def typed_just_now(self: Putting) -> None:
        project.write("a.txt", "typed just now\n")
        run(self)

    monkeypatch.setattr(Putting, "run", typed_just_now)
    done = project.store.put_back("A", 9, start, ["a.txt", "b.txt"])
    assert done.not_done == {"a.txt": "changed"} and done.written == ("b.txt",)
    assert project.text("a.txt") == "typed just now\n"


@posix_only
def test_nothing_is_written_through_a_link(project: Project, tmp_path: Path) -> None:
    fill(project)
    outside = tmp_path / "outside"
    outside.mkdir()
    start = project.turn()
    end = project.shell(f"rm -rf src; ln -s '{outside}' src")
    done = project.store.put_back("A", 9, start, ["src/main.py"])
    assert list(outside.iterdir()) == [] and "src/main.py" in done.not_done
    project.store.put_back("A", 9, start, [c.path for c in project.changed(start, end)])
    assert project.text("src/main.py") == "print('one')\n"
    assert not (project.top / "src").is_symlink() and list(outside.iterdir()) == []


@pytest.mark.parametrize("path", ["../x", "/etc/x", "a/../../x", "", "a//b", "./x"])
def test_paths_out_of_the_project_are_refused(project: Project, path: str) -> None:
    start = project.turn()
    with pytest.raises(ValueError, match="not a path of the project"):
        project.store.put_back("A", 1, start, [path])


def test_one_store_for_a_folder_however_it_is_named(project: Project, tmp_path: Path) -> None:
    here = project.store
    assert UndoStore.for_project(project.data, project.top / "." / ".." / "project") is here
    if sys.platform != "win32":
        (tmp_path / "other").symlink_to(project.top)
        assert UndoStore.for_project(project.data, tmp_path / "other") is here


def test_points_survive_a_restart(project: Project) -> None:
    fill(project)
    start = project.turn()
    end = project.call(lambda: project.write("readme.md", "two\n"))
    close_all(project.data)
    assert project.changes(start, end) == {"readme.md": ("changed", "this")}
    assert project.store.first_point("A", 1) == start
    assert project.store.first_point("A", 2) == start + 1
    assert project.store.first_point("A", 99) is None
    project.store.put_back("A", 9, start, ["readme.md"])
    assert project.text("readme.md") == "hello\n"


def test_unknown_points(project: Project) -> None:
    start = project.turn()
    with pytest.raises(PointGone):
        project.store.changed(1, start)
    with pytest.raises(PointGone):
        project.store.read(start + 5, "a")
    with pytest.raises(PointGone):
        project.store.put_back("A", 1, 7, [])


def test_a_look_under_way_ends_when_the_app_closes(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tstd.undo_look import Look

    for i in range(50):
        project.write(f"f{i}", str(i))
    take, reached, go_on = Look._take, threading.Event(), threading.Event()

    def slow(self: Look, path: bytes, st: os.stat_result) -> object:
        reached.set()
        go_on.wait(10)
        return take(self, path, st)

    monkeypatch.setattr(Look, "_take", slow)
    store, got = project.store, []
    looking = threading.Thread(target=lambda: got.append(store.point("A", 1, "turn", "")))
    looking.start()
    reached.wait(10)
    closing = threading.Thread(target=store.close)
    closing.start()
    while not store._stop.is_set():
        pass
    go_on.set()
    looking.join(10)
    closing.join(10)
    assert got == [None] and store.why_off() == "the app is closing"
    monkeypatch.undo()
    assert store.point("A", 1, "turn", "") is not None


def test_another_engine_in_the_same_data_folder_has_no_undo(project: Project) -> None:
    project.write("a.txt", "one")
    project.turn()
    script = (
        "import sys; from pathlib import Path; from tstd.undo_store import UndoStore\n"
        "s = UndoStore.for_project(Path(sys.argv[1]), Path(sys.argv[2]))\n"
        "print(s.point('B', 1, 'turn', ''), '|', s.why_off())"
    )
    run = [sys.executable, "-c", script, str(project.data), str(project.top)]
    out = subprocess.run(run, capture_output=True, text=True, check=True).stdout
    assert out.strip() == "None | another TST Desk is using the undo folder"
    close_all(project.data)
    out = subprocess.run(run, capture_output=True, text=True, check=True).stdout
    assert out.strip().endswith("| None") and out[0].isdigit()


def test_a_newer_index_is_left_alone(project: Project) -> None:
    from tstd.undo_pack import connect

    project.turn()
    index = project.store.room.index_folder(project.store.key) / "index.db"
    close_all(project.data)
    db = connect(index)
    db.execute("pragma user_version=99")
    db.close()
    assert project.store.point("A", 1, "turn", "") is None
    assert project.store.why_off() == "a newer TST Desk wrote the undo folder"
    with pytest.raises(CannotPutBack):
        project.store.put_back("A", 1, 1, [])


@pytest.mark.parametrize("which", ["index", "pack"])
def test_a_database_broken_inside_is_made_anew(project: Project, which: str) -> None:
    """Its first page is whole, so it opens; what lies behind is rubbish."""
    for i in range(400):
        project.write(f"f{i:04}", f"text {i} " * 20)
    project.turn()
    room, key = project.store.room, project.store.key
    folder = room.index_folder(key) if which == "index" else room.folder / "packs"
    path = next(folder.rglob("index.db" if which == "index" else "pack.db"))
    close_all(project.data)
    whole = path.read_bytes()
    path.write_bytes(whole[:4096] + b"rubbish!" * ((len(whole) - 4096) // 8))
    store = project.store
    for i in range(400):
        project.write(f"f{i:04}", f"other {i}")
    tries = [store.point("A", n, "turn", "") for n in range(3)]
    assert tries[-1] is not None, store.why_off()
    end = project.call(lambda: project.write("f0001", "agent"))
    assert project.changes(tries[-1], end) == {"f0001": ("changed", "this")}
    project.store.put_back("A", 9, tries[-1], ["f0001"])
    assert project.text("f0001") == "other 1"


@pytest.mark.parametrize("which", ["index", "pack"])
def test_a_broken_database_is_made_anew(project: Project, which: str) -> None:
    fill(project)
    start = project.turn()
    room, key = project.store.room, project.store.key
    broken = (
        room.index_folder(key) / "index.db"
        if which == "index"
        else room.folder / "packs" / project.store._pack / "pack.db"
    )
    close_all(project.data)
    broken.write_bytes(b"no database " * 1000)
    with pytest.raises(PointGone):
        project.store.changed(start, start)
    again = project.turn()
    end = project.call(lambda: project.write("readme.md", "two\n"))
    assert project.changes(again, end) == {"readme.md": ("changed", "this")}
    project.store.put_back("A", 9, again, ["readme.md"])
    assert project.text("readme.md") == "hello\n"
