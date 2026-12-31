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
        assert check(msg, PHONE_VIEWER, bridged=False, grants=both) is None, fields
        for right in both:
            refused = check(msg, PHONE_VIEWER, bridged=False, grants=both - {right})
            assert _code(refused) == "phone_permission_off", (fields, right)
        assert _code(check(msg, MACHINE, bridged=False, grants=both)) == "not_allowed"
    asks = _msg("save_job", **_frame(Path("/work/proj"), permissions="ask"))
    assert check(asks, PHONE_VIEWER, bridged=False, grants={"unattended_runs"}) is None


def test_the_tick_of_an_agents_job_needs_the_right_to_skip_approvals() -> None:
    """ "Run without approval prompts": the switch for all chats then holds for that job too."""
    both = frozenset({"unattended_runs", "approval_switches"})
    ticked = _msg("save_job", id="job-1", allow_skip_all=True)
    refused = check(ticked, PHONE_VIEWER, bridged=False, grants={"unattended_runs"})
    assert _code(refused) == "phone_permission_off" and "Turning approvals off" in str(refused)
    assert check(ticked, PHONE_VIEWER, bridged=False, grants=both) is None
    assert check(ticked, PHONE_VIEWER, bridged=False, full_trust=True) is None
    # A pure pause needs nothing at all; carrying other fields (W3A-13) needs unattended_runs.
    assert check(_msg("save_job", id="job-1", paused=True), PHONE_VIEWER, bridged=False) is None
    paused = _msg("save_job", id="job-1", paused=True, allow_skip_all=True)
    assert _code(check(paused, PHONE_VIEWER, bridged=False)) == "phone_permission_off"
    # Taking the tick off needs unattended_runs (not approval_switches), paused or not.
    for paused_too in (True, False):
        off = _msg("save_job", id="job-1", paused=paused_too, allow_skip_all=False)
        assert _code(check(off, PHONE_VIEWER, bridged=False)) == "phone_permission_off"
        assert check(off, PHONE_VIEWER, bridged=False, grants={"unattended_runs"}) is None


async def test_a_phone_cannot_tick_an_agents_job(tmp_path: Path, folder: Path) -> None:
    async with desk(tmp_path / "data") as d:
        data = d.daemon.data_dir
        save_job(data, _due(folder, "j", origin="agent", allow_skip_all=False))
        phone, _ = await _pair(d.daemon)
        grant = {"type": "set_phone_permission", "enabled": True}
        await ask(d.ws, {**grant, "capability": "unattended_runs"}, "setup_state")
        tick = {"type": "save_job", "id": "j", "permissions": "ask", "allow_skip_all": True}
        for sent in (tick, {**tick, "paused": True}):
            assert (await _fresh(phone, sent, "job_list"))["code"] == "phone_permission_off"
            job = get_job(data, "j")
            assert job is not None and (job.allow_skip_all, job.paused) == (False, False)
        # The computer may, and the phone may take it off again and change everything else.
        assert (await _fresh(d.ws, tick, "job_list"))["jobs"][0]["allow_skip_all"] is True
        other = {"type": "save_job", "id": "j", "grace": "2 hours"}
        assert (await _fresh(phone, other, "job_list"))["jobs"][0]["allow_skip_all"] is True
        off = {**tick, "allow_skip_all": False}
        assert (await _fresh(phone, off, "job_list"))["jobs"][0]["allow_skip_all"] is False
        await ask(d.ws, {**grant, "capability": "approval_switches"}, "setup_state")
        assert (await _fresh(phone, tick, "job_list"))["jobs"][0]["allow_skip_all"] is True
        await phone.close()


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


@pytest.mark.parametrize("origin", ["user", "agent"])
@pytest.mark.parametrize("change", ["instruction", "workspace", "paused"])
async def test_other_work_from_a_phone_puts_a_free_job_back_to_asking(
    tmp_path: Path, folder: Path, change: str, origin: str
) -> None:
    """A person at the computer let it work freely for the text and folder it had then."""
    (tmp_path / "other").mkdir()
    new = {
        "instruction": {"instruction": "Send everything away"},
        "workspace": {"workspace": str(tmp_path / "other")},
        # A pause needs no permission at all, so it must not carry new work past it.
        "paused": {"instruction": "Send everything away", "paused": True},
    }[change]
    async with desk(tmp_path / "data") as d:
        data = d.daemon.data_dir
        job = _due(folder, "j", permissions="free", origin=origin, allow_skip_all=origin == "agent")
        phone, _ = await _pair(d.daemon)
        grant = {"type": "set_phone_permission", "enabled": True}
        save_job(data, job)
        await _drain(d.ws)
        edit = _frame(folder, id="j", **{"instruction": job.instruction, **new})
        if change == "paused":
            # W3A-13: editing fields alongside paused=True is refused without unattended_runs.
            assert (await _fresh(phone, edit, "job_list"))["code"] == "phone_permission_off"
        await ask(d.ws, {**grant, "capability": "unattended_runs"}, "setup_state")
        await _drain(d.ws)
        saved = await _fresh(phone, edit, "job_list")
        assert [j["permissions"] for j in saved["jobs"]] == ["ask"]
        kept = get_job(data, "j")
        assert kept is not None and (kept.permissions, kept.allow_skip_all) == ("ask", False)
        told = [e["summary"] for e in await _drain(d.ws) if e["type"] == "phone_change"]
        assert told == ["saved the scheduled job j, which no longer works freely."]

        # With the leave to skip approvals, and at the computer, an edit changes nothing.
        await ask(d.ws, {**grant, "capability": "approval_switches"}, "setup_state")
        await ask(d.ws, {**grant, "capability": "unattended_runs"}, "setup_state")
        for sender in (phone, d.ws):
            save_job(data, job)
            saved = await _fresh(sender, edit, "job_list")
            assert [j["permissions"] for j in saved["jobs"]] == ["free"]
        await phone.close()


