"""What reaches the person who is not in the chat: by mail, in Slack and from ``tst run``.

Each shape is a whole run of the real engine on a scripted model.
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any, Literal

import pytest

from tests.test_add_model import _start, _stop
from tests.test_dispatch import make_config, start_loop, wait_for_turn
from tests.test_shell_tools import _python, make_shell_dispatcher
from tstd import cli
from tstd.daemon import Daemon
from tstd.mock import MockProvider, Script
from tstd.provider import content_as_text
from tstd.router import TierRouter
from tstd.scheduler.models import Job
from tstd.scheduler.store import get_job, save_job
from tstd.session import QueuedUserMessage, Session

pytestmark = pytest.mark.goal_gate

LONG = "Weekly sales report\n\nRegion North: 412 units, up 4 percent.\n\nThe table is in report.md."
OLD = "Sales this week: 1. Lamp (40), 2. Chair (31), 3. Desk (22)."
NEW = "I had read last week's rows. Corrected: 1. Desk (90), 2. Lamp (12), 3. Chair (3)."
STATUS = "Release 2.1\n\nDone:\n- Build\n- Tests\n\nNot done:\n- Signing (Ana does it on Friday)"
PASSED = "yes, I ran the check and it passed."
ADDS_UP = "Yes, the table adds up."
MET = "\n\nGoal: met"
REST = "Everything is checked."
GOAL = {"request": "Write the report", "quality": "right numbers", "check": "read it again"}


def _say(text: str) -> Script:
    return Script(kind="text", content=text)


def _batch(*calls: tuple[str, dict[str, Any]], beside: str = "") -> Script:
    batch = tuple((name, json.dumps(arguments)) for name, arguments in calls)
    return Script(kind="tool_call", tool_batch=batch, narration=beside)


def _steps(**status: str) -> tuple[str, dict[str, Any]]:
    tasks = [{"content": name, "status": state} for name, state in status.items()]
    return "task_list", {"goal": GOAL, "tasks": tasks}


def _write(path: str, text: str = "x") -> tuple[str, dict[str, Any]]:
    return "fs_write", {"path": path, "content": text}


def _shell(code: str) -> tuple[str, dict[str, Any]]:
    return "shell", {"command": _python(code)}


CHECK = _shell("print('ok')")
SAVED = _batch(_shell("open('report.md', 'w').write('x')"))
READS = [_batch(("fs_read", {"path": "a.txt"}))] * 3
#: With two steps, so that they are asked about and a review comes.
REPORT_DONE = [
    _batch(_steps(Report="in_progress", Numbers="pending"), _write("report.md")),
    _batch(CHECK),
    _batch(_steps(Report="done", Numbers="done")),
]
ONE_STEP = [_batch(_steps(Report="in_progress"), _write("report.md")), _batch(CHECK)]
TWO_BEGUN = [_batch(_steps(Report="in_progress", Table="pending")), _batch(_write("report.md"))]

#: What the model does, and the report. It says "Goal: met" to all that follows.
SHAPES: dict[str, tuple[list[Script], str]] = {
    "in the reply that answers the question": (
        [*REPORT_DONE, _say(f"{PASSED}\n\n{LONG}")],
        LONG,
    ),
    "beside the last tick": (
        [
            *REPORT_DONE[:2],
            _batch(_steps(Report="done", Numbers="done"), beside=LONG),
            _say(PASSED),
        ],
        LONG,
    ),
    "then one more step": (
        [
            *[*TWO_BEGUN, _batch(CHECK), _batch(_steps(Report="done", Table="pending"))],
            _say(f"{PASSED}\n\n{LONG}"),
            *[_batch(_write("table.md")), _batch(CHECK)],
            *[_batch(_steps(Report="done", Table="done")), _say(PASSED)],
        ],
        LONG,
    ),
    "not met, by the step's own name": (
        [
            *[*TWO_BEGUN, _batch(CHECK), _batch(_steps(Report="done", Table="done"))],
            *[_say(f"{PASSED}\n\n{LONG}"), _batch(CHECK)],
            *[_say(f"{LONG}\n\nGoal: not met, Table"), _batch(_write("table.md")), _batch(CHECK)],
        ],
        LONG,
    ),
    "after the round, which changed nothing": (
        [
            *[*REPORT_DONE, _say(f"{ADDS_UP}\n\nThe file is written, now the last check.")],
            *[_batch(CHECK), _say(OLD + MET)],
        ],
        f"The file is written, now the last check.\n\n{OLD}",
    ),
    "as the answer to the comparison": (
        [SAVED, _say("The file is saved."), _say(OLD + MET)],
        f"The file is saved.\n\n{OLD}",
    ),
    "corrected with a command after the comparison": (
        [SAVED, _say(OLD), SAVED, _say(NEW + MET)],
        f"{OLD}\n\n{NEW}",
    ),
    "then asked about a command that never ran": (
        [SAVED, _say(LONG), _say(f"The file was not written.{MET}")],
        f"{LONG}\n\nThe file was not written.",
    ),
    "then asked about a file that was never written": (
        [_batch(_write("report.md")), _say(LONG), _say(f"The file was not written.{MET}")],
        f"{LONG}\n\nThe file was not written.",
    ),
    "then the command, and corrected": (
        [SAVED, _say(LONG), SAVED, _say("The file is saved now."), _say(NEW + MET)],
        f"{LONG}\n\nThe file is saved now.\n\n{NEW}",
    ),
    "corrected in words only": (
        [*READS, _say(OLD), READS[0], _say(NEW + MET)],
        f"{OLD}\n\n{NEW}",
    ),
    "with a part that is not done": ([*READS, _say(STATUS)], STATUS),
    "said again to the comparison": (
        [*READS, _say(STATUS + MET), _say(STATUS + MET), _say(STATUS + MET)],
        STATUS,
    ),
    "corrected in the round with a command": (
        [
            *[*REPORT_DONE, _say(f"{ADDS_UP}\n\n{OLD}")],
            *[SAVED, _say(NEW + MET)],
        ],
        f"{OLD}\n\n{NEW}",
    ),
    "corrected in the round with a file tool": (
        [
            *[*REPORT_DONE, _say(f"{ADDS_UP}\n\n{OLD}")],
            *[_batch(_write("report.md", "new")), _batch(CHECK), _say(NEW + MET)],
        ],
        f"{OLD}\n\n{NEW}",
    ),
    "corrected in the round, in words only": (
        [*REPORT_DONE, _say(f"{ADDS_UP}\n\n{OLD}"), _batch(CHECK), _say(NEW + MET)],
        f"{OLD}\n\n{NEW}",
    ),
    "of one step, in the reply that ends it": (
        [*ONE_STEP, _batch(_steps(Report="done")), _say(LONG + MET)],
        LONG,
    ),
    "of one step, beside its tick": (
        [*ONE_STEP, _batch(_steps(Report="done"), beside=LONG)],
        LONG,
    ),
    "of one step, corrected in the reply that ends it": (
        [*ONE_STEP, _batch(_steps(Report="done"), beside=OLD), _say(NEW + MET)],
        f"{OLD}\n\n{NEW}",
    ),
}
#: What may stand above a report for the person: the card of its job (TD-5607), which is a
#: title, and one sentence below it unless the job is done and checked. An answer has none.
ENDING = re.compile(r"(?:Done|(?:Done, not checked|Not finished|Needs you)\n[^\n]+)?")
Channel = Literal["slack", "email"]


async def _job(
    root: Path, monkeypatch: pytest.MonkeyPatch, channel: Channel, model: MockProvider
) -> str:
    """The one message a due job sent."""
    data, work = root / "data", root / "ws"
    data.mkdir()
    work.mkdir()
    (work / "a.txt").write_text("row\n", encoding="utf-8")
    mails: list[str] = []

    async def mail(_self: Daemon, _job: Job, body: str, _when: object) -> None:
        mails.append(body)

    monkeypatch.setattr(Daemon, "_send_job_email", mail)
    job = Job(
        id="report",
        workspace=str(work),
        instruction="Send me the weekly sales report",
        cadence="every 1 hour",
        next_run="2026-08-21T17:45:00+00:00",
        deliver_to=channel,
        email_to="owner@example.com" if channel == "email" else None,
        allow_skip_all=True,
    )
    save_job(data, job)
    daemon = Daemon(data_dir=data, provider=model)
    daemon.config = make_config()
    daemon.skip_all_approvals = True
    try:
        await asyncio.wait_for(daemon.run_due_jobs(), timeout=20)
        stored = get_job(data, "report")
        assert stored is not None and stored.last_status == "ok", stored
        (told,) = mails or [text for _, text in daemon._scheduler_deliver.records]
        return told
    finally:
        await daemon._shutdown()


def _model(script: list[Script], rest: str) -> MockProvider:
    """The chat's model and the one it hands over to go through one script."""
    left = [*script]

    class Scripted(MockProvider):
        def _script_for(self, _model: str) -> Script:
            if not self.calls[-1].tools:
                return _say("A title")
            return left.pop(0) if left else _say(rest)

    return Scripted()


