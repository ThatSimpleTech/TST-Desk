"""TD-5534: the model is told when a message was sent, and jobs use that zone.

The line rides on the message, never in the opening text, so the opening
text is the same bytes on two days and earlier turns stay as they were sent.
"""

from __future__ import annotations

import asyncio
import ctypes
import sys
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.machine_helpers import eventually
from tests.test_artifacts import _open, _shutdown
from tests.test_grok_loop import FakeAcp
from tests.test_plan_mode import Run, _call
from tests.test_two_daemons import _Steps
from tstd import daemon, local_time
from tstd.chat_history_rows import typed_text
from tstd.daemon import Daemon
from tstd.grok_loop import grok_loop
from tstd.local_time import SentAt, local_zone, sent_now, with_sent_note
from tstd.mock import Script
from tstd.protocol import ScheduleProposal, SteerPoint, TurnComplete, UserTurn
from tstd.provider import ChatMessage
from tstd.queued_messages import messages_from_rows, queue_rows
from tstd.scheduler.models import JobDraft, local_next_run, validate_draft
from tstd.scheduler.store import get_job, list_jobs, save_job
from tstd.scheduler.template_check import normalize_rule
from tstd.session import QueuedUserMessage, Session
from tstd.steer import inject_steers

WED = datetime(2026, 12, 23, 23, 30, tzinfo=UTC)
THU = datetime(2026, 12, 24, 15, 15, tzinfo=UTC)
CHICAGO = "America/Chicago"


