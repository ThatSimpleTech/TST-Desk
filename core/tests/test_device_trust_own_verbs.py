"""TD-5441: a full-trust device and the computer's own verbs, over the wire.

The owner's ask was "full and complete access", so a device with full
trust is treated like the window for the computer's own verbs too:
Configuration, the audit log, folder trust, a project's own config and
drain. The four messages that give access (full trust itself, phone
permissions, pairing another computer, minting a pairing code) are refused
from every device, full trust included; a full-trust device can still run a
program here that does what the window does. An ordinary phone is refused
all of them, as before.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from tests.machine_helpers import eventually, recv_until, window
from tests.test_add_model import _ask, _stop
from tests.test_mcp_peer import _drain, _fresh
from tests.test_models_on_phone import PHONE, _seeded
from tstd import peer_policy
from tstd.peer_policy import FULL_TRUST_REFUSAL
from tstd.workspace_trust import read_view

CONFIG_EDIT = {"type": "set_config_value", "path": ["workflow", "max_parallel"], "value": 6}
DRAIN = {"type": "drain", "timeout_s": 0, "hold_s": 5}
RELEASE = {"type": "drain", "timeout_s": 0, "hold_s": 0}
AUDIT = {"type": "get_audit_rows", "filters": {}}
GRANTS = [
    {"type": "set_device_trust", "device_id": "dev_0123456789ab", "full_trust": True},
    {"type": "set_phone_permission", "capability": "mcp_servers", "enabled": True},
    {"type": "add_machine", "host": "100.64.1.5", "port": 39079, "code": "ABCD-2345"},
    {"type": "start_pairing"},
]
# What the window sends in its hello; the phone build sends the same.
FEATURES = ["machines", "history", "local_card", "replay_done"]


def _trust(device_id: str, on: bool) -> dict[str, Any]:
    return {"type": "set_device_trust", "device_id": device_id, "full_trust": on}


async def _refused(device: Any, msg: dict[str, Any]) -> dict[str, Any]:
    await _drain(device)
    reply = await _ask(device, msg, "error")
    assert reply["type"] == "error", reply
    return reply


async def _connect(stack: contextlib.AsyncExitStack, daemon: Any, key: str) -> Any:
    """A paired device's key on the remote listener, asking what the UI asks for."""
    return await stack.enter_async_context(window(daemon, FEATURES, token=key, path=PHONE))


