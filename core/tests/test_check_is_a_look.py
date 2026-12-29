"""A check never does the work again (TD-5609).

A paid run sent an invitation to 13 people, wrote a report and was told "Run the check
now". The step's check was the script that sends, so 13 people got it twice.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any, ClassVar

import pytest

from tstd.app_goal import APP_CHECK, APP_QUALITY, APP_WROTE, noted_goal
from tstd.goal_end import review_part
from tstd.goal_steps import NO_CHECK_YET, TurnGoalSteps
from tstd.job_checks import LeftCheck
from tstd.protocol import GoalCheck, TaskListItem, WorkGoal
from tstd.provider import ChatMessage, content_as_text
from tstd.session import Session
from tstd.task_list import pinned_text
from tstd.todo_loop import TurnTodoLoop, request_messages
from tstd.todo_notes import (
    ADVICE_CHECK,
    CARRY_ON_FROM,
    CHECK_GUIDE,
    NONE_SINCE_CHANGE,
    NOT_TWICE,
    PUNCH_CHECK_GUIDE,
    PUNCH_CHECKS_UNENDED,
    PUNCH_REVIEW_AGAIN,
    REVIEW_TEXTS,
    checks_left_text,
    left_before_text,
)
from tstd.tools.results import ToolResult
from tstd.tools.task_list import PUNCH_LIST_DESCRIPTIONS, TASK_LIST_DESCRIPTIONS
from tstd.turn_seal import CUT_CODE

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

    #: The error code of each tool or command that did not go through.
    errors: ClassVar[dict[str, str]] = {}
    #: What a command prints instead of its exit code.
    printed: ClassVar[dict[str, str]] = {}
    #: What a command writes that does not say so.
    scripts: ClassVar[dict[str, str]] = {}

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
        if error := self.errors.get(str(arguments.get("command") or name)):
            return ToolResult("c", name, "error", "Not finished", error_code=error)
        if name == "task_list":
            self.set(arguments["tasks"])
        elif name in ("fs_write", "fs_edit"):
            (self.root / arguments["path"]).parent.mkdir(parents=True, exist_ok=True)
            (self.root / arguments["path"]).write_text(arguments["content"])
        elif name == "shell":
            if script := self.scripts.get(arguments["command"]):
                (self.root / script).write_text("by the script")
            code = codes.get(arguments["command"], 0)
            ended = f"exit code: {code}\n── stdout ──\nshown"
            output = self.printed.get(arguments["command"], ended)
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


def test_the_list_does_not_say_to_work_it_again() -> None:
    """It rides at the end of every request, behind what the app said of the step."""
    item = TaskListItem(content=LETTERS, status="in_progress", check=SEND)
    assert f"Next open item: 1. {LETTERS} (check: {SEND}). Work it, and" in pinned_text([item])
    again = item.model_copy(update={"kept_open": True, "note": "No check ran"})
    assert f"Next open item: 1. {LETTERS} (check: {SEND}). Finish it, and" in pinned_text([again])


def _pin(job: Job) -> str:
    """The line under the list that rides along with the next request."""
    asked = [ChatMessage(role="user", content="go on")]
    return content_as_text(request_messages(job.session, asked)[-1].content).splitlines()[-1]


async def test_the_list_says_so_as_soon_as_the_step_did_something(tmp_path: Path) -> None:
    """Also once the agent has written its list anew, which takes the app's mark away."""
    for check, shown in ((SEND, ""), ("npm test", " (check: npm test)")):
        job = Job(tmp_path, {LETTERS: check})
        await job.reply({LETTERS: "in_progress", REPORT: "pending"})
        assert f"1. {LETTERS} (check: {check}). Work it, and keep" in _pin(job)
        await job.reply(_shell(SEND))
        assert f"1. {LETTERS}{shown}. Finish it, and keep" in _pin(job)
        await job.reply({LETTERS: "done", REPORT: "in_progress"}, _write("app.py"))
        await job.reply(_shell("pwd"), text=YES)
        assert job.status(LETTERS) == "in_progress"
        await job.reply({LETTERS: "in_progress"})
        job.session.task_list = [
            item.model_copy(update={"kept_open": False, "note": "will look"})
            for item in job.session.task_list
        ]
        assert f"1. {LETTERS}{shown}. Finish it, and keep" in _pin(job)


