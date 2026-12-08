"""TD-5014: ``tst pair`` and ``tst devices [remove <id>]`` against a real daemon.

TD-5441: ``tst devices trust|untrust <id>`` gives or takes away full trust.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from tests.test_pairing import pair, running_daemon
from tstd import cli, data_version
from tstd.cli_pairing import (
    _print_pairing_code,
    list_devices,
    pair_device,
    remove_device,
    set_device_trust,
)
from tstd.daemon import Daemon
from tstd.data_version import NewerData


@contextlib.asynccontextmanager
async def daemon_in(tmp_path: Path) -> AsyncIterator[tuple[Daemon, Path]]:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    async with running_daemon(data_dir) as daemon:
        yield daemon, data_dir


class TestParser:
    def test_pair_and_no_wait(self, tmp_path: Path) -> None:
        ns = cli.parse_args(["pair", "--no-wait", "--data-dir", str(tmp_path)])
        assert ns.command == "pair" and ns.no_wait is True and ns.data_dir == tmp_path
        assert cli.parse_args(["pair"]).no_wait is False

    def test_devices_lists_by_default(self) -> None:
        ns = cli.parse_args(["devices"])
        assert ns.command == "devices" and ns.devices_command is None

    @pytest.mark.parametrize(
        "argv",
        [
            ["devices", "remove", "dev_0123456789ab", "--data-dir", "{d}"],
            ["devices", "--data-dir", "{d}", "remove", "dev_0123456789ab"],
        ],
    )
    def test_devices_remove_keeps_data_dir_on_either_side(
        self, tmp_path: Path, argv: list[str]
    ) -> None:
        ns = cli.parse_args([a.replace("{d}", str(tmp_path)) for a in argv])
        assert ns.devices_command == "remove"
        assert ns.device_id == "dev_0123456789ab"
        assert ns.data_dir == tmp_path

    @pytest.mark.parametrize("verb", ["trust", "untrust"])
    def test_devices_trust_and_untrust(self, tmp_path: Path, verb: str) -> None:
        for argv in (
            ["devices", verb, "dev_0123456789ab", "--data-dir", str(tmp_path)],
            ["devices", "--data-dir", str(tmp_path), verb, "dev_0123456789ab"],
        ):
            ns = cli.parse_args(argv)
            assert ns.devices_command == verb and ns.device_id == "dev_0123456789ab"
            assert ns.data_dir == tmp_path


async def test_pair_no_wait_prints_the_code_and_leaves_it_active(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    async with daemon_in(tmp_path) as (daemon, data_dir):
        assert await pair_device(data_dir, wait=False) == 0
        assert daemon.pairing.active
    out = capsys.readouterr().out
    assert re.search(r"^Code:    [0-9A-Z]{4}-[0-9A-Z]{4}$", out, re.M), out
    assert f"Address: 100.64.1.5:{daemon.ws_server.port}" in out
    assert "Link:    tstdesk://pair?h=100.64.1.5&p=" in out
    assert "The code expires in 10 minutes." in out


@pytest.mark.parametrize(
    ("host", "want"),
    [
        ("100.64.1.5", "Address: 100.64.1.5:47811"),
        ("fd7a:115c:a1e0::1", "Address: [fd7a:115c:a1e0::1]:47811"),
    ],
)
def test_the_address_brackets_an_ipv6_host(
    host: str, want: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _print_pairing_code(
        {
            "desktop_name": "desk",
            "host": host,
            "port": 47811,
            "display_code": "ABCD-2345",
            "link": "tstdesk://pair?c=ABCD2345",
        }
    )
    assert want in capsys.readouterr().out.splitlines()


async def _printed_code(capsys: pytest.CaptureFixture[str]) -> tuple[str, str]:
    """Wait for ``tst pair`` to print its code. Returns (code, output so far)."""
    seen = ""
    for _ in range(200):
        seen += capsys.readouterr().out
        found = re.search(r"^Code:    (\w{4})-(\w{4})$", seen, re.M)
        if found and "Waiting for the phone" in seen:
            return found[1] + found[2], seen
        await asyncio.sleep(0.02)
    raise AssertionError(seen)


async def test_pair_waits_for_the_phone(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    async with daemon_in(tmp_path) as (daemon, data_dir):
        waiting = asyncio.create_task(pair_device(data_dir))
        code, _ = await _printed_code(capsys)
        reply, _ = await pair(daemon.ws_server.port, code, name="Pixel")
        assert reply["type"] == "pair_ok"
        assert await asyncio.wait_for(waiting, 5) == 0
    assert "Paired: Pixel" in capsys.readouterr().out


async def test_cancelling_the_wait_cancels_the_code(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    async with daemon_in(tmp_path) as (daemon, data_dir):
        waiting = asyncio.create_task(pair_device(data_dir))
        code, _ = await _printed_code(capsys)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        for _ in range(100):
            if not daemon.pairing.active:
                break
            await asyncio.sleep(0.02)
        assert not daemon.pairing.active
        reply, _ = await pair(daemon.ws_server.port, code)
        assert reply["code"] == "pair_failed"


async def test_devices_lists_and_removes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    async with daemon_in(tmp_path) as (daemon, data_dir):
        assert await list_devices(data_dir) == 0
        assert "No paired devices. Run `tst pair` to add one." in capsys.readouterr().out

        phone, _ = daemon.remote_devices.add("Pixel")
        assert await list_devices(data_dir) == 0
        listed = capsys.readouterr().out
        assert phone.id in listed and "Pixel" in listed and "last seen" in listed

        assert await remove_device(data_dir, "dev_000000000000") == 1
        assert "No paired device dev_000000000000." in capsys.readouterr().err
        assert await remove_device(data_dir, phone.id) == 0
        assert "Removed: Pixel" in capsys.readouterr().out
        assert phone.id not in daemon.remote_devices


async def test_no_tailscale_is_a_plain_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    async with running_daemon(data_dir, dict):
        assert await pair_device(data_dir, wait=False) == 1
    assert "Tailscale isn't running" in capsys.readouterr().err


async def test_devices_trust_and_untrust(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    async with daemon_in(tmp_path) as (daemon, data_dir):
        phone, _ = daemon.remote_devices.add("Pixel")
        tower, _ = daemon.remote_devices.add("tower", kind="machine")
        assert await set_device_trust(data_dir, "dev_000000000000", True) == 1
        assert "No paired device dev_000000000000." in capsys.readouterr().err

        assert await set_device_trust(data_dir, phone.id, True) == 0
        said = capsys.readouterr().out
        assert "Pixel now has full trust." in said
        # Every phone permission, the four acts no phone permission opens, and the
        # computer's own verbs, named; then what stays the computer's.
        for words in (
            "MCP servers",
            "approval prompts off",
            "models and API keys",
            "computer use on",
            "autonomous runs",
            "release a computer-use Stop",
            "shut TST Desk down",
            "already saved here to another server",
            "without typing the mail password",
            # The computer's own verbs (TD-5441, the owner's "full and complete access").
            "Settings > Configuration",
            "read and export the audit log",
            "trust a project folder's own instructions",
            "(drain)",
            "trust a project's own .tst/config.yaml",
            # And what refusing the four granting messages does not mean (review round 1).
            "are refused from every device. But a device with full trust can run anything on "
            "this computer, so it can do whatever the window can, giving access included.",
            "Give it only to a device you would hand this computer to.",
        ):
            assert words in said, words
        assert daemon.device_trust.holds(phone.id)
        assert await list_devices(data_dir) == 0
        listed = {line.split()[0]: line for line in capsys.readouterr().out.splitlines()}
        assert "FULL TRUST since " in listed[phone.id]
        assert "FULL TRUST" not in listed[tower.id]

        # Paired machines may also be granted and revoked full trust (TD-5441).
        assert await set_device_trust(data_dir, tower.id, True) == 0
        assert daemon.device_trust.holds(tower.id)
        assert await set_device_trust(data_dir, tower.id, False) == 0
        assert not daemon.device_trust.holds(tower.id)
        capsys.readouterr()

        assert await set_device_trust(data_dir, phone.id, False) == 0
        assert "Pixel no longer has full trust." in capsys.readouterr().out
        assert not daemon.device_trust.holds(phone.id)
        assert await list_devices(data_dir) == 0
        assert "FULL TRUST" not in capsys.readouterr().out


async def test_devices_answers_while_the_stop_is_engaged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A new connection hears the Stop's state first; that is not the answer.

    Found running TD-5441's repro: with the Stop engaged, ``tst devices``
    printed "get_setup_state did not return setup_state" and gave up.
    """
    async with daemon_in(tmp_path) as (daemon, data_dir):
        phone, _ = daemon.remote_devices.add("Pixel")
        daemon.set_computer_use_killed(True, write_file=False)
        assert await list_devices(data_dir) == 0
        assert phone.id in capsys.readouterr().out
        assert await set_device_trust(data_dir, phone.id, True) == 0
        assert await set_device_trust(data_dir, phone.id, False) == 0
        assert await remove_device(data_dir, phone.id) == 0
        assert "Removed: Pixel" in capsys.readouterr().out


async def test_untrust_in_a_read_only_folder_warns_and_applies(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """UPGRADE-02: the revoke holds until restart, and the terminal is told so."""
    async with daemon_in(tmp_path) as (daemon, data_dir):
        phone, _ = daemon.remote_devices.add("Pixel")
        assert await set_device_trust(data_dir, phone.id, True) == 0
        capsys.readouterr()
        monkeypatch.setattr(data_version, "_read_only", NewerData(format=9, written_by="9.9.9"))
        assert await set_device_trust(data_dir, phone.id, True) == 1
        assert "written by TST Desk 9.9.9" in capsys.readouterr().err
        assert await set_device_trust(data_dir, phone.id, False) == 0
        said = capsys.readouterr()
        assert "until TST Desk restarts" in said.err
        assert "Pixel no longer has full trust." in said.out
        assert not daemon.device_trust.holds(phone.id)
