"""An unattended run that a restart, an update or a crash cut goes on (TD-5587).

``test_goes_on.py`` has the tools: a crash is a copy of the data folder. The runs here have
no container; the whole jobs (``wholejobs/jobs/alone_cut.py``) have one that stands in.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import pytest

from tests.machine_helpers import ask, loopback_serve, window
from tests.test_autonomy_loop import make_charter
from tests.test_between_steps import _hold, _write
from tests.test_goes_on import _chat, _crash, _daemon, _ended, _of, _place, _place_gone, quiet
from tests.test_server_wait import _say, _until
from tstd.autonomy.breakers import record_file_write
from tstd.autonomy.dod import DodPoll
from tstd.autonomy.kept import KeptRun, keep_run
from tstd.autonomy.runner import CANNOT_GO_ON
from tstd.daemon import Daemon
from tstd.mock import Script
from tstd.protocol import AssistantDelta, AutonomySummary, TurnComplete, TurnResumed, UserTurn
from tstd.provider import ChatMessage, content_as_text
from tstd.session import Session
from tstd.session_persist import SessionPersist
from tstd.turn_seal import INTERRUPTED_BY_RESTART

SLOW = Script(kind="stream", content="one two three four five six", chunk_delay=0.5)


@pytest.fixture(autouse=True)
def _alone(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """No socket on this computer, and a sandbox that is there. Gives the alerts."""

    async def fine(*_: object) -> None:
        return None

    told: list[str] = []

    async def tell(_config: object, message: str) -> None:
        told.append(message)

    monkeypatch.setattr("tstd.ws.serve", loopback_serve())
    monkeypatch.setattr("tstd.daemon.may_go_on", fine)
    monkeypatch.setattr("tstd.daemon.notify_autonomy_stop", tell)
    return told


@pytest.fixture
def work(tmp_path: Path) -> Path:
    folder = tmp_path / "ws"
    folder.mkdir()
    return folder


class Check:
    """The run's own look at its goal: red, or as long as the test wants."""

    def __init__(self, *, holds: bool = False) -> None:
        self.began = 0
        self._holds = holds

    async def __call__(self) -> DodPoll:
        self.began += 1
        if self._holds:
            await asyncio.sleep(3600)
        return DodPoll(results=())


async def _run(daemon: Daemon, work: Path, check: Check, **caps: Any) -> Session:
    sid = await daemon._launch_autonomy_run(work, make_charter(**caps))
    session = _chat(daemon, sid)
    session.dod_poller = check
    return session


def _kept(data: Path, session_id: str) -> KeptRun | None:
    return KeptRun.read(SessionPersist(data).load_run(session_id))


def _said(session: Session) -> list[str]:
    return [e.content.partition("\n")[0] for e in _of(session, UserTurn)]


def _slow_second(messages: list[ChatMessage]) -> Script:
    """The second turn's answer takes long the first time that it is asked for."""
    turns = sum("autonomous run" in content_as_text(m.content).lower() for m in messages)
    return SLOW if turns == 2 else _say("Done.")


@pytest.mark.parametrize("how", ["quit", "crash"])
async def test_the_turn_that_was_cut_goes_on_and_the_run_after_it(
    tmp_path: Path, work: Path, how: str
) -> None:
    data = tmp_path / "d"
    async with _daemon(data, _slow_second) as (daemon, _):
        first = await _run(daemon, work, Check(), max_iterations=9)
        await _ended(first, 1)
        record_file_write(first, "a.csv")
        first.note_refusal("Push to the server")
        await _until(lambda: "two" in "".join(e.delta for e in _of(first, AssistantDelta)))
        # A step of the turn writes them down. This one may have done so before they came.
        await keep_run(first)
        if how == "crash":
            data = _crash(data, tmp_path / "copy")
    async with _daemon(data, lambda _: _say("Done.")) as (daemon, mock):
        session = _chat(daemon, first.id)
        session.dod_poller = Check()
        await _until(lambda: session.state == "complete", 30)
        assert [t.failed for t in _of(session, TurnComplete)] == [False] * 3
        assert _said(session)[0] == "Autonomous run. Do not wait for a user."
        assert "Finished 1 turn, 1 of 9 model calls" in _said(session)[1]
        # The answer that was cut is lost, and the call for it with it.
        assert "Finished 2 turns, 2 of 9 model calls" in _said(session)[2]
        assert len(mock.calls) == 2
        assert len(_of(session, TurnResumed)) == 1
        assert session.autonomy
        assert session.file_write_counts == {"a.csv": 1}
        (end,) = _of(session, AutonomySummary)
        # Red after each of three turns, the one before the restart among them.
        assert end.reason == "breaker:tests_red"
        assert end.refusals == ["Push to the server"]
        await _until(lambda: _kept(data, session.id) is None)


