"""Who may set a chat to work freely, and what stands above it (TD-5586)."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.free_chats import cards, desk, ended, lines, parked
from tests.machine_helpers import PHONE_PATH, ask, eventually, window
from tests.test_cap_enforcement import _Cost
from tests.test_delegate import _bind_runtime, _parent_dispatcher, _workspace
from tests.test_managed_daemon import ACTIVE, WHERE, start
from tests.test_mcp_peer import _drain, _fresh, _pair
from tests.test_peer_policy import (
    LOOPBACK_PLAIN,
    MACHINE,
    PHONE_PLAIN,
    PHONE_VIEWER,
    PLAIN_REMOTE,
    VIEWER,
    _code,
    _msg,
)
from tstd.boundary_config import BoundaryConfig, CapsSection
from tstd.chat_permissions import works_freely
from tstd.config import ModelConfig
from tstd.mock import MockProvider, Script
from tstd.peer_policy import MACHINE_PEER_VERBS, check
from tstd.phone_verbs import required_capability
from tstd.session import Session
from tstd.tools.delegate import run_worker_child

__all__ = ["lines", "start"]

GRANT = {"type": "set_phone_permission", "capability": "approval_switches", "enabled": True}
GRANTED = frozenset({"approval_switches"})
CALL = {"session_id": "s", "tool_call_id": "c"}


# ── Phones and other computers ─────────────────────────────────────────


@pytest.mark.parametrize(
    ("kind", "fields"),
    [
        ("set_permissions", {"session_id": "s", "permissions": "free"}),
        ("always_allow_tool", CALL),
    ],
)
def test_a_phone_needs_the_right_and_another_computer_never_has_it(
    kind: str, fields: dict[str, Any]
) -> None:
    msg = _msg(kind, **fields)
    assert required_capability(msg) == "approval_switches"
    for phone in (PHONE_VIEWER, PHONE_PLAIN):
        assert _code(check(msg, phone, bridged=False)) == "phone_permission_off"
        assert check(msg, phone, bridged=False, grants=GRANTED) is None
    assert kind not in MACHINE_PEER_VERBS
    assert _code(check(msg, MACHINE, bridged=False, grants=GRANTED)) == "not_allowed"
    assert _code(check(msg, PLAIN_REMOTE, bridged=False, grants=GRANTED)) == "phone_permission_off"
    for own in (LOOPBACK_PLAIN, VIEWER):
        assert check(msg, own, bridged=False) is None


def test_asking_again_needs_no_right() -> None:
    msg = _msg("set_permissions", session_id="s", permissions="ask")
    assert required_capability(msg) is None
    for peer in (PHONE_VIEWER, PHONE_PLAIN, PLAIN_REMOTE, LOOPBACK_PLAIN):
        assert check(msg, peer, bridged=False) is None, peer
    # Another computer's window does not steer this one's questions either way.
    assert _code(check(msg, MACHINE, bridged=False)) == "not_allowed"


@pytest.mark.usefixtures("lines")
async def test_from_a_phone(tmp_path: Path) -> None:
    """Without the right nothing changes, not even by a new chat; with it the computer is told."""
    folder = tmp_path / "project"
    folder.mkdir()
    async with desk(tmp_path / "data") as d:
        chat = await d.chat(folder)
        free = {"type": "set_permissions", "session_id": chat.id, "permissions": "free"}
        phone, _ = await _pair(d.daemon)
        await ask(phone, {"type": "attach", "session_id": chat.id, "from_seq": 1}, "tier_state")
        refused = await _fresh(phone, free, "chat_permissions")
        assert refused["code"] == "phone_permission_off" and chat.permissions == "ask"

        await d.set(chat, "free")
        key = d.daemon.remote_devices.add("Pixel 9", kind="phone")[1]
        opened = {"type": "open_workspace", "path": str(folder)}
        async with window(d.daemon, ["machines"], token=key, path=PHONE_PATH) as viewer:
            mine = await ask(viewer, opened, "session_state")
            assert d.session(mine["session_id"]).permissions == "ask"
            await ask(d.ws, GRANT, "setup_state")
            await _drain(d.ws)
            mine = await ask(viewer, opened, "session_state")
            assert d.session(mine["session_id"]).permissions == "free"

        assert (await _fresh(phone, {**free, "permissions": "ask"}, "chat_permissions"))[
            "permissions"
        ] == "ask"
        assert [e for e in await _drain(d.ws) if e["type"] == "phone_change"] == []
        await _fresh(phone, free, "chat_permissions")
        assert chat.permissions == "free"
        told = [e for e in await _drain(d.ws) if e["type"] == "phone_change"]
        assert [(e["device_name"], e["capability"], e["summary"]) for e in told] == [
            (
                "Pixel 8",
                "approval_switches",
                "set a chat to work freely: it no longer asks before it acts.",
            )
        ]
        await phone.close()


# ── What stands above the choice ───────────────────────────────────────


async def test_a_computer_set_up_to_ask_keeps_asking(
    start: Callable[[str], Any], tmp_path: Path
) -> None:
    """``policy.skip_all: false`` closes it: one chat at a time would be the way around."""
    daemon = await start(ACTIVE)
    folder = tmp_path / "project"
    folder.mkdir()
    async with window(daemon, ["machines"]) as ws:
        opened = await ask(ws, {"type": "open_workspace", "path": str(folder)}, "session_state")
        chat = daemon.session_registry.get(opened["session_id"])
        frame = {"type": "set_permissions", "session_id": chat.id, "permissions": "free"}
        refused = await ask(ws, frame, "chat_permissions")
        assert refused["code"] == "managed_by_policy" and str(WHERE) in refused["message"]
        assert chat.permissions == "ask"
        job = {
            "type": "save_job",
            "workspace": str(folder),
            "instruction": "x",
            "cadence": "every 2 hours",
            "deliver_to": "window",
        }
        refused = await ask(ws, {**job, "permissions": "free"}, "job_list")
        assert refused["code"] == "managed_by_policy"
        assert (await ask(ws, {**job, "permissions": "ask"}, "job_list"))["type"] == "job_list"
        # A choice from before the policy came stops at once.
        chat.permissions = "free"
        assert not works_freely(chat, daemon.config)


@pytest.fixture
def newer(monkeypatch: pytest.MonkeyPatch) -> Callable[[ModelConfig], None]:
    """A config that holds a policy key this build cannot read."""

    def close(config: ModelConfig) -> None:
        monkeypatch.setattr(type(config), "policy_closed", property(lambda _: True))

    return close


@pytest.mark.usefixtures("lines")
async def test_a_newer_versions_setting_holds_it(
    tmp_path: Path, newer: Callable[[ModelConfig], None]
) -> None:
    folder = tmp_path / "project"
    folder.mkdir()
    async with desk(tmp_path / "data") as d:
        chat = await d.chat(folder)
        await d.set(chat, "free")
        newer(d.daemon.config)
        assert (await d.set(chat, "free"))["code"] == "closed_by_newer_data"
        assert (await d.chat(folder)).permissions == "ask"
        await chat.add_user_message("run touch closed.txt")
        await parked(chat)
        assert not (folder / "closed.txt").exists()


# ── Typed limits ───────────────────────────────────────────────────────


@pytest.mark.usefixtures("lines")
async def test_a_typed_limit_pauses_a_chat_that_works_freely(tmp_path: Path) -> None:
    """The switch for all chats lifts it, as before; the choice for one chat does not."""
    folder = tmp_path / "project"
    folder.mkdir()
    async with desk(tmp_path / "data") as d:
        chat = await d.chat(folder)
        await d.set(chat, "free")
        chat.boundary_config = BoundaryConfig(caps=CapsSection(max_iterations=1))
        await chat.add_user_message("run touch limit.txt")
        await eventually(lambda: chat.state == "paused", within=20)
        assert (folder / "limit.txt").exists() and cards(chat) == []
        await chat.cancel()

        other = await d.chat(folder)
        await ask(d.ws, {"type": "set_skip_all_approvals", "enabled": True}, "setup_state")
        other.boundary_config = BoundaryConfig(caps=CapsSection(max_iterations=1))
        await other.add_user_message("run touch lifted.txt")
        await ended(other)
        assert (folder / "lifted.txt").exists()


@pytest.mark.parametrize("limit", ["max_iterations", "spend_usd"])
async def test_a_helper_of_a_free_chat_keeps_the_limit(tmp_path: Path, limit: str) -> None:
    ws = _workspace(tmp_path)
    parent = Session(str(ws))
    parent.boundary_config.caps = CapsSection.model_validate({limit: 3})
    dispatcher = _parent_dispatcher(ws)
    dispatcher.works_freely_fn = lambda: True
    mock = MockProvider(default=Script(kind="text", content="should not run"))
    runtime = _bind_runtime(parent, dispatcher, mock)
    runtime.iterations = 3
    if limit == "spend_usd":
        parent.cost_tracker = _Cost()  # type: ignore[assignment]

    summary = await run_worker_child(parent=parent, task="go")

    assert "cap exceeded" in summary and mock.calls == []


async def test_a_helper_of_a_free_chat_asks_no_more_than_the_chat(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    parent = Session(str(ws))
    dispatcher = _parent_dispatcher(ws)
    asked: list[str] = []

    async def handler(call_id: str, *_: Any) -> Any:
        asked.append(call_id)
        raise AssertionError("asked")

    dispatcher.approval_handler = handler
    dispatcher.works_freely_fn = lambda: True
    run = Script(
        kind="tool_call",
        tool_name="shell",
        tool_arguments=json.dumps({"command": "touch by-helper"}),
    )
    done = Script(kind="text", content="helper done")
    met = Script(kind="text", content="Goal: met")
    mock = MockProvider(sequences={"test-worker": [run, done, met]}, default=met)
    _bind_runtime(parent, dispatcher, mock)
    assert await run_worker_child(parent=parent, task="go") == "helper done"
    assert asked == [] and (ws / "by-helper").exists()