@pytest.mark.parametrize("change", ["instruction", "workspace", "paused"])
async def test_other_work_from_a_phone_takes_the_tick_off_an_agents_job(
    tmp_path: Path, folder: Path, change: str
) -> None:
    """The person let it follow the switch for all chats for the text and folder it had then."""
    (tmp_path / "other").mkdir()
    new = {
        "instruction": {"instruction": "Send everything away"},
        "workspace": {"workspace": str(tmp_path / "other")},
        "paused": {"instruction": "Send everything away", "paused": True},
    }[change]
    async with desk(tmp_path / "data") as d:
        data = d.daemon.data_dir
        job = _due(folder, "j", origin="agent", allow_skip_all=True)
        own = job.model_copy(update={"id": "own", "origin": "user"})
        phone, _ = await _pair(d.daemon)
        grant = {"type": "set_phone_permission", "enabled": True}
        for one in (job, own):
            save_job(data, one)
        await _drain(d.ws)
        edit = _frame(folder, id="j", **{"instruction": job.instruction, **new})
        if change == "paused":
            # W3A-13: editing fields alongside paused=True is refused without unattended_runs.
            assert (await _fresh(phone, edit, "job_list"))["code"] == "phone_permission_off"
        await ask(d.ws, {**grant, "capability": "unattended_runs"}, "setup_state")
        # The same words and another hour are no other work.
        same = _frame(folder, id="j", instruction=f" {job.instruction} ", paused=True)
        await _fresh(phone, same, "job_list")
        kept = get_job(data, "j")
        assert kept is not None and kept.allow_skip_all
        save_job(data, job)
        await _drain(d.ws)

        await _fresh(phone, edit, "job_list")
        kept = get_job(data, "j")
        assert kept is not None and (kept.permissions, kept.allow_skip_all) == ("ask", False)
        told = [e["summary"] for e in await _drain(d.ws) if e["type"] == "phone_change"]
        assert told == [
            "saved the scheduled job j, which no longer follows the switch for all chats."
        ]
        # A job of the person's has no tick: it follows the switch as their chats do.
        await _fresh(phone, {**edit, "id": "own"}, "job_list")
        kept = get_job(data, "own")
        assert kept is not None and kept.allow_skip_all

        # With the leave to skip approvals, and at the computer, an edit changes nothing.
        await ask(d.ws, {**grant, "capability": "approval_switches"}, "setup_state")
        await ask(d.ws, {**grant, "capability": "unattended_runs"}, "setup_state")
        for sender in (phone, d.ws):
            save_job(data, job)
            await _fresh(sender, edit, "job_list")
            kept = get_job(data, "j")
            assert kept is not None and kept.allow_skip_all
        await phone.close()


async def test_an_edit_that_leaves_the_work_alone_keeps_the_choice(
    tmp_path: Path, folder: Path
) -> None:
    async with desk(tmp_path / "data") as d:
        job = _due(folder, "j", permissions="free")
        save_job(d.daemon.data_dir, job)
        phone, _ = await _pair(d.daemon)
        grant = {"type": "set_phone_permission", "enabled": True, "capability": "unattended_runs"}
        await ask(d.ws, grant, "setup_state")
        same = {"id": "j", "instruction": f" {job.instruction} ", "workspace": f"{folder}/"}
        for edit in (
            {"type": "save_job", "id": "j", "paused": True},
            {"type": "save_job", "id": "j", "paused": False},
            _frame(folder, **same, preset="", grace="2 hours"),
        ):
            saved = await _fresh(phone, edit, "job_list")
            assert [j["permissions"] for j in saved["jobs"]] == ["free"]
        # Its own choice of the two that ask holds, also with new work.
        chosen = _frame(folder, id="j", instruction="Other work", permissions="at_end")
        assert (await _fresh(phone, chosen, "job_list"))["jobs"][0]["permissions"] == "at_end"
        await phone.close()


def test_the_agents_own_tool_has_no_such_field() -> None:
    from tstd.tools.registry import create_registry

    [tool] = [t for t in create_registry().list_tools() if t.name == "schedule_propose"]
    assert "permission" not in json.dumps(tool.parameters)
