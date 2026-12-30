"""The agent waits for a file (TD-5602): ``wait_for`` with ``file``.

It ends when the file is there and two looks in a row found it as it was, or, when it was
there already, once it has changed. With a job or a time the first of them ends it. It asks
for no model call, looks once in two seconds, and goes on after a restart. What the agent
may not read is refused as ``fs_read`` refuses it.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest

from tests.machine_helpers import loopback_serve
from tests.test_goes_on import _asked, _chat, _crash, _of, _place, _results, quiet
from tests.test_goes_on import _daemon as _any_daemon
from tests.test_server_wait import _call, _ended, _say, _until
from tests.test_turn_wait import _UNTIL_GO, _waiting, _waits
from tstd import file_wait
from tstd.autonomy import AmbiguousClassifier, Boundary, DecisionClassifier
from tstd.mock import Script
from tstd.policy import PolicyConfig, PolicyEffect, PolicyRule
from tstd.protocol import ApprovalRequest, AssistantModel
from tstd.provider import ChatMessage
from tstd.session import Session
from tstd.shell_jobs import ShellJob
from tstd.tools import create_registry, register_builtin_handlers
from tstd.tools.boundary import PathGuard
from tstd.tools.dispatch import ToolDispatcher
from tstd.tools.wait_for import wait_for

FILE = "inbox/sales.csv"
_POSIX = pytest.mark.skipif(sys.platform == "win32", reason="POSIX commands")


@pytest.fixture(autouse=True)
def _quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("tstd.ws.serve", loopback_serve())
    monkeypatch.setattr(file_wait, "LOOK_SECS", 0.1)


@pytest.fixture
def work(tmp_path: Path) -> Path:
    folder = tmp_path / "ws"
    (folder / "inbox").mkdir(parents=True)
    return folder


def _daemon(data: Path, model: Any, *, ask: bool = False) -> Any:
    config = quiet()
    config.tier("worker").slug = "test-brain"
    return _any_daemon(data, model, config=config, ask=ask)


def _wait(**more: Any) -> list[Any]:
    return [_call("wait_for", **{"file": FILE, **more}), _say("I have read it.")]


async def _some_looks() -> None:
    await asyncio.sleep(0.8)


def _woken(session: Session) -> str | None:
    return _waits(session)[-1].woken_by


# ── what ends it ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("file", [FILE, "inbox/2027/january/sales.csv"])
async def test_a_file_that_comes_ends_it(tmp_path: Path, work: Path, file: str) -> None:
    """Also in a folder that is not there yet. Nobody is asked, and no reason is needed."""
    async with _daemon(tmp_path / "d", _wait(file=file), ask=True) as (daemon, _):
        chat = await _asked(daemon, work, "Add them up when they are there.")
        await _waiting(chat)
        shown = _waits(chat)[0].waiting
        assert shown is not None and (shown.file, shown.why) == (file, "")
        assert shown.job_id is None and shown.until is None
        await _some_looks()
        assert chat.at_work and len(_of(chat, AssistantModel)) == 1
        assert not chat.in_a_step, "an update may restart the engine meanwhile"
        (work / file).parent.mkdir(parents=True, exist_ok=True)
        (work / file).write_text("a,1\n")
        assert not (await _ended(chat, 1)).failed
        assert _results(chat) == [(f"{file} is there now.", None)] and _woken(chat) == "file"


async def test_a_file_that_is_still_written_is_waited_for(tmp_path: Path, work: Path) -> None:
    async with _daemon(tmp_path / "d", _wait()) as (daemon, _):
        chat = await _asked(daemon, work, "Add them up when they are there.")
        await _waiting(chat)
        for number in range(20):
            with (work / FILE).open("a") as slowly:
                slowly.write(f"row {number}\n")
            await asyncio.sleep(0.05)
            assert _waits(chat)[-1].waiting is not None, f"it ended at row {number}"
        await _ended(chat, 1)
        assert _woken(chat) == "file"


async def test_a_file_that_is_there_is_waited_for_until_it_changes(
    tmp_path: Path, work: Path
) -> None:
    """Here by another one that takes its name, as long and as old as the first."""
    (work / FILE).write_text("a,1\n")
    async with _daemon(tmp_path / "d", _wait()) as (daemon, _):
        chat = await _asked(daemon, work, "Add them up again when they change.")
        await _waiting(chat)
        await _some_looks()
        assert _waits(chat)[-1].waiting is not None
        old, new = (work / FILE).stat(), work / "inbox/.part"
        new.write_text("a,2\n")
        os.utime(new, ns=(old.st_atime_ns, old.st_mtime_ns))
        os.replace(new, work / FILE)
        await _ended(chat, 1)
        assert _results(chat) == [(f"{FILE} has changed.", None)] and _woken(chat) == "file"


@_POSIX
async def test_a_link_that_leads_to_another_file_has_changed(tmp_path: Path, work: Path) -> None:
    for name in ("one", "two"):
        (work / name).write_text(name)
    (work / FILE).symlink_to(work / "one")
    async with _daemon(tmp_path / "d", _wait()) as (daemon, _):
        chat = await _asked(daemon, work, "Look at the newest when there is a newer one.")
        await _waiting(chat)
        (work / "next").symlink_to(work / "two")
        os.replace(work / "next", work / FILE)
        await _ended(chat, 1)
        assert _results(chat)[0][0] == f"{FILE} has changed."


async def test_a_file_that_goes_is_waited_for_until_it_is_back(tmp_path: Path, work: Path) -> None:
    (work / FILE).write_text("a,1\n")
    async with _daemon(tmp_path / "d", _wait()) as (daemon, _):
        chat = await _asked(daemon, work, "Add them up again when they change.")
        await _waiting(chat)
        (work / FILE).unlink()
        await _some_looks()
        assert _waits(chat)[-1].waiting is not None
        (work / FILE).write_text("a,1\nb,2\n")
        await _ended(chat, 1)
        assert _results(chat)[0][0] == f"{FILE} has changed."


async def test_a_file_that_came_while_the_model_answered_is_news(
    tmp_path: Path, work: Path
) -> None:
    """The agent looked, it was not there, and it came before the wait began."""

    def model(messages: list[ChatMessage]) -> Any:
        if messages[-1].role == "tool":
            return _say("I have read it.")
        (work / FILE).write_text("a,1\n")
        return _wait()[0]

    async with _daemon(tmp_path / "d", model) as (daemon, _):
        chat = await _asked(daemon, work, "Add them up when they are there.")
        await _ended(chat, 1)
        assert _results(chat) == [(f"{FILE} is there now.", None)]


@pytest.mark.parametrize(("behind", "news"), [(0.001, True), (1.0, False)])
def test_the_clock_of_the_files_goes_in_ticks(work: Path, behind: float, news: bool) -> None:
    """A file that came right after the model was asked may look a moment older than that: 16 of
    5,000 did here. What is a second older was there before."""
    (work / FILE).write_text("a,1\n")
    there = (work / FILE).stat()
    asked = max(there.st_mtime, there.st_ctime) + behind
    wait = file_wait.begin(str(work / FILE), str(work), None, asked)
    assert (wait.first is None) is news


@_POSIX
@pytest.mark.parametrize("first", ["file", "job"])
async def test_the_first_of_a_command_and_a_file_ends_it(
    tmp_path: Path, work: Path, first: str
) -> None:
    script = [_call("shell", command=_UNTIL_GO, background=True), *_wait(job_id="job-1")]
    async with _daemon(tmp_path / "d", script) as (daemon, _):
        chat = await _asked(daemon, work, "Go on with whichever is first.")
        await _waiting(chat)
        shown = _waits(chat)[-1].waiting
        assert shown is not None and (shown.job_id, shown.file) == ("job-1", FILE)
        (work / (FILE if first == "file" else "go")).touch()
        await _ended(chat, 1)
        said = _results(chat)[-1][0]
        assert _woken(chat) == first
        if first == "file":
            assert said.startswith(f"{FILE} is there now.\njob-1: running\n")
        else:
            assert said.startswith(f"{FILE} is not there yet.\njob-1: exited with code 3\n")
            assert "built" in said


@pytest.mark.parametrize(
    ("before", "after", "stands"),
    [
        (None, None, "is not there yet."),
        ("a,1\n", "a,1\n", "has not changed."),
        ("a,1\n", None, "is gone."),
    ],
)
async def test_a_time_ends_it_and_the_answer_says_how_the_file_stands(
    tmp_path: Path, work: Path, before: str | None, after: str | None, stands: str
) -> None:
    if before:
        (work / FILE).write_text(before)
    async with _daemon(tmp_path / "d", _wait(minutes=0.02)) as (daemon, _):
        chat = await _asked(daemon, work, "Wait a second for them.")
        await _waiting(chat)
        if before and not after:
            (work / FILE).unlink()
        await _ended(chat, 1)
        said = _results(chat)[0][0]
        assert _woken(chat) == "time" and said.startswith("The time is up: it is 20")
        assert said.endswith(f"\n{FILE} {stands}")


async def test_stop_ends_it_and_nobody_looks_any_more(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    looks = _count(monkeypatch)
    async with _daemon(tmp_path / "d", _wait()) as (daemon, _):
        chat = await _asked(daemon, work, "Add them up when they are there.")
        await _waiting(chat)
        await _until(lambda: len(looks) > 2)
        await chat.stop_turn()
        assert (await _ended(chat, 1)).error_code == "stopped" and _woken(chat) == "stop"
        seen = len(looks)
        (work / FILE).write_text("a,1\n")
        await _some_looks()
        assert len(looks) == seen


def _count(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """When each look at the disk was."""
    looks: list[float] = []
    real = file_wait.look

    def look(path: str) -> Any:
        looks.append(time.monotonic())
        return real(path)

    monkeypatch.setattr(file_wait, "look", look)
    return looks


async def test_it_looks_once_in_two_seconds(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.undo()
    monkeypatch.setattr("tstd.ws.serve", loopback_serve())
    looks = _count(monkeypatch)
    async with _daemon(tmp_path / "d", _wait()) as (daemon, _):
        chat = await _asked(daemon, work, "Add them up when they are there.")
        await _waiting(chat)
        (work / FILE).write_text("a,1\n")
        await _ended(chat, 1)
    assert len(looks) == 4, "one before, then it is there, and twice as it was"
    assert all(later - earlier > 1.9 for earlier, later in pairwise(looks))


# ── a restart in between ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("before", "off", "said"),
    [(None, "a,1\n", "is there now."), ("a,1\n", "a,1\nb,2\n", "has changed.")],
)
async def test_what_happened_while_the_engine_was_off_counts(
    tmp_path: Path, work: Path, before: str | None, off: str, said: str
) -> None:
    if before:
        (work / FILE).write_text(before)
    async with _daemon(tmp_path / "d", _wait()[:1]) as (daemon, _):
        first = await _asked(daemon, work, "Add them up when they are new.")
        await _waiting(first)
    kept = _place(tmp_path / "d", first.id)
    assert kept is not None and kept["wait_for"]["file"].endswith("sales.csv")
    (work / FILE).write_text(off)
    async with _daemon(tmp_path / "d", [_say("I have read it.")]) as (daemon, _):
        chat = _chat(daemon, first.id)
        assert not (await _ended(chat, 1)).failed
        assert _results(chat) == [(f"{FILE} {said}", None)] and _woken(chat) == "file"


async def test_after_a_crash_an_old_file_is_still_waited_for(tmp_path: Path, work: Path) -> None:
    (work / FILE).write_text("a,1\n")
    async with _daemon(tmp_path / "d", _wait()[:1]) as (daemon, _):
        first = await _asked(daemon, work, "Add them up again when they change.")
        await _waiting(first)
        copy = _crash(tmp_path / "d", tmp_path / "copy")
    async with _daemon(copy, [_say("I have read it.")]) as (daemon, _):
        chat = _chat(daemon, first.id)
        await _waiting(chat)
        await _some_looks()
        assert _waits(chat)[-1].waiting is not None
        (work / FILE).write_text("a,1\nb,2\n")
        await _ended(chat, 1)
        assert _results(chat)[0][0] == f"{FILE} has changed."


# ── what the agent may read ──────────────────────────────────────────────


async def test_a_file_outside_the_project_asks_once_as_a_read_does(
    tmp_path: Path, work: Path
) -> None:
    """Also when a restart comes in between: the yes was for this wait."""
    outside = tmp_path / "elsewhere/sales.csv"
    read = _call("fs_read", path=str(outside))
    async with _daemon(tmp_path / "d", [read, *_wait(file=str(outside))[:1]], ask=True) as (d, _):
        first = await _asked(d, work, "Wait for the one over there.")
        await _until(lambda: first.state == "awaiting_approval")
        assert first.resolve_approval(_of(first, ApprovalRequest)[-1].tool_call_id, approved=False)
        await _until(lambda: len(_of(first, ApprovalRequest)) == 2)
        as_read, card = _of(first, ApprovalRequest)
        assert (card.summary, card.reason) == (as_read.summary, as_read.reason)
        assert card.tool_name == "wait_for" and not _waits(first)
        assert first.resolve_approval(card.tool_call_id, approved=True)
        await _waiting(first)
        shown = _waits(first)[-1].waiting
        assert shown is not None and shown.file == outside.as_posix()
    async with _daemon(tmp_path / "d", [_say("I have read it.")], ask=True) as (daemon, _):
        chat = _chat(daemon, first.id)
        await _waiting(chat)
        outside.parent.mkdir()
        outside.write_text("a,1\n")
        assert not (await _ended(chat, 1)).failed
        assert _results(chat)[-1][0] == f"{outside.as_posix()} is there now."
        assert len({card.tool_call_id for card in _of(chat, ApprovalRequest)}) == 2


def _rule(tool: str, args: str, effect: PolicyEffect) -> PolicyRule:
    return PolicyRule(tool=tool, args=args, effect=effect)


async def _no_worker(prompt: str) -> str:
    raise AssertionError(f"a model was asked about a wait: {prompt}")


def _dispatcher(work: Path, *rules: PolicyRule) -> ToolDispatcher:
    boundary = Boundary(workspace_root=work)
    registry = create_registry()
    dispatcher = ToolDispatcher(
        registry,
        classifier=AmbiguousClassifier(static=DecisionClassifier(boundary), call_worker=_no_worker),
        path_guard=PathGuard(boundary),
        policy=PolicyConfig(rules=list(rules)),
        workspace=work,
    )
    register_builtin_handlers(dispatcher)
    return dispatcher


@pytest.mark.parametrize(
    ("path", "rule", "code"),
    [
        ("../other/sales.csv", None, "boundary_refusal"),
        ("\\\\server\\share\\sales.csv", None, "boundary_refusal"),
        ("inbox/leads_out/sales.csv", None, "boundary_refusal"),
        ("inbox/.env", _rule("fs_read", "*.env*", "never"), "policy_denied"),
        ("inbox/.env", _rule("fs_*", "*", "never"), "policy_denied"),
    ],
)
@_POSIX
async def test_what_the_agent_may_not_read_is_refused_in_the_same_words(
    work: Path, path: str, rule: PolicyRule | None, code: str
) -> None:
    calls = _dispatcher(work, *([rule] if rule else []))
    (work / "inbox/leads_out").symlink_to(work.parent)
    chat = Session(str(work))
    read = await calls.dispatch("c1", "fs_read", {"path": path}, chat)
    waited = await calls.dispatch("c2", "wait_for", {"file": path, "minutes": 1}, chat)
    assert (read.error_code, waited.error_code) == (code, code)
    assert waited.output == read.output and not _waits(chat)


async def test_a_rule_over_waiting_holds_for_a_file_too_and_one_over_reads_for_a_file_only(
    work: Path,
) -> None:
    chat = Session(str(work))
    no_waits = _dispatcher(work, _rule("wait_for", "*", "never"))
    refused = await no_waits.dispatch("c1", "wait_for", {"file": FILE}, chat)
    assert refused.error_code == "policy_denied" and "`wait_for: *`" in refused.output
    no_reads = _dispatcher(work, _rule("fs_read", "*", "never"))
    waited = await no_reads.dispatch("c2", "wait_for", {"minutes": 0.001}, chat)
    assert waited.status == "success" and _woken(chat) == "time"


async def test_job_writing_file_and_exiting_before_poll_reports_file_there(
    work: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """W3B-2: waking on job exit refreshes stat before FileWait.said()."""
    monkeypatch.setattr(file_wait, "LOOK_SECS", 2.0)
    target = work / "report.txt"
    chat = Session(str(work))
    chat.model_asked_at = time.time() - 1.0
    job = ShellJob(job_id="job-1", command="make report", kill=None)  # type: ignore[arg-type]
    chat.shell_jobs._jobs["job-1"] = job

    async def finish_fast() -> None:
        await asyncio.sleep(0.1)
        target.write_text("complete report\n", encoding="utf-8")
        job.status = "exited"
        job.exit_code = 0
        job.over.set()

    bg = asyncio.create_task(finish_fast())
    result = await wait_for(
        session=chat,
        tool_call_id="tc-wait",
        why="build report",
        job_id="job-1",
        file=str(target),
    )
    await bg
    assert result.startswith("report.txt is there now, but may not be complete yet.\n")
    assert "is not there yet." not in result

    # Same when an existing file changes just before the job exits.
    job2 = ShellJob(job_id="job-2", command="update report", kill=None)  # type: ignore[arg-type]
    chat.shell_jobs._jobs["job-2"] = job2
    chat.model_asked_at = time.time() + 1.0

    async def update_fast() -> None:
        await asyncio.sleep(0.1)
        target.write_text("complete report v2\n", encoding="utf-8")
        job2.status = "exited"
        job2.exit_code = 0
        job2.over.set()

    bg2 = asyncio.create_task(update_fast())
    result2 = await wait_for(
        session=chat,
        tool_call_id="tc-wait-2",
        why="update report",
        job_id="job-2",
        file=str(target),
    )
    await bg2
    assert result2.startswith("report.txt has changed, but may not be complete yet.\n")
    assert "has not changed." not in result2


async def test_cut_batch_restores_model_asked_at_for_file_wait(tmp_path: Path, work: Path) -> None:
    """W3B-3: a cut tool batch before wait_for persists wait_for restores model_asked_at from
    turn.json so a file that arrived after the model was asked is recognized immediately,
    while a pre-existing file is still waited on for a change."""
    outside = tmp_path / "elsewhere/seed.txt"
    outside.parent.mkdir()
    outside.write_text("seed\n", encoding="utf-8")

    old_file = work / "inbox/old.csv"
    old_file.write_text("old\n", encoding="utf-8")
    old_ts = time.time() - 10.0
    os.utime(old_file, (old_ts, old_ts))

    batch = Script(
        kind="tool_call",
        tool_batch=(
            ("fs_read", json.dumps({"path": str(outside)})),
            ("wait_for", json.dumps({"file": FILE})),
        ),
    )
    async with _daemon(tmp_path / "d", [batch], ask=True) as (daemon, _):
        first = await _asked(daemon, work, "Read seed then wait for sales.csv.")
        await _until(lambda: first.state == "awaiting_approval")
        kept = _place(tmp_path / "d", first.id)
        assert kept is not None and kept["step"]["at"] == "batch" and kept["wait_for"] is None
        assert isinstance(kept["spent"].get("asked"), float)
        copy = _crash(tmp_path / "d", tmp_path / "copy")

    # Target file lands after the model was asked and before restart.
    (work / FILE).write_text("a,1\n", encoding="utf-8")

    async with _daemon(copy, [_say("Got sales.csv.")], ask=True) as (daemon, _):
        chat = _chat(daemon, first.id)
        await _until(lambda: chat.state == "awaiting_approval")
        assert chat.resolve_approval(_of(chat, ApprovalRequest)[-1].tool_call_id, approved=True)
        assert not (await _ended(chat, 1)).failed
        assert _results(chat)[-1] == (f"{FILE} is there now.", None)
        assert _woken(chat) == "file"

    # Contrast: a file created BEFORE the model was asked is still waited on until it changes.
    batch_old = Script(
        kind="tool_call",
        tool_batch=(
            ("fs_read", json.dumps({"path": str(outside)})),
            ("wait_for", json.dumps({"file": "inbox/old.csv"})),
        ),
    )
    async with _daemon(tmp_path / "d2", [batch_old], ask=True) as (daemon, _):
        first2 = await _asked(daemon, work, "Read seed then wait for old.csv to change.")
        await _until(lambda: first2.state == "awaiting_approval")
        copy2 = _crash(tmp_path / "d2", tmp_path / "copy2")

    async with _daemon(copy2, [_say("Got updated old.csv.")], ask=True) as (daemon, _):
        chat2 = _chat(daemon, first2.id)
        await _until(lambda: chat2.state == "awaiting_approval")
        assert chat2.resolve_approval(_of(chat2, ApprovalRequest)[-1].tool_call_id, approved=True)
        await _waiting(chat2)
        await _some_looks()
        assert _waits(chat2)[-1].waiting is not None
        old_file.write_text("updated\n", encoding="utf-8")
        assert not (await _ended(chat2, 1)).failed
        assert _results(chat2)[-1] == ("inbox/old.csv has changed.", None)
