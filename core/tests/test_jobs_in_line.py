"""Due jobs work one at a time, and one that waits for its model server holds up nobody."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tests.test_dispatch import make_config
from tests.test_scheduler_limit import _NOW, _base_job
from tests.test_server_wait import DOWN, _call, _say, _short, _until
from tstd.config import ModelConfig
from tstd.daemon import Daemon
from tstd.mock import MockProvider, Script
from tstd.provider import ChatCompletionRequest, ProviderError, StreamChunk, content_as_text
from tstd.scheduler.history import list_runs
from tstd.scheduler.models import Job
from tstd.scheduler.store import get_job, save_job

__all__ = ["_short"]
pytestmark = pytest.mark.server_wait


class _Servers(MockProvider):
    """Model servers that are down or up. Keeps what each job asked, and when."""

    def __init__(self, *down: str, seconds: float = 0.05) -> None:
        super().__init__(default=_say("Report."))
        self.down = set(down)
        self.seconds = seconds
        self.replies: dict[str, list[Script]] = {}
        #: (job, began, ended) of every answer a job got.
        self.work: list[tuple[str, float, float]] = []
        self.refused: list[tuple[str, float]] = []

    async def chat_completion_stream(
        self, request: ChatCompletionRequest
    ) -> AsyncIterator[StreamChunk | ProviderError]:
        said = " ".join(content_as_text(m.content) or "" for m in request.messages)
        job = next((w for w in said.split() if w.startswith("job-")), "")
        began = time.monotonic()
        if request.model in self.down:
            self.refused.append((job, began))
            yield self._render_error(DOWN)
            return
        replies = self.replies.get(job)
        script = replies.pop(0) if replies else self._default
        await asyncio.sleep(self.seconds)
        async for chunk in self._render_stream(script, request.model):
            yield chunk
        self.work.append((job, began, time.monotonic()))

    def order(self) -> list[str]:
        """The jobs, as they were answered, each stretch of work once."""
        jobs = [job for job, _, _ in self.work]
        return [job for i, job in enumerate(jobs) if i == 0 or jobs[i - 1] != job]

    def together(self) -> bool:
        """Whether two jobs were ever at work at the same time."""
        spans = sorted((began, ended, job) for job, began, ended in self.work)
        return any(
            a[2] != b[2] and b[0] < a[1] for i, a in enumerate(spans) for b in spans[i + 1 :]
        )


def _config() -> ModelConfig:
    """``test`` works with test-brain, ``other`` with other-brain at another address."""
    config = make_config()
    other = config.presets["test"].model_copy(deep=True)
    for tier in (other.brain, other.worker, other.validator):
        tier.slug, tier.base_url = "other-brain", "http://other.local/v1"
    config.presets["other"] = other
    return config


def _save(
    tmp_path: Path,
    name: str,
    preset: str,
    due: datetime | None = None,
    max_run: int | None = None,
) -> Path:
    data, workspace = tmp_path / "data", tmp_path / name
    data.mkdir(exist_ok=True)
    workspace.mkdir()
    over = {"next_run": due.isoformat()} if due is not None else {}
    save_job(
        data,
        _base_job(
            id=name,
            workspace=str(workspace),
            instruction=f"Do job-{name} now",
            max_run=max_run,
            retries=0,
            preset=preset,
            **over,
        ),
    )
    return data


def _job(data: Path, name: str) -> Job:
    job = get_job(data, name)
    assert job is not None
    return job


@contextlib.asynccontextmanager
async def _engine(
    data: Path, servers: MockProvider, limit: float = 30.0, tick: float = 15.0
) -> AsyncIterator[Daemon]:
    daemon = Daemon(data_dir=data, provider=servers, scheduler_tick=tick)
    daemon.skip_all_approvals = True
    daemon.config = _config()
    daemon.config.scheduler.max_run_seconds = limit
    try:
        yield daemon
    finally:
        await daemon._shutdown()


async def _ok(data: Path, names: Sequence[str]) -> None:
    await _until(lambda: all(_job(data, name).last_status == "ok" for name in names))


async def test_the_next_jobs_run_while_one_waits_for_its_server(tmp_path: Path) -> None:
    data = _save(tmp_path, "a", "test")
    _save(tmp_path, "b", "other")
    _save(tmp_path, "c", "other")
    servers = _Servers("test-brain")
    async with _engine(data, servers) as daemon:
        due = asyncio.create_task(daemon.run_due_jobs(_NOW))
        await _ok(data, ["b", "c"])
        assert _job(data, "a").last_status is None and not due.done()
        servers.down.clear()
        assert sorted(await due) == ["a", "b", "c"]
    assert _job(data, "a").last_status == "ok"
    assert servers.order() == ["job-b", "job-c", "job-a"]


async def test_the_waiting_job_goes_on_only_when_no_other_works(tmp_path: Path) -> None:
    """Its server is back while another works, and it is next after that one."""
    data = _save(tmp_path, "a", "test")
    _save(tmp_path, "b", "other")
    _save(tmp_path, "c", "other")
    servers = _Servers("test-brain", seconds=0.3)
    async with _engine(data, servers) as daemon:
        servers.replies["job-b"] = [_call("fs_list", path=".")] * 2
        due = asyncio.create_task(daemon.run_due_jobs(_NOW))
        await _until(lambda: bool(servers.work))
        servers.down.clear()
        await due
    assert not servers.together()
    assert servers.order() == ["job-b", "job-a", "job-c"]
    assert [_job(data, name).last_status for name in "abc"] == ["ok"] * 3


async def test_a_job_goes_on_waiting_when_its_server_is_still_down(tmp_path: Path) -> None:
    """Its tries come between the others' work, never into it."""
    data = _save(tmp_path, "a", "test")
    _save(tmp_path, "b", "other")
    _save(tmp_path, "c", "other")
    servers = _Servers("test-brain", seconds=0.3)
    async with _engine(data, servers) as daemon:
        due = asyncio.create_task(daemon.run_due_jobs(_NOW))
        await _ok(data, ["b", "c"])
        servers.down.clear()
        await due
    tries = [at for job, at in servers.refused if job == "job-a"]
    assert len(tries) > 1
    assert not any(began < at < ended for at in tries for _, began, ended in servers.work)
    assert _job(data, "a").last_status == "ok"


