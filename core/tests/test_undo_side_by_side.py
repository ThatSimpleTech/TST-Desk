"""Several chats at the same files: nothing is booked for certain that another may have done
(TD-5585)."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.undo_kit import Project
from tstd.undo_store import UndoStore, close_all

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="needs a file's change time")


@pytest.fixture
def project(tmp_path: Path) -> Iterator[Project]:
    p = Project(tmp_path)
    p.write("a", "a")
    p.write("sub/x", "x")
    p.write("sub/y", "y")
    yield p
    close_all(p.data)


def test_a_tools_file_seen_first_by_another_chats_command(project: Project) -> None:
    """A's tool has written, and its second look is still to come when B's command ends."""
    start_b, start_a = project.turn("B"), project.turn("A")
    project.point("before", "b1", "B")
    project.point("before", "a1", "A", ["a", "new/n"])
    project.write("a", "A's words")
    project.write("new/n", "A's file")
    end_b = project.point("after", "b1", "B")
    end_a = project.point("after", "a1", "A", ["a", "new/n"])
    unsure = {"a": ("changed", "unsure"), "new/n": ("added", "unsure")}
    assert project.changes(start_b, end_b) == unsure
    assert project.changes(start_a, end_a) == unsure
    # So B undoes nothing of A's when it undoes what is its own for certain.
    mine = [path for path, (_, who) in project.changes(start_b, end_b).items() if who == "this"]
    project.store.put_back("B", 9, start_b, mine)
    assert project.text("a") == "A's words"


def test_a_tools_file_seen_first_by_a_persons_message(project: Project) -> None:
    start = project.turn("A")
    project.point("before", "a1", "A", ["a"])
    project.write("a", "A's words")
    seen = project.turn("B")
    assert project.changes(start, seen) == {"a": ("changed", "this")}


def test_what_the_person_does_after_a_tool_is_the_persons(project: Project) -> None:
    project.turn("A")
    end = project.call(lambda: project.write("a", "A's words"), "A", ["a"])
    project.write("a", "the person's")
    assert project.changes(end, project.turn("A")) == {"a": ("changed", "hand")}


def test_a_tool_whose_second_look_failed_may_have_changed_its_file(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tstd.undo_look import Look

    def broken(*args: object) -> None:
        raise OSError(5, "Input/output error")

    start = project.turn("A")
    project.point("before", "a1", "A", ["a"])
    project.write("a", "A's words")
    with monkeypatch.context() as patch:
        patch.setattr(Look, "named", broken)
        assert project.store.point("A", 3, "after", "a1", ["a"]) is None
    assert project.changes(start, project.turn("A")) == {"a": ("changed", "unsure")}


def test_a_command_that_writes_a_tools_file_while_the_tool_runs(project: Project) -> None:
    start = project.turn("A")
    project.turn("B")
    project.point("before", "b1", "B")
    project.point("before", "a1", "A", ["a"])
    project.write("a", "B's command wrote this")
    end = project.point("after", "a1", "A", ["a"])
    project.point("after", "b1", "B")
    assert project.changes(start, end) == {"a": ("changed", "unsure")}


def test_a_command_that_was_over_before_the_tool_began(project: Project) -> None:
    start = project.turn("A")
    project.call(lambda: project.write("b", "B's"), "B")
    end = project.call(lambda: project.write("a", "A's words"), "A", ["a"])
    assert project.changes(start, end) == {
        "a": ("changed", "this"),
        "b": ("added", "other_chat"),
    }


def test_a_tool_in_the_project_seen_from_a_folder_with_a_store_of_its_own(
    project: Project,
) -> None:
    inner = UndoStore.for_project(project.data, project.top / "sub")
    start = inner.point("B", 1, "turn", "")
    assert start is not None
    project.turn("A")
    inner.point("B", 2, "before", "b1")
    project.call(lambda: project.write("sub/x", "A's words"), "A", ["sub/x"])
    end = inner.point("B", 3, "after", "b1")
    assert end is not None
    assert [(c.path, c.by) for c in inner.changed(start, end)] == [("x", "unsure")]


def test_an_undo_beside_a_command_in_a_folder_with_a_store_of_its_own(project: Project) -> None:
    """The command changed nothing; what the undo changed isn't its doing for certain."""
    inner = UndoStore.for_project(project.data, project.top / "sub")
    start = project.turn("A")
    project.call(lambda: project.write("sub/x", "two"), "A")
    first = inner.point("B", 1, "turn", "")
    inner.point("B", 2, "before", "b1")
    project.store.put_back("A", 9, start, ["sub/x"])
    project.write("sub/y", "B's command")
    last = inner.point("B", 3, "after", "b1")
    assert first is not None and last is not None
    seen = {c.path: c.by for c in inner.changed(first, last)}
    assert seen == {"x": "unsure", "y": "this"}