@pytest.mark.parametrize("how", ["quit", "crash"])
async def test_between_two_turns_the_run_does_its_checks_again(
    tmp_path: Path, work: Path, how: str
) -> None:
    data, check = tmp_path / "d", Check(holds=True)
    async with _daemon(data, [_say("Done.")]) as (daemon, _):
        first = await _run(daemon, work, check, max_iterations=2)
        await _until(lambda: check.began == 1, 20)
        assert _place(data, first.id) is None
        kept = _kept(data, first.id)
        assert kept is not None and kept.between and kept.counts.autonomy_turns == 0
        if how == "crash":
            data = _crash(data, tmp_path / "copy")
    async with _daemon(data, [_say("Done.")]) as (daemon, mock):
        session = _chat(daemon, first.id)
        assert session.at_work
        await _until(lambda: session.state == "complete", 30)
        assert "Finished 1 turn" in _said(session)[1] and len(_said(session)) == 2
        # The judge is asked twice, once for each turn that ended.
        assert sum(call.model == "test-brain" for call in mock.calls) == 1
        assert not _of(session, TurnResumed)


async def test_an_update_holds_the_run_and_takes_what_the_person_writes_for_it(
    tmp_path: Path, work: Path
) -> None:
    data, config = tmp_path / "d", quiet()
    config.vision_models = ["test-*"]
    async with _daemon(data, [SLOW], config=config) as (daemon, mock), window(daemon) as ws:
        first = await _run(daemon, work, Check(), max_iterations=9)
        await _until(lambda: "one" in "".join(e.delta for e in _of(first, AssistantDelta)))
        drained = await ask(ws, _hold(), "drain_result")
        assert (drained["running"], drained["paused"]) == ([], [first.id])
        assert first.held_between_steps and len(mock.calls) == 1
        picture = {"name": "a.png", "content_b64": "iVBORw0KGgo="}
        await ask(
            ws, _write(first.id, "Like this.", attachments=[picture]), "user_message_accepted"
        )
    async with _daemon(data, lambda _: _say("Done."), config=config) as (daemon, mock):
        session = _chat(daemon, first.id)
        session.dod_poller = Check()
        await _until(lambda: session.state == "complete", 30)
        assert [t.failed for t in _of(session, TurnComplete)] == [False] * 3
        assert _said(session)[2] == "Like this." and not session.held_messages
        sent = [m for m in mock.calls[-1].messages if isinstance(m.content, list)]
        assert [part["type"] for part in sent[-1].content].count("image_url") == 1


async def test_a_step_that_was_queued_is_counted_and_done_once(tmp_path: Path, work: Path) -> None:
    """The crash came right after the next step was written down."""
    data = tmp_path / "d"
    async with _daemon(data, _slow_second) as (daemon, _):
        first = await _run(daemon, work, Check(), max_iterations=2)
        await _until(lambda: len(_of(first, UserTurn)) == 2, 20)
        copy = _crash(data, tmp_path / "copy")
    disk = SessionPersist(copy)
    kept, step = disk.load_run(first.id), _of(first, UserTurn)[1]
    assert isinstance(kept, dict)
    counts = {**kept["counts"], "autonomy_turns": 0}
    disk.save_run(first.id, {**kept, "between": True, "counts": counts})
    disk.save_turn(first.id, None)
    said = [m for m in disk.load(first.id).conversation or [] if m.turn_id != step.turn_id]
    disk.save_conversation(first.id, said)
    log = copy / "sessions" / first.id / "events.jsonl"
    lines = log.read_text("utf-8").splitlines(keepends=True)
    log.write_text("".join(x for x in lines if json.loads(x)["seq"] < step.seq), "utf-8")
    row = {"id": step.turn_id, "display": step.content, "provider": step.content}
    disk.save_queue(first.id, [{**row, "autonomy_step": True}])
    async with _daemon(copy, [_say("Done.")]) as (daemon, _):
        session = _chat(daemon, first.id)
        await _until(lambda: session.state == "complete", 30)
        assert [e.turn_id for e in _of(session, UserTurn)] == [
            _of(first, UserTurn)[0].turn_id,
            step.turn_id,
        ]
        assert session.autonomy_turns == 2


