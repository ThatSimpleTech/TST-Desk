"""Whether a review round changed the work is read from the files (TD-5594).

The first tests play the calls of a round to the todo loop, with the files changed as the
calls would have; the chats below run the real agent loop.
"""

from __future__ import annotations

import random
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from tests.chat_turns import GOAL, Chat, listed, named, say, shell, write
from tests.shell_told import told
from tests.test_ending_table import BUILD, TEST, project
from tests.undo_chat import attach_undo
from tstd import work_points
from tstd.protocol import UserTurn
from tstd.session import Session
from tstd.todo_loop import TurnTodoLoop
from tstd.tools.results import ToolResult
from tstd.undo_store import UndoStore, close_all

__all__ = ["project", "told"]
has_git = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
posix = pytest.mark.skipif(sys.platform == "win32", reason="POSIX command lines")


class Ran(NamedTuple):
    """A call, and what it does to the files."""

    name: str
    arguments: Mapping[str, Any]
    does: Callable[[Path], object] = lambda root: None
    status: str = "success"
    picture: bytes | None = None
    output: str = "exit code: 0"


def _write(path: str, text: str, *, status: str = "success") -> Ran:
    def does(root: Path) -> None:
        if status == "success":
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(text, encoding="utf-8")

    return Ran("fs_write", {"path": path, "content": text}, does, status)


def _run(command: str, does: Callable[[Path], object] = lambda root: None) -> Ran:
    return Ran("shell", {"command": command}, does)


def _puts(path: str, text: str) -> Callable[[Path], object]:
    return lambda root: (root / path).write_text(text, encoding="utf-8")


class Job:
    """A chat's todo loop in *root*, and the files."""

    def __init__(self, root: Path, data: Path | None) -> None:
        self.root = root
        self.ran = 0
        self.session = Session(str(root))
        if data is not None:
            attach_undo(self.session, data)
        self.loop = TurnTodoLoop(self.session, message="Build the page.")

    async def reply(self, *calls: Ran) -> None:
        """One reply of the agent, with these calls."""
        said = [(c.name, c.arguments) for c in calls]
        await self.loop.see_files(said)
        for one in calls:
            await self._run(one)
        results = [
            ToolResult(str(n), c.name, c.status, c.output, image_png=c.picture)
            for n, c in enumerate(calls)
        ]
        await self.loop.after_batch([], said, results)

    async def _run(self, one: Ran) -> None:
        """The call, between its two points as the dispatcher takes them."""
        undo, file = self.session.undo, one.arguments.get("path")
        if undo is None or not (file or one.name == "shell"):
            one.does(self.root)
            return
        self.ran += 1
        paths = [str(self.root / file)] if file else None
        await undo.begins(f"call {self.ran}", paths)
        one.does(self.root)
        undo.ended(f"call {self.ran}", paths)

    async def begins(self) -> None:
        await self.loop._next_round([])

    async def changed(self) -> bool:
        await self.loop._look_at_round()
        return self.loop.round_edits > 0


@pytest.fixture
def root(tmp_path: Path) -> Path:
    folder = tmp_path / "work"
    folder.mkdir()
    (folder / "index.html").write_text("<h1>Pagoda</h1>", encoding="utf-8")
    (folder / "scene.js").write_text("roof()", encoding="utf-8")
    return folder


@pytest.fixture
def data(tmp_path: Path) -> Path:
    return tmp_path / "data"


@pytest.fixture
async def job(root: Path, data: Path) -> Any:
    yield Job(root, data)
    close_all(data)


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


BUILDS = "node build.cjs"
SOURCE = ".tst/scratch/chat/part.js"