@pytest.mark.parametrize("channel", ["slack", "email"])
@pytest.mark.parametrize("shape", SHAPES)
async def test_a_job_sends_its_report_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, channel: Channel, shape: str
) -> None:
    script, report = SHAPES[shape]
    told = await _job(tmp_path, monkeypatch, channel, _model(script, "Goal: met"))
    assert told.endswith(report)
    assert ENDING.fullmatch(told.removesuffix(report).strip())


async def test_a_word_about_what_comes_next_is_no_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = [SAVED, _say("I'll save it now."), SAVED, _say(LONG)]
    told = await _job(tmp_path, monkeypatch, "email", _model(script, "Goal: met"))
    assert told.endswith(LONG)
    assert ENDING.fullmatch(told.removesuffix(LONG).strip())


@pytest.mark.parametrize("shape", list(SHAPES)[:4])
async def test_what_it_says_after_the_report_stands_below(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shape: str
) -> None:
    script, report = SHAPES[shape]
    told = await _job(tmp_path, monkeypatch, "slack", _model(script, REST))
    assert told.endswith(f"\n{report}\n\n{REST}")


@pytest.mark.parametrize("below", ["\nReturns: 2", ""], ids=["in the middle", "last"])
async def test_a_reports_own_line_about_a_goal_keeps_its_report_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, below: str
) -> None:
    kpi = f"# Week 51\n\nRevenue: 12,400\nGoal: not met, we sold 40 of 50 lamps{below}"
    told = await _job(tmp_path, monkeypatch, "email", _model([*READS, _say(kpi)], "Goal: met"))
    assert told.endswith(kpi) and told.count("Goal: ") == 1


