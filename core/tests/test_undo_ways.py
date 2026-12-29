"""Links where folders were, rights that were taken away, and files somebody wrote among a
tool's (TD-5585)."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from tests.undo_kit import Project, fill
from tstd.undo_place import look_at
from tstd.undo_put_back import Putting
from tstd.undo_store import close_all

pytestmark = [
    pytest.mark.skipif(sys.platform == "win32", reason="a POSIX shell and its files"),
    pytest.mark.skipif(getattr(os, "geteuid", lambda: 1)() == 0, reason="root may do all"),
]


@pytest.fixture
def project(tmp_path: Path) -> Iterator[Project]:
    p = Project(tmp_path)
    fill(p)
    yield p
    close_all(p.data)
    p.top.chmod(0o700)
    for here, folders, _names in os.walk(p.top):
        for name in folders:
            if not os.path.islink(os.path.join(here, name)):
                os.chmod(os.path.join(here, name), 0o700)


@pytest.fixture
def outside(tmp_path: Path) -> Path:
    """A folder that is none of the project's, with files of the same names."""
    for name in ("diary.txt", "readme.md", "main.py", "deep/er/util.py"):
        (tmp_path / "outside" / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "outside" / name).write_text("not the project's")
    return tmp_path / "outside"


def tree(top: Path) -> dict[str, str]:
    return {str(p.relative_to(top)): p.read_text() for p in top.rglob("*") if p.is_file()}


def test_a_link_in_the_place_of_the_whole_project(project: Project, outside: Path) -> None:
    was, theirs = project.snapshot(), tree(outside)
    start = project.turn()
    aside = project.top.with_name("aside")

    def work() -> None:
        project.top.rename(aside)
        project.top.symlink_to(outside)

    end = project.call(work)
    changes = project.changes(start, end)
    assert changes.pop(".") == ("changed", "this")
    assert changes and set(changes.values()) == {("removed", "this")}
    assert project.store.read(end, "diary.txt") is None
    assert project.store.not_covered() == {".": "link"}
    done = project.store.put_back("A", 9, start, [".", *changes])
    assert not done.not_done and not project.top.is_symlink()
    assert project.snapshot() == was and tree(outside) == theirs


