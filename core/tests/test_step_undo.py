"""A "not closer" step is undone, in git and outside of it (TD-5478, TD-5585).

The real agent loop runs against the scripted mock provider, mostly in a plain
folder (no git), with the chat's undo attached as the daemon does it.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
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
from tests.undo_chat import Chat, attach_undo
from tstd import undo_points
from tstd.config import GoalCheckMode, LoopConfig
from tstd.goal_steps import UNDONE
from tstd.mock import MockProvider, Script
from tstd.router import TierRouter
from tstd.session import Session
from tstd.step_back import NOTHING, OFF, step_back
from tstd.tools.delegate_relay import worker_tag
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
    if data is not None:
        attach_undo(session, data)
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
    session = await _run(
        workspace, tmp_path / "data", MockProvider(sequences={"test-brain": brain})
    )
    await wait_for_turn(session, 1, 6.0)

    check = _checks(session)[0]
    assert (check.answer, check.kept) == ("not_closer", False)
    assert check.undone == ["notes.txt", "drafts/new/idea.txt"]
    assert check.undo_note is None
    assert (workspace / "notes.txt").read_text() == "hello\n"
    # The made file goes, with the folders its write made.
    assert not (workspace / "drafts").exists()
    # What the undo keeps is never in the workspace.
    assert {p.name for p in workspace.iterdir()} - {".tst"} == {"notes.txt"}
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


async def test_with_no_undo_nothing_is_undone_and_the_calls_run(tmp_path: Path) -> None:
    """No false "undone" refusal then."""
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
    assert (check.undone, check.undo_note) == ([], OFF)
    assert not any(r.output == UNDONE for r in _results(session))
    assert (workspace / "notes.txt").read_text() == "hello\n"


async def test_a_step_whose_command_changed_nothing_says_so(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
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
    assert (shell_step.answer, shell_step.undone) == ("not_closer", [])
    assert shell_step.undo_note == NOTHING
    # The write answered closer before it stays.
    assert (workspace / "notes.txt").read_text() == "hello there\n"
    assert any(
        note.startswith(f"[TST Desk] Nothing was undone ({NOTHING}): revert that step")
        for note in _notes(session)
    )
    assert "goal step undo failed" not in caplog.text


@pytest.mark.parametrize("in_git", [False, True])
async def test_what_the_steps_commands_changed_goes_back_too(tmp_path: Path, in_git: bool) -> None:
    workspace = make_repo(tmp_path) if in_git else _plain(tmp_path)
    (workspace / "notes.txt").write_text("hello\n")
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
    assert (check.undone, check.undo_note) == (["notes.txt", "made.txt"], None)
    assert (workspace / "notes.txt").read_text() == "hello\n"
    assert not (workspace / "made.txt").exists()


async def test_only_the_latest_step_goes_back(tmp_path: Path) -> None:
    workspace = _plain(tmp_path)
    brain = [
        _list(("Write the notes", "in_progress")),
        _write("one\n"),
        _write("two\n", "Closer: a first line."),
        _say("Not closer: the second is worse."),
        *FINISH,
    ]
    session = await _run(
        workspace, tmp_path / "data", MockProvider(sequences={"test-brain": brain})
    )
    await wait_for_turn(session, 1, 6.0)
    assert [c.undone for c in _checks(session)[:2]] == [[], ["notes.txt"]]
    assert (workspace / "notes.txt").read_text() == "one\n"


async def test_a_large_file_goes_back_too(tmp_path: Path) -> None:
    """Over 5 MB there was no copy, and the step's change of it stayed."""
    workspace = _plain(tmp_path)
    big = "a line of a long table\n" * 300_000
    (workspace / "table.csv").write_text(big)
    brain = [
        _list(("Write the notes", "in_progress")),
        _call("fs_write", path="table.csv", content="short\n"),
        _say("Not closer: the table is gone."),
        *FINISH,
    ]
    session = await _run(
        workspace, tmp_path / "data", MockProvider(sequences={"test-brain": brain})
    )
    await wait_for_turn(session, 1, 9.0)
    assert _checks(session)[0].undone == ["table.csv"]
    assert (workspace / "table.csv").read_text() == big


