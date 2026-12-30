"""How a check that ran in the background settles its command (TD-5602).

A build that takes minutes runs beside the work: the agent writes meanwhile, and waits for it
later. Its end says of the work as it was when it began what a build in the foreground would
have said then. Who reads that end makes no difference: ``wait_for``, ``shell_job_output``, or
nobody at all, since the engine has the exit code itself. The card said of a build that had
ended well that it "was still running when it was last read".
"""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from tests.chat_turns import GOAL, Chat, call, listed, named, say, shell, write
from tests.test_ending_table import BUILD, LINT, TEST, project
from tests.test_seen_checks import Log
from tstd.failed_commands import failed_commands_text
from tstd.job_checks import JobChecks
from tstd.mock import Script
from tstd.protocol import WorkerRunStarted
from tstd.session import Session
from tstd.shell_jobs import ShellJob
from tstd.step_checks import StepChecks
from tstd.tools.results import ToolResult
from tstd.tools.shell_job_tools import read_text
from tstd.turn_card import card_line_of

__all__ = ["project"]

NOT_THERE = "inbox/sales.csv is not there yet.\n"
RUNS = "was still running when it was last read"
FAILED = "exited with code 1"


class Work:
    """The checks of a turn, as its calls come in."""

    def __init__(self, root: Path) -> None:
        self.root, self.session = root, Session(str(root))
        self.checks = JobChecks(self.session)
        self.steps = StepChecks(self.session)

    def took(self, name: str, output: str = "ok", **arguments: Any) -> None:
        ran = [(name, arguments, ToolResult("1", name, "success", output))]
        self.checks.track(ran, self.root)
        self.steps.track(ran, self.root)

    def ran(self, command: str, code: int = 0) -> None:
        self.took("shell", f"exit code: {code}\n── stdout ──\nran", command=command)

    async def begins(self, command: str) -> ShellJob:
        async def kill() -> None:
            return None

        job = self.session.shell_jobs.new_job(command, kill)
        await self.session.shell_jobs.add(job)
        text = f"started background job {job.job_id} (pid 7)."
        self.took("shell", text, command=command, background=True)
        return job

    async def ends(self, job: ShellJob, code: int) -> None:
        await job.add("part 1 of 2\npart 2 of 2\n")
        await self.session.shell_jobs.finished(job, code)

    async def reads(self, name: str, job: ShellJob) -> None:
        said = NOT_THERE if name == "wait_for" else ""
        self.took(name, said + await read_text(job), job_id=job.job_id)

    def left(self) -> list[tuple[str, str, str]]:
        """What the ending would name, and as what."""
        red = [("check", c.command, c.reason) for c in self.checks.failing]
        return red + [("unsettled", c.command, c.reason) for c in self.checks.unsettled]


@pytest.fixture
def work(tmp_path: Path) -> Work:
    return Work(tmp_path)


@pytest.fixture
async def chat(project: Path) -> AsyncIterator[Chat]:
    chat = Chat(project)
    yield chat
    await chat.close()


READERS = pytest.mark.parametrize("reader", ["wait_for", "shell_job_output", None])


# ── The work went on while it ran ────────────────────────────────────────


@READERS
@pytest.mark.parametrize("code", [0, 1])
async def test_its_end_settles_it(work: Work, reader: str | None, code: int) -> None:
    job = await work.begins("./build.sh")
    work.took("fs_write", path="release.md", content="x")
    await work.ends(job, code)
    if reader:
        await work.reads(reader, job)
    else:
        work.took("fs_read", path="other.md")
    assert work.left() == ([("check", "./build.sh", FAILED)] if code else [])
    # It says nothing of the page that was written after it began.
    assert (work.checks.unchecked, work.steps.unchecked) == (True, True)
    assert "part 2 of 2" in work.checks.shown()[0].output
    assert work.checks.shown()[0].changed == {"release.md": None}


@pytest.mark.parametrize("reader", ["wait_for", "shell_job_output"])
async def test_a_wait_that_ended_before_it_did_settles_nothing(work: Work, reader: str) -> None:
    job = await work.begins("./build.sh")
    for _ in range(2):
        await work.reads(reader, job)
        assert work.left() == [("unsettled", "./build.sh", RUNS)]
        work.took("fs_write", path="release.md", content="x")
    work.ran(TEST)
    assert work.left() == [("unsettled", "./build.sh", RUNS)]


@READERS
async def test_what_passed_since_it_began_counts_as_after_it(
    work: Work, reader: str | None
) -> None:
    job = await work.begins(BUILD)
    work.took("fs_write", path="a.js", content="x")
    work.ran(TEST)
    await work.ends(job, 1)
    if reader:
        await work.reads(reader, job)
    else:
        work.checks.track([], work.root)
    assert work.left() == [("unsettled", BUILD, FAILED)]
    assert (work.checks.unchecked, work.checks.last) == (False, "passed")