@pytest.mark.parametrize("output", ["text", "json"])
@pytest.mark.parametrize("shape", SHAPES)
async def test_the_command_prints_the_report_once(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], shape: str, output: str
) -> None:
    script, report = SHAPES[shape]
    data, work = tmp_path / "data", tmp_path / "ws"
    data.mkdir()
    work.mkdir()
    (work / "a.txt").write_text("row\n", encoding="utf-8")
    _daemon, task, ws = await _start(data, _model(script, "Goal: met"))
    argv = ["run", "--workspace", str(work), "--message", "Send me the weekly sales report"]
    argv += ["--data-dir", str(data), "--output", output, "--timeout", "20", "--allow", "shell"]
    try:
        await asyncio.to_thread(cli.main, argv)
        out = capsys.readouterr().out
        assert (json.loads(out)["reply"] if output == "json" else out.removesuffix("\n")) == report
    finally:
        await _stop(task, ws)


@pytest.mark.parametrize("asked_in", ["the comparison", "the review round"])
@pytest.mark.parametrize("who", ["a job", "a command", "a person in the chat"])
async def test_the_question_asks_for_the_whole_report_where_it_is_sent_on(
    tmp_path: Path, asked_in: str, who: str
) -> None:
    (tmp_path / "a.txt").write_text("row\n", encoding="utf-8")
    script = [*READS, _say(OLD)] if asked_in == "the comparison" else [*REPORT_DONE, _say(PASSED)]
    model = _model(script, "Goal: met")
    session, dispatcher = Session(str(tmp_path)), make_shell_dispatcher(tmp_path)
    session.scheduled_run = who == "a job"
    runner = await start_loop(
        session, TierRouter(), model, make_config(), dispatcher.registry, dispatcher
    )
    try:
        message = "Send me the weekly sales report"
        await session.add_user_message(
            QueuedUserMessage(message, message, wait_for_server=who != "a command")
        )
        await wait_for_turn(session, 1, 8.0)
    finally:
        await runner.cancel()
    asked = [content_as_text(m.content) or "" for m in model.calls[-1].messages if m.role == "user"]
    note = next(text for text in reversed(asked) if "compare the work as it is now" in text)
    in_a_chat = who == "a person in the chat"
    assert ("below it the whole report as it should be read" in note) != in_a_chat
    assert ("below it what the user should read instead of it" in note) == in_a_chat