async def test_a_turn_that_ends_early_is_not_sent_back_to_do_it_again(tmp_path: Path) -> None:
    job = Job(tmp_path, {LETTERS: SEND})
    await job.reply({LETTERS: "in_progress", REPORT: "pending"})
    await job.loop.send_back(job.messages)
    assert f"Next: 1. {LETTERS} (check: {SEND}). Carry on with it. If an item" in job.said
    job.messages.clear()
    await job.reply(_shell(SEND))
    await job.loop.send_back(job.messages)
    assert f"Next: 1. {LETTERS}. Part of it ran already: look at what came of that" in job.said
    assert NOT_TWICE in job.said and SEND not in job.said and "Carry on with it" not in job.said


async def test_a_plain_check_is_still_named(tmp_path: Path) -> None:
    note = await _reopened(tmp_path, "npm test")
    assert note.endswith("and none ran. Run its check (npm test) now.")


@pytest.mark.parametrize(
    "check", ["./check_and_send.sh", "./build_and_deploy.sh", "make", "npm run build:deploy"]
)
async def test_a_check_in_the_name_is_not_enough_to_name_it(tmp_path: Path, check: str) -> None:
    """The step's own script sends, and a step that failed with it may have sent."""
    note = await _reopened(tmp_path, check)
    assert check not in note and "Check the result now with something that changes" in note
    note = await _reopened(tmp_path, SEND, _shell(check), codes={check: 1})
    assert "exited with code 1. Fix what it found, then run a check of the result" in note
    assert check not in note and "again" not in note


async def test_a_script_is_named_where_the_step_edited_something(tmp_path: Path) -> None:
    """``sh test.sh`` after an edit of the code. Of a step that only ran it, it is the work."""
    assert (await _reopened(tmp_path, "sh test.sh")).endswith("Run its check (sh test.sh) now.")
    job = Job(tmp_path, {LETTERS: "./check.sh"})
    await job.reply({LETTERS: "in_progress", REPORT: "pending"}, _shell("./check.sh"))
    await job.reply({LETTERS: "done", REPORT: "in_progress"}, _write("app.py"))
    note = await job.reply(_shell("pwd"), text=YES)
    assert job.status(LETTERS) == "in_progress" and "./check.sh" not in note
    job.session.work_goal = WorkGoal(request="Send", quality="Once", check="./check.sh")
    job.session.task_list = []
    assert job.steps._check_hint() == f" ({NOT_TWICE})"


async def test_what_failed_runs_again_only_when_it_is_a_test(tmp_path: Path) -> None:
    note = await _reopened(tmp_path, SEND, _shell("npm test"), codes={"npm test": 1})
    assert "exited with code 1. Fix what it found, then run it again. If it cannot" in note
    note = await _reopened(tmp_path, SEND, _shell(SEND), codes={SEND: 1})
    assert "exited with code 1. Fix what it found, then run a check of the result" in note
    assert NOT_TWICE in note and "again" not in note and SEND not in note


@pytest.mark.parametrize(
    ("command", "again"),
    [("npm test", True), (SEND, False), ("./build_and_send.sh", False)],
)
async def test_what_still_runs_is_read_and_only_a_test_runs_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str, again: bool
) -> None:
    async def kill() -> None:
        return None

    job = Job(tmp_path, {REPORT: command})
    begun = job.session.shell_jobs.new_job(command, kill)
    await job.session.shell_jobs.add(begun)
    said = f"started background job {begun.job_id} (pid 7)."
    monkeypatch.setattr(Job, "printed", {command: said})
    await job.reply({REPORT: "in_progress"}, _write("app.py"))
    await job.reply(_shell(command))
    await job.reply({REPORT: "done"})
    note = await job.reply(_shell("pwd"), text="Yes, it is right.")
    ends = ", or run it again." if again else f", but {NOT_TWICE}."
    assert "the last one has not finished. Read it with shell_job_output until it ends" in note
    assert note.endswith(ends)