@pytest.mark.parametrize("code", [0, 1])
async def test_a_later_run_of_the_same_goes_before_it(work: Work, code: int) -> None:
    job = await work.begins(TEST)
    work.took("fs_write", path="a.js", content="x")
    work.ran(TEST, code)
    await work.ends(job, 1 - code)
    await work.reads("wait_for", job)
    assert work.left() == ([("check", TEST, FAILED)] if code else [])


@pytest.mark.parametrize("code", [0, 1])
async def test_it_settles_the_failure_before_it_began(work: Work, code: int) -> None:
    work.ran(TEST, 2)
    job = await work.begins(TEST)
    work.took("fs_write", path="a.js", content="x")
    assert work.left() == [("check", TEST, "exited with code 2")]
    await work.ends(job, code)
    await work.reads("wait_for", job)
    assert work.left() == ([("check", TEST, FAILED)] if code else [])


async def test_one_that_was_stopped_says_nothing(work: Work) -> None:
    job = await work.begins(TEST)
    work.took("fs_write", path="a.js", content="x")
    await work.ends(job, 143)
    await work.reads("wait_for", job)
    assert work.left() == [("unsettled", TEST, "was stopped before it ended")]


# ── Nobody read it, and nothing was changed ──────────────────────────────


@pytest.mark.parametrize("code", [0, 1])
async def test_the_engine_knows_how_a_check_ended(work: Work, code: int) -> None:
    work.took("fs_write", path="a.js", content="x")
    job = await work.begins(TEST)
    await work.ends(job, code)
    work.took("fs_list", path="somewhere")
    assert work.left() == ([("check", TEST, FAILED)] if code else [])
    assert (work.checks.unchecked, work.steps.unchecked) == (bool(code), bool(code))
    assert work.steps.shortfall == (FAILED if code else None)


async def test_a_server_that_somebody_killed_is_no_check(work: Work) -> None:
    job = await work.begins("npm run dev")
    work.ran(TEST)
    await work.ends(job, 1)
    work.took("fs_list", path=".")
    assert work.left() == []


# ── After a restart ──────────────────────────────────────────────────────


@pytest.mark.parametrize("code", [0, 1])
@pytest.mark.parametrize("said", ["", NOT_THERE], ids=["job", "job-and-file"])
async def test_what_a_wait_returned_still_says_it(work: Work, said: str, code: int) -> None:
    """The job is forgotten, and the log has what the calls returned."""
    calls = [
        ("shell", {"command": "./build.sh"}, "started background job job-1 (pid 7)."),
        ("fs_write", {"path": "release.md", "content": "x"}, "wrote 1 byte"),
        ("wait_for", {"job_id": "job-1"}, f"{said}job-1: running\n── new output ──\n(none)"),
        (
            "wait_for",
            {"job_id": "job-1"},
            f"{said}job-1: exited with code {code}\n── new output ──\njob-1: exited with code 7",
        ),
    ]
    for at, (name, arguments, output) in enumerate(calls):
        if at == 3:
            assert work.left() == [("unsettled", "./build.sh", RUNS)]
        work.took(name, output, **arguments)
    assert work.left() == ([("check", "./build.sh", FAILED)] if code else [])


# ── In a chat ────────────────────────────────────────────────────────────

posix = pytest.mark.skipif(sys.platform == "win32", reason="POSIX command lines")
DONE = listed(("Fix the cart", "done"), goal=GOAL)


def _slow(project: Path, code: int = 0) -> Script:
    """A build that goes on until there is a file ``go``."""
    (project / "build.sh").write_text(
        f"until [ -e go ]; do sleep 0.02; done\necho built\nexit {code}\n", encoding="utf-8"
    )
    return call("shell", command="sh build.sh", background=True)


def _begun(project: Path, code: int = 0) -> list[Script]:
    first = listed(("Fix the cart", "in_progress"), goal=GOAL)
    return [first, _slow(project, code), write()]


GO, WAIT = shell("touch go"), call("wait_for", job_id="job-1", why="The build has to finish.")
#: Its end comes while the agent waits for something else.
ELSEWHERE = call("wait_for", file="built.txt")


def _ending(*more: Script) -> list[Script]:
    return [*more, shell(TEST), DONE, say("I ran it."), shell(TEST), say("Goal: met")]


