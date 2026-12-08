"""TD-5441: full trust over the wire, from either listener.

A paired device is refused the never-list (TD-5301) and every opt-in verb
until the person at the computer gives it full trust; then the same
device is allowed each of them, and refused again once it is taken away.
Only the computer can give it. A device key works on the loopback listener
too, as that device: under its own rules, never as the window.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

import pytest
from websockets.asyncio.client import connect

from tests.test_add_model import _ask, _stop
from tests.test_mcp_peer import _drain, _fresh, _pair
from tests.test_models_on_phone import _phone as _legacy_token_client
from tests.test_models_on_phone import _seeded
from tstd import data_version
from tstd.data_version import NewerData
from tstd.hub import OWN_TRUST_FIELD
from tstd.phone_never import COMPUTER_ONLY, KEY_ELSEWHERE, MAIL_PASSWORD
from tstd.protocol import PROTOCOL_VERSION

MAIL = {"type": "set_email_notify", "enabled": True, "host": "smtp.first.example", "username": "me"}
MAIL_MOVED = {**MAIL, "host": "smtp.elsewhere.example"}
KEY_MOVED = {
    "type": "set_credential",
    "name": "OpenRouter",
    "credential": "openrouter",
    "base_url": "https://elsewhere.example/v1",
}
SERVER = {"type": "set_mcp_server", "id": "walk", "transport": "stdio", "command": ["true"]}
RELEASE = {"type": "set_cu_kill", "killed": False}
ENGAGE = {"type": "set_cu_kill", "killed": True}


def _trust(device_id: str, on: bool) -> dict[str, Any]:
    return {"type": "set_device_trust", "device_id": device_id, "full_trust": on}


async def _loopback_device(daemon: Any, key: str) -> Any:
    """A device key presented on the loopback listener (``/``, not ``/phone``)."""
    ws = await connect(f"ws://127.0.0.1:{daemon.ws_server.port}/")
    await ws.send(json.dumps({"type": "hello", "token": key, "version": PROTOCOL_VERSION}))
    ack = json.loads(await ws.recv())
    assert ack["type"] == "hello_ack", ack
    return ws


async def _refused(device: Any, msg: dict[str, Any]) -> dict[str, Any]:
    await _drain(device)
    reply = await _ask(device, msg, "error")
    assert reply["type"] == "error", reply
    return reply


async def _engaged(window: Any) -> None:
    state = await _fresh(window, ENGAGE, "cu_kill_state")
    assert state["killed"] is True


async def _assert_ordinary(device: Any, window: Any, daemon: Any) -> None:
    """Each never-list act and an opt-in verb, refused as for any paired phone."""
    await _engaged(window)
    assert (await _refused(device, RELEASE))["message"] == COMPUTER_ONLY
    assert (await _refused(device, {"type": "shutdown"}))["code"] == "loopback_only"
    assert (await _refused(device, MAIL_MOVED))["message"] == MAIL_PASSWORD
    assert (await _refused(device, KEY_MOVED))["message"] == KEY_ELSEWHERE
    assert (await _refused(device, SERVER))["code"] == "phone_permission_off"
    assert daemon.config.notify.email.host == "smtp.first.example"
    assert daemon.config.credentials["openrouter"].base_url == "https://openrouter.ai/api/v1"
    assert "walk" not in daemon.config.mcp.servers


async def _assert_full_trust(device: Any, window: Any, daemon: Any) -> None:
    """The same acts from the same device, allowed."""
    await _engaged(window)
    released = await _fresh(device, RELEASE, "cu_kill_state")
    assert released["killed"] is False, released
    done = await _fresh(device, MAIL_MOVED)
    assert done["type"] == "setup_state", done
    assert daemon.config.notify.email.host == "smtp.elsewhere.example"
    done = await _fresh(device, KEY_MOVED)
    assert done["type"] == "setup_state", done
    assert daemon.config.credentials["openrouter"].base_url == "https://elsewhere.example/v1"
    done = await _fresh(device, SERVER)
    assert done["type"] == "setup_state", done
    assert "walk" in daemon.config.mcp.servers


async def _reset(window: Any, daemon: Any) -> None:
    """Back to the starting point, from the computer."""
    await _fresh(window, MAIL)
    await _fresh(window, {**KEY_MOVED, "base_url": "https://openrouter.ai/api/v1"})
    await _fresh(window, {"type": "delete_mcp_server", "id": "walk"})
    assert daemon.config.notify.email.host == "smtp.first.example"


@pytest.mark.parametrize("listener", ["remote", "loopback"])
async def test_given_at_the_computer_allowed_then_taken_away(tmp_path: Path, listener: str) -> None:
    daemon, task, window = await _seeded(tmp_path)
    if listener == "remote":
        device, device_id = await _pair(daemon)
    else:
        summary, key = daemon.remote_devices.add("Pixel 8")
        device, device_id = await _loopback_device(daemon, key), summary.id
    try:
        await _fresh(window, MAIL)
        await _assert_ordinary(device, window, daemon)

        granted = await _fresh(window, _trust(device_id, True))
        (row,) = granted["remote_devices"]
        assert row["full_trust"] is True and row["full_trust_since"]
        await _assert_full_trust(device, window, daemon)

        await _reset(window, daemon)
        revoked = await _fresh(window, _trust(device_id, False))
        assert revoked["remote_devices"][0]["full_trust"] is False
        await _assert_ordinary(device, window, daemon)
    finally:
        await device.close()
        await _stop(task, window)


@pytest.mark.parametrize("listener", ["remote", "loopback"])
async def test_a_full_trust_device_may_shut_the_daemon_down(
    tmp_path: Path, listener: str, caplog: pytest.LogCaptureFixture
) -> None:
    daemon, task, window = await _seeded(tmp_path)
    if listener == "remote":
        device, device_id = await _pair(daemon)
    else:
        summary, key = daemon.remote_devices.add("Pixel 8")
        device, device_id = await _loopback_device(daemon, key), summary.id
    try:
        assert (await _refused(device, {"type": "shutdown"}))["code"] == "loopback_only"
        await asyncio.sleep(0.2)
        assert not task.done()
        await _fresh(window, _trust(device_id, True))
        await _drain(device)
        with caplog.at_level(logging.WARNING, logger="tstd.hub"):
            await device.send(json.dumps({"type": "shutdown"}))
            await asyncio.wait_for(asyncio.shield(task), 15)
        # The daemon log says full trust let it through, naming the device.
        used = [r for r in caplog.records if r.getMessage().startswith("full-trust device")]
        assert [getattr(r, "extra_fields", {}) for r in used] == [
            {"device_id": device_id, "verb": "shutdown"}
        ]
    finally:
        await device.close()
        await _stop(task, window)


async def test_no_device_can_send_the_grant_message(tmp_path: Path) -> None:
    daemon, task, window = await _seeded(tmp_path)
    trusted, trusted_id = await _pair(daemon, "Mine")
    other, other_id = await _pair(daemon, "Other")
    machine, machine_id = await _pair(daemon, "tower", kind="machine")
    try:
        await _fresh(window, _trust(trusted_id, True))
        for sender in (trusted, other, machine):
            for target in (trusted_id, other_id, machine_id):
                for on in (True, False):
                    reply = await _refused(sender, _trust(target, on))
                    assert reply["code"] == "loopback_only", reply
        assert daemon.device_trust.holds(trusted_id)
        assert not daemon.device_trust.holds(other_id)
        assert not daemon.device_trust.holds(machine_id)
        # The local window CAN grant full trust to a paired machine (TD-5441),
        # while unknown device ids remain refused.
        granted = await _fresh(window, _trust(machine_id, True))
        assert granted["type"] == "setup_state"
        assert daemon.device_trust.holds(machine_id)
        refused = await _fresh(window, _trust("dev_000000000000", True))
        assert (refused["type"], refused["code"]) == ("error", "bad_request")
    finally:
        for ws in (trusted, other, machine):
            await ws.close()
        await _stop(task, window)


async def test_a_machine_peer_can_be_granted_full_trust(tmp_path: Path) -> None:
    """A paired machine peer is restricted until explicitly granted full trust."""
    daemon, task, window = await _seeded(tmp_path)
    machine, machine_id = await _pair(daemon, "tower", kind="machine")
    try:
        assert not daemon.device_trust.holds(machine_id)
        for msg in (RELEASE, SERVER, {"type": "shutdown"}):
            reply = await _refused(machine, msg)
            assert reply["code"] in ("loopback_only", "not_allowed"), reply
        # Granting full trust from the local window lifts the restriction.
        await _fresh(window, _trust(machine_id, True))
        assert daemon.device_trust.holds(machine_id)
        # Full-trust machine still cannot self-grant or grant others.
        reply = await _refused(machine, _trust(machine_id, False))
        assert reply["code"] == "loopback_only", reply
    finally:
        await machine.close()
        await _stop(task, window)


async def test_each_device_reads_its_own_trust_and_never_the_list(tmp_path: Path) -> None:
    daemon, task, window = await _seeded(tmp_path)
    trusted, trusted_id = await _pair(daemon, "Mine")
    other, _ = await _pair(daemon, "Other")
    try:
        await _drain(trusted)
        await _fresh(window, _trust(trusted_id, True))
        # The trusted device is told at once, without asking.
        pushed = [e for e in await _drain(trusted) if e["type"] == "setup_state"]
        assert pushed and pushed[-1][OWN_TRUST_FIELD] is True
        mine = await _fresh(trusted, {"type": "get_setup_state"})
        theirs = await _fresh(other, {"type": "get_setup_state"})
        assert mine[OWN_TRUST_FIELD] is True and theirs[OWN_TRUST_FIELD] is False
        assert "remote_devices" not in mine and "remote_devices" not in theirs
        own = await _fresh(window, {"type": "get_setup_state"})
        assert own[OWN_TRUST_FIELD] is False
        rows = {d["name"]: d for d in own["remote_devices"]}
        assert rows["Mine"]["full_trust"] is True and rows["Other"]["full_trust"] is False
        # A frame meant for every phone carries no device's own trust.
        await _drain(other)
        await _fresh(window, {"type": "set_preset_label", "name": "local", "label": "Here"})
        heard = [e for e in await _drain(other) if e["type"] == "setup_state"]
        assert heard and all(OWN_TRUST_FIELD not in e for e in heard)
    finally:
        await trusted.close()
        await other.close()
        await _stop(task, window)


async def test_removing_the_device_takes_its_trust_and_its_connections(tmp_path: Path) -> None:
    daemon, task, window = await _seeded(tmp_path)
    summary, key = daemon.remote_devices.add("Pixel 8")
    device = await _loopback_device(daemon, key)
    try:
        await _fresh(window, _trust(summary.id, True))
        assert daemon.device_trust.holds(summary.id)
        await window.send(json.dumps({"type": "remove_remote_device", "device_id": summary.id}))
        await asyncio.wait_for(device.wait_closed(), 5)
        assert not daemon.device_trust.holds(summary.id)
        assert summary.id not in daemon.device_trust._records
        # The removed key is refused on loopback, as on the remote listener.
        for path in ("/", "/phone"):
            async with connect(f"ws://127.0.0.1:{daemon.ws_server.port}{path}") as ws:
                await ws.send(
                    json.dumps({"type": "hello", "token": key, "version": PROTOCOL_VERSION})
                )
                assert json.loads(await ws.recv())["code"] == "auth_failed"
        # Pairing again starts without it.
        again, again_key = daemon.remote_devices.add("Pixel 8")
        assert not daemon.device_trust.holds(again.id)
        fresh = await _loopback_device(daemon, again_key)
        await _engaged(window)
        assert (await _refused(fresh, RELEASE))["message"] == COMPUTER_ONLY
        await fresh.close()
    finally:
        await device.close()
        await _stop(task, window)


async def test_the_window_token_is_unchanged(tmp_path: Path) -> None:
    """The port-file token is still the window: loopback, no device, every verb of its own."""
    daemon, task, window = await _seeded(tmp_path)
    try:
        (conn,) = [c for c in daemon.ws_server._handshaken]
        view = daemon.ws_server.peer_view(conn)
        assert view.loopback and not view.phone and not view.remote
        assert daemon.ws_server.device_of(conn) is None
        await _engaged(window)
        released = await _fresh(window, RELEASE, "cu_kill_state")
        assert released["killed"] is False
        state = await _fresh(window, {"type": "get_setup_state"})
        assert state["type"] == "setup_state" and "remote_devices" in state
    finally:
        await _stop(task, window)


# ── review round 1 ───────────────────────────────────────────────────


async def test_doctor_names_devices_only_where_the_device_list_is_shown(tmp_path: Path) -> None:
    """The full-trust row named every device; it reached any phone (review round 1)."""
    daemon, task, window = await _seeded(tmp_path)
    trusted, trusted_id = await _pair(daemon, "Mine")
    ordinary, ordinary_id = await _pair(daemon, "Other")
    legacy = await _legacy_token_client(daemon)
    try:
        await _fresh(window, _trust(trusted_id, True))
        for who, expect_named in (
            (window, True),
            (trusted, True),
            (ordinary, False),
            (legacy, False),
        ):
            report = await _fresh(who, {"type": "run_diagnostics"}, "diagnostics_report")
            assert report["type"] == "diagnostics_report", report
            rows = [c for c in report["checks"] if c["name"] == "device_full_trust"]
            if expect_named:
                (row,) = rows
                assert "Mine" in row["detail"] and trusted_id in row["detail"]
                assert ordinary_id not in row["detail"]
            else:
                assert rows == []
                assert trusted_id not in json.dumps(report) and "Mine" not in json.dumps(report)
    finally:
        for ws in (trusted, ordinary, legacy):
            await ws.close()
        await _stop(task, window)


async def test_a_newer_versions_file_is_device_trust_failed(tmp_path: Path) -> None:
    """NewerFile is a ValueError: it was caught as a bad ask (review round 1)."""
    daemon, task, window = await _seeded(tmp_path)
    summary, _ = daemon.remote_devices.add("Pixel 8")
    path = daemon.data_dir / "device-trust.yaml"
    path.write_text("version: 2\ndevices: {}\n", encoding="utf-8")
    try:
        refused = await _fresh(window, _trust(summary.id, True))
        assert (refused["type"], refused["code"]) == ("error", "device_trust_failed"), refused
        assert "newer TST Desk" in refused["message"]
        assert path.read_text(encoding="utf-8") == "version: 2\ndevices: {}\n"
    finally:
        await _stop(task, window)


async def test_a_read_only_folder_refuses_a_grant_and_keeps_a_revoke_until_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    daemon, task, window = await _seeded(tmp_path)
    device, device_id = await _pair(daemon)
    other, other_id = await _pair(daemon, "Other")
    try:
        await _fresh(window, _trust(device_id, True))
        saved = (daemon.data_dir / "device-trust.yaml").read_text(encoding="utf-8")
        monkeypatch.setattr(data_version, "_read_only", NewerData(format=9, written_by="9.9.9"))
        refused = await _fresh(window, _trust(other_id, True))
        assert (refused["type"], refused["code"]) == ("error", "data_read_only"), refused
        assert not daemon.device_trust.holds(other_id)

        await _drain(window)
        await window.send(json.dumps(_trust(device_id, False)))
        first = json.loads(await asyncio.wait_for(window.recv(), 10))
        assert first["type"] == "error" and first["code"] == "device_trust_not_saved", first
        assert "until TST Desk restarts" in first["message"] and "Pixel 8" in first["message"]
        ack = await _ask(window, {"type": "get_setup_state"}, "setup_state")
        assert ack["remote_devices"][0]["full_trust"] is False
        assert not daemon.device_trust.holds(device_id)
        reply = await _refused(device, {"type": "shutdown"})
        assert reply["code"] == "loopback_only"
        # Nothing was written: the next start reads it back.
        assert (daemon.data_dir / "device-trust.yaml").read_text(encoding="utf-8") == saved
    finally:
        await device.close()
        await other.close()
        await _stop(task, window)