async def test_a_command_of_two_lines_is_read_as_two(tmp_path: Path) -> None:
    """On one line, as a person is shown it, the script looks like a file of the tests."""
    both = f"pytest -q\n{SEND}"
    note = await _reopened(tmp_path, SEND, _shell(both), codes={both: 1})
    assert "Fix what it found, then run a check of the result" in note and "again" not in note
    note = await _reopened(
        tmp_path, SEND, _shell("cd api\npytest -q"), codes={"cd api\npytest -q": 1}
    )
    assert "Fix what it found, then run it again." in note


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


def _left(command: str, line: str = "") -> LeftCheck:
    names = frozenset({tuple(command.split())})
    return LeftCheck(command, "exited with code 1", names, names, plain=names, line=line)


@pytest.mark.parametrize(
    ("commands", "limited"),
    [
        (["npm test"], False),
        ([SEND], True),
        (["npm test", SEND], True),
        # With a word that says check, and they send all the same.
        (["./build_and_send.sh"], True),
        (["npm test && ./send.sh"], True),
        (["pytest -q && git push"], True),
        (["npm run build:deploy"], True),
        # Nobody saw this script's step edit anything.
        (["./run_tests.sh"], True),
    ],
    ids=str,
)
def test_run_each_again_leaves_out_what_goes_out_twice(commands: list[str], limited: bool) -> None:
    unless = "unless that sends, pays or imports twice: then look at the result instead"
    left = [_left(command) for command in commands]
    texts = [checks_left_text(left), left_before_text(left, []), review_part("", checks=left)]
    assert [unless in str(text) for text in texts] == [limited] * 3


def test_the_whole_line_counts_and_not_what_is_shown_of_it() -> None:
    for shown, line in (("npm test", "npm test && ./send.sh"), ("pytest a.py", "pytest\n./pay.sh")):
        assert "unless that sends" in checks_left_text([_left(shown, line=line)])


def test_every_ask_for_a_check_says_it() -> None:
    """The review, the end check, the advice, the guide and the tool that writes the list."""
    for texts in REVIEW_TEXTS.values():
        looks = (texts.review, texts.review_again, PUNCH_REVIEW_AGAIN)
        for text in (*looks, texts.run_checks, texts.end_check):
            assert "what went out would go out twice" in text
            assert "run the item's own check" not in text and "Run each item's check" not in text
    for text in (ADVICE_CHECK, PUNCH_CHECKS_UNENDED, NONE_SINCE_CHANGE, CARRY_ON_FROM):
        assert NOT_TWICE in text
    assert "run it if that does nothing twice" in APP_CHECK
    for guide in (CHECK_GUIDE, PUNCH_CHECK_GUIDE):
        assert "look at what arrived; the same command again would do it twice" in guide
    for told in (TASK_LIST_DESCRIPTIONS, PUNCH_LIST_DESCRIPTIONS):
        for mode in ("enforce", "end_check"):
            assert "a look at what arrived for anything sent, paid or deployed" in told[mode]
            assert "re-run" not in told[mode]


def test_an_experiment_runs_again_and_a_letter_does_not() -> None:
    """The review asked for both in one breath: rerun it, and never repeat a step."""
    review = REVIEW_TEXTS["basic"].review
    assert "rerun the experiment; do not rely on earlier results. Of what was sent, paid" in review
    assert "never repeat a step" not in review


@pytest.mark.parametrize(
    "check",
    [APP_CHECK, "Run or open the result and compare it with the request, point by point."],
    ids=["as it is", "up to 0.5.20"],
)
def test_the_goal_the_app_wrote_is_read_back_from_older_chats_too(check: str) -> None:
    goal = WorkGoal(request="Invite all", quality=APP_QUALITY, check=check)
    found = noted_goal(APP_WROTE.format(goal=goal))
    assert found is not None and found.request == "Invite all"


# ── When a check is old ──────────────────────────────────────────────────

LOOK = _shell(SENT)


async def _sent_then(
    job: Job, *did: _Call, then: _Call | None = None, codes: Mapping[str, int] | None = None
) -> str:
    """The first step does *did*, one reply each. One more reply writes the report, or does
    *then*, marks that step done and begins the next. What the app then says to a yes."""
    await job.reply({LETTERS: "in_progress", REPORT: "pending"})
    for call in did:
        await job.reply(call, codes=codes)
    await job.reply(
        then or _write("report.md"), {LETTERS: "done", REPORT: "in_progress"}, codes=codes
    )
    return await job.reply(_shell("pwd"), text=YES)


