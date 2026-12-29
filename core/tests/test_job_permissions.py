"""A scheduled job asks, or works freely, by the person's choice for it (TD-5586)."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.free_chats import Desk, cards, desk, lines, parked
from tests.machine_helpers import ask, eventually
from tests.test_mcp_peer import _drain, _fresh, _pair
from tests.test_peer_policy import MACHINE, PHONE_VIEWER, _code, _msg
from tstd.peer_policy import check
from tstd.scheduler.history import list_runs
from tstd.scheduler.models import Job
from tstd.scheduler.store import get_job, jobs_path, list_jobs, save_job
from tstd.session import Session

__all__ = ["lines"]

pytestmark = pytest.mark.usefixtures("lines")


def _due(folder: Path, name: str, **fields: Any) -> Job:
    return Job(
        id=name,
        workspace=str(folder),
        instruction=f"Please run touch {name}.txt",
        cadence="every 1 hour",
        next_run=(datetime.now(UTC) - timedelta(minutes=1)).isoformat(),
        deliver_to="window",
        **fields,
    )


def _frame(folder: Path, **fields: Any) -> dict[str, Any]:
    return {
        "type": "save_job",
        "workspace": str(folder),
        "instruction": "Check the build",
        "cadence": "every 2 hours",
        "deliver_to": "window",
        **fields,
    }


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    (tmp_path / "project").mkdir()
    return tmp_path / "project"


async def _run(d: Desk, job: Job) -> tuple[Session, asyncio.Task[Any]]:
    """Run *job* when it is due, and the chat it runs in."""
    save_job(d.daemon.data_dir, job)
    before = {s.id for s in d.daemon.session_registry.all_sessions()}
    running = asyncio.create_task(d.daemon.run_due_jobs())

    def new() -> list[Session]:
        return [s for s in d.daemon.session_registry.all_sessions() if s.id not in before]

    await eventually(lambda: bool(new()), within=20)
    return new()[0], running


# ── Runs ───────────────────────────────────────────────────────────────


async def test_one_job_asks_and_one_does_not(tmp_path: Path, folder: Path) -> None:
    async with desk(tmp_path / "data") as d:
        free, running = await _run(d, _due(folder, "free", permissions="free"))
        await asyncio.wait_for(running, 30)
        assert free.permissions == "free" and cards(free) == []
        assert (folder / "free.txt").exists()
        done = get_job(d.daemon.data_dir, "free")
        assert done is not None and done.last_status == "ok"

        asks, running = await _run(d, _due(folder, "asks"))
        await parked(asks)
        assert asks.permissions == "ask" and len(cards(asks)) == 1
        assert not (folder / "asks.txt").exists()
        await asks.cancel()
        await asyncio.wait_for(running, 30)


@pytest.mark.parametrize("chosen", ["ask", "free"])
async def test_a_job_the_agent_proposed_runs_as_the_person_chose(
    tmp_path: Path, folder: Path, chosen: str
) -> None:
    """The choice for the job is the person's, also for one that ignores the switch."""
    job = _due(folder, "proposed", origin="agent", allow_skip_all=False, permissions=chosen)
    async with desk(tmp_path / "data") as d:
        d.daemon.skip_all_approvals = True
        chat, running = await _run(d, job)
        if chosen == "ask":
            await parked(chat)
            await chat.cancel()
        await asyncio.wait_for(running, 30)
        assert (folder / "proposed.txt").exists() is (chosen == "free")


async def test_a_job_does_not_take_the_projects_last_choice(tmp_path: Path, folder: Path) -> None:
    """Nor does its own become the project's."""
    async with desk(tmp_path / "data") as d:
        await d.set(await d.chat(folder), "free")
        asks, running = await _run(d, _due(folder, "asks"))
        await parked(asks)
        await asks.cancel()
        await asyncio.wait_for(running, 30)
        await d.set(await d.chat(folder), "ask")
        await asyncio.wait_for((await _run(d, _due(folder, "free", permissions="free")))[1], 30)
        assert (await d.chat(folder)).permissions == "ask"


# ── The job as it is kept ──────────────────────────────────────────────