def _no_machine_dialled(daemon: Any, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Pairing a computer would dial out; record it instead, so a test can say it never did."""
    calls: list[Any] = []
    monkeypatch.setattr(daemon.hub.bridge, "start_add", lambda *a, **k: calls.append(a) or None)
    return calls


async def _ordinary_is_refused(device: Any, project: Path) -> None:
    for msg in ({"type": "get_config_editor"}, CONFIG_EDIT, AUDIT, DRAIN):
        assert (await _refused(device, msg))["code"] == "loopback_only", msg
    revoke = {"type": "revoke_folder_trust", "folder": str(project)}
    assert (await _refused(device, revoke))["code"] == "loopback_only"


async def test_configuration_audit_log_and_drain_as_the_window(tmp_path: Path) -> None:
    daemon, task, ws = await _seeded(tmp_path)
    summary, key = daemon.remote_devices.add("Pixel 8")
    project = tmp_path / "project"
    try:
        async with contextlib.AsyncExitStack() as stack:
            device = await _connect(stack, daemon, key)
            await _ordinary_is_refused(device, project)
            assert daemon.config.workflow.max_parallel != 6

            await _fresh(ws, _trust(summary.id, True))
            view = await _fresh(device, {"type": "get_config_editor"}, "config_editor")
            assert view["type"] == "config_editor", view
            edited = await _fresh(device, CONFIG_EDIT, "config_editor")
            assert edited["type"] == "config_editor", edited
            assert daemon.config.workflow.max_parallel == 6
            rows = await _fresh(device, AUDIT, "audit_rows")
            assert rows["type"] == "audit_rows", rows
            held = await _fresh(device, DRAIN, "drain_result")
            assert held["type"] == "drain_result" and held["drained"] is True, held
            released = await _fresh(device, RELEASE, "drain_result")
            assert released["type"] == "drain_result", released

            await _fresh(ws, _trust(summary.id, False))
            await _ordinary_is_refused(device, project)
    finally:
        await _stop(task, ws)


async def _open_and_attach(device: Any, project: Path) -> tuple[str, list[dict[str, Any]]]:
    opened = await _fresh(device, {"type": "open_workspace", "path": str(project)}, "session_state")
    sid = str(opened["session_id"])
    await device.send(json.dumps({"type": "attach", "session_id": sid, "from_seq": 1}))
    frames: list[dict[str, Any]] = []

    def seen(frame: dict[str, Any]) -> bool:
        frames.append(frame)
        return frame.get("type") == "boundary_update"

    await recv_until(device, seen)
    frames.extend(await _drain(device))
    return sid, frames


def _decide(sid: str, project: Path) -> dict[str, Any]:
    digest = hashlib.sha256((project / "AGENTS.md").read_bytes()).hexdigest()
    return {
        "type": "decide_folder_trust",
        "session_id": sid,
        "trust": True,
        "shown": {"AGENTS.md": digest},
    }


def _decided(frame: dict[str, Any]) -> bool:
    return frame.get("type") == "error" or (
        frame.get("type") == "boundary_update" and frame.get("folder_trust") is None
    )


@pytest.mark.folder_trust
async def test_folder_trust_as_the_window(tmp_path: Path) -> None:
    daemon, task, ws = await _seeded(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    (project / "AGENTS.md").write_text("Be brief.\nDB_PASSWORD=hunter22\n", encoding="utf-8")
    summary, key = daemon.remote_devices.add("Pixel 8")
    try:
        # An ordinary phone gets the redacted card only, and cannot decide.
        async with contextlib.AsyncExitStack() as stack:
            device = await _connect(stack, daemon, key)
            sid, frames = await _open_and_attach(device, project)
            assert not any(f["type"] == "folder_trust_local" for f in frames)
            assert "hunter22" not in json.dumps(frames)
            assert (await _refused(device, _decide(sid, project)))["code"] == "loopback_only"
        assert not daemon.folder_trust.allows(str(project), "instructions")

        # With full trust it is shown the folder's own text, as the window is,
        # and may trust the folder and take that back.
        await _fresh(ws, _trust(summary.id, True))
        async with contextlib.AsyncExitStack() as stack:
            device = await _connect(stack, daemon, key)
            sid, frames = await _open_and_attach(device, project)
            local = [f for f in frames if f["type"] == "folder_trust_local"]
            assert local and "hunter22" in json.dumps(local[0]), [f["type"] for f in frames]
            await device.send(json.dumps(_decide(sid, project)))
            decided = await recv_until(device, _decided)
            assert decided["type"] == "boundary_update", decided
            assert daemon.folder_trust.allows(str(project), "instructions")
            revoke = {"type": "revoke_folder_trust", "folder": str(project)}
            revoked = await _fresh(device, revoke)
            assert revoked["type"] == "setup_state", revoked
            assert not daemon.folder_trust.allows(str(project), "instructions")
    finally:
        await _stop(task, ws)


async def test_the_four_granting_messages_are_refused_from_every_device(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    daemon, task, ws = await _seeded(tmp_path)
    dialled = _no_machine_dialled(daemon, monkeypatch)
    mine, mine_key = daemon.remote_devices.add("Mine")
    _, other_key = daemon.remote_devices.add("Other")
    try:
        async with contextlib.AsyncExitStack() as stack:
            trusted = await _connect(stack, daemon, mine_key)
            ordinary = await _connect(stack, daemon, other_key)
            await _fresh(ws, _trust(mine.id, True))
            for msg in GRANTS:
                reply = await _refused(trusted, msg)
                assert (reply["code"], reply["message"]) == ("loopback_only", FULL_TRUST_REFUSAL)
                assert (await _refused(ordinary, msg))["code"] == "loopback_only", msg
        assert not any(state.enabled for state in daemon.phone_store.states().values())
        assert not daemon.pairing.active
        assert dialled == [] and len(daemon.hub.registry) == 0
        assert [
            d.id for d in daemon.remote_devices.summaries() if daemon.device_trust.holds(d.id)
        ] == [mine.id]
    finally:
        await _stop(task, ws)


async def test_each_grant_is_refused_again_past_the_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the policy's list emptied, the handlers still refuse a full-trust device."""
    daemon, task, ws = await _seeded(tmp_path)
    dialled = _no_machine_dialled(daemon, monkeypatch)
    summary, key = daemon.remote_devices.add("Pixel 8")
    try:
        async with contextlib.AsyncExitStack() as stack:
            device = await _connect(stack, daemon, key)
            await _fresh(ws, _trust(summary.id, True))
            monkeypatch.setattr(peer_policy, "GRANTING_VERBS", frozenset())
            for msg in GRANTS:
                reply = await _refused(device, msg)
                assert reply["code"] == "loopback_only", (msg, reply)
        assert not any(state.enabled for state in daemon.phone_store.states().values())
        assert not daemon.pairing.active
        assert dialled == [] and len(daemon.hub.registry) == 0
    finally:
        await _stop(task, ws)


async def test_removing_devices_and_computers_as_the_window(tmp_path: Path) -> None:
    """Taking access away is not giving it: a full-trust device may remove another device."""
    daemon, task, ws = await _seeded(tmp_path)
    mine, mine_key = daemon.remote_devices.add("Mine")
    other, other_key = daemon.remote_devices.add("Other")
    try:
        async with contextlib.AsyncExitStack() as stack:
            ordinary = await _connect(stack, daemon, other_key)
            remove_mine = {"type": "remove_remote_device", "device_id": mine.id}
            assert (await _refused(ordinary, remove_mine))["code"] == "loopback_only"
            trusted = await _connect(stack, daemon, mine_key)
            await _fresh(ws, _trust(mine.id, True))
            await _drain(trusted)
            await trusted.send(json.dumps({"type": "remove_remote_device", "device_id": other.id}))
            await recv_until(trusted, lambda f: f.get("type") in ("setup_state", "error"))
            assert other.id not in daemon.remote_devices
            assert mine.id in daemon.remote_devices
            cancelled = await _fresh(trusted, {"type": "cancel_pairing"})
            assert cancelled["type"] == "setup_state", cancelled
    finally:
        await _stop(task, ws)


async def test_a_projects_own_config_as_the_window(tmp_path: Path) -> None:
    """trust_workspace_config (TD-5113) is opened too, and disclosed (review round 1)."""
    daemon, task, ws = await _seeded(tmp_path)
    project = tmp_path / "project"
    (project / ".tst").mkdir(parents=True)
    loosening = "policy:\n  rules:\n    - {tool: shell, args: 'make *', effect: auto}\n"
    (project / ".tst" / "config.yaml").write_text(loosening, encoding="utf-8")
    summary, key = daemon.remote_devices.add("Pixel 8")
    try:
        async with contextlib.AsyncExitStack() as stack:
            device = await _connect(stack, daemon, key)
            opened = await _fresh(
                device, {"type": "open_workspace", "path": str(project)}, "session_state"
            )
            sha = read_view(str(project), daemon.workspace_trust).sha256
            assert (
                sha is not None
                and read_view(str(project), daemon.workspace_trust).state != "trusted"
            )
            trust = {
                "type": "trust_workspace_config",
                "session_id": opened["session_id"],
                "sha256": sha,
                "trust": True,
            }
            assert (await _refused(device, trust))["code"] == "loopback_only"
            assert read_view(str(project), daemon.workspace_trust).state != "trusted"

            await _fresh(ws, _trust(summary.id, True))
            await _drain(device)
            await device.send(json.dumps(trust))
            await eventually(
                lambda: read_view(str(project), daemon.workspace_trust).state == "trusted"
            )
    finally:
        await _stop(task, ws)
