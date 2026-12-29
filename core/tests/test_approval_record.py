"""Every decided approval is recorded with who decided it, from which device (TD-5421).

Unit level: :func:`approver_of` from the peer kind; the session records the
outcome its resolver gave (approve, deny, always allow, skip all, Stop) and
a timeout as TST Desk's. Daemon level, over real sockets: the window, the
OS notification's button, the CLI, a named phone, a named paired computer
and the legacy remote token each land as their own kind, and the approval
shows in the Audit view with no token, key or address in it.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from tests.machine_helpers import PHONE_PATH, Fleet, ask, window
from tstd.approval_record import TST_DESK, ApprovalDecision, Approver, approver_of
from tstd.autonomy.classifier import DecisionClass
from tstd.daemon import Daemon
from tstd.peer_policy import classify
from tstd.policy import PolicyConfig
from tstd.session import Session
from tstd.tools import Tool

TOKEN = "ghp_" + "C" * 36

# ── Who a connection is ────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("remote", "kind", "features", "device", "via", "expected"),
    [
        (False, None, ["machines", "history", "local_card"], None, None, Approver("window")),
        (False, None, ["local_card"], None, "os_notification", Approver("os_notification")),
        (False, None, ["local_card"], None, "card", Approver("window")),
        (False, None, [], None, None, Approver("cli")),
        # Only the window answers the notification: a CLI saying so is a CLI.
        (False, None, [], None, "os_notification", Approver("cli")),
        (True, "phone", ["machines"], "Pixel", None, Approver("phone", "Pixel")),
        (True, "phone", [], "Pixel", "os_notification", Approver("phone", "Pixel")),
        (True, "machine", ["bridge"], "Studio", None, Approver("paired_computer", "Studio")),
        (True, None, [], None, None, Approver("remote_token")),
        # Review round 2: a hello's bridge feature makes no one a paired computer.
        (True, "phone", ["bridge"], "Pixel", None, Approver("phone", "Pixel")),
        (True, None, ["bridge"], None, None, Approver("remote_token")),
        (False, None, ["bridge"], None, None, Approver("cli")),
        (False, None, ["bridge", "local_card"], None, None, Approver("cli")),
    ],
)
def test_a_connection_is_the_approver_kind_the_daemon_can_tell(
    remote: bool,
    kind: Any,
    features: list[str],
    device: str | None,
    via: Any,
    expected: Approver,
) -> None:
    peer = classify(remote, kind, features)
    device_id = "dev_0123456789ab" if device else None
    assert approver_of(peer, device_id, kind, device, via) == expected


def test_a_device_with_no_record_is_named_by_its_id_and_no_connection_is_tst_desk() -> None:
    peer = classify(True, "phone", [])
    got = approver_of(peer, "dev_0123456789ab", "phone", None)
    assert got == Approver("phone", "dev_0123456789ab")
    assert approver_of(None) == TST_DESK


# ── The session records each way a pending approval ends ──────────────


async def _park(session: Session, call: str) -> asyncio.Task[Any]:
    if session.state == "idle":
        await session.set_state("running")
    task = asyncio.create_task(
        session.request_approval(
            call, Tool(name="shell"), {"command": "ls"}, DecisionClass.B, "ls", "class B"
        )
    )
    for _ in range(200):
        # The card is there a moment before the chat waits for it, and a Stop
        # in between is not for it (TD-5606).
        if session.get_pending_approval(call) and session.state == "awaiting_approval":
            return task
        await asyncio.sleep(0.01)
    raise AssertionError("never parked")


@pytest.fixture
def recorded(tmp_path: Path) -> tuple[Session, list[ApprovalDecision]]:
    session = Session(str(tmp_path))
    found: list[ApprovalDecision] = []
    session.approval_recorder = found.append
    return session, found


async def test_approve_deny_always_allow_and_skip_all_are_recorded_with_who(
    recorded: tuple[Session, list[ApprovalDecision]],
) -> None:
    session, found = recorded
    phone = Approver("phone", "Pixel")
    for call, approved, extra in (
        ("c1", True, {}),
        ("c2", False, {"detail": "not now"}),
        ("c3", True, {"outcome": "always_allowed"}),
    ):
        task = await _park(session, call)
        assert session.resolve_approval(call, approved, by=phone, **extra)
        await task
    task = await _park(session, "c4")
    assert session.resolve_skippable_approvals(Approver("window")) == 1
    await task
    assert [(d.tool_call_id, d.outcome, d.approver, d.reason) for d in found] == [
        ("c1", "approved", phone, None),
        ("c2", "denied", phone, "not now"),
        ("c3", "always_allowed", phone, None),
        ("c4", "skip_all", Approver("window"), None),
    ]


async def test_stop_and_a_timeout_are_recorded(
    recorded: tuple[Session, list[ApprovalDecision]],
) -> None:
    session, found = recorded
    task = await _park(session, "c1")
    await session.stop_turn(by=Approver("cli"))
    await task
    session.acknowledge_stop_turn()
    session.policy = PolicyConfig(approval_timeout_seconds=0.05)
    outcome = await session.request_approval(
        "c2", Tool(name="shell"), {"command": "ls"}, DecisionClass.B, "ls", "class B"
    )
    assert not outcome.approved
    assert [(d.tool_call_id, d.outcome, d.approver) for d in found] == [
        ("c1", "stopped", Approver("cli")),
        ("c2", "timed_out", TST_DESK),
    ]


async def test_a_second_answer_records_nothing(
    recorded: tuple[Session, list[ApprovalDecision]],
) -> None:
    session, found = recorded
    task = await _park(session, "c1")
    assert session.resolve_approval("c1", True, by=Approver("window"))
    assert not session.resolve_approval("c1", False, by=Approver("phone", "Pixel"))
    await task
    assert [(d.outcome, d.approver.kind) for d in found] == [("approved", "window")]


# ── The daemon: every device, end to end ──────────────────────────────


@pytest.fixture
async def daemon(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Daemon]:
    data = tmp_path / "a"
    data.mkdir()
    fleet = Fleet(monkeypatch)
    try:
        yield await fleet.start(data)
    finally:
        await fleet.close()


async def _session(daemon: Daemon, workspace: Path) -> Session:
    async with window(daemon) as ws:
        reply = await ask(ws, {"type": "open_workspace", "path": str(workspace)}, "session_state")
    session = daemon.session_registry.get(str(reply["session_id"]))
    assert session is not None
    return session


async def _decide(
    daemon: Daemon, session: Session, call: str, frame: dict[str, Any], **conn: Any
) -> None:
    task = await _park(session, call)
    async with window(daemon, **conn) as ws:
        await ws.send(json.dumps({"session_id": session.id, "tool_call_id": call, **frame}))
        await asyncio.wait_for(task, 5)


async def test_each_device_is_recorded_as_its_own_kind_and_shown(
    daemon: Daemon, tmp_path: Path
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    session = await _session(daemon, workspace)
    phone_key = daemon.remote_devices.add(f"Pixel {TOKEN}")[1]
    machine_key = daemon.remote_devices.add("Studio", kind="machine")[1]
    card = ["machines", "history", "local_card", "replay_done"]
    approve, deny = {"type": "approve"}, {"type": "deny", "reason": f"no {TOKEN}"}
    notice = {"type": "approve", "via": "os_notification"}
    await _decide(daemon, session, "c-window", approve, features=card)
    await _decide(daemon, session, "c-notice", notice, features=card)
    await _decide(daemon, session, "c-cli", deny)
    await _decide(daemon, session, "c-cli-notice", notice)
    await _decide(daemon, session, "c-phone", approve, token=phone_key, path=PHONE_PATH)
    await _decide(
        daemon, session, "c-machine", deny, features=["bridge"], token=machine_key, path=PHONE_PATH
    )
    remote_token = daemon.ws_server.remote_token
    assert remote_token
    await _decide(daemon, session, "c-legacy", approve, token=remote_token, path=PHONE_PATH)
    frame = {"type": "get_audit_rows", "filters": {"kinds": ["approval"]}}
    async with window(daemon) as ws:
        reply = await ask(ws, frame, "audit_rows")
    rows = {r["tool_call_id"]: r for r in reply["rows"]}
    got = {k: (r["approval_outcome"], r["approver_kind"], r["approver"]) for k, r in rows.items()}
    assert got == {
        "c-window": ("approved", "window", None),
        "c-notice": ("approved", "os_notification", None),
        "c-cli": ("denied", "cli", None),
        "c-cli-notice": ("approved", "cli", None),
        "c-phone": ("approved", "phone", "Pixel [REDACTED]"),
        "c-machine": ("denied", "paired_computer", "Studio"),
        "c-legacy": ("approved", "remote_token", None),
    }
    text = json.dumps(reply)
    assert TOKEN not in text and phone_key not in text and machine_key not in text
    assert remote_token not in text and "127.0.0.1" not in text
    assert rows["c-cli"]["detail"]["reason"] == "no [REDACTED]"
    # The approver filter matches the kind and the name.
    for wanted, calls in (("phone", {"c-phone"}), ("Studio", {"c-machine"})):
        frame = {"type": "get_audit_rows", "filters": {"kinds": ["approval"], "approver": wanted}}
        async with window(daemon) as ws:
            reply = await ask(ws, frame, "audit_rows")
        assert {r["tool_call_id"] for r in reply["rows"]} == calls


async def test_a_bridge_feature_does_not_make_a_client_a_paired_computer(
    daemon: Daemon, tmp_path: Path
) -> None:
    """Review round 2: the kind is the authenticated device record's, never a hello feature."""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    session = await _session(daemon, workspace)
    phone_key = daemon.remote_devices.add("Pixel")[1]
    remote_token = daemon.ws_server.remote_token
    assert remote_token
    approve, bridge = {"type": "approve"}, ["bridge"]
    await _decide(
        daemon, session, "c-phone", approve, features=bridge, token=phone_key, path=PHONE_PATH
    )
    await _decide(
        daemon, session, "c-legacy", approve, features=bridge, token=remote_token, path=PHONE_PATH
    )
    await _decide(daemon, session, "c-cli", approve, features=bridge)
    frame = {"type": "get_audit_rows", "filters": {"kinds": ["approval"]}}
    async with window(daemon) as ws:
        reply = await ask(ws, frame, "audit_rows")
    got = {r["tool_call_id"]: (r["approver_kind"], r["approver"]) for r in reply["rows"]}
    assert got == {
        "c-phone": ("phone", "Pixel"),
        "c-legacy": ("remote_token", None),
        "c-cli": ("cli", None),
    }


async def test_skip_all_and_stop_are_recorded_as_the_connection_that_sent_them(
    daemon: Daemon, tmp_path: Path
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    session = await _session(daemon, workspace)
    task = await _park(session, "c-stop")
    async with window(daemon) as ws:
        await ws.send(json.dumps({"type": "stop_turn", "session_id": session.id}))
        await asyncio.wait_for(task, 5)
    session.acknowledge_stop_turn()
    task = await _park(session, "c-skip")
    async with window(daemon, ["local_card"]) as ws:
        await ask(ws, {"type": "set_skip_all_approvals", "enabled": True}, "setup_state")
        await asyncio.wait_for(task, 5)
        reply = await ask(
            ws, {"type": "get_audit_rows", "filters": {"kinds": ["approval"]}}, "audit_rows"
        )
        await ask(ws, {"type": "set_skip_all_approvals", "enabled": False}, "setup_state")
    got = {r["tool_call_id"]: (r["decision"], r["approver_kind"]) for r in reply["rows"]}
    assert got == {"c-stop": ("stopped", "cli"), "c-skip": ("skip_all", "window")}