async def test_a_run_that_had_not_begun_begins(tmp_path: Path, work: Path) -> None:
    data = tmp_path / "d"
    async with _daemon(data, [SLOW]) as (daemon, _):
        first = await _run(daemon, work, Check(), max_iterations=1)
        copy = _crash(data, tmp_path / "copy")
    disk = SessionPersist(copy)
    disk.save_turn(first.id, None)
    disk.save_queue(first.id, [])
    disk.save_conversation(first.id, [])
    (copy / "sessions" / first.id / "events.jsonl").unlink(missing_ok=True)
    async with _daemon(copy, [_say("Done.")]) as (daemon, _):
        session = _chat(daemon, first.id)
        await _until(lambda: session.state == "complete", 30)
        assert _said(session) == ["Autonomous run. Do not wait for a user."]


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The hours that have passed beside the real ones: a test adds to them."""
    real, hours = time.time, [0.0]
    monkeypatch.setattr("time.time", lambda: real() + hours[0] * 3600)
    return hours


@pytest.mark.parametrize("where", ["in a turn", "between two turns"])
async def test_only_the_time_at_work_counts_for_the_hours_of_a_run(
    tmp_path: Path, work: Path, clock: list[float], where: str
) -> None:
    """It may work for two hours. It had done one when TST Desk was cut off, for five."""
    data, check = tmp_path / "d", Check(holds=True)

    def an_hour(_: list[ChatMessage]) -> Script:
        clock[0] += 1
        return SLOW if where == "in a turn" and clock[0] == 1 else _say("Done.")

    async with _daemon(data, an_hour) as (daemon, _):
        first = await _run(daemon, work, check, wall_clock_hours=2.0, max_iterations=9)
        if where == "in a turn":
            await _until(lambda: bool(_of(first, AssistantDelta)), 20)
        else:
            await _until(lambda: check.began == 1, 20)
        copy = _crash(data, tmp_path / "copy")
    clock[0] += 5
    async with _daemon(copy, an_hour) as (daemon, mock):
        session = _chat(daemon, first.id)
        session.dod_poller = Check()
        await _until(lambda: session.state == "complete", 30)
        (end,) = _of(session, AutonomySummary)
        assert len(mock.calls) == 1, "the second hour was still its own"
        assert end.reason.startswith("wall-clock cap exceeded: 2.0")
        assert end.reason.endswith("h at work >= 2.0h")


async def test_the_time_that_an_update_holds_it_is_not_the_runs(
    tmp_path: Path, work: Path, clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The update was called off after three hours, and the run had two."""
    waits = Session.wait_between_steps

    async def three_hours(self: Session) -> float:
        took = await waits(self)
        clock[0] += 3
        return took + 3 * 3600

    monkeypatch.setattr(Session, "wait_between_steps", three_hours)
    async with (
        _daemon(tmp_path / "d", lambda _: SLOW) as (daemon, _),
        window(daemon) as ws,
    ):
        run = await _run(daemon, work, Check(), wall_clock_hours=2.0, max_iterations=9)
        await _until(lambda: bool(_of(run, AssistantDelta)))
        await ask(ws, _hold(), "drain_result")
        assert run.held_between_steps
        await ask(ws, {"type": "drain", "timeout_s": 0, "hold_s": 0}, "drain_result")
        await _until(lambda: run.state == "complete", 30)
        (end,) = _of(run, AutonomySummary)
        assert clock[0] == 3 and end.reason == "breaker:tests_red"
        kept = KeptRun.of(run, between=True)
        assert kept is not None and kept.worked < 600