@posix
@pytest.mark.parametrize("reads", [True, False], ids=["read", "told"])
async def test_a_job_with_a_build_beside_it_ends_done(
    chat: Chat, project: Path, reads: bool
) -> None:
    if reads:
        script = [*_begun(project), GO, WAIT]
    else:
        script = [*_begun(project), shell("touch go; sleep 0.5"), call("fs_list", path=".")]
    ended = await chat.send("Fix the cart.", *_ending(*script))
    assert (card_line_of(ended), ended.needs) == ("Done", [])


@posix
@pytest.mark.parametrize("reads", [True, False], ids=["read", "told"])
async def test_a_build_that_failed_beside_it_is_named(
    chat: Chat, project: Path, reads: bool
) -> None:
    look = [GO, WAIT] if reads else [shell("touch go; sleep 0.5"), call("fs_list", path=".")]
    ended = await chat.send("Fix the cart.", *_ending(*_begun(project, 1), *look))
    assert [(n.kind, n.text, n.reason) for n in ended.needs] == [
        ("unsettled", "sh build.sh", FAILED)
    ]


@posix
async def test_one_that_ends_after_the_turn_is_settled_in_the_next(
    chat: Chat, project: Path
) -> None:
    """Whether the next turn waits for it, or it had ended before."""
    ended = await chat.send("Fix the cart.", *_ending(*_begun(project)))
    assert named(ended) == [("unsettled", "sh build.sh")]
    ended = await chat.send("continue", write("y"), GO, WAIT, shell(TEST), say("Goal: met"))
    assert (named(ended), ended.before) == ([], [])


@posix
@pytest.mark.parametrize("code", [0, 1])
@pytest.mark.parametrize("looked", [True, False], ids=["looked", "not-looked"])
async def test_one_that_ends_between_two_turns_is_settled(
    chat: Chat, project: Path, monkeypatch: pytest.MonkeyPatch, looked: bool, code: int
) -> None:
    look = [call("shell_job_output", job_id="job-1")] if looked else []
    ended = await chat.send("Fix the cart.", *_ending(*_begun(project, code), *look))
    assert named(ended) == [("unsettled", "sh build.sh")]
    # The person is quicker than the end of the job, which would start a turn too.
    monkeypatch.setattr("tstd.turn_wait._may_wake", lambda session: False)
    (project / "go").touch()
    job = chat.session.shell_jobs.get("job-1")
    assert job is not None
    await job.over.wait()
    ended = await chat.send("continue", write("y"), shell(LINT), say("Goal: met"))
    assert [(n.kind, n.reason) for n in ended.needs] == ([("unsettled", FAILED)] if code else [])


# ── What is told of the chat ─────────────────────────────────────────────


async def _build_beside(log: Log, helper: str, code: int) -> None:
    """``npm run build`` as job-1, a page, and its end as a wait for it and a file tells it."""
    began = "started background job job-1 (pid 7)."
    await log.call("shell", {"command": BUILD, "background": True}, began, helper)
    await log.write("a.js", helper)
    end = f"{NOT_THERE}job-1: exited with code {code}\n── new output ──\nthe bundle"
    await log.call("wait_for", {"job_id": "job-1", "file": "inbox/sales.csv"}, end, helper)


async def test_the_judge_and_a_summary_read_how_it_ended(tmp_path: Path) -> None:
    log = Log(tmp_path)
    await _build_beside(log, "", 1)
    assert log.seen.startswith(f"- `{BUILD}`: failed (exit code 1)\n  Files changed since: a.js\n")
    assert "  | the bundle" in log.seen
    assert f"- `{BUILD}`: {FAILED}" in failed_commands_text(log.session)


async def test_a_helpers_job_is_not_the_chats_job_of_that_name(tmp_path: Path) -> None:
    """Each has its own jobs, and both begin with job-1."""
    log = Log(tmp_path)

    async def kill() -> None:
        return None

    jobs = log.session.shell_jobs
    own = jobs.new_job(TEST, kill)
    await jobs.add(own)
    began = f"started background job {own.job_id} (pid 7)."
    await log.call("shell", {"command": TEST, "background": True}, began)
    call_id = await log.call("delegate", {"task": "build it"}, "")
    await log.session.event_log.add(
        WorkerRunStarted(session_id=log.session.id, worker_id="r1", parent_call_id=call_id, seq=1)
    )
    await _build_beside(log, "r1", 1)
    await log.result(call_id, "It does not build.")
    await jobs.finished(own, 0)
    assert f"- `{TEST}`: passed\n" in log.seen
    assert f"- `{BUILD}`: failed (exit code 1)\n" in log.seen
    failed = failed_commands_text(log.session)
    assert f"- `{BUILD}`: {FAILED}" in failed
    assert TEST not in failed
