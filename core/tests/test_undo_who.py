"""Who changed a file: many chats, the person and programs in one folder (TD-5585)."""

from __future__ import annotations

import os
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.undo_kit import Project
from tstd.undo_store import UndoStore, close_all

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="needs a file's change time")


@pytest.fixture
def project(tmp_path: Path) -> Iterator[Project]:
    p = Project(tmp_path)
    for name in ("a", "b", "c", "d"):
        p.write(name, name)
    yield p
    close_all(p.data)


def test_a_change_between_two_calls_is_the_persons(project: Project) -> None:
    start = project.turn()
    project.call(lambda: project.write("a", "agent"))
    project.write("b", "person")
    end = project.call(lambda: project.write("c", "agent"))
    assert project.changes(start, end) == {
        "a": ("changed", "this"),
        "b": ("changed", "hand"),
        "c": ("changed", "this"),
    }


def test_two_commands_of_two_chats_at_once_are_nobodys_for_certain(project: Project) -> None:
    start_a, start_b = project.turn("A"), project.turn("B")
    project.point("before", "a1", "A")
    project.write("a", "only A runs")
    project.point("before", "b1", "B")
    project.write("b", "both run")
    project.point("after", "a1", "A")
    project.write("c", "only B runs")
    project.point("after", "b1", "B")
    project.write("d", "nobody runs")
    end = project.turn("A")
    assert project.changes(start_a, end) == {
        "a": ("changed", "this"),
        "b": ("changed", "unsure"),
        "c": ("changed", "other_chat"),
        "d": ("changed", "hand"),
    }
    assert project.changes(start_b, end) == {
        "a": ("changed", "other_chat"),
        "b": ("changed", "unsure"),
        "c": ("changed", "this"),
        "d": ("changed", "hand"),
    }


def test_what_another_chat_did_during_a_whole_call_is_not_booked_to_it(project: Project) -> None:
    """Chat B's command begins and ends while chat A's runs."""
    start = project.turn("A")
    project.point("before", "a1", "A")
    project.call(lambda: project.write("b", "B"), chat="B")
    end = project.point("after", "a1", "A")
    assert project.changes(start, end) == {"b": ("changed", "unsure")}
    assert project.changes(project.turn("B"), end) == {}


def test_a_file_tools_change_while_another_chats_command_runs(project: Project) -> None:
    """The command may have written into the same file, so it is nobody's for certain."""
    start = project.turn("A")
    project.point("before", "b1", "B")
    project.call(lambda: project.write("a", "A's tool"), "A", ["a"])
    project.write("b", "B's command")
    end = project.point("after", "b1", "B")
    assert project.changes(start, end) == {
        "a": ("changed", "unsure"),
        "b": ("changed", "other_chat"),
    }


def test_two_file_tools_on_one_file_at_once(project: Project) -> None:
    start = project.turn("A")
    project.point("before", "a1", "A", ["a"])
    project.point("before", "b1", "B", ["a"])
    project.write("a", "one of them")
    end = project.point("after", "a1", "A", ["a"])
    project.point("after", "b1", "B", ["a"])
    assert project.changes(start, end) == {"a": ("changed", "unsure")}


def test_two_calls_of_one_chat_at_once_are_its_own(project: Project) -> None:
    start = project.turn("A")
    project.point("before", "a1", "A")
    project.point("before", "a2", "A")
    project.write("a", "one of the two")
    project.point("after", "a1", "A")
    end = project.point("after", "a2", "A")
    assert project.changes(start, end) == {"a": ("changed", "this")}


def test_a_program_that_goes_on_in_the_background(project: Project) -> None:
    start = project.turn("A")
    project.point("before", "server", "A")
    project.write("a", "while the call ran")
    project.point("background", "server", "A")
    project.write("b", "by the program, or the person")
    project.call(lambda: project.write("c", "a command beside it"))
    project.write("d", "the program's last words")
    end = project.point("job_end", "server", "A")
    assert project.changes(start, end) == {
        "a": ("changed", "this"),
        "b": ("changed", "running"),
        "c": ("changed", "this"),
        "d": ("changed", "running"),
    }
    assert project.changes(project.turn("B"), end) == {}
    project.write("a", "after it all")
    later = project.turn("A")
    assert project.changes(end, later) == {"a": ("changed", "hand")}


def test_anothers_program_makes_a_command_uncertain(project: Project) -> None:
    project.point("before", "server", "B")
    project.point("background", "server", "B")
    start = project.turn("A")
    end = project.call(lambda: project.write("a", "x"))
    project.write("b", "y")
    later = project.turn("A")
    assert project.changes(start, end) == {"a": ("changed", "unsure")}
    assert project.changes(end, later) == {"b": ("changed", "other_chat")}


def test_what_the_person_saves_just_after_a_command_is_not_booked_to_it(project: Project) -> None:
    """Between the command's end and the moment the look gets to the file."""
    store, arrived, go_on = project.store, threading.Event(), threading.Event()
    start = project.turn("A")
    project.point("before", "a1", "A")
    project.write("a", "command")
    got: list[int | None] = []

    def after() -> None:
        returned = store._returned

        def note(*args: object) -> object:
            call = returned(*args)  # type: ignore[arg-type]
            arrived.set()
            go_on.wait(10)
            return call

        store._returned = note  # type: ignore[method-assign, assignment]
        got.append(store.point("A", 5, "after", "a1"))

    looking = threading.Thread(target=after)
    looking.start()
    arrived.wait(10)
    time.sleep(0.05)
    project.write("b", "person")
    os.unlink(project.top / "c")
    go_on.set()
    looking.join(10)
    assert got[0] is not None
    assert project.changes(start, got[0]) == {
        "a": ("changed", "this"),
        "b": ("changed", "unsure"),
        "c": ("removed", "unsure"),
    }


