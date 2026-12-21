"""A "not closer" step is undone outside git too (TD-5478).

Loop tests run the real agent loop against the scripted mock provider in a
plain folder (no git, so no checkpoints), with the chat's data folder set
as the daemon sets it. The store tests drive the copies directly.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.test_checkpoint import make_repo
from tests.test_dispatch import make_config, start_loop, wait_for_turn
from tests.test_goal_steps import (
    FINISH,
    MAKES_A_FILE,
    RUN_IT,
    _call,
    _checks,
    _list,
    _notes,
    _results,
    _say,
    _step_questions,
    _with_screenshot,
    _write,
)
from tests.test_shell_tools import _python, make_shell_dispatcher
from tstd import step_undo
from tstd.config import GoalCheckMode, LoopConfig
from tstd.goal_steps import UNDONE
from tstd.mock import MockProvider, Script
from tstd.router import TierRouter
from tstd.session import Session
from tstd.step_undo import FOLDER, StepPreimages
from tstd.tools.dispatch import ToolDispatcher

pytestmark = pytest.mark.goal_gate


class _EditsByHand(MockProvider):
    """The scripted model, with *edit* run (the person's hand edit) before its *at*-th reply."""

    def __init__(self, brain: list[Script], at: int, edit: Callable[[], None]) -> None:
        super().__init__(sequences={"test-brain": brain})
        self._served = 0
        self._at = at
        self._edit = edit

    def _script_for(self, model: str) -> Script:
        if model == "test-brain":
            self._served += 1
            if self._served == self._at:
                self._edit()
        return super()._script_for(model)


def _plain(tmp_path: Path) -> Path:
    workspace = tmp_path / "plain"
    workspace.mkdir()
    (workspace / "notes.txt").write_text("hello\n")
    return workspace


async def _run(
    workspace: Path,
    data: Path | None,
    mock: MockProvider,
    message: str = "Write notes.txt.",
    goal_check: GoalCheckMode = "per_change",
    dispatcher: ToolDispatcher | None = None,
) -> Session:
    session = Session(str(workspace))
    session.persist_dir = data
    dispatcher = dispatcher or make_shell_dispatcher(workspace)
    loop = LoopConfig(enforcement="enforce", goal_check=goal_check)
    config = make_config().model_copy(update={"loop": loop})
    await start_loop(
        session, TierRouter(lead_turns=80), mock, config, dispatcher.registry, dispatcher
    )
    await session.add_user_message(message)
    return session


def _batch(*calls: tuple[str, dict[str, Any]], text: str = "") -> Script:
    return Script(
        kind="tool_call",
        tool_batch=[(name, json.dumps(arguments)) for name, arguments in calls],
        narration=text,
    )


# ── In the loop, with no git ─────────────────────────────────────────────


async def test_not_closer_outside_git_restores_an_edited_file_and_removes_a_made_one(
    tmp_path: Path,
) -> None:
    workspace = _plain(tmp_path)
    data = tmp_path / "data" / "sessions" / "chat"
    seen: list[list[str]] = []

    def look() -> None:
        # Between the step and its answer: the copies are in the chat's data folder.
        seen.append(sorted(p.name for p in (data / FOLDER).iterdir()))

    brain = [
        _list(("Write the notes", "in_progress")),
        _batch(
            ("fs_write", {"path": "notes.txt", "content": "HELLO!!\n"}),
            ("fs_write", {"path": "drafts/new/idea.txt", "content": "draft\n"}),
        ),
        _write("again\n", "Not closer: shouting is not the style asked for."),
        _say("Closer: it is back to hello."),
        *FINISH,
    ]
    session = await _run(workspace, data, _EditsByHand(brain, 3, look))
    await wait_for_turn(session, 1, 6.0)

    check = _checks(session)[0]
    assert (check.answer, check.kept) == ("not_closer", False)
    assert check.undone == ["notes.txt", "drafts/new/idea.txt"]
    assert check.undo_note is None
    assert (workspace / "notes.txt").read_text() == "hello\n"
    # The made file goes, with the folders its write made.
    assert not (workspace / "drafts").exists()
    # One copy (notes.txt) was kept, never in the workspace; the turn's end drops it.
    assert len(seen) == 1 and len(seen[0]) == 1
    assert {p.name for p in workspace.iterdir()} - {".tst"} == {"notes.txt"}
    assert not (data / FOLDER).exists()
    # Something was undone, so the write planned on the old files came back unrun.
    assert any(r.output == UNDONE for r in _results(session))
    assert any(
        note.startswith("[TST Desk] Undone: notes.txt, drafts/new/idea.txt are back as before")
        for note in _notes(session)
    )


async def test_a_file_edited_by_hand_after_the_step_is_left_alone(tmp_path: Path) -> None:
    workspace = _plain(tmp_path)
    (workspace / "other.txt").write_text("other\n")

    def hand_edit() -> None:
        (workspace / "other.txt").write_text("mine now\n")

    brain = [
        _list(("Write the notes", "in_progress")),
        _batch(
            ("fs_write", {"path": "notes.txt", "content": "HELLO!!\n"}),
            ("fs_write", {"path": "other.txt", "content": "OTHER!!\n"}),
        ),
        _say("Not closer: shouting is not the style asked for."),
        *FINISH,
    ]
    session = await _run(workspace, tmp_path / "data", _EditsByHand(brain, 3, hand_edit))
    await wait_for_turn(session, 1, 6.0)

    check = _checks(session)[0]
    assert check.undone == ["notes.txt"]
    assert (workspace / "notes.txt").read_text() == "hello\n"
    assert (workspace / "other.txt").read_text() == "mine now\n"
    left = "other.txt was edited by hand after the step, so left alone"
    assert check.undo_note == f"Not undone: {left}."
    assert any(
        note.startswith("[TST Desk] Undone: notes.txt is back as before that step. Not undone: ")
        and left in note
        for note in _notes(session)
    )


async def test_nothing_undone_lets_the_same_reply_run(tmp_path: Path) -> None:
    """Nothing was undone, so the files are as the model left them: its next calls run."""
    workspace = _plain(tmp_path)

    def hand_edit() -> None:
        (workspace / "notes.txt").write_text("mine now\n")

    brain = [
        _list(("Write the notes", "in_progress")),
        _write("HELLO!!\n"),
        _write("hello\n", "Not closer: shouting is not the style asked for."),
        _say("Closer: it says hello again."),
        *FINISH,
    ]
    session = await _run(workspace, tmp_path / "data", _EditsByHand(brain, 3, hand_edit))
    await wait_for_turn(session, 1, 6.0)

    check = _checks(session)[0]
    assert (check.answer, check.undone) == ("not_closer", [])
    assert check.undo_note == "notes.txt was edited by hand after the step, so left alone"
    assert not any(r.output == UNDONE for r in _results(session))
    assert (workspace / "notes.txt").read_text() == "hello\n"  # the same reply's write ran
    assert (
        "[TST Desk] Nothing was undone (notes.txt was edited by hand after the step, so left "
        "alone): revert that step by hand. The open item's note records what did not work, so "
        "try something else."
    ) in _notes(session)


async def test_with_no_copies_nothing_is_undone_and_the_calls_run(tmp_path: Path) -> None:
    """No data folder (so no copies): the old wording, and no false "undone" refusal."""
    workspace = _plain(tmp_path)
    brain = [
        _list(("Write the notes", "in_progress")),
        _write("HELLO!!\n"),
        _write("hello\n", "Not closer: shouting is not the style asked for."),
        _say("Closer: it says hello again."),
        *FINISH,
    ]
    session = await _run(workspace, None, MockProvider(sequences={"test-brain": brain}))
    await wait_for_turn(session, 1, 6.0)

    check = _checks(session)[0]
    assert (check.undone, check.undo_note) == ([], "checkpoints are off here")
    assert not any(r.output == UNDONE for r in _results(session))
    assert (workspace / "notes.txt").read_text() == "hello\n"


async def test_a_step_that_only_ran_shell_names_the_shell_not_checkpoints(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A shell-only step kept no copies: the note says the shell cannot be undone here."""
    workspace = _plain(tmp_path)
    brain = [
        _list(("Write the notes", "in_progress")),
        _write("hello there\n"),
        _call("shell", "Closer: it says hello.", command=RUN_IT),
        _say("Not closer: the run showed nothing new."),
        *FINISH,
    ]
    session = await _run(
        workspace, tmp_path / "data", MockProvider(sequences={"test-brain": brain})
    )
    await wait_for_turn(session, 1, 6.0)

    closer, shell_step = _checks(session)[:2]
    assert closer.answer == "closer"
    shell_only = "what the shell commands changed cannot be undone here"
    assert (shell_step.answer, shell_step.undone) == ("not_closer", [])
    assert shell_step.undo_note == shell_only
    # The write answered closer before it stays.
    assert (workspace / "notes.txt").read_text() == "hello there\n"
    assert any(
        note.startswith(f"[TST Desk] Nothing was undone ({shell_only}): revert that step")
        for note in _notes(session)
    )
    assert "goal step undo failed" not in caplog.text


async def test_with_no_copies_a_step_with_writes_and_shell_says_checkpoints_are_off(
    tmp_path: Path,
) -> None:
    """Its file writes got no copy either: the shell alone is not the reason."""
    workspace = _plain(tmp_path)
    brain = [
        _list(("Write the notes", "in_progress")),
        _batch(
            ("fs_write", {"path": "notes.txt", "content": "HELLO!!\n"}),
            ("shell", {"command": RUN_IT}),
        ),
        _say("Not closer: shouting is not the style asked for."),
        *FINISH,
    ]
    session = await _run(workspace, None, MockProvider(sequences={"test-brain": brain}))
    await wait_for_turn(session, 1, 6.0)

    check = _checks(session)[0]
    assert (check.undone, check.undo_note) == ([], "checkpoints are off here")


async def test_shell_changes_in_the_step_are_named_as_not_undone(tmp_path: Path) -> None:
    workspace = _plain(tmp_path)
    shell = _python("open('made.txt', 'w').write('x')")
    brain = [
        _list(("Write the notes", "in_progress")),
        _batch(
            ("fs_write", {"path": "notes.txt", "content": "HELLO!!\n"}),
            ("shell", {"command": shell}),
        ),
        _say("Not closer: shouting is not the style asked for."),
        *FINISH,
    ]
    session = await _run(
        workspace, tmp_path / "data", MockProvider(sequences={"test-brain": brain})
    )
    await wait_for_turn(session, 1, 6.0)

    check = _checks(session)[0]
    assert check.undone == ["notes.txt"]
    assert (workspace / "notes.txt").read_text() == "hello\n"
    assert (workspace / "made.txt").exists()
    only = (
        "Only the file tools' changes were undone, not what the shell commands changed: "
        "revert that by hand."
    )
    assert check.undo_note == only
    assert any(only in note for note in _notes(session))


async def test_a_git_workspace_keeps_no_copies(tmp_path: Path) -> None:
    """The git path is unchanged: the branch undoes the step, and no copy is made."""
    repo = make_repo(tmp_path)
    (repo / "notes.txt").write_text("hello\n")
    data = tmp_path / "data"
    seen: list[bool] = []
    brain = [
        _list(("Write the notes", "in_progress")),
        _write("HELLO!!\n"),
        _say("Not closer: shouting is not the style asked for."),
        *FINISH,
    ]
    mock = _EditsByHand(brain, 3, lambda: seen.append((data / FOLDER).exists()))
    session = await _run(repo, data, mock)
    await wait_for_turn(session, 1, 6.0)

    assert seen == [False]
    assert _checks(session)[0].undone == ["notes.txt"]
    assert (repo / "notes.txt").read_text() == "hello\n"


async def test_per_item_keeps_no_copies(tmp_path: Path) -> None:
    """Per item (TD-5481) nothing is undone, so a write keeps no copy."""
    workspace = _plain(tmp_path)
    data = tmp_path / "data"
    seen: list[bool] = []
    brain = [
        _list(("Write the notes", "in_progress")),
        _write("HELLO!!\n"),
        _call("shell", command=RUN_IT),
        _list(("Write the notes", "done")),
        _say("Yes: the script printed it."),
        _call("fs_read", path="notes.txt"),
        _say("Checked."),
    ]
    mock = _EditsByHand(brain, 3, lambda: seen.append((data / FOLDER).exists()))
    session = await _run(workspace, data, mock, goal_check="per_item")
    await wait_for_turn(session, 1, 6.0)

    assert seen == [False]
    assert (workspace / "notes.txt").read_text() == "HELLO!!\n"


# ── A not sure step stays open until its check, with no git ──────────────

#: The note's sentence when a step ran the shell too.
ONLY_FILE_TOOLS = (
    "Only the file tools' changes were undone, not what the shell commands changed: revert "
    "that by hand."
)


async def test_not_closer_after_not_sure_and_its_check_undoes_the_edit_outside_git(
    tmp_path: Path,
) -> None:
    workspace = _plain(tmp_path)
    data = tmp_path / "data"
    seen: list[int] = []

    def look() -> None:
        # Before the answer after the check: the edit's copy is still kept.
        folder = data / FOLDER
        seen.append(len(list(folder.iterdir())) if folder.exists() else 0)

    brain = [
        _list(("Write the notes", "in_progress")),
        _write("HELLO!!\n"),
        _call("shell", "Not sure: I have not run it yet.", command=RUN_IT),
        _say("Not closer: the script shows it shouts."),
        *FINISH,
    ]
    session = await _run(workspace, data, _EditsByHand(brain, 4, look))
    await wait_for_turn(session, 1, 6.0)

    assert seen == [1]
    not_sure, not_closer = _checks(session)[:2]
    assert (not_sure.answer, not_closer.answer) == ("not_sure", "not_closer")
    assert (not_closer.undone, not_closer.undo_note) == (["notes.txt"], ONLY_FILE_TOOLS)
    assert (workspace / "notes.txt").read_text() == "hello\n"
    assert (
        f"[TST Desk] Undone: notes.txt is back as before that step. {ONLY_FILE_TOOLS} The open "
        "item's note records what did not work, so try something else."
    ) in _notes(session)
    assert not (data / FOLDER).exists()


async def test_not_sure_twice_outside_git_undoes_every_file_tool_change(tmp_path: Path) -> None:
    workspace = _plain(tmp_path)
    data = tmp_path / "data"
    brain = [
        _list(("Write the notes", "in_progress")),
        _batch(
            ("fs_write", {"path": "notes.txt", "content": "HELLO!!\n"}),
            ("fs_write", {"path": "drafts/new/idea.txt", "content": "draft\n"}),
        ),
        _call("shell", "Not sure: I have not run it yet.", command=RUN_IT),
        _call("shell", "Not sure: the output is cut off.", command=MAKES_A_FILE),
        _say("Not closer: the script shows it shouts."),
        *FINISH,
    ]
    session = await _run(workspace, data, MockProvider(sequences={"test-brain": brain}))
    await wait_for_turn(session, 1, 6.0)

    assert [c.answer for c in _checks(session)[:3]] == ["not_sure", "not_sure", "not_closer"]
    check = _checks(session)[2]
    assert check.undone == ["notes.txt", "drafts/new/idea.txt"]
    assert (workspace / "notes.txt").read_text() == "hello\n"
    assert not (workspace / "drafts").exists()
    # What the shell made is named as not undone, and stays.
    assert check.undo_note == ONLY_FILE_TOOLS
    assert (workspace / "made.txt").exists()


async def test_a_check_that_changes_nothing_outside_git_still_undoes_the_edit(
    tmp_path: Path,
) -> None:
    workspace = _plain(tmp_path)
    brain = [
        _list(("Write the notes", "in_progress")),
        _write("HELLO!!\n"),
        _call("desktop_screenshot", "Not sure: I have not looked yet."),
        _say("Not closer: the screen shows it shouts."),
        *FINISH,
    ]
    session = await _run(
        workspace,
        tmp_path / "data",
        MockProvider(sequences={"test-brain": brain}),
        dispatcher=_with_screenshot(workspace),
    )
    await wait_for_turn(session, 1, 6.0)

    assert _step_questions(session) == 2
    check = _checks(session)[1]
    # The step ran no shell, so the note names nothing as not undone.
    assert (check.answer, check.undone, check.undo_note) == ("not_closer", ["notes.txt"], None)
    assert (workspace / "notes.txt").read_text() == "hello\n"


async def test_a_joined_step_with_no_copies_says_checkpoints_are_off(tmp_path: Path) -> None:
    """Its edit got no copy: the check's shell is not the only reason nothing was undone."""
    workspace = _plain(tmp_path)
    brain = [
        _list(("Write the notes", "in_progress")),
        _write("HELLO!!\n"),
        _call("shell", "Not sure: I have not run it yet.", command=RUN_IT),
        _say("Not closer: the script shows it shouts."),
        *FINISH,
    ]
    session = await _run(workspace, None, MockProvider(sequences={"test-brain": brain}))
    await wait_for_turn(session, 1, 6.0)

    check = _checks(session)[1]
    assert (check.undone, check.undo_note) == ([], "checkpoints are off here")
    assert (workspace / "notes.txt").read_text() == "HELLO!!\n"


# ── The store ────────────────────────────────────────────────────────────


def _store(tmp_path: Path, enabled: bool = True) -> tuple[StepPreimages, Path, Path]:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    data = tmp_path / "data"
    session: Any = SimpleNamespace(persist_dir=data, workspace_path=str(workspace))
    return StepPreimages(session, lambda: enabled), workspace.resolve(), data / FOLDER


async def test_a_file_over_the_limit_gets_no_copy_and_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(step_undo, "MAX_COPY_BYTES", 10)
    store, workspace, folder = _store(tmp_path)
    big, small = workspace / "big.csv", workspace / "small.txt"
    big.write_text("x" * 20)
    small.write_text("a\n")
    await store.keep([big, small])
    big.write_text("y" * 20)
    small.write_text("b\n")
    await store.end_batch([])
    assert len(list(folder.iterdir())) == 1  # only the small file was copied

    done = await store.undo()
    assert done.undone == ["small.txt"]
    assert big.read_text() == "y" * 20
    why = done.why() or ""
    assert why.startswith("Not undone: big.csv is over ") and "too large to keep a copy" in why


async def test_only_the_latest_step_is_kept(tmp_path: Path) -> None:
    store, workspace, folder = _store(tmp_path)
    notes = workspace / "notes.txt"
    notes.write_text("one\n")
    await store.keep([notes])
    notes.write_text("two\n")
    await store.end_batch([])
    first = set(folder.iterdir())
    await store.keep([notes])
    notes.write_text("three\n")
    await store.end_batch([])
    # The first step's copy went when the second replaced it.
    assert first.isdisjoint(folder.iterdir()) and len(list(folder.iterdir())) == 1
    assert (await store.undo()).undone == ["notes.txt"]
    assert notes.read_text() == "two\n"
    await store.clear()
    assert not folder.exists()


async def test_a_batch_that_changed_nothing_is_not_a_step(tmp_path: Path) -> None:
    store, workspace, folder = _store(tmp_path)
    notes = workspace / "notes.txt"
    notes.write_text("one\n")
    await store.keep([notes])
    await store.end_batch(None)
    assert not store.holds_step() and list(folder.iterdir()) == []


async def test_no_copy_when_the_gate_asks_no_step(tmp_path: Path) -> None:
    store, workspace, folder = _store(tmp_path, enabled=False)
    (workspace / "notes.txt").write_text("one\n")
    await store.keep([workspace / "notes.txt"])
    await store.end_batch([])
    assert not store.holds_step() and not folder.exists()


async def test_joined_batches_undo_together_from_the_oldest_copy(tmp_path: Path) -> None:
    store, workspace, folder = _store(tmp_path)
    a, b = workspace / "a.txt", workspace / "b.txt"
    a.write_text("one\n")
    await store.keep([a])
    a.write_text("two\n")
    await store.end_batch([])
    await store.keep([a, b])
    a.write_text("three\n")
    b.write_text("new\n")
    await store.end_batch(["shell"], join=True)
    await store.keep([b])
    b.write_text("newer\n")
    await store.end_batch(["shell"], join=True)
    # Only the copy of a.txt from before the step is kept.
    assert len(list(folder.iterdir())) == 1

    done = await store.undo()
    assert (done.restored, done.removed) == (("a.txt",), ("b.txt",))
    assert a.read_text() == "one\n" and not b.exists()
    assert done.why() == (
        "Only the file tools' changes were undone, not what the shell commands changed: "
        "revert that by hand."
    )


async def test_a_file_changed_between_joined_batches_is_left_alone(tmp_path: Path) -> None:
    store, workspace, _ = _store(tmp_path)
    a = workspace / "a.txt"
    a.write_text("one\n")
    await store.keep([a])
    a.write_text("two\n")
    await store.end_batch([])
    a.write_text("mine\n")  # by hand, before the next batch
    await store.keep([a])
    a.write_text("three\n")
    await store.end_batch([], join=True)

    done = await store.undo()
    assert done.left_alone == ("a.txt",) and a.read_text() == "three\n"


async def test_a_joined_batch_that_changed_nothing_keeps_the_step(tmp_path: Path) -> None:
    store, workspace, _ = _store(tmp_path)
    a = workspace / "a.txt"
    a.write_text("one\n")
    await store.keep([a])
    a.write_text("two\n")
    await store.end_batch([])
    await store.end_batch(None, join=True)

    assert (await store.undo()).undone == ["a.txt"]
    assert a.read_text() == "one\n"
