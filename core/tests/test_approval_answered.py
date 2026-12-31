"""An answered approval says so at once, not with its call's result (TD-5611).

A window that did not give the answer kept the card until the command had ended, and a
press on it was refused. ``question_answered`` and ``plan_reviewed`` said it all along.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from tests.machine_helpers import PHONE_PATH, Fleet, eventually, recv_until, window
from tests.test_approval_flow import ask_policy, make_echo, tool_call_then, wait_for_approval
from tests.test_approval_record import _park, _session
from tests.test_dispatch import make_config, start_loop, wait_for_turn
from tstd.approval_record import Approver
from tstd.daemon import Daemon
from tstd.mock import MockProvider
from tstd.policy import PolicyConfig
from tstd.protocol import ApprovalAnswered
from tstd.router import TierRouter
from tstd.session import Session

WINDOW = Approver("window")


def said(session: Session) -> list[tuple[str, str]]:
    log = session.event_log.all_events
    return [(e.tool_call_id, e.outcome) for e in log if isinstance(e, ApprovalAnswered)]


async def test_it_comes_before_the_command_runs(tmp_path: Path) -> None:
    session = Session(str(tmp_path))
    session.policy = ask_policy()
    registry, dispatcher = make_echo()
    runs, may_end = asyncio.Event(), asyncio.Event()

    async def slow(session: object, message: str, tool_call_id: str = "") -> str:
        runs.set()
        await may_end.wait()
        return "done"

    dispatcher.register_handler("echo", slow)
    mock = MockProvider(sequences=tool_call_then("ok"))
    await start_loop(session, TierRouter(), mock, make_config(), registry, dispatcher)
    await session.add_user_message("echo hello")
    call = (await wait_for_approval(session)).tool_call_id
    assert said(session) == []
    assert session.resolve_approval(call, True, by=WINDOW)
    await asyncio.wait_for(runs.wait(), 5)
    assert said(session) == [(call, "approved")]
    assert "tool_result" not in [e.type for e in session.event_log.all_events]
    may_end.set()
    await wait_for_turn(session, 1)
    assert said(session) == [(call, "approved")]


@pytest.mark.parametrize(
    ("way", "outcome"),
    [
        ("approve", "approved"),
        ("deny", "denied"),
        ("always allow", "always_allowed"),
        ("skip all", "skip_all"),
        ("stop", "stopped"),
        ("time runs out", "timed_out"),
    ],
)
async def test_it_says_how(tmp_path: Path, way: str, outcome: str) -> None:
    session = Session(str(tmp_path))
    if way == "time runs out":
        session.policy = PolicyConfig(approval_timeout_seconds=0.3)
    task = await _park(session, "c1")
    if way in ("approve", "deny"):
        session.resolve_approval("c1", way == "approve", by=WINDOW)
    elif way == "always allow":
        session.resolve_approval("c1", True, by=WINDOW, outcome="always_allowed")
    elif way == "skip all":
        session.resolve_skippable_approvals(WINDOW)
    elif way == "stop":
        await session.stop_turn(by=WINDOW)
    await asyncio.wait_for(task, 5)
    assert said(session) == [("c1", outcome)]


async def test_it_names_the_one_of_two_that_was_answered(tmp_path: Path) -> None:
    session = Session(str(tmp_path))
    first = await _park(session, "c1")
    second = await _park(session, "c2")
    session.resolve_approval("c2", True, by=WINDOW)
    await asyncio.wait_for(second, 5)
    assert said(session) == [("c2", "approved")]
    assert session.state == "awaiting_approval"
    session.resolve_approval("c1", False, by=WINDOW)
    await asyncio.wait_for(first, 5)
    assert said(session) == [("c2", "approved"), ("c1", "denied")]


async def test_a_card_that_nobody_answered_was_not_answered(tmp_path: Path) -> None:
    session = Session(str(tmp_path))
    task = await _park(session, "c1")
    await session.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert said(session) == []


async def test_grok_s_card_and_a_file_from_outside_say_it_before_their_result(
    tmp_path: Path,
) -> None:
    session = Session(str(tmp_path))
    await session.set_state("running")
    ls = {"command": "ls"}
    for call, asks in (
        ("g1", session.request_acp_approval("g1", "shell", ls, summary="ls", reason="Grok")),
        ("external-import:/x/n.md", session.request_import_approval(Path("/x/n.md"))),
    ):
        task = asyncio.create_task(asks)
        await eventually(lambda: session.state == "awaiting_approval")
        assert session.resolve_approval(call, True, by=WINDOW)
        await asyncio.wait_for(task, 5)
        kinds = [
            e.type for e in session.event_log.all_events if getattr(e, "tool_call_id", None) == call
        ]
        assert kinds == ["approval_request", "approval_answered", "tool_result"]


@pytest.fixture
async def daemon(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Daemon]:
    data = tmp_path / "a"
    data.mkdir()
    fleet = Fleet(monkeypatch)
    try:
        yield await fleet.start(data)
    finally:
        await fleet.close()


async def test_every_window_hears_of_the_phone_s_answer_and_a_late_press_is_refused(
    daemon: Daemon, tmp_path: Path
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    chat = await _session(daemon, workspace)
    task = await _park(chat, "c1")
    key = daemon.remote_devices.add("Pixel")[1]
    attach = json.dumps({"type": "attach", "session_id": chat.id, "last_seq": 0})
    answer = {"session_id": chat.id, "tool_call_id": "c1"}

    def named(kind: str) -> Any:
        return lambda f: f.get("type") == kind and f.get("tool_call_id") == "c1"

    async with (
        window(daemon) as one,
        window(daemon) as two,
        window(daemon, token=key, path=PHONE_PATH) as phone,
    ):
        for ws in (one, two, phone):
            await ws.send(attach)
            await recv_until(ws, named("approval_request"))
        await phone.send(json.dumps({"type": "approve", **answer}))
        for ws in (one, two, phone):
            heard = await recv_until(ws, named("approval_answered"))
            assert heard["outcome"] == "approved"
        await asyncio.wait_for(task, 5)
        await one.send(json.dumps({"type": "deny", **answer}))
        refused = await recv_until(one, lambda f: f.get("type") == "error")
        assert refused["code"] == "no_pending_approval"
    # A window that opens the chat while the command runs gets no card either.
    async with window(daemon) as late:
        await late.send(attach)
        await recv_until(late, named("approval_request"))
        await recv_until(late, named("approval_answered"))
