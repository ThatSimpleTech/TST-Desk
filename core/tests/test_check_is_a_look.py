"""A check never does the work again (TD-5609).

A paid run sent an invitation to 13 people, wrote a report and was told "Run the check
now". The step's check was the script that sends, so 13 people got it twice.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from tstd.goal_end import review_part
from tstd.goal_steps import NO_CHECK_YET, TurnGoalSteps
from tstd.job_checks import LeftCheck
from tstd.protocol import GoalCheck, TaskListItem, WorkGoal
from tstd.provider import ChatMessage, content_as_text
from tstd.session import Session
from tstd.todo_loop import TurnTodoLoop
from tstd.todo_notes import (
    ADVICE_CHECK,
    CHECK_GUIDE,
    NOT_TWICE,
    PUNCH_CHECK_GUIDE,
    REVIEW_TEXTS,
    checks_left_text,
    left_before_text,
)
from tstd.tools.results import ToolResult
from tstd.tools.task_list import PUNCH_LIST_DESCRIPTIONS, TASK_LIST_DESCRIPTIONS
from tstd.work_checks import only_checks

pytestmark = pytest.mark.goal_gate

SEND, SENT = "./send.sh", "./mail --sent"
LETTERS, REPORT = "Send the letters", "Write the report"
YES = "Yes, the mail log has all 13."

_Call = tuple[str, dict[str, Any]]


def _shell(command: str) -> _Call:
    return "shell", {"command": command}


def _write(path: str, content: str = "x\n") -> _Call:
    return "fs_write", {"path": path, "content": content}


class Job:
    """One turn's list, played reply by reply as the loop hands them over."""

    def __init__(self, root: Path, checks: Mapping[str, str] | None = None) -> None:
        self.root, self.checks = root, dict(checks or {})
        self.session = Session(str(root))
        self.loop = TurnTodoLoop(self.session, message="Send the letters")
        self.session.todo_loop = self.loop
        self.steps = TurnGoalSteps(self.session, "turn")
        self.session.work_goal = WorkGoal(
            request="Send them", quality="Each once", check="all have it"
        )
        self.loop.own_goal = True
        self.messages: list[ChatMessage] = []

    async def reply(
        self, *calls: _Call | dict[str, str], text: str = "", codes: Mapping[str, int] | None = None
    ) -> str:
        """One reply: a dict is a ``task_list`` call, step by step. What the app then says."""
        batch = [
            ("task_list", {"tasks": call}) if isinstance(call, dict) else call for call in calls
        ]
        before = len(self.said)
        await self.steps.on_reply(text, self.messages, batch)
        if not batch:
            await self.steps.at_turn_end(self.messages)
            return self.said[before:]
        await self.loop.see_files(batch)
        self.steps.before_batch()
        results = [self._run(name, args, codes or {}) for name, args in batch]
        await self.loop.after_batch(self.messages, batch, results)
        await self.steps.after_batch(self.messages, batch, results)
        return self.said[before:]

    def _run(self, name: str, arguments: dict[str, Any], codes: Mapping[str, int]) -> ToolResult:
        output = "ok"
        if name == "task_list":
            self.set(arguments["tasks"])
        elif name in ("fs_write", "fs_edit"):
            (self.root / arguments["path"]).parent.mkdir(parents=True, exist_ok=True)
            (self.root / arguments["path"]).write_text(arguments["content"])
        elif name == "shell":
            code = codes.get(arguments["command"], 0)
            output = f"exit code: {code}\n── stdout ──\nshown"
        return ToolResult("c", name, "success", output)

    def set(self, steps: Mapping[str, str]) -> None:
        had = {item.content: item for item in self.session.task_list}
        for name, status in steps.items():
            old = had.get(name) or TaskListItem(
                content=name, status="pending", check=self.checks.get(name)
            )
            had[name] = old.model_copy(update={"status": status})
        self.session.task_list = list(had.values())

    @property
    def said(self) -> str:
        """All that the app told the agent."""
        return "\n".join(content_as_text(message.content) for message in self.messages)

    @property
    def answers(self) -> list[tuple[str, str]]:
        events = self.session.event_log.all_events
        return [(e.item or "", e.answer) for e in events if isinstance(e, GoalCheck)]

    def status(self, name: str) -> str:
        return next(i.status for i in self.session.task_list if i.content == name)