async def test_a_report_does_not_make_the_letters_old(tmp_path: Path) -> None:
    """The recorded run: sent, looked at, and then the next step's report."""
    job = Job(tmp_path, {LETTERS: SEND})
    assert await _sent_then(job, _shell(SEND), LOOK) == ""
    assert job.answers == [(LETTERS, "closer")]
    assert job.status(LETTERS) == "done"
    assert SEND not in job.said and "A yes needs a check" not in job.said


async def test_the_report_itself_still_wants_its_check(tmp_path: Path) -> None:
    job = Job(tmp_path)
    await _sent_then(job, _shell(SEND), LOOK)
    assert job.steps.unchecked
    assert "A yes needs a check that passed after your last edit" in await job.reply(
        {REPORT: "done"}
    )
    note = await job.reply(_shell("pwd"), text="Yes, it lists all 13.")
    assert f"Reopened: {REPORT}. Yes needs a check after your last edit (report.md)" in note
    assert job.answers == [(LETTERS, "closer"), (REPORT, "not_sure")]


async def test_two_steps_marked_at_once_are_told_apart(tmp_path: Path) -> None:
    """What the app saw of a step decides: the second never had its turn."""
    job = Job(tmp_path)
    await job.reply({LETTERS: "in_progress", REPORT: "pending"}, _shell(SEND))
    await job.reply(LOOK)
    await job.reply(_write("report.md"), {LETTERS: "done", REPORT: "done"})
    note = await job.reply(_shell("pwd"), text=YES)
    assert job.answers == [(LETTERS, "closer"), (REPORT, "not_sure")]
    assert (job.status(LETTERS), job.status(REPORT)) == ("done", "in_progress")
    assert f"Reopened: {REPORT}." in note and LETTERS not in note


@pytest.mark.parametrize(
    "did",
    [
        [_shell(f"{SEND} && {SENT}")],
        [_shell(SEND), ("fs_read", {"path": "sent.log"})],
        [_shell(SEND), _shell("cat sent.log | wc -l")],
        [_shell(SEND), LOOK, LOOK],
        [_shell("./pay.sh ann"), _shell("./pay.sh bob"), _shell("./pay.sh --paid")],
        [_shell("git push"), _shell("git log origin/main -1")],
        [_shell("kubectl apply -f app.yaml"), _shell("kubectl get pods")],
        [("mail__send", {"to": "all"}), ("mail__list_sent", {})],
        [_shell(SEND), ("web_fetch", {"url": "https://example.com/sent"})],
        [_shell("./put-online"), _shell("curl -s https://example.com/")],
        [_shell("git push"), _shell("gh run list")],
        [_shell("./prepare.sh"), _shell(SEND), LOOK],
        [_shell(SEND), LOOK, _shell("rm -rf /tmp/w && mkdir /tmp/w")],
        # It has a check in its name, and it is what the step did.
        [_shell("./check_and_send.sh"), LOOK],
        [_shell("make test-email"), ("fs_read", {"path": "sent.log"})],
    ],
    ids=lambda did: " then ".join(str(call[1].get("command", call[0])) for call in did),
)
async def test_done_and_looked_at(tmp_path: Path, did: list[_Call]) -> None:
    job = Job(tmp_path)
    assert await _sent_then(job, *did) == ""
    assert job.status(LETTERS) == "done"