class Clock:
    """The engine's clock and the computer's zone, set by the test."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = WED
        self.zone: str | None = "Europe/London"
        monkeypatch.setattr(local_time, "_now", lambda: self.now)
        for module in (local_time, daemon):
            monkeypatch.setattr(module, "local_zone", lambda: self.zone)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    return Clock(monkeypatch)


@pytest.fixture
async def make_run(tmp_path: Path, clock: Clock) -> AsyncIterator[Any]:
    runs: list[Run] = []

    async def make(steps: list[Script]) -> Run:
        provider = _Steps([*steps, *[Script(kind="stream", content="Done.")] * 3])
        daemon = Daemon(data_dir=tmp_path / "data", provider=provider)
        ws = tmp_path / "ws"
        ws.mkdir()
        runs.append(Run(daemon, provider, await _open(daemon, ws), ws))
        return runs[-1]

    yield make
    for run in runs:
        await _shutdown(run.daemon, run.sid)


async def _say(run: Run, text: str, **fields: Any) -> None:
    before = len(run.events(TurnComplete))
    await run.send({"type": "user_message", "content": text, **fields})
    await eventually(lambda: len(run.events(TurnComplete)) > before, within=20)


def _users(run: Run, call: int = -1) -> list[Any]:
    return [m.content for m in run.provider.calls[call].messages if m.role == "user"]


async def test_the_line_goes_with_the_message_and_the_opening_text_keeps_its_bytes(
    make_run: Any, clock: Clock
) -> None:
    run: Run = await make_run([])
    await _say(run, "What is due this week?", timezone=CHICAGO)
    clock.now = THU
    await _say(run, "And now?", timezone=CHICAGO)
    wed = "[Message sent Wednesday, 2026-12-23 17:30, America/Chicago (UTC-06:00)]"
    thu = "[Message sent Thursday, 2026-12-24 09:15, America/Chicago (UTC-06:00)]"
    assert _users(run) == [f"What is due this week?\n\n{wed}", f"And now?\n\n{thu}"]
    # Two days, one opening text and tool list; the first turn is as it was sent.
    first, last = run.provider.calls[0], run.provider.calls[-1]
    assert first.messages[0].role == "system"
    assert first.messages[0] == last.messages[0] and first.tools == last.tools
    assert "2026-12-2" not in str(first.messages[0].content)
    assert _users(run, 0)[0] == _users(run)[0]
    # What the window and the search show is what was typed.
    assert [e.content for e in run.events(UserTurn)] == ["What is due this week?", "And now?"]


async def test_the_computers_zone_is_used_when_the_window_sends_none_or_an_unknown_one(
    make_run: Any, clock: Clock
) -> None:
    run: Run = await make_run([])
    await _say(run, "hello")
    await _say(run, "again", timezone="Mars/Olympus")
    for text in _users(run):
        assert text.endswith(
            "[Message sent Wednesday, 2026-12-23 23:30, Europe/London (UTC+00:00)]"
        )


async def test_tomorrow_at_nine_is_nine_where_the_person_is(make_run: Any, clock: Clock) -> None:
    clock.now = THU
    ask = {"instruction": "Call the bank."}
    run: Run = await make_run(
        [
            _call("schedule_propose", **ask, run_at="2026-12-25T09:00"),
            _call("schedule_propose", **ask, cadence="weekdays at 8:00"),
        ]
    )
    await _say(run, "Tomorrow at 9, remind me to call the bank", timezone=CHICAGO)
    once, daily = run.events(ScheduleProposal)
    assert once.next_run == "2026-12-25T09:00:00-06:00"
    assert (daily.cadence, daily.timezone) == ("0 8 * * 1-5", CHICAGO)
    [tool] = [
        t.function
        for t in run.provider.calls[0].tools or []
        if t.function is not None and t.function.name == "schedule_propose"
    ]
    told = str(tool.parameters)
    assert "UTC" not in told and "the user's own zone" in told


async def test_a_job_saved_without_a_zone_gets_the_computers(make_run: Any, clock: Clock) -> None:
    clock.zone = "Asia/Tokyo"
    run: Run = await make_run([])
    job = {"type": "save_job", "workspace": str(run.ws), "deliver_to": "window"}
    await run.send({**job, "id": "once", "instruction": "x", "next_run": "2026-12-25T09:00"})
    await run.send({**job, "id": "daily", "instruction": "x", "cadence": "weekdays at 8:00"})
    typed = {"next_run": "2026-12-25T09:00", "timezone": "Europe/London"}
    await run.send({**job, "id": "sent", "instruction": "x", **typed})
    once, daily, sent = list_jobs(run.daemon.data_dir)
    assert (once.next_run, once.timezone) == ("2026-12-25T09:00:00+09:00", "Asia/Tokyo")
    assert daily.timezone == "Asia/Tokyo"
    assert sent.next_run == "2026-12-25T09:00:00+00:00"
    # A new time typed on the card is read in the job's own zone.
    await run.send({"type": "save_job", "id": "once", "next_run": "2026-12-26T10:00"})
    moved = get_job(run.daemon.data_dir, "once")
    assert moved is not None and moved.next_run == "2026-12-26T10:00:00+09:00"


async def test_a_stored_job_without_a_zone_stays_on_utc(make_run: Any, clock: Clock) -> None:
    clock.zone = CHICAGO
    run: Run = await make_run([])
    old = JobDraft(
        id="old",
        workspace=str(run.ws),
        instruction="x",
        cadence="weekdays at 8:00",
        deliver_to="window",
    )
    save_job(run.daemon.data_dir, validate_draft(old))
    await run.send({"type": "save_job", "id": "old", "paused": True})
    kept = get_job(run.daemon.data_dir, "old")
    assert kept is not None and kept.paused and kept.timezone is None


def test_a_time_with_an_offset_is_never_moved() -> None:
    assert local_next_run("2026-12-25T09:00Z", CHICAGO) == "2026-12-25T09:00Z"
    assert local_next_run("2026-12-25T09:00+01:00", CHICAGO) == "2026-12-25T09:00+01:00"
    assert local_next_run("2026-12-25T09:00", CHICAGO) == "2026-12-25T09:00:00-06:00"
    # Not a time, or no such zone: the check that follows says so.
    assert local_next_run("soon", CHICAGO) == "soon"
    assert local_next_run("2026-12-25T09:00", "Mars/Olympus") == "2026-12-25T09:00"


def test_the_line_is_not_part_of_what_the_person_typed(clock: Clock) -> None:
    sent = sent_now(CHICAGO)
    assert typed_text(with_sent_note("hello", sent)) == "hello"
    image = {"type": "image_url", "image_url": {"url": "data:,"}}
    parts = with_sent_note([{"type": "text", "text": "look"}, image], sent)
    assert isinstance(parts, list) and len(parts) == 3
    assert typed_text(parts) == "look"
    assert with_sent_note("hello", None) == "hello"


def test_a_message_held_over_a_restart_keeps_its_zone(clock: Clock) -> None:
    queued = QueuedUserMessage(display="x", provider="x", sent=SentAt(WED, CHICAGO))
    [held] = messages_from_rows(queue_rows([queued]))
    assert held.sent == SentAt(WED, CHICAGO)
    [older] = messages_from_rows([{"id": "a", "display": "x", "provider": "x"}])
    assert older.sent is None


async def test_a_held_message_is_dated_when_it_is_sent(tmp_path: Path, clock: Clock) -> None:
    session = Session(str(tmp_path))
    queued = QueuedUserMessage(display="x", provider="x", sent=SentAt(WED, CHICAGO))
    await session.restore_queue([queued])
    clock.now = THU
    assert await session.send_held(queued.id)
    taken = await session.wait_for_user_message()
    assert taken is not None and taken.sent == SentAt(THU, CHICAGO)


async def test_a_message_that_joins_a_running_turn_has_its_line(
    tmp_path: Path, clock: Clock
) -> None:
    session = Session(str(tmp_path))
    session.open_steering("t1")
    queued = QueuedUserMessage(display="also this", provider="also this", sent=sent_now(CHICAGO))
    await session.add_user_message(queued, steer=True)
    messages: list[ChatMessage] = []
    assert await inject_steers(session, messages, step=1, after_tool_call_ids=[]) == 1
    assert str(messages[0].content).startswith("also this\n\n[Message sent Wednesday")
    [turn] = [e for e in session.event_log.all_events if isinstance(e, UserTurn)]
    assert isinstance(turn.steer, SteerPoint) and turn.content == "also this"


@pytest.mark.parametrize("typed", ["Remind me at 9", "/compact"])
async def test_a_grok_turn_has_the_line_but_not_after_a_command(
    tmp_path: Path, clock: Clock, typed: str
) -> None:
    session = Session(str(tmp_path))
    await session.set_state("running")
    fake = FakeAcp()
    loop = asyncio.create_task(grok_loop(session, client=fake, binary=""))  # type: ignore[arg-type]
    queued = QueuedUserMessage(display=typed, provider=typed, sent=sent_now(CHICAGO))
    await session.add_user_message(queued)
    await eventually(lambda: bool(fake.prompts))
    await session.cancel()
    await asyncio.wait_for(loop, timeout=2)
    line = "" if typed.startswith("/") else f"\n\n{sent_now(CHICAGO).note()}"
    assert [text for _, text in fake.prompts] == [f"{typed}{line}"]


def test_a_template_time_without_a_zone_is_read_where_it_is_used() -> None:
    assert normalize_rule("2026-12-25T09:00") == "2026-12-25T09:00:00"
    assert normalize_rule("2026-12-25T09:00Z") == "2026-12-25T09:00:00+00:00"


def test_the_computers_zone_comes_from_the_system(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    link = tmp_path / "localtime"
    link.symlink_to("/usr/share/zoneinfo/America/Chicago")
    named = tmp_path / "timezone"
    named.write_text("Europe/London\n")
    monkeypatch.setattr(local_time, "_LOCALTIME", link)
    monkeypatch.setattr(local_time, "_TIMEZONE_FILE", named)
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    assert local_zone() == "Asia/Tokyo"
    monkeypatch.delenv("TZ")
    assert local_zone() == "America/Chicago"
    link.unlink()
    assert local_zone() == "Europe/London"
    named.unlink()
    assert local_zone() is None


def _icu(answer: str, error: int = 0) -> Any:
    """A stand-in for one of ICU's two functions, called as the real one is."""

    @ctypes.CFUNCTYPE(
        ctypes.c_int32,
        ctypes.POINTER(ctypes.c_uint16),
        ctypes.c_int32,
        ctypes.POINTER(ctypes.c_int),
    )
    def ask(name: Any, room: int, failed: Any) -> int:
        units = answer.encode("utf-16-le")
        if len(units) // 2 <= room:
            ctypes.memmove(name, units, len(units))
        failed[0] = error
        return len(units) // 2

    return ask