async def test_the_choice_is_saved_shown_and_kept_by_other_edits(
    tmp_path: Path, folder: Path
) -> None:
    async with desk(tmp_path / "data") as d:

        async def save(**fields: Any) -> str:
            listed = await ask(d.ws, {"type": "save_job", **fields}, "job_list")
            [shown] = listed["jobs"]
            [stored] = list_jobs(d.daemon.data_dir)
            assert shown["permissions"] == stored.permissions
            return str(stored.permissions)

        listed = await ask(d.ws, _frame(folder), "job_list")
        [job] = listed["jobs"]
        assert job["permissions"] == "ask", "not said is asked"
        assert await save(id=job["id"], permissions="free") == "free"
        assert await save(id=job["id"], paused=True) == "free"
        assert await save(id=job["id"], paused=False) == "free"
        assert await save(id=job["id"], instruction="Something else") == "free"
        assert await save(id=job["id"], permissions="ask") == "ask"

        new = await ask(d.ws, _frame(folder, permissions="free"), "job_list")
        assert [j["permissions"] for j in new["jobs"]].count("free") == 1


async def test_a_job_that_asks_at_the_end_ends_and_leaves_the_question(
    tmp_path: Path, folder: Path
) -> None:
    """It does not stand still on a card: the run is over, and says what it needs (TD-5593)."""
    async with desk(tmp_path / "data") as d:
        chat, running = await _run(d, _due(folder, "end", permissions="at_end"))
        await asyncio.wait_for(running, 30)
        assert cards(chat) == [] and not (folder / "end.txt").exists()
        job = get_job(d.daemon.data_dir, "end")
        assert job is not None and (job.last_status, job.parked_session_id) == ("ok", None)
        [run] = list_runs(d.daemon.data_dir, "end")
        assert (run.outcome, run.card) == ("needs_you", "needs_you")
        assert run.summary.startswith("May the agent run touch end.txt?")


async def test_a_grok_job_cannot_ask_at_the_end(tmp_path: Path, folder: Path) -> None:
    async with desk(tmp_path / "data") as d:
        told = await ask(d.ws, _frame(folder, permissions="at_end", engine="grok"), "job_list")
        assert (told["type"], told["code"]) == ("error", "job_invalid")
        assert list(told["fields"]) == ["permissions"] and "Grok" in told["message"]
        assert list_jobs(d.daemon.data_dir) == []


def test_a_word_of_a_newer_build_in_the_file_asks(tmp_path: Path, folder: Path) -> None:
    save_job(tmp_path, _due(folder, "newer", permissions="free"))
    path = jobs_path(tmp_path)
    path.write_text(path.read_text(encoding="utf-8").replace('"free"', '"when_i_nod"'), "utf-8")
    [job] = list_jobs(tmp_path)
    assert job.permissions == "ask"


# ── From a phone ───────────────────────────────────────────────────────


def test_a_free_job_from_a_phone_needs_both_rights() -> None:
    both = frozenset({"unattended_runs", "approval_switches"})
    for fields in (
        _frame(Path("/work/proj")),
        {"id": "job-1"},
        {"id": "job-1", "paused": True},
    ):
        msg = _msg("save_job", **{**fields, "permissions": "free"})
        needs = both if fields.get("paused") is not True else frozenset({"approval_switches"})
        assert check(msg, PHONE_VIEWER, bridged=False, grants=needs) is None, fields
        for right in needs:
            refused = check(msg, PHONE_VIEWER, bridged=False, grants=needs - {right})
            assert _code(refused) == "phone_permission_off", (fields, right)
        assert _code(check(msg, MACHINE, bridged=False, grants=both)) == "not_allowed"
    asks = _msg("save_job", **_frame(Path("/work/proj"), permissions="ask"))
    assert check(asks, PHONE_VIEWER, bridged=False, grants={"unattended_runs"}) is None


async def test_the_computer_is_told_that_a_phone_saved_a_free_job(
    tmp_path: Path, folder: Path
) -> None:
    async with desk(tmp_path / "data") as d:
        phone, _ = await _pair(d.daemon)
        frame = _frame(folder, permissions="free")
        grant = {"type": "set_phone_permission", "enabled": True}
        await ask(d.ws, {**grant, "capability": "unattended_runs"}, "setup_state")
        assert (await _fresh(phone, frame, "job_list"))["code"] == "phone_permission_off"
        assert list_jobs(d.daemon.data_dir) == []
        await ask(d.ws, {**grant, "capability": "approval_switches"}, "setup_state")
        await _drain(d.ws)
        assert (await _fresh(phone, frame, "job_list"))["type"] == "job_list"
        [job] = list_jobs(d.daemon.data_dir)
        told = [e for e in await _drain(d.ws) if e["type"] == "phone_change"]
        assert [e["summary"] for e in told] == [
            f"saved the scheduled job {job.id}, to work freely."
        ]
        await phone.close()


def test_the_agents_own_tool_has_no_such_field() -> None:
    from tstd.tools.registry import create_registry

    [tool] = [t for t in create_registry().list_tools() if t.name == "schedule_propose"]
    assert "permission" not in json.dumps(tool.parameters)