#: What a round did, and whether it changed the work.
ROUNDS = {
    "a change stays": ([_write("scene.js", "roof(2)")], True),
    "put in and taken out again": ([_write("scene.js", "x"), _write("scene.js", "roof()")], False),
    "a file made and removed": (
        [_write("try.js", "x"), _run("rm try.js", lambda root: (root / "try.js").unlink())],
        False,
    ),
    "a new file": ([_write("sky.js", "sky()")], True),
    "a file removed": ([_run("rm scene.js", lambda root: (root / "scene.js").unlink())], True),
    "a source in the scratch folder only": ([_write(SOURCE, "pond()")], False),
    "a page built of a source in the scratch folder": (
        [_write(SOURCE, "pond()"), _run(BUILDS, _puts("index.html", "<h1>Pond</h1>"))],
        True,
    ),
    "the same page built again": ([_write(SOURCE, "pond()"), _run(BUILDS)], False),
    "a script that names no file": ([_run("python fix.py", _puts("scene.js", "roof(3)"))], True),
    "a script that changed nothing": ([_run("python look.py")], False),
    "tests that leave a report": ([_run("pytest", _puts("report.txt", "1 passed"))], False),
    "a tool's folder": (
        [_run("npm install", lambda root: _write("node_modules/a/i.js", "x").does(root))],
        False,
    ),
}


@pytest.mark.parametrize("round_", ROUNDS.values(), ids=ROUNDS)
async def test_a_round_counts_by_what_is_there_at_its_end(
    job: Job, round_: tuple[list[Ran], bool]
) -> None:
    calls, changed = round_
    await job.reply(_write("start.js", "start()"))
    await job.begins()
    for one in calls:
        await job.reply(one)
    assert await job.changed() is changed


async def test_a_picture_that_was_replaced_counts(job: Job, root: Path) -> None:
    (root / "logo.png").write_bytes(b"\x89PNG one")
    await job.begins()
    await job.reply(_run("python draw.py", lambda r: (r / "logo.png").write_bytes(b"\x89PNG two")))
    assert await job.changed()


async def test_a_command_that_ran_before_the_round_starts_none(job: Job) -> None:
    """It writes something else on each run; a round has looked at what it does."""

    def random_numbers(root: Path) -> None:
        (root / "data.json").write_text(str(random.random()), encoding="utf-8")

    await job.reply(_run("python make_data.py", random_numbers))
    await job.begins()
    await job.reply(_run("python make_data.py", random_numbers))
    assert not await job.changed()


async def test_a_new_part_built_with_the_same_command_counts(job: Job) -> None:
    await job.reply(_run(BUILDS, _puts("index.html", "one")))
    await job.begins()
    await job.reply(_write(SOURCE, "more()"), _run(BUILDS, _puts("index.html", "two")))
    assert await job.changed()


async def test_what_only_the_person_changed_starts_no_round(job: Job, root: Path) -> None:
    await job.begins()
    (root / "scene.js").write_text("mine()", encoding="utf-8")
    await job.reply(_run("npm test"))
    assert not await job.changed()


async def test_an_edit_that_failed_counts_until_the_file_was_edited(job: Job) -> None:
    failed = _write("scene.js", "roof(9)", status="error")
    await job.begins()
    await job.reply(failed)
    assert await job.changed()

    await job.begins()
    await job.reply(failed)
    await job.reply(_write("scene.js", "roof(9)"))
    await job.reply(_write("scene.js", "roof()"))
    assert not await job.changed()


async def test_what_no_look_can_see_counts_by_the_call(job: Job, tmp_path: Path) -> None:
    """Outside the project, in a folder that a tool fills, in a place nobody can read."""
    outside = str(tmp_path / "other.txt")
    for one in (
        _write(outside, "x"),
        _write("node_modules/a.js", "x"),
        _run("sed -i s/a/b/ $FILE"),
    ):
        await job.begins()
        await job.reply(one)
        assert await job.changed(), one


@has_git
async def test_a_file_that_git_ignores_counts_when_a_call_names_it(job: Job, root: Path) -> None:
    _git(root, "init", "-q")
    (root / ".gitignore").write_text("*.log\nlocal.env\n", encoding="utf-8")
    await job.begins()
    await job.reply(_run("python serve.py", _puts("run.log", "started")))
    assert not await job.changed()
    await job.reply(_write("local.env", "KEY=1"))
    assert await job.changed()


