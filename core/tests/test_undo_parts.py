"""Single parts of the undo store that a whole run can't reach on every system (TD-5585)."""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest

from tests.undo_kit import Project
from tstd import undo_paths, undo_scan
from tstd.undo_paths import as_listed, below
from tstd.undo_scan import Unreadable, online_only, read_whole
from tstd.undo_store import close_all
from tstd.undo_who import Call, Watch, booking, by


@pytest.fixture
def project(tmp_path: Path) -> Iterator[Project]:
    p = Project(tmp_path)
    yield p
    close_all(p.data)


def test_a_tool_may_spell_a_name_as_the_disk_does_not(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    """macOS and Windows find ``readme.md`` for ``README.md``; the look lists one name."""
    project.write("Docs/README.md", "x")
    project.write("caf\u00e9.txt", "x")
    top = os.fsencode(project.top)
    assert as_listed(top, b"docs/readme.md") == b"Docs/README.md"
    assert as_listed(top, "cafe\u0301.txt".encode()) == "caf\u00e9.txt".encode()
    assert as_listed(top, b"docs/New.md") == b"Docs/New.md"
    monkeypatch.setattr(undo_paths, "_LOOSE_NAMES", True)
    assert below(top, ["docs/readme.md"]) == frozenset({b"Docs/README.md"})


def test_paths_of_a_tool(project: Project, tmp_path: Path) -> None:
    top = os.fsencode(os.path.realpath(project.top))
    project.write("src/a.py", "x")
    assert below(top, [project.top / "src/a.py", "src/../b"]) == frozenset({b"src/a.py", b"b"})
    assert below(top, [tmp_path / "elsewhere", "../x"]) == frozenset()
    assert below(top, ["src"]) is None


@pytest.mark.parametrize(
    ("st", "online"),
    [
        ({"st_flags": 0x40000000}, True),
        ({"st_file_attributes": 0x400000}, True),
        ({"st_file_attributes": 0x1000}, True),
        ({"st_file_attributes": 0x20, "st_flags": 0}, False),
        ({}, False),
    ],
)
def test_files_that_lie_online_are_known(st: dict[str, int], online: bool) -> None:
    assert online_only(cast(os.stat_result, SimpleNamespace(**st))) is online


def test_a_file_that_lies_online_is_named_and_never_read(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    project.write("cloud.doc", "x" * 5000)
    monkeypatch.setattr("tstd.undo_look.online_only", lambda st: st.st_size == 5000)

    def never(*args: object) -> None:
        raise AssertionError("it was read")

    with monkeypatch.context() as patch:
        patch.setattr("tstd.undo_look.read_whole", never)
        start = project.turn()
    end = project.call(lambda: (project.top / "cloud.doc").unlink())
    (change,) = project.changed(start, end)
    assert (change.how, change.lost) == ("removed", "online")
    assert project.store.put_back("A", 9, start, ["cloud.doc"]).not_done == {"cloud.doc": "online"}


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no such files")
def test_a_pipe_in_a_files_place_is_not_waited_for(tmp_path: Path) -> None:
    os.mkfifo(tmp_path / "pipe")
    with pytest.raises(Unreadable):
        read_whole(os.fsencode(tmp_path / "pipe"), 100)


def test_the_bytes_of_a_file_that_grows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "log"
    path.write_bytes(b"1" * 10)
    read = undo_scan._read

    def grows(fd: int, size: int, limit: int) -> bytes:
        data = read(fd, size, limit)
        with open(path, "ab") as log:
            log.write(b"2")
        return data

    monkeypatch.setattr(undo_scan, "_read", grows)
    data, _st, sure = read_whole(os.fsencode(path), 100)
    assert not sure and data.startswith(b"1" * 10)


def test_a_content_the_disk_gives_back_wrong_is_lost_not_wrong(project: Project) -> None:
    project.write("a", os.urandom(5_000))
    start = project.turn()
    project.call(lambda: project.write("a", b"new"))
    held = project.store._held
    assert held is not None
    segment = held.folder / "small" / "000001"
    data = bytearray(segment.read_bytes())
    data[2_000] ^= 1
    segment.write_bytes(data)
    assert project.store.read(start, "a") is None
    done = project.store.put_back("A", 9, start, ["a"])
    assert done.not_done == {"a": "gone"} and project.text("a") == "new"


def test_what_cannot_be_packed_is_kept_plain(project: Project) -> None:
    photo, text = os.urandom(600_000), b"a line of text\n" * 40_000
    project.write("photo", photo)
    project.write("text", text)
    point = project.turn()
    held = project.store._held
    assert held is not None
    assert 600_000 <= (held.folder / "small" / "000001").stat().st_size < 610_000
    assert project.store.read(point, "photo") == photo
    assert project.store.read(point, "text") == text


def test_calls_of_a_folder_that_nobody_looks_at_do_not_pile_up() -> None:
    watch, still = Watch(), Call("B", "server", running=True)
    watch.begin(still)
    for i in range(1_000):
        call = Call(f"chat{i % 3}", str(i), look_began=i, began=i + 1, ended=i + 2)
        watch.begin(call, git_only=i % 2 == 0)
        watch.end(call)
    assert len(watch.since) <= 110
    watch._merge()
    assert len(watch.since) == 7 and watch.since[-1][0] is still
    ends = [c.ended for c, _ in watch.since if c.session == "chat0"]
    assert sorted(ends, key=lambda e: e or 0) == [998, 1001]
    calls = watch.suspects(b"file", None)
    assert by(booking(calls), "chat0") == "unsure" and by(booking(calls), "D") == "other_chat"


@pytest.mark.parametrize(
    ("calls", "doubt", "word"),
    [
        ([], False, "hand"),
        ([], True, "hand"),
        ([Call("A", "1")], False, "this"),
        ([Call("A", "1")], True, "unsure"),
        ([Call("A", "1", cut=True)], False, "unsure"),
        ([Call("A", "1"), Call("A", "2")], False, "this"),
        ([Call("A", "1"), Call("B", "2")], False, "unsure"),
        ([Call("B", "2")], False, "other_chat"),
        ([Call("B", "2")], True, "other_chat"),
        ([Call("A", "1", running=True)], False, "running"),
        ([Call("A", "1", running=True), Call("A", "2")], False, "this"),
        ([Call("A", "1", running=True), Call("B", "2")], False, "unsure"),
    ],
)
def test_the_word_for_who_did_it(calls: list[Call], doubt: bool, word: str) -> None:
    assert by(booking(calls, doubt), "A") == word