# ── The words ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("check", "may"),
    [
        ("npm test", True),
        ("cd api && npm test", True),
        ("./run_tests.sh", True),
        ("python -m pytest -q && ruff check .", True),
        ("grep -c @ report.md", True),
        ("cat sent.log", True),
        # What these do nobody knows, or it is a sentence.
        (SEND, False),
        (SENT, False),
        ("npm test && ./send.sh", False),
        ("npm run deploy", False),
        ("./send.sh completes and prints sent to for all", False),
        ("Verify that ./send.sh sends all", False),
        ("Run script and inspect imported rows in ledger.csv", False),
        ("the tests pass", False),
        ("", False),
    ],
)
def test_only_a_plain_check_or_a_look_is_named(tmp_path: Path, check: str, may: bool) -> None:
    assert only_checks(check, tmp_path) is may


async def _reopened(root: Path, check: str, *between: _Call, codes: Any = None) -> str:
    """A step edits a file and is marked done with a yes that nothing backs."""
    job = Job(root, {REPORT: check})
    await job.reply({REPORT: "in_progress"}, _write("app.py"))
    if between:
        await job.reply(*between, codes=codes)
    await job.reply({REPORT: "done"})
    note = await job.reply(_shell("pwd"), text="Yes, it is right.")
    assert job.status(REPORT) == "in_progress"
    assert f"Reopened: {REPORT}." in note
    return note


async def test_a_step_that_goes_back_is_told_to_look(tmp_path: Path) -> None:
    note = await _reopened(tmp_path, SEND)
    assert "after your last edit (app.py), and none ran" in note
    assert "Check the result now with something that changes nothing (tests, a build" in note
    assert NOT_TWICE in note
    assert SEND not in note


async def test_a_plain_check_is_still_named(tmp_path: Path) -> None:
    note = await _reopened(tmp_path, "npm test")
    assert note.endswith("and none ran. Run its check (npm test) now.")


async def test_what_failed_runs_again_only_when_it_is_a_test(tmp_path: Path) -> None:
    note = await _reopened(tmp_path, SEND, _shell("npm test"), codes={"npm test": 1})
    assert "exited with code 1. Fix what it found, then run it again. If it cannot" in note
    note = await _reopened(tmp_path, SEND, _shell(SEND), codes={SEND: 1})
    assert "exited with code 1. Fix what it found, then run a check of the result" in note
    assert NOT_TWICE in note and "again" not in note and SEND not in note


async def test_an_edit_that_waits_is_told_the_same(tmp_path: Path) -> None:
    for check, hint in ((SEND, NOT_TWICE), ("npm test", "npm test")):
        job = Job(tmp_path, {REPORT: check})
        await job.reply({REPORT: "in_progress"}, _write("app.py"))
        await job.reply({REPORT: "done"})
        await job.reply(_shell("pwd"), text="Yes, it is right.")
        await job.steps.on_reply("", job.messages, [_write("app.py")])
        why = job.steps.refusal("fs_write", {"path": "app.py"}, goal_in_batch=False)
        assert why == NO_CHECK_YET.format(check=f" ({hint})")


async def test_a_no_brings_no_second_run_either(tmp_path: Path) -> None:
    job = Job(tmp_path, {LETTERS: SEND})
    await job.reply({LETTERS: "in_progress"}, _shell(SEND))
    await job.reply({LETTERS: "done"})
    note = await job.reply(text="Not sure, one may be missing.")
    assert note.endswith(f"Reopened: {LETTERS}. Check the result ({NOT_TWICE}), then finish it.")


def _left(command: str, *, plain: bool) -> LeftCheck:
    name = tuple(command.split())
    names = frozenset({name})
    return LeftCheck(
        command, "exited with code 1", names, names, plain=names if plain else names - names
    )


def test_run_each_again_leaves_out_what_goes_out_twice() -> None:
    unless = "unless that sends, pays or imports twice: then look at the result instead"
    test, send = _left("npm test", plain=True), _left(SEND, plain=False)
    for left, limited in (([test], False), ([send], True), ([test, send], True)):
        texts = [checks_left_text(left), left_before_text(left, []), review_part("", checks=left)]
        assert [unless in str(text) for text in texts] == [limited] * 3


def test_every_ask_for_a_check_says_it() -> None:
    """The review, the end check, the advice, the guide and the tool that writes the list."""
    for texts in REVIEW_TEXTS.values():
        for text in (texts.review, texts.run_checks, texts.end_check):
            assert "what went out would go out twice" in text
            assert "run the item's own check" not in text and "Run each item's check" not in text
    assert NOT_TWICE in ADVICE_CHECK
    for guide in (CHECK_GUIDE, PUNCH_CHECK_GUIDE):
        assert "look at what arrived; the same command again would do it twice" in guide
    for texts in (TASK_LIST_DESCRIPTIONS, PUNCH_LIST_DESCRIPTIONS):
        for mode in ("enforce", "end_check"):
            assert "a look at what arrived for anything sent, paid or deployed" in texts[mode]
            assert "re-run" not in texts[mode]