@pytest.mark.parametrize(
    "did",
    [
        [_shell(SEND)],
        [_shell(f"{SEND} | tail -3")],
        [_shell("./pay.sh ann"), _shell("./pay.sh bob")],
        [_shell("timeout 60 ./pay.sh ann"), _shell("timeout 60 ./pay.sh bob")],
        [_shell("TO=1 ./pay.sh ann"), _shell("cd . && ./pay.sh bob")],
        [_shell("python3 tools/pay.py ann"), _shell("python3 tools/pay.py bob")],
        [_shell(SEND), LOOK, _shell("git push")],
        [("mail__send", {"to": "ann"}), ("mail__send", {"to": "bob"})],
        # The second thing it did is no look at the first, nor at itself.
        [_shell("./prepare.sh"), _shell(SEND)],
        [_shell(f"./prepare.sh && {SEND}")],
        [_shell(SEND), _shell("./pay.sh")],
        [_shell("python3 -c 'print(1)'"), _shell(SEND)],
        [LOOK, _shell(SEND)],
        [_shell("./prepare.sh"), _shell(f"{SEND} | tail -3")],
        [_shell(SEND), _shell("./send.sh --list guests.csv")],
        [_shell(SEND), _shell("curl -d to=ann https://example.com/send")],
        [_shell(SEND), LOOK, _shell("cat guests.csv | xargs -n1 ./send.sh")],
        [_shell(SEND), LOOK, _shell(". ./send.sh")],
        [_shell(SEND), _shell("cat <<EOF\n$(./send.sh)\nEOF")],
        [_shell(SEND), LOOK, _shell("cat <<EOF\n$(./send.sh)\nEOF")],
        [_shell(SEND), _shell("./mail --sent <<EOF\n$(./send.sh)\nEOF")],
        [_shell("./prepare.sh"), _shell("./test")],
        [("mail__send", {"to": "ann"}), ("mail__get_or_create", {"to": "bob"})],
        # It only looked, and acted on nothing.
        [LOOK],
        [("fs_read", {"path": "sent.log"})],
        [],
    ],
    ids=lambda did: " then ".join(str(call[1].get("command", call[0])) for call in did),
)
async def test_nothing_looked_at_what_it_did(tmp_path: Path, did: list[_Call]) -> None:
    """The app cannot tell, so it asks, and for a look."""
    job = Job(tmp_path)
    note = await _sent_then(job, *did)
    assert job.status(LETTERS) == "in_progress"
    assert "Check the result now with something that changes nothing" in note
    assert NOT_TWICE in note


@pytest.mark.parametrize("look", ["cat sent.log", SENT])
async def test_a_look_that_failed_shows_nothing(tmp_path: Path, look: str) -> None:
    job = Job(tmp_path)
    await _sent_then(job, _shell(SEND), _shell(look), codes={look: 1})
    assert job.status(LETTERS) == "in_progress"


async def test_a_check_that_fails_after_the_edit_still_reopens(tmp_path: Path) -> None:
    job = Job(tmp_path)
    await job.reply({LETTERS: "in_progress", REPORT: "pending"}, _shell(SEND))
    await job.reply(LOOK)
    begun = {LETTERS: "done", REPORT: "in_progress"}
    await job.reply(_write("report.md"), begun, _shell("./count.sh"), codes={"./count.sh": 1})
    note = await job.reply(_shell("pwd"), text=YES)
    assert f"Reopened: {LETTERS}. Yes needs a check that passes" in note
    assert "exited with code 1" in note and NOT_TWICE in note


@pytest.mark.parametrize(
    "did",
    [
        [_write("guests.csv"), _shell(SEND), LOOK],
        [_shell("tail -n +6 all.csv > guests.csv"), _shell(SEND), LOOK],
        [_shell("sed -i s/a/b/ send.sh"), _shell(SEND), LOOK],
        [_shell(SEND), LOOK, _write("notes.md"), LOOK],
        [_shell('eval "$(cat <<EOF'), _shell(SEND), LOOK],
        [("delegate", {"task": "fix it"}), _shell(SEND), LOOK],
        [_shell("npm test"), _shell(SEND), LOOK],
        [_shell(SEND), _shell("make build")],
        [_shell(SEND), _shell("ruff check ."), LOOK],
        [_shell(SEND), ("browser_screenshot", {}), LOOK],
    ],
    ids=lambda did: " then ".join(str(call[1].get("command", call[0])) for call in did),
)
async def test_an_edit_makes_the_rest_old_as_before(tmp_path: Path, did: list[_Call]) -> None:
    """A step that edited, or was tested, built, linted or seen on a screen."""
    job = Job(tmp_path)
    note = await _sent_then(job, *did)
    assert job.status(LETTERS) == "in_progress"
    assert f"Reopened: {LETTERS}. Yes needs a check after your last edit" in note