async def test_per_item_undoes_nothing(tmp_path: Path) -> None:
    """Per item (TD-5481) an item spans many steps: it is reopened with a note."""
    workspace = _plain(tmp_path)
    brain = [
        _list(("Write the notes", "in_progress")),
        _write("HELLO!!\n"),
        _call("shell", command=RUN_IT),
        _list(("Write the notes", "done")),
        _say("Yes: the script printed it."),
        _call("fs_read", path="notes.txt"),
        _say("Checked."),
    ]
    mock = MockProvider(sequences={"test-brain": brain})
    session = await _run(workspace, tmp_path / "data", mock, goal_check="per_item")
    await wait_for_turn(session, 1, 6.0)
    assert (workspace / "notes.txt").read_text() == "HELLO!!\n"


async def test_a_folder_too_large_for_commands_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(undo_points, "SLOW_LOOK_S", -1.0)
    workspace = _plain(tmp_path)
    brain = [
        _list(("Write the notes", "in_progress")),
        _batch(
            ("fs_write", {"path": "notes.txt", "content": "HELLO!!\n"}),
            ("shell", {"command": MAKES_A_FILE}),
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
    assert check.undo_note == (
        "Not undone: what commands changed is not known in a folder this large."
    )
    assert (workspace / "made.txt").exists()


# ── A not sure step stays open until its check, with no git ──────────────


async def test_not_closer_after_not_sure_and_its_check_undoes_the_edit_outside_git(
    tmp_path: Path,
) -> None:
    workspace = _plain(tmp_path)
    brain = [
        _list(("Write the notes", "in_progress")),
        _write("HELLO!!\n"),
        _call("shell", "Not sure: I have not run it yet.", command=RUN_IT),
        _say("Not closer: the script shows it shouts."),
        *FINISH,
    ]
    session = await _run(
        workspace, tmp_path / "data", MockProvider(sequences={"test-brain": brain})
    )
    await wait_for_turn(session, 1, 6.0)

    not_sure, not_closer = _checks(session)[:2]
    assert (not_sure.answer, not_closer.answer) == ("not_sure", "not_closer")
    assert (not_closer.undone, not_closer.undo_note) == (["notes.txt"], None)
    assert (workspace / "notes.txt").read_text() == "hello\n"
    assert (
        "[TST Desk] Undone: notes.txt is back as before that step. The open item's note records "
        "what did not work, so try something else."
    ) in _notes(session)


async def test_not_sure_twice_outside_git_undoes_every_change(tmp_path: Path) -> None:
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
    assert (check.undone, check.undo_note) == (
        ["notes.txt", "drafts/new/idea.txt", "made.txt"],
        None,
    )
    assert (workspace / "notes.txt").read_text() == "hello\n"
    assert not (workspace / "drafts").exists() and not (workspace / "made.txt").exists()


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
    assert (check.answer, check.undone, check.undo_note) == ("not_closer", ["notes.txt"], None)
    assert (workspace / "notes.txt").read_text() == "hello\n"


async def test_a_file_edited_by_hand_between_the_step_and_its_check(tmp_path: Path) -> None:
    """The same line, so nobody can tell the two apart: it stays."""
    workspace = _plain(tmp_path)

    def hand_edit() -> None:
        (workspace / "notes.txt").write_text("mine\n")

    brain = [
        _list(("Write the notes", "in_progress")),
        _write("HELLO!!\n"),
        _write("three\n", "Not sure: I have not run it yet."),
        _call("shell", command=RUN_IT),
        _say("Not closer: the script shows it shouts."),
        *FINISH,
    ]
    session = await _run(workspace, tmp_path / "data", _EditsByHand(brain, 3, hand_edit))
    await wait_for_turn(session, 1, 6.0)
    check = next(c for c in _checks(session) if c.answer == "not_closer")
    assert check.undone == []
    assert check.undo_note == "notes.txt was edited by hand after the step, so left alone"
    assert (workspace / "notes.txt").read_text() == "three\n"


async def test_a_helpers_changes_are_the_steps(tmp_path: Path) -> None:
    """The store knows a helper's calls by the chat's call that started it."""
    chat = Chat(_plain(tmp_path), tmp_path / "data")
    await chat.says()
    helper = Session(str(chat.top))
    helper.undo = chat.undo
    helper.worker_tag = worker_tag("call_delegate", "")
    await chat.dispatcher.dispatch("call_1", "shell", {"command": "rm notes.txt"}, session=helper)
    back = await step_back(chat.session, ["call_delegate"])
    assert back == (["notes.txt"], None)
    assert (await step_back(chat.session, ["call_other"])) == ([], NOTHING)