async def test_its_own_limit_goes_on_while_it_waits(tmp_path: Path) -> None:
    """It ends at its limit while another works, and that one is not cut."""
    data = _save(tmp_path, "a", "test")
    _save(tmp_path, "b", "other", max_run=60)
    servers = _Servers("test-brain", seconds=0.5)
    async with _engine(data, servers, limit=1.0) as daemon:
        servers.replies["job-b"] = [_call("fs_list", path=".")] * 4
        due = asyncio.create_task(daemon.run_due_jobs(_NOW))
        await _until(lambda: bool(servers.work))
        servers.down.clear()  # back, but the other one works on
        await _until(lambda: _job(data, "a").last_status == "failed")
        assert not due.done()
        await due
    assert "waiting for it" in (_job(data, "a").last_summary or "")
    assert _job(data, "b").last_status == "ok"
    assert servers.order() == ["job-b"]


async def test_a_job_that_comes_due_meanwhile_runs_too(tmp_path: Path) -> None:
    """The clock goes on: a job due at a later tick does not wait for the first."""
    now = datetime.now(UTC)
    data = _save(tmp_path, "a", "test", now - timedelta(seconds=5))
    _save(tmp_path, "b", "other", now + timedelta(seconds=1))
    servers = _Servers("test-brain")
    async with _engine(data, servers, tick=0.05) as daemon:
        daemon._tasks.append(asyncio.create_task(daemon._scheduler_loop()))
        await _until(lambda: bool(servers.refused))
        await _ok(data, ["b"])
        assert _job(data, "a").last_status is None
        servers.down.clear()
        await _ok(data, ["a"])
        await asyncio.sleep(0.3)
    assert not servers.together()
    assert [len(list_runs(data, name)) for name in "ab"] == [1, 1]


async def test_a_job_two_ticks_have_on_their_list_runs_once(tmp_path: Path) -> None:
    data = _save(tmp_path, "a", "other")
    _save(tmp_path, "b", "other")
    async with _engine(data, _Servers()) as daemon:
        ran = await asyncio.gather(*(daemon.run_due_jobs(_NOW) for _ in range(2)))
    assert sorted(name for names in ran for name in names) == ["a", "b"]
    assert [len(list_runs(data, name)) for name in "ab"] == [1, 1]


async def test_a_job_paused_while_it_stands_in_line_does_not_run(tmp_path: Path) -> None:
    data = _save(tmp_path, "a", "other")
    _save(tmp_path, "b", "other")
    servers = _Servers(seconds=0.3)
    async with _engine(data, servers) as daemon:
        servers.replies["job-a"] = [_call("fs_list", path=".")]
        due = asyncio.create_task(daemon.run_due_jobs(_NOW))
        await _until(lambda: bool(servers.work))
        save_job(data, _job(data, "b").model_copy(update={"paused": True}))
        assert await due == ["a"]
    assert servers.order() == ["job-a"]
    assert not list_runs(data, "b")


