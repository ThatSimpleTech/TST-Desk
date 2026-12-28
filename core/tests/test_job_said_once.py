"""A scheduled job that reports to a channel says its ending there once (TD-5579)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.test_dispatch import make_config
from tstd.config import ModelConfig
from tstd.daemon import Daemon
from tstd.mock import MockProvider, Script
from tstd.scheduler.models import DeliverTo, Job
from tstd.scheduler.store import save_job
from tstd.session import Session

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


async def _daemon(tmp_path: Path, script: Script, deliver_to: DeliverTo) -> Daemon:
    data, workspace = tmp_path / "data", tmp_path / "ws"
    data.mkdir()
    workspace.mkdir()
    daemon = Daemon(data_dir=data, provider=MockProvider(default=script))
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


async def test_a_job_that_reports_in_the_window_alerts_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    posts = Posts(monkeypatch)
    daemon = await _daemon(tmp_path, REPORT, "window")
    await daemon.run_due_jobs(_NOW)
    await _posted(daemon)
    assert posts.on("slack") == ["Turn complete: The agent finished a turn"]
    await daemon._shutdown()
