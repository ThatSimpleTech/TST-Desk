"""What the wiring asks of the undo store: sure edits, big files, slow folders (TD-5585)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.undo_kit import Project
from tstd import undo_big, undo_slow
from tstd.undo_pack import digest
from tstd.undo_store import UndoStore, close_all

PHOTO = 1_200_000


@pytest.fixture
def project(tmp_path: Path) -> Iterator[Project]:
    p = Project(tmp_path)
    p.write("a.txt", "one\n")
    p.write("b.txt", "one\n")
    yield p
    close_all(p.data)


def edit(p: Project, path: str, text: str, chat: str = "A", wrote: str | None = None) -> int:
    """A file tool's edit, with the hash of what it wrote."""
    p.store.point(chat, 1, "before", f"edit {path}", [path])
    p.write(path, text)
    said = {path: digest((text if wrote is None else wrote).encode())}
    end = p.store.point(chat, 1, "after", f"edit {path}", [path], said)
    assert end is not None
    return end


# ── An edit that says what it wrote ──────────────────────────────────────


def test_an_edit_beside_another_chats_program_is_sure(project: Project) -> None:
    start = project.turn()
    project.point("before", "server", "B")
    project.point("background", "server", "B")
    end = edit(project, "a.txt", "two\n")
    assert project.changes(start, end) == {"a.txt": ("changed", "this")}


def test_an_edit_that_the_program_wrote_over_is_not(project: Project) -> None:
    start = project.turn()
    project.point("before", "server", "B")
    project.point("background", "server", "B")
    end = edit(project, "a.txt", "by the server\n", wrote="two\n")
    assert project.changes(start, end) == {"a.txt": ("changed", "unsure")}


def test_an_edit_that_another_look_saw_first_is_sure(project: Project) -> None:
    start = project.turn()
    project.point("before", "server", "B")
    project.store.point("A", 1, "before", "e", ["new/c.txt"])
    project.write("new/c.txt", "three\n")
    seen = project.point("after", "server", "B")
    assert project.changes(start, seen)["new/c.txt"] == ("added", "unsure")
    end = project.store.point(
        "A", 1, "after", "e", ["new/c.txt"], {"new/c.txt": digest(b"three\n")}
    )
    assert end is not None
    assert project.changes(start, end)["new/c.txt"] == ("added", "this")


def test_an_edit_with_no_look_before_it_stays_unsure(project: Project) -> None:
    start = project.turn()
    project.write("a.txt", "the person's\n")
    project.write("a.txt", "two\n")
    said = {"a.txt": digest(b"two\n")}
    end = project.store.point("A", 1, "after", "late", ["a.txt"], said)
    assert end is not None
    assert project.changes(start, end) == {"a.txt": ("changed", "unsure")}


def test_a_change_says_whether_a_command_had_a_part_and_which_chats(project: Project) -> None:
    start = project.turn()
    edit(project, "a.txt", "two\n")
    project.shell("echo more >> b.txt")
    project.shell("echo c > c.txt", chat="B")
    end = project.shell("echo d >> a.txt; echo d > d.txt", chat="A")
    found = {c.path: (c.by, c.command, c.chats) for c in project.changed(start, end)}
    assert found == {
        "a.txt": ("this", True, ()),
        "b.txt": ("this", True, ()),
        "c.txt": ("other_chat", True, ("B",)),
        "d.txt": ("this", True, ()),
    }
    again = project.turn()
    end = edit(project, "a.txt", "three\n")
    assert [c.command for c in project.changed(again, end)] == [False]


# ── Photos and archives ──────────────────────────────────────────────────


def small_files(p: Project) -> int:
    held = p.store._held
    assert held is not None
    return sum(path.stat().st_size for path in (held.folder / "small").iterdir())


