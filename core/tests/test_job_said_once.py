"""A scheduled job that reports to a channel says its ending there once (TD-5579)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.chat_turns import GOAL, listed, say, write
from tests.test_dispatch import make_config
from tests.test_last_round import STEP
from tstd.config import ModelConfig
from tstd.daemon import Daemon
from tstd.mock import MockProvider, Script
from tstd.protocol import DaemonEvent, TurnComplete
from tstd.scheduler.models import DeliverTo, Job
from tstd.scheduler.store import list_jobs, save_job
from tstd.session import Session
from tstd.session_persist import AppendResult

_NOW = datetime(2026, 8, 17, 12, 0, tzinfo=UTC)
REPORT = Script(kind="stream", content="The inbox is empty.\n\nNothing to do.")


class Posts:
    """What went to each channel, and which posts come back refused."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, refuse: str = "") -> None:
        self.sent: list[tuple[str, str]] = []
        for name in ("slack", "ntfy"):

            async def send(
                _config: ModelConfig, message: str, *, _name: str = name, **_more: object
            ) -> bool:
                if refuse and refuse in message:
                    return False
                self.sent.append((_name, message))
                return True

            monkeypatch.setattr(f"tstd.notify.{name}.send", send)

    def on(self, channel: str) -> list[str]:
        return [message for name, message in self.sent if name == channel]


async def _daemon(tmp_path: Path, script: Script, deliver_to: DeliverTo, *first: Script) -> Daemon:
    data, workspace = tmp_path / "data", tmp_path / "ws"
    data.mkdir()
    workspace.mkdir()
    daemon = Daemon(
        data_dir=data, provider=MockProvider(default=script, sequences={"test-brain": list(first)})
    )
    daemon.config = make_config()
    for name in ("slack", "ntfy"):
        channel = getattr(daemon.config.notify, name)
        channel.enabled, channel.host = True, "127.0.0.1"
    save_job(
        data,
        Job(
            id="inbox",
            cadence="every 5 minutes",
            workspace=str(workspace),
            instruction="summarize the inbox",
            deliver_to=deliver_to,
            next_run="2026-08-17T11:55:00Z",
        ),
    )
    return daemon


def _mailed(job: Job) -> Job:
    where = {"deliver_to": "email", "email_to": "a@example.com"}
    return Job.model_validate({**job.model_dump(), **where})


async def _posted(daemon: Daemon) -> None:
    pending = [task for task in daemon._tasks if (task.get_coro().__name__ == "_deliver")]
    await asyncio.gather(*pending)


async def _sessions(daemon: Daemon) -> list[Session]:
    return list(await daemon.session_registry.list_sessions())


@pytest.mark.parametrize(("own", "other"), [("slack", "ntfy"), ("ntfy", "slack")])
async def test_the_channel_with_the_report_gets_no_alert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, own: DeliverTo, other: str
) -> None:
    posts = Posts(monkeypatch)
    daemon = await _daemon(tmp_path, REPORT, own)
    await daemon.run_due_jobs(_NOW)
    await _posted(daemon)
    [said] = posts.on(own)
    assert said.startswith("The inbox is empty.")
    # A channel that gets no report still hears that the turn ended.
    assert posts.on(other) == ["Turn complete: The agent finished a turn"]

    # The next turn in that chat is a person's: it alerts as ever.
    [session] = await _sessions(daemon)
    await session.add_user_message("and the outbox?")
    for _ in range(500):
        if len(posts.on(own)) > 1:
            break
        await asyncio.sleep(0.01)
    assert posts.on(own)[1:] == ["Turn complete: The agent finished a turn"]
    await daemon._shutdown()


async def test_a_report_that_does_not_get_through_leaves_one_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    posts = Posts(monkeypatch, refuse="Nothing to do.")
    daemon = await _daemon(tmp_path, REPORT, "slack")
    await daemon.run_due_jobs(_NOW)
    await _posted(daemon)
    assert posts.on("slack") == ["The inbox is empty."]
    await daemon._shutdown()


@pytest.mark.parametrize("slow", [False, True], ids=["at-once", "slow-disk"])
async def test_a_job_that_needs_the_person_is_mailed_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, slow: bool
) -> None:
    """TD-5605: while the end was written to disk the job's run was over, so the alert took
    the chat for a person's and mailed the ending that the job's own report tells."""
    begun = listed((STEP, "in_progress"), goal=GOAL)
    done = listed((STEP, "done"), ("Publish it", "blocked", "No login"), goal=GOAL)
    turn = [begun, write("one"), done, say("Ok."), say("a"), say("b"), say("c")]
    daemon = await _daemon(tmp_path, say("d"), "window", *turn)
    daemon.config.notify.email.enabled = True
    one_model = daemon.config.presets["test"]
    one_model.worker = one_model.brain
    [job] = list_jobs(daemon.data_dir)
    save_job(daemon.data_dir, _mailed(job))
    alerts: list[str] = []
    reports: list[str] = []
    written = daemon._persist_event

    async def alert(_config: ModelConfig, message: str, **_more: object) -> None:
        alerts.append(message)

    async def report(_job: Job, text: str, _when: datetime) -> None:
        reports.append(text)

    async def persist(session_id: str, event: DaemonEvent) -> AppendResult:
        if slow and isinstance(event, TurnComplete):
            await asyncio.sleep(0.2)
        return await written(session_id, event)

    monkeypatch.setattr("tstd.alert_channels.send_email", alert)
    monkeypatch.setattr(daemon, "_send_job_email", report)
    monkeypatch.setattr(daemon, "_persist_event", persist)
    await daemon.run_due_jobs(_NOW)
    await asyncio.sleep(0.4)
    assert (alerts, len(reports)) == ([], 1)
    assert reports[0].startswith("Not finished\nOne part could not be done here.\n")
    await daemon._shutdown()


async def test_a_job_that_reports_in_the_window_alerts_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    posts = Posts(monkeypatch)
    daemon = await _daemon(tmp_path, REPORT, "window")
    await daemon.run_due_jobs(_NOW)
    await _posted(daemon)
    assert posts.on("slack") == ["Turn complete: The agent finished a turn"]
    await daemon._shutdown()