async def test_a_script_that_changes_what_the_job_wrote_edits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The app sees that a file is not as the job left it, whatever changed it."""
    monkeypatch.setattr(Job, "scripts", {"./gen.sh": "app.py"})
    for wrote, status in (("app.py", "in_progress"), ("other.py", "done")):
        job = Job(tmp_path)
        await job.reply({"Write it": "in_progress"}, _write(wrote))
        await job.reply(_shell("npm test"))
        await job.reply({"Write it": "done"})
        await job.reply(_shell("pwd"), text="Yes, the tests pass.")
        assert job.status("Write it") == "done"
        await _sent_then(job, _shell("./gen.sh"), _shell("ls -l app.py"))
        assert job.status(LETTERS) == status
        (tmp_path / "report.md").unlink()


@pytest.mark.parametrize(
    "then",
    [
        _write("app.py"),
        _write("web/index.html"),
        _write("settings.json"),
        _write("ledger.csv"),
        _write("Makefile"),
        _shell("echo x >> send.sh"),
        _shell("sort report.md > a.md; sort guests.csv > b.csv"),
        _shell("git pull"),
        # Texts that a site, a book or a program is made of.
        _write("pages/about.md"),
        _write("chapters/04.md"),
        _write("requirements.txt"),
        _write("public/robots.txt"),
        _write("CMakeLists.txt"),
        _write("prompts/system.txt"),
        _write("README.md"),
        # Nobody knows which files.
        ("delegate", {"task": "write the report"}),
    ],
    ids=lambda call: str(call[1].get("command") or call[1].get("path") or call[0]),
)
async def test_only_a_new_report_leaves_it_as_it_was(tmp_path: Path, then: _Call) -> None:
    """Anything else may be what it ran on."""
    job = Job(tmp_path)
    await _sent_then(job, _shell(SEND), LOOK, then=then)
    assert job.status(LETTERS) == "in_progress"


@pytest.mark.parametrize(
    ("there", "then", "status"),
    [
        ("README.md", "report.md", "done"),
        ("letter.txt", "report.md", "done"),
        # It was there, so the script may read it, whether the agent looked or not.
        ("report.md", "report.md", "in_progress"),
        ("guests.txt", "guests.txt", "in_progress"),
        # One more of those that go out.
        ("letter-1.md", "letter-2.md", "in_progress"),
    ],
)
async def test_a_document_that_was_there_makes_it_old(
    tmp_path: Path, there: str, then: str, status: str
) -> None:
    (tmp_path / there).write_text("Dear all\n")
    job = Job(tmp_path)
    await _sent_then(job, _shell(SEND), LOOK, then=_write(then))
    assert job.status(LETTERS) == status


ONLINE = _shell("./put-online"), _shell("curl -s https://example.com/")


@pytest.mark.parametrize(
    ("changed", "status"),
    [
        ([], "done"),
        ([_write("app.py"), _shell("npm test")], "in_progress"),
        ([_shell("sed -i s/a/b/ index.html"), _shell("npm test")], "in_progress"),
        ([_shell("python3 rename.py")], "in_progress"),
        ([_write("NOTES.md"), _shell("npm test"), _write("NOTES.md", "y")], "done"),
        ([_shell("npm test"), _shell("git log -1"), _shell("ls")], "done"),
        # Git kept or sent what was there. Which files a script wrote nobody knows.
        ([_shell("git commit -qm 'The page'"), _shell("git push")], "done"),
        ([_shell("cat <<EOF\n$(./rename.sh)\nEOF")], "in_progress"),
    ],
    ids=str,
)
async def test_what_changed_since_its_own_look_counts(
    tmp_path: Path, changed: list[_Call], status: str
) -> None:
    """A test that passed since then says nothing of what is online."""
    (tmp_path / "index.html").write_text("a")
    job = Job(tmp_path)
    await job.reply({LETTERS: "in_progress", REPORT: "pending"}, ONLINE[0])
    await job.reply(ONLINE[1])
    await job.reply({LETTERS: "pending", REPORT: "in_progress"})
    for call in changed:
        await job.reply(call)
    await job.reply(_write("NOTES.md", "z"), {LETTERS: "done", REPORT: "done"})
    await job.reply(_shell("pwd"), text="Yes, both are there.")
    assert (job.status(LETTERS), job.status(REPORT)) == (status, "in_progress")


async def test_a_later_look_does_not_bring_it_up_to_date(tmp_path: Path) -> None:
    """The new code is not online because somebody looked. Once it is, the step stands."""
    for again, status in (((ONLINE[1],), "in_progress"), (ONLINE, "done")):
        job = Job(tmp_path)
        await job.reply({LETTERS: "in_progress", REPORT: "pending"}, *ONLINE)
        await job.reply({LETTERS: "pending", REPORT: "in_progress"}, _write("app.py"))
        await job.reply({LETTERS: "in_progress", REPORT: "pending"}, *again)
        await job.reply({LETTERS: "done", REPORT: "in_progress"}, _write("report.md"))
        await job.reply(_shell("pwd"), text=YES)
        assert job.status(LETTERS) == status
        (tmp_path / "report.md").unlink()


async def test_what_was_refused_or_cut_off_shows_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A command that never ran did nothing, and one that a restart cut off may have."""
    read: _Call = ("fs_read", {"path": "sent.log"})
    listed: _Call = ("mail__list_sent", {})
    for code, did in (
        ("approval_denied", [_shell(SEND), LOOK]),
        (CUT_CODE, [_shell(SEND)]),
        (CUT_CODE, [_shell("./pay.sh"), read]),
        (CUT_CODE, [_shell("./pay.sh"), listed]),
    ):
        monkeypatch.setattr(Job, "errors", dict.fromkeys((SEND, "fs_read", listed[0]), code))
        job = Job(tmp_path)
        await _sent_then(job, *did)
        assert job.status(LETTERS) == "in_progress"
        (tmp_path / "report.md").unlink()
    monkeypatch.setattr(Job, "errors", {SEND: CUT_CODE})
    job = Job(tmp_path)
    await _sent_then(job, _shell(SEND), LOOK)
    assert job.status(LETTERS) == "done"