def test_a_folder_that_becomes_a_link_while_it_is_read(
    project: Project, outside: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tstd import undo_look

    read, src = undo_look.read_whole, project.top / "src"

    def swapped(*args: object) -> object:
        if not src.is_symlink() and os.path.basename(os.fsdecode(args[0])) == "main.py":  # type: ignore[arg-type]
            src.rename(project.top.with_name("aside"))
            src.symlink_to(outside)
        return read(*args)  # type: ignore[arg-type]

    monkeypatch.setattr(undo_look, "read_whole", swapped)
    point = project.turn()
    assert src.is_symlink()
    assert project.store.read(point, "src/main.py") in (None, b"print('one')\n")


@pytest.mark.skipif(sys.platform != "linux", reason="only Linux names a file by its open folder")
def test_a_folder_that_becomes_a_link_while_it_is_written_to(
    project: Project, outside: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tstd import undo_put_back

    write, src, theirs = undo_put_back.write_bytes, project.top / "src", tree(outside)

    def swapping(data: bytes) -> Callable[[bytes], bool]:
        def fill_it(target: bytes) -> bool:
            src.rename(project.top.with_name("aside"))
            src.symlink_to(outside)
            return write(data)(target)

        return fill_it

    start = project.turn()
    project.shell("rm src/main.py")
    monkeypatch.setattr(undo_put_back, "write_bytes", swapping)
    project.store.put_back("A", 9, start, ["src/main.py"])
    assert src.is_symlink() and tree(outside) == theirs


def test_nothing_is_seen_through_a_link(project: Project, outside: Path) -> None:
    project.sh(f"rm -r src; ln -s {outside} src")
    top = os.fsencode(project.top)
    assert look_at(top, b"src") is not None and look_at(top, b"readme.md") is not None
    assert look_at(top, b"src/main.py") is None and look_at(top, b"src/deep/er/util.py") is None


def test_a_link_that_becomes_a_file_during_a_look(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    link, readlink = project.top / "link", os.readlink
    link.symlink_to("readme.md")

    def meanwhile(path: bytes, **where: int | None) -> bytes:
        if os.fsencode(path).endswith(b"link") and link.is_symlink():
            link.unlink()
            link.write_text("a file now")
        return readlink(path, **where)

    monkeypatch.setattr(os, "readlink", meanwhile)
    point = project.turn()
    assert project.store.read(point, "link") == b"a file now"
    assert project.store.read(point, "readme.md") == b"hello\n"


@pytest.mark.parametrize(
    "command",
    [
        "chmod 000 readme.md",
        "chmod -R 644 . || true",
        "chmod -R 600 src || true",
        "chmod -R a-rwx src || true",
        "find . -depth -exec chmod 600 {} ';' || true",
        "chmod 700 src; chmod +x readme.md",
        "echo two > src/main.py; echo n > src/new; chmod 555 src",
        "rm -r src/deep; chmod 500 src .",
    ],
)
def test_rights_that_were_taken_away_come_back(project: Project, command: str) -> None:
    project.top.chmod(0o755)
    was = project.snapshot()
    start = project.turn()
    end = project.shell(command)
    changes = project.changes(start, end)
    assert changes and {who for _, who in changes.values()} == {"this"}
    done = project.store.put_back("A", 9, start, list(changes))
    assert not done.not_done and {*done.written, *done.removed} >= set(changes)
    assert project.top.stat().st_mode & 0o777 == 0o755
    assert project.snapshot() == was


def test_rights_of_a_folder_stay_when_nobody_asks(project: Project) -> None:
    start = project.turn()
    project.shell("chmod 500 src; echo two > src/main.py")
    done = project.store.put_back("A", 9, start, ["src/main.py"])
    assert done.written == ("src/main.py",) and project.text("src/main.py") == "print('one')\n"
    assert (project.top / "src").stat().st_mode & 0o777 == 0o500


def test_a_file_where_a_folder_was_stays_when_nobody_asks(project: Project) -> None:
    start = project.turn()
    project.shell("rm -r src; echo n > src; chmod 640 src")
    done = project.store.put_back("A", 9, start, ["src/main.py"])
    assert "src/main.py" in done.not_done
    assert set(done.not_done.values()) == {"src is not a folder"}
    assert project.text("src") == "n\n"
    assert (project.top / "src").stat().st_mode & 0o777 == 0o640


def test_an_undo_of_folders_only_can_be_taken_back(project: Project) -> None:
    start = project.turn()
    was = project.snapshot()
    project.shell("rmdir hollow; mkdir made")
    then = project.snapshot()
    done = project.store.put_back("A", 9, start, [])
    assert project.snapshot() == was
    project.store.put_back("A", 10, done.before, [])
    assert project.snapshot() == then


OWN = [
    ".yarn/patches/left-pad.patch",
    ".yarn/note.txt",
    "app/main.py",
    "app/src/deep.py",
    "cachelib/own.py",
    "node_modules/loose.js",
]


def test_what_somebody_wrote_among_a_tools_files_comes_back(project: Project) -> None:
    for path in OWN:
        project.write(path, f"mine {path}")
    project.write("app/pyvenv.cfg", "home = /usr/bin")
    project.write("app/lib/m.py", "m")
    project.write("cachelib/CACHEDIR.TAG", "Signature: 8a477f597d28d172789f06886806bc55")
    project.write("node_modules/left-pad/index.js", "x")
    start = project.turn()
    assert set(project.store.not_covered()) == {".yarn", "app", "cachelib", "node_modules"}
    end = project.shell("rm -rf .yarn app cachelib node_modules")
    assert project.changes(start, end) == {path: ("removed", "this") for path in OWN}
    # What is gone for good is named, though no look finds those folders any more.
    named = dict.fromkeys([".yarn", "app", "cachelib", "node_modules"], "tool")
    assert project.store.not_covered() == project.store.not_covered(start) == named
    assert project.store.not_covered(end) == {}
    project.store.put_back("A", 9, start, OWN)
    assert {path: project.text(path) for path in OWN} == {path: f"mine {path}" for path in OWN}


def test_a_file_that_changes_just_before_it_would_be_removed_stays(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = Putting.run

    def typed_meanwhile(self: Putting) -> None:
        project.write("made.txt", "the person went on typing here")
        run(self)

    start = project.turn()
    project.shell("echo agent > made.txt")
    monkeypatch.setattr(Putting, "run", typed_meanwhile)
    done = project.store.put_back("A", 9, start, ["made.txt"])
    assert dict(done.not_done) == {"made.txt": "changed"} and done.removed == ()
    assert project.text("made.txt") == "the person went on typing here"