@has_git
async def test_what_git_takes_back_is_no_change(job: Job, root: Path) -> None:
    _git(root, "init", "-q")
    _git(root, "add", ".")
    await job.begins()
    await job.reply(_write("scene.js", "worse()"))
    back = _run("git checkout -- scene.js", lambda root: _git(root, "checkout", "--", "scene.js"))
    await job.reply(back)
    assert (root / "scene.js").read_text(encoding="utf-8") == "roof()"
    assert not await job.changed()


async def _in_and_out(job: Job) -> bool:
    await job.begins()
    await job.reply(_write("scene.js", "x"))
    await job.reply(_write("scene.js", "roof()"))
    return await job.changed()


async def test_without_a_look_the_calls_count(
    root: Path, data: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """No store, a full disk, a point that is gone, a look that takes too long."""
    assert await _in_and_out(Job(root, None))

    with monkeypatch.context() as full, caplog.at_level("INFO"):
        full.setattr(UndoStore, "point", lambda *_, **__: None)
        assert await _in_and_out(Job(root, data))
    said = [record for record in caplog.records if "no look at the work" in record.message]
    assert len(said) == 1

    gone = Job(root, data)
    await gone.begins()
    gone.loop.points.round = f"999999@{root}"
    await gone.reply(_write("scene.js", "x"))
    await gone.reply(_write("scene.js", "roof()"))
    assert await gone.changed()

    monkeypatch.setattr(work_points, "SLOW_LOOK_S", 0)
    slow = Job(root, data)
    assert await _in_and_out(slow)
    monkeypatch.setattr(work_points, "SLOW_LOOK_S", 3.0)
    assert await slow.loop.points.take() is None  # this turn does not wait for one again
    close_all(data)


async def test_a_project_that_the_store_does_not_look_through_is_not_compared(
    job: Job, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(UndoStore, "not_covered", lambda *_: {".": "link"})
    assert await _in_and_out(job)


async def test_a_chat_that_moved_to_another_copy_is_not_compared(
    job: Job, root: Path, tmp_path: Path
) -> None:
    copy = tmp_path / "copy"
    shutil.copytree(root, copy)
    await job.begins()
    await job.reply(_write("scene.js", "x"))
    job.session.workspace_path = str(copy)
    assert await job.changed()  # as its calls say


async def test_a_restart_keeps_what_the_round_began_with(job: Job, root: Path, data: Path) -> None:
    await job.begins()
    await job.reply(_write("scene.js", "x"))
    place = job.loop.place()

    again = Job(root, data)
    again.loop = TurnTodoLoop(again.session, message="Build the page.", place=place)
    await again.reply(_write("scene.js", "roof()"))
    assert not await again.changed()

    old = {name: value for name, value in place.items() if name != "looks"}
    again.loop = TurnTodoLoop(again.session, message="Build the page.", place=old)
    assert await again.changed()  # an older version kept no look


async def test_whose_change_it_was_counts(job: Job, root: Path) -> None:
    """The store is told of each call (TD-5585): what the person changes meanwhile is theirs."""
    look = _run("python look.py", lambda root: None)
    await job.begins()
    await job.reply(look)
    assert job.session.undo is not None
    await job.session.undo.settle()
    (root / "scene.js").write_text("mine()", encoding="utf-8")
    assert not await job.changed()
    await job.begins()
    await job.reply(_run("python draw.py", _puts("scene.js", "its()")))
    assert await job.changed()


async def test_a_look_reads_a_file_as_it_was(job: Job, root: Path) -> None:
    points = job.loop.points
    first = await points.take()
    assert first is not None
    (root / "scene.js").write_text("later()", encoding="utf-8")
    second = await points.take()
    assert await points.read(first, "scene.js") == b"roof()"
    changes = await points.changed(first, second)
    assert [(c.path, c.how) for c in changes or ()] == [("scene.js", "changed")]
    assert await points.read(first, "none.js") is None


# ── Chats ────────────────────────────────────────────────────────────────


STEP = "Fix the total"


def _begin() -> list[Any]:
    """The work, its tests, and the first stop."""
    return [
        listed((STEP, "in_progress"), ("Test it", "pending"), goal=GOAL),
        write("one"),
        shell(TEST),
        listed((STEP, "done"), ("Test it", "done"), goal=GOAL),
        say("Fixed."),
    ]


async def _chat(project: Path, *script: Any) -> tuple[Chat, Any]:
    chat = Chat(project)
    data = project.parent / "data"
    attach_undo(chat.session, data)
    ended = await chat.send("Fix the total.", *script)
    await chat.close()
    close_all(data)
    return chat, ended


@posix
async def test_what_was_put_in_and_taken_out_starts_no_round(project: Path) -> None:
    round_ = [shell(TEST), write("two"), write("one"), say("As it was.\n\nGoal: met")]
    chat, ended = await _chat(project, *_begin(), *round_)
    assert chat.kinds().count("review_started") == 1
    assert chat.kinds()[-1] == "review_clean"
    # The tests passed on just these files.
    assert (ended.outcome, named(ended)) == ("checked", [])


@posix
async def test_without_a_look_it_starts_one(project: Path) -> None:
    """As it was, where nobody can look at the files."""
    chat = Chat(project)
    round_ = [shell(TEST), write("two"), write("one"), say("As it was.\n\nGoal: met")]
    clean = [shell(TEST), say("Nothing to fix.\n\nGoal: met")]
    await chat.send("Fix the total.", *_begin(), *round_, *clean)
    await chat.close()
    assert chat.kinds().count("review_started") == 2


@posix
async def test_files_that_nothing_passed_on_are_checked_before_the_end(project: Path) -> None:
    """The round took its change out again, and no check had passed before it."""
    first = [
        listed((STEP, "in_progress"), ("Test it", "pending"), goal=GOAL),
        write("one"),
        listed((STEP, "done"), ("Test it", "done"), goal=GOAL),
        say("Fixed."),
    ]
    round_ = [write("two"), shell(TEST), write("one"), say("As it was.\n\nGoal: met")]
    chat, ended = await _chat(project, *first, *round_, shell(TEST), say("It passes.\n\nGoal: met"))
    asked = [text for text in chat.asked() if "as they were when this round began" in text]
    assert len(asked) == 1
    assert chat.kinds().count("review_started") == 1
    assert (ended.outcome, named(ended)) == ("checked", [])


@posix
async def test_a_failing_check_from_in_between_is_asked_about(project: Path) -> None:
    """It failed on the change that is gone, and nobody knows how it ends now."""
    (project / "build.code").write_text("1", encoding="utf-8")
    round_ = [write("two"), shell(BUILD), write("one"), say("As it was.\n\nGoal: met")]
    after = [say("The build is broken on its own.\n\nGoal: met")]
    chat, ended = await _chat(project, *_begin(), *round_, *after)
    assert chat.kinds()[-1] == "review_failed"
    assert named(ended) == [("check", BUILD)]


@posix
async def test_a_page_built_from_scratch_sources_starts_a_round(project: Path) -> None:
    source = f".tst/scratch/{'x' * 8}/part.txt"
    build = f"cat {source} | tee page.txt | wc -l"
    (project / source).parent.mkdir(parents=True)
    round_ = [write("two", source), shell(TEST), shell(build), say("Better.\n\nGoal: met")]
    clean = [shell(TEST), say("Nothing to fix.\n\nGoal: met")]
    chat, _ = await _chat(project, *_begin(), *round_, *clean)
    assert chat.kinds().count("review_started") == 2


@posix
async def test_the_log_has_the_turn(project: Path) -> None:
    """A point is a mark of the chat at a place in its log."""
    chat, _ = await _chat(project, *_begin(), shell(TEST), say("Nothing.\n\nGoal: met"))
    first = next(e for e in chat.session.event_log.all_events if isinstance(e, UserTurn))
    store = UndoStore.for_project(project.parent / "data", project)
    try:
        assert store.first_point(chat.session.id, first.seq) is not None
        assert store.first_point("another", 0) is None
    finally:
        close_all(project.parent / "data")