def test_a_photo_is_linked_and_not_packed(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(undo_big, "clone", lambda source, target: False)
    monkeypatch.setattr(undo_big, "room_for", lambda folder, size: False)  # a full disk's rule
    photo = os.urandom(PHOTO)
    project.write("photo.jpg", photo)
    project.write("table.csv", "1,2,3\n" * (PHOTO // 6))
    start = project.turn()
    assert small_files(project) < PHOTO / 2  # the table is there, packed
    held = project.store._held
    assert held is not None and project.store.room.copier.settle(30)
    assert len(list((held.folder / "big").iterdir())) == 1  # settled: no half of a copy beside it
    assert held.big.links() == []  # it is copied though a big file would not be
    (project.top / "photo.jpg").write_bytes(b"written over in place")
    end = project.shell("rm photo.jpg table.csv")
    change = {c.path: c.lost for c in project.changed(start, end)}
    assert change == {"photo.jpg": None, "table.csv": None}
    done = project.store.put_back("A", 9, start, list(change))
    assert not done.not_done and (project.top / "photo.jpg").read_bytes() == photo


def test_a_photo_that_comes_anew_with_the_same_bytes_is_no_change(project: Project) -> None:
    photo = os.urandom(PHOTO)
    project.write("photo.jpg", photo)
    project.write("other.jpg", photo)
    start = project.turn()
    project.call(lambda: (project.top / "photo.jpg").unlink())
    end = project.call(lambda: project.write("photo.jpg", photo))
    assert project.changes(start, end) == {}
    end = project.call(lambda: project.write("photo.jpg", os.urandom(PHOTO)))
    assert project.changes(start, end) == {"photo.jpg": ("changed", "this")}


# ── A big file that every command writes into ────────────────────────────


@pytest.fixture
def database(project: Project, monkeypatch: pytest.MonkeyPatch) -> Project:
    monkeypatch.setattr(undo_big, "BIG_BYTES", 100_000)
    monkeypatch.setattr(undo_big, "room_for", lambda folder, size: True)
    project.write("base.db", os.urandom(150_000))
    return project


def grow(p: Project) -> int:
    def write() -> None:
        p.write("new", os.urandom(150_000))
        os.replace(p.top / "new", p.top / "base.db")

    return p.call(write)


def bigs(p: Project) -> int:
    held = p.store._held
    assert held is not None and p.store.room.copier.settle(30)
    return len(list((held.folder / "big").iterdir()))


def test_of_a_database_two_states_are_kept_for_each_message(database: Project) -> None:
    was = database.snapshot()
    first = database.turn()
    middle = grow(database)
    grow(database)
    end = grow(database)
    assert bigs(database) == 2
    assert [c.lost for c in database.changed(first, end)] == [None]
    assert [c.lost for c in database.changed(middle, end)] == ["between"]
    between = database.snapshot()
    second = database.turn()
    grow(database)
    grow(database)
    assert bigs(database) == 3  # each message has its own
    paths = ["base.db"]
    assert not database.store.put_back("A", 8, second, paths).not_done
    assert database.snapshot() == between
    done = database.store.put_back("A", 9, first, paths)
    assert not done.not_done and database.snapshot() == was
    assert not database.store.put_back("A", 9, done.before, paths).not_done
    assert database.snapshot() == between


def test_a_state_in_between_that_lies_elsewhere_stays(database: Project) -> None:
    database.turn()
    grow(database)
    middle = database.shell("mv base.db moved.db")
    was = (database.top / "moved.db").read_bytes()
    end = database.shell("mv moved.db base.db")
    assert database.store.read(middle, "moved.db") == was
    assert database.changes(middle, end)["base.db"] == ("added", "this")


def test_a_small_file_keeps_every_state(project: Project) -> None:
    project.turn()
    middle = project.shell("echo two > a.txt")
    project.shell("echo three > a.txt")
    assert project.store.read(middle, "a.txt") == b"two\n"


# ── A folder that takes too long to look through ─────────────────────────


@pytest.fixture
def slow(project: Project, monkeypatch: pytest.MonkeyPatch) -> Project:
    monkeypatch.setattr(undo_slow, "SLOW_LOOK_S", -1.0)
    return project


def test_in_a_slow_folder_edits_are_covered_and_commands_are_not(slow: Project) -> None:
    start = slow.turn()
    assert slow.store.slow and slow.store.not_covered(start) == {".": "slow"}
    end = slow.shell("echo two > b.txt; echo c > c.txt")
    assert slow.changes(start, end) == {}
    end = edit(slow, "a.txt", "two\n")
    assert slow.changes(start, end) == {"a.txt": ("changed", "this")}
    done = slow.store.put_back("A", 9, start, ["a.txt"])
    assert done.written == ("a.txt",) and slow.text("a.txt") == "one\n"
    assert slow.text("b.txt") == "two\n"
    assert slow.changes(start, done.after or 0) == {}
    assert not slow.store.put_back("A", 9, done.before, ["a.txt"]).not_done
    assert slow.text("a.txt") == "two\n"


def test_an_edit_after_a_command_that_was_not_covered(slow: Project) -> None:
    """The edit's look finds what the command did, but not when: it is no more than named."""
    start = slow.turn()
    slow.shell("echo two > a.txt")
    end = edit(slow, "a.txt", "three\n")
    [change] = slow.changed(start, end)
    assert (change.by, change.parts, change.command) == ("unsure", ("unsure", "this"), True)
    assert slow.store.read(start, "a.txt") == b"one\n"


def test_a_slow_folder_that_got_quick_is_covered_again(
    slow: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    start = slow.turn()
    slow.shell("echo two > b.txt")
    close_all(slow.data)
    monkeypatch.setattr(undo_slow, "SLOW_LOOK_S", 60.0)
    again = slow.turn()
    assert slow.changes(start, again) == {"b.txt": ("changed", "unsure")}  # nobody saw who
    assert slow.store.not_covered(start) == {".": "slow"}
    assert slow.store.not_covered(again) == {}
    end = slow.shell("echo three > b.txt")
    assert slow.changes(again, end) == {"b.txt": ("changed", "this")}


def test_the_turn_after_a_slow_one_tries_again(
    slow: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    slow.turn()
    slow.shell("echo two > b.txt")
    monkeypatch.setattr(undo_slow, "SLOW_LOOK_S", 60.0)
    slow.shell("echo two > a.txt")
    assert slow.store.slow, "it tries again in the turn itself"
    again = slow.turn()
    end = slow.shell("echo three > b.txt")
    assert slow.changes(again, end) == {"b.txt": ("changed", "this")}
    assert slow.store.not_covered(again) == {}

    # A quick turn in between: the next slow one is the first again.
    monkeypatch.setattr(undo_slow, "SLOW_LOOK_S", -1.0)
    slow.turn()
    assert slow.store.slow
    monkeypatch.setattr(undo_slow, "SLOW_LOOK_S", 60.0)
    slow.turn()
    assert not slow.store.slow


def test_after_two_slow_turns_in_a_row_it_stays_so_until_the_engine_starts_anew(
    slow: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    slow.turn()
    slow.turn()
    monkeypatch.setattr(undo_slow, "SLOW_LOOK_S", 60.0)
    for _ in range(3):
        start = slow.turn()
        assert slow.store.slow and slow.store.not_covered(start) == {".": "slow"}
        assert slow.changes(start, slow.shell("date > b.txt")) == {}
    close_all(slow.data)
    start = slow.turn()
    assert not slow.store.slow and slow.store.not_covered(start) == {}


def test_one_turn_counts_once_though_another_chat_looked_again_in_between() -> None:
    slowness = undo_slow.Slowness()
    long, short = undo_slow.SLOW_LOOK_S + 1, 0.1
    slowness.turn_begins()
    slowness.looked(("A", 1), long)
    slowness.turn_begins()
    slowness.looked(("B", 1), short)
    slowness.looked(("A", 1), long)
    assert slowness.now
    slowness.turn_begins()
    assert not slowness.now
    slowness.looked(("B", 2), long)
    slowness.turn_begins()
    assert slowness.now


# ── Finding a folder and a message again ─────────────────────────────────


def test_the_real_path_leads_to_the_folder_whatever_lies_there_now(
    project: Project, tmp_path: Path
) -> None:
    start = project.turn()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()

    def swap() -> None:
        os.rename(project.top, tmp_path / "moved")
        project.top.symlink_to(elsewhere)

    project.call(swap)
    close_all(project.data)
    assert UndoStore.for_project(project.data, project.top).first_point("A", 0) is None
    close_all(project.data)
    store = UndoStore.for_project(project.data, project.top, as_is=True)
    assert store.first_point("A", 0) == start
    assert not store.put_back("A", 9, start, [".", "a.txt", "b.txt"]).not_done
    assert project.text("a.txt") == "one\n" and not project.top.is_symlink()


def test_a_message_is_found_by_its_number(project: Project) -> None:
    project.store.point("A", 3, "before", "c")
    turn = project.store.point("A", 4, "turn", "")
    project.store.point("A", 4, "before", "d")
    assert project.store.turn_point("A", 4) == turn
    assert project.store.turn_point("A", 3) is None
    assert project.store.turn_point("B", 4) is None