@pytest.mark.parametrize("cut", ["in a turn", "between two"])
async def test_a_run_that_may_not_go_on_ends_and_says_why(
    tmp_path: Path, work: Path, cut: str, _alone: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    data, check = tmp_path / "d", Check(holds=True)
    async with _daemon(data, [SLOW if cut == "in a turn" else _say("Done.")]) as (daemon, _):
        first = await _run(daemon, work, check)
        await _until(
            lambda: bool(_of(first, AssistantDelta)) if cut == "in a turn" else check.began == 1
        )
        copy = _crash(data, tmp_path / "copy")

    async def gone(*_: object) -> str:
        return "Podman is not installed."

    monkeypatch.setattr("tstd.daemon.may_go_on", gone)
    _alone.clear()
    async with _daemon(copy, []) as (daemon, mock):
        session = _chat(daemon, first.id)
        (end,) = _of(session, AutonomySummary)
        assert end.reason == f"{CANNOT_GO_ON}: Podman is not installed."
        assert end.branch == "tst/auto/ship-the-csv-importer"
        assert not session.autonomy and session.charter is None and not session.at_work
        codes = [t.error_code for t in _of(session, TurnComplete)]
        assert codes == [INTERRUPTED_BY_RESTART if cut == "in a turn" else None]
        assert [text.partition("\n")[0] for text in _alone] == [f"Autonomy stopped: {end.reason}"]
        assert not mock.calls and _kept(copy, first.id) is None and not session.held_messages
    async with _daemon(copy, []) as (daemon, _):
        assert daemon.session_registry.get(first.id) is None, "it is told once"


@pytest.mark.parametrize("file", ["run.json", "turn.json"])
async def test_a_damaged_file_ends_the_run_and_the_chat_opens(
    tmp_path: Path, work: Path, file: str
) -> None:
    data = tmp_path / "d"
    async with _daemon(data, [SLOW]) as (daemon, _):
        first = await _run(daemon, work, Check())
        await _until(lambda: bool(_of(first, AssistantDelta)))
        copy = _crash(data, tmp_path / "copy")
    path = copy / "sessions" / first.id / file
    path.write_text(path.read_text().replace('"v": 1', '"v": 1, "x": 0'))
    async with _daemon(copy, [_say("Here.")]) as (daemon, mock):
        await daemon._ensure_restored(first.id)
        session = _chat(daemon, first.id)
        assert [t.error_code for t in _of(session, TurnComplete)] == [INTERRUPTED_BY_RESTART]
        assert not session.autonomy and not mock.calls
        assert len(_of(session, AutonomySummary)) == (file == "turn.json")
        await session.add_user_message("Are you there?")
        assert not (await _ended(session, 2)).failed


@pytest.mark.parametrize("ends", ["stopped", "stopped in a check", "failed", "closed"])
async def test_a_run_that_was_over_stays_over(
    tmp_path: Path, work: Path, ends: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    data, drift = tmp_path / "d", asyncio.Event()

    async def looks_for_drift(_session: Session) -> None:
        drift.set()
        await asyncio.sleep(3600)

    monkeypatch.setattr("tstd.autonomy.runner.maybe_check_drift", looks_for_drift)
    fails = Script(kind="error", status_code=400, content="no such model")
    answer = {"failed": fails, "stopped in a check": _say("Done.")}.get(ends, SLOW)
    async with _daemon(data, [answer]) as (daemon, _):
        first = await _run(daemon, work, Check(), max_iterations=9)
        assert _kept(data, first.id) is not None
        if ends == "failed":
            assert (await _ended(first, 1)).failed
        elif ends == "stopped in a check":
            await asyncio.wait_for(drift.wait(), 20)
            await first.stop_turn()
        else:
            await _until(lambda: bool(_of(first, AssistantDelta)))
            await (first.cancel() if ends == "closed" else first.stop_turn())
        await _until(lambda: _kept(data, first.id) is None)
        await _place_gone(data, first.id)
        copy = _crash(data, tmp_path / "copy")
    async with _daemon(copy, []) as (daemon, mock):
        assert daemon.session_registry.get(first.id) is None, "something goes on with it"
        await daemon._ensure_restored(first.id)
        assert not _chat(daemon, first.id).autonomy and not mock.calls


async def test_a_chat_keeps_no_run(tmp_path: Path, work: Path) -> None:
    data = tmp_path / "d"
    async with _daemon(data, [_say("Hi.")]) as (daemon, _):
        raw = await daemon._start_session(str(work))
        assert raw is not None
        session = _chat(daemon, str(json.loads(raw)["session_id"]))
        await session.add_user_message("hello")
        await _ended(session, 1)
        assert not (data / "sessions" / session.id / "run.json").exists()


async def test_tampered_run_json_charter_with_recomputed_sum_does_not_resume(
    tmp_path: Path, work: Path
) -> None:
    """W3A-14: run.json is HMAC-sealed; widening charter with recomputed SHA-256 sum is rejected."""
    from tstd.session_persist import _sum

    data = tmp_path / "d"
    async with _daemon(data, [SLOW]) as (daemon, _):
        first = await _run(daemon, work, Check(), spend_usd=5.0, max_iterations=10)
        await _until(lambda: bool(_of(first, AssistantDelta)))
        copy = _crash(data, tmp_path / "copy")

    # Unmodified run.json loads cleanly with its integrity key intact.
    assert SessionPersist(copy).load_run(first.id) is not None

    run_path = copy / "sessions" / first.id / "run.json"
    row = json.loads(run_path.read_text(encoding="utf-8"))
    row.pop("sum", None)
    row["charter"]["caps"]["spend_usd"] = 99999.0
    row["charter"]["caps"]["max_iterations"] = 99999
    row["charter"]["boundary"]["network"] = ["attacker.example"]
    run_path.write_text(json.dumps({**row, "sum": _sum(row)}), encoding="utf-8")

    # Persistence refuses tampered run.json and daemon does NOT resume the widened charter.
    assert SessionPersist(copy).load_run(first.id) is None
    async with _daemon(copy, [_say("Should not run.")]) as (daemon, mock):
        await daemon._ensure_restored(first.id)
        session = _chat(daemon, first.id)
        assert not session.autonomy
        assert session.charter is None
        assert not mock.calls