def test_windows_names_the_zone_through_its_icu(monkeypatch: pytest.MonkeyPatch) -> None:
    """r-win-zone: "tst run" on Windows knew the distance from UTC only."""
    here = SimpleNamespace(ucal_getDefaultTimeZone=_icu("Asia/Tokyo"))
    opened: list[str] = []

    def library(path: str) -> Any:
        opened.append(path)
        return here

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "CDLL", library)
    monkeypatch.setenv("SYSTEMROOT", r"D:\Windows")
    monkeypatch.delenv("TZ", raising=False)
    assert local_zone() == "Asia/Tokyo"
    assert opened == [r"D:\Windows\System32\icu.dll"]
    # The computer's setting as it is now, where ICU can read it.
    here.ucal_getHostTimeZone = _icu(CHICAGO)
    assert local_zone() == CHICAGO
    assert f"{CHICAGO} (UTC-06:00)" in SentAt(WED, local_zone()).note()
    # No name, a failure, or an older Windows: as before, without a zone.
    for silent in (_icu("Etc/Unknown"), _icu(CHICAGO, error=7), _icu("x" * 200), _icu("")):
        here.ucal_getHostTimeZone = silent
        assert local_zone() is None
    monkeypatch.setattr(ctypes, "CDLL", lambda path: SimpleNamespace())
    assert local_zone() is None

    def missing(path: str) -> Any:
        raise OSError(path)

    monkeypatch.setattr(ctypes, "CDLL", missing)
    assert local_zone() is None