async def test_the_window_hears_of_a_job_that_ended_while_another_waits(tmp_path: Path) -> None:
    data = _save(tmp_path, "a", "test")
    _save(tmp_path, "b", "other")
    servers = _Servers("test-brain")
    async with _engine(data, servers) as daemon:
        said: list[str | None] = []

        async def push() -> None:
            said.append(_job(data, "b").last_status)

        daemon._in_flight._on_change = push  # type: ignore[attr-defined]
        due = asyncio.create_task(daemon.run_due_jobs(_NOW))
        await _until(lambda: "ok" in said)
        assert not due.done() and "b" not in daemon._in_flight
        servers.down.clear()
        await due


async def test_a_job_whose_helper_waits_lets_the_next_one_run(tmp_path: Path) -> None:
    data = _save(tmp_path, "a", "test")
    _save(tmp_path, "b", "other")
    servers = _Servers()
    async with _engine(data, servers) as daemon:
        for tier in ("brain", "worker"):
            getattr(daemon.config.presets["test"], tier).slug = "test-brain"
        servers.replies["job-a"] = [_call("delegate", task="read for job-a")]
        due = asyncio.create_task(daemon.run_due_jobs(_NOW))
        await _until(lambda: bool(servers.work))
        servers.down.add("test-brain")
        await _ok(data, ["b"])
        assert not due.done()
        servers.down.clear()
        await due
    assert _job(data, "a").last_status == "ok"
    assert not servers.together()


async def test_a_job_with_a_helper_at_work_keeps_its_turn(tmp_path: Path) -> None:
    """One of two helpers waits. The job still works, so no other one starts."""
    data = _save(tmp_path, "a", "test")
    _save(tmp_path, "b", "other")

    class _OneFails(_Servers):
        async def chat_completion_stream(
            self, request: ChatCompletionRequest
        ) -> AsyncIterator[StreamChunk | ProviderError]:
            said = " ".join(content_as_text(m.content) or "" for m in request.messages[1:2])
            if "slowly" in said:
                self.seconds = 0.6
            if "fails" in said and self.failing:
                self.refused.append(("job-a", time.monotonic()))
                yield self._render_error(DOWN)
                return
            async for chunk in super().chat_completion_stream(request):
                yield chunk
            if "slowly" in said:
                self.failing, self.seconds = False, 0.05

        failing = True

    servers = _OneFails()
    tasks = [{"task": f"job-a {how}", "kind": "research"} for how in ("fails", "slowly")]
    async with _engine(data, servers) as daemon:
        daemon.config.presets["test"].worker.slug = "test-brain"
        servers.replies["job-a"] = [
            Script(
                kind="tool_call",
                tool_batch=[("delegate", json.dumps(task)) for task in tasks],
            )
        ]
        await daemon.run_due_jobs(_NOW)
    assert servers.refused
    assert not servers.together()
    assert servers.order()[:2] == ["job-a", "job-b"]
    assert [_job(data, name).last_status for name in "ab"] == ["ok"] * 2


async def test_stop_ends_a_waiting_job_while_another_works(tmp_path: Path) -> None:
    data = _save(tmp_path, "a", "test")
    _save(tmp_path, "b", "other")
    servers = _Servers("test-brain", seconds=0.5)
    async with _engine(data, servers) as daemon:
        servers.replies["job-b"] = [_call("fs_list", path=".")] * 2
        due = asyncio.create_task(daemon.run_due_jobs(_NOW))
        await _until(lambda: bool(servers.work))
        daemon._in_flight.stop("a")
        await _until(lambda: _job(data, "a").last_status == "failed")
        assert not due.done()
        await due
    assert _job(data, "b").last_status == "ok"
    assert servers.order() == ["job-b"]


async def test_the_engine_stops_while_a_job_waits(tmp_path: Path) -> None:
    """Its slot stays due, as for any run the engine's end cut."""
    data = _save(tmp_path, "a", "test")
    servers = _Servers("test-brain")
    async with _engine(data, servers, tick=0.05) as daemon:
        daemon._tasks.append(asyncio.create_task(daemon._scheduler_loop()))
        await _until(lambda: bool(servers.refused))
        started = time.monotonic()
    assert time.monotonic() - started < 8
    assert _job(data, "a").last_status is None