def test_a_file_the_person_works_on_is_not_certain_when_a_command_changes_it(
    project: Project,
) -> None:
    project.write("b", "typed before this message")
    start = project.turn("A")
    project.write("a", "typed since")

    def formats() -> None:
        project.write("a", "Typed since.")
        project.write("b", "Typed before this message.")

    end = project.call(formats)
    assert project.changed(start, end)[0].parts == ("hand", "unsure")
    assert project.changes(start, end)["b"] == ("changed", "this")


def test_after_a_failed_look_nothing_is_certain(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tstd.undo_look import Look

    start = project.turn("A")
    project.write("a", "person")

    def broken(*args: object) -> None:
        raise OSError(5, "Input/output error")

    with monkeypatch.context() as patch:
        patch.setattr(Look, "whole", broken)
        assert project.store.point("A", 3, "before", "a1") is None
        assert project.store.why_off() == "Input/output error"
    project.write("b", "command")
    end = project.point("after", "a1", "A")
    assert project.store.why_off() is None
    assert project.changes(start, end) == {
        "a": ("changed", "unsure"),
        "b": ("changed", "unsure"),
    }
    later = project.call(lambda: project.write("c", "next command"))
    assert project.changes(end, later) == {"c": ("changed", "this")}


def test_a_chat_in_a_folder_of_the_project(project: Project) -> None:
    """Two chats, two folders, one inside the other: each has a store of its own."""
    project.write("sub/x", "x")
    inner = UndoStore.for_project(project.data, project.top / "sub")
    assert inner is not project.store
    start = project.turn("A")
    first = inner.point("B", 1, "turn", "")
    assert first is not None

    inner.point("B", 2, "before", "b1")
    project.call(lambda: project.write("sub/x", "whose?"), chat="A")
    end_inner = inner.point("B", 3, "after", "b1")
    end = project.turn("A")
    assert end_inner is not None
    assert project.changes(start, end) == {"sub/x": ("changed", "unsure")}
    assert [(c.path, c.by) for c in inner.changed(first, end_inner)] == [("x", "unsure")]


def test_a_store_opened_while_a_call_runs_next_to_it(project: Project) -> None:
    project.write("sub/x", "x")
    inner = UndoStore.for_project(project.data, project.top / "sub")
    first = inner.point("B", 1, "turn", "")
    close_all(project.data)

    project.turn("A")
    project.point("before", "a1", "A")
    project.write("sub/x", "A did it")
    inner = UndoStore.for_project(project.data, project.top / "sub")
    end = inner.point("B", 2, "turn", "")
    assert first is not None and end is not None
    assert [(c.path, c.by) for c in inner.changed(first, end)] == [("x", "other_chat")]


def test_a_call_that_a_crash_cut_off_counts_up_to_the_next_look_only(project: Project) -> None:
    project.write("a", "1")
    first = project.turn("A")
    project.point("before", "a1", "A")
    close_all(project.data)  # the engine ends; no word of the call's end will ever come
    project.write("a", "2")
    second = project.turn("A")
    close_all(project.data)  # started once more: the call isn't taken up a second time
    project.write("a", "3")
    third = project.turn("B")
    end = project.shell("echo 4 > b", chat="B")
    assert project.changes(first, second) == {"a": ("changed", "unsure")}
    assert project.changes(second, third) == {"a": ("changed", "hand")}
    assert [(c.path, c.by) for c in project.store.changed(third, end)] == [("b", "this")]


def test_a_disk_with_a_clock_ahead_of_ours(
    project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its times say nothing about when a command ran, so they are not used."""
    from tstd.undo_scan import changed_at

    monkeypatch.setattr("tstd.undo_look.changed_at", lambda st: changed_at(st) + 5 * 10**9)
    start = project.turn("A")
    end = project.call(lambda: project.write("a", "x"))
    assert project.changes(start, end) == {"a": ("changed", "this")}


def test_many_chats_at_once(project: Project) -> None:
    """Eight chats, ten commands each: every change is kept, none is booked to a wrong chat."""
    store = project.store
    starts = {f"chat{i}": project.turn(f"chat{i}") for i in range(8)}
    failed: list[str] = []

    def work(chat: str) -> None:
        for n in range(10):
            if store.point(chat, n, "before", f"{chat}-{n}") is None:
                failed.append(store.why_off() or "")
            project.write(f"{chat}/{n}", f"{chat} {n}")
            if store.point(chat, n, "after", f"{chat}-{n}") is None:
                failed.append(store.why_off() or "")

    threads = [threading.Thread(target=work, args=(chat,)) for chat in starts]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert failed == []
    end = project.turn()
    for chat, start in starts.items():
        changes = project.changes(start, end)
        assert len(changes) == 80
        for path, (how, by) in changes.items():
            assert how == "added"
            if path.startswith(f"{chat}/"):
                assert by in ("this", "unsure"), (chat, path, by)
            else:
                assert by in ("other_chat", "unsure"), (chat, path, by)