async def test_code_edited_after_the_tests_still_goes_back(tmp_path: Path) -> None:
    job = Job(tmp_path, {LETTERS: "npm test"})
    note = await _sent_then(job, _write("app.js"), _shell("npm test"), then=_write("app.js", "y"))
    assert note.endswith("(app.js), and none ran. Run its check (npm test) now.")
    assert job.status(LETTERS) == "in_progress"


async def test_it_holds_after_a_restart_a_retry_and_a_new_name(tmp_path: Path) -> None:
    job = Job(tmp_path)
    await job.reply({LETTERS: "in_progress", REPORT: "pending"}, _shell("./send.sh --key s3cret"))
    await job.reply(LOOK)
    await job.reply({LETTERS: "pending", REPORT: "in_progress"}, _write("report.md"))
    place = json.loads(json.dumps(job.steps.place()))
    # A command can hold a secret, so the chat's row keeps nothing of it.
    since = [str(tmp_path / "report.md")]
    assert place["actions"]["steps"][LETTERS] == [True, False, False, True, False, since]
    assert job.steps._actions.stands(LETTERS)
    restarted = TurnGoalSteps(job.session, "turn", place={"steps": place})
    job.session.goal_steps = job.steps
    retried = TurnGoalSteps(job.session, "turn", retry=True)
    for steps in (retried, restarted):
        assert steps._actions.stands(LETTERS)
        steps.renamed(LETTERS, "Mail them")
        assert steps._actions.stands("Mail them") and not steps._actions.stands(LETTERS)
        steps.renamed("Mail them", LETTERS)
    # Another message: nobody saw what the step did, so the app asks.
    assert not TurnGoalSteps(job.session, "next")._actions.stands(LETTERS)


async def test_what_follows_the_list_call_is_the_next_steps(tmp_path: Path) -> None:
    """In one reply: the letters are done, the report begins, and is written and read."""
    job = Job(tmp_path)
    await job.reply({LETTERS: "in_progress", REPORT: "pending"}, _shell(SEND))
    await job.reply(LOOK)
    await job.reply({LETTERS: "done", REPORT: "in_progress"}, _write("report.md"))
    assert await job.reply(_shell("pwd"), text=YES) == ""
    assert job.answers == [(LETTERS, "closer")]
    assert not job.steps._actions.stands(REPORT)
