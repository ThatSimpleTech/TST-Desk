"""The audit of 0.5.10's small gaps (TD-5397).

1. Stop did not reach an autonomous run's drift check or look at the last steps
   between turns, memory distill or a manual /compact: a server that never
   answered held each for the call's whole timeout.
2. A phone's or remote client's IP went into the log under ``remote``, and
   a host:port written without a scheme was not scrubbed.
3. An unreadable data_version.json was restamped as this build's.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.test_autonomy_loop import _wire_autonomy, make_charter
from tstd.autonomy.runner import advance_autonomy
from tstd.data_version import STAMP_NAME, check_and_stamp
from tstd.logging import _for_log, _scrub_file
from tstd.session import Session


async def _never(*_args: Any, **_kwargs: Any) -> Any:
    await asyncio.sleep(3600)


async def _stop_after(session: Session, delay: float = 0.1) -> None:
    await asyncio.sleep(delay)
    await session.stop_turn()


async def _between_turns(workspace: Path) -> Session:
    session = Session(str(workspace))
    _wire_autonomy(session, make_charter())
    await session.set_state("running")  # an unattended run, between turns
    return session


async def test_stop_ends_a_hung_drift_check_between_turns(tmp_path: Path) -> None:
    session = await _between_turns(tmp_path)
    session.autonomy_check_every = 1
    session.validator_call = _never
    started = time.monotonic()
    stopper = asyncio.create_task(_stop_after(session))
    queued = len(session.conversation)
    assert await asyncio.wait_for(advance_autonomy(session), 5) is True, "the chat stays open"
    await stopper
    assert time.monotonic() - started < 2
    assert len(session.conversation) == queued, "no next turn is queued"
    assert session.autonomy_stop_reason is None
    assert not session.stop_turn_requested, "the next message is not stopped"


async def test_stop_ends_a_hung_look_at_the_last_steps(tmp_path: Path) -> None:
    session = await _between_turns(tmp_path)
    session.judgment_backend = SimpleNamespace(judge=_never)  # type: ignore[assignment]
    started = time.monotonic()
    stopper = asyncio.create_task(_stop_after(session))
    assert await asyncio.wait_for(advance_autonomy(session), 5) is True
    await stopper
    assert time.monotonic() - started < 2
    assert not session.stop_turn_requested


async def test_stop_ends_a_hung_manual_compaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tstd import compaction_model

    session = Session(str(tmp_path))  # idle: a manual /compact between turns
    session.context_meter = SimpleNamespace(tier_cfg=None, counter=None, tools=None)  # type: ignore[assignment]
    monkeypatch.setattr(compaction_model, "compact_manual", _never)
    before = list(session.conversation)
    started = time.monotonic()
    stopper = asyncio.create_task(_stop_after(session))
    code = await asyncio.wait_for(session._compact_now("", None), 5)
    await stopper
    assert code == "compaction_stopped"
    assert time.monotonic() - started < 2
    assert session.conversation == before, "the conversation is unchanged"
    assert not session.stop_turn_requested


async def test_stop_ends_a_hung_distill(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tstd import daemon as daemon_mod
    from tstd.daemon import Daemon

    daemon = Daemon(data_dir=tmp_path / "data")
    session = Session(str(tmp_path))
    monkeypatch.setattr(daemon_mod, "completed_turn_count", lambda _s: 1)
    monkeypatch.setattr(daemon_mod, "distill_if_due", _never)
    monkeypatch.setattr(daemon, "_distill_entry", lambda _s: daemon.config.active_preset)

    async def provider(_config: object) -> object:
        return object()

    monkeypatch.setattr(daemon, "_ensure_provider", provider)
    try:
        started = time.monotonic()
        stopper = asyncio.create_task(_stop_after(session))
        await asyncio.wait_for(daemon._run_distill(session), 5)
        await stopper
        assert time.monotonic() - started < 2
        assert session.id not in daemon._pending_memory
        assert not session.stop_turn_requested
    finally:
        await daemon._shutdown()


@pytest.mark.parametrize(
    ("line", "kept"),
    [
        ("connect to 192.168.1.20:11434 failed", "connect to [lan] failed"),
        ("gpu-box:11434 is down", "[lan] is down"),
        ("[fd7a:115c:a1e0::1]:8080 refused", "[tailnet] refused"),
        ("ollama.lan:11434 slow", "[lan] slow"),
        ("on localhost:8080", "on [local]"),
        ("at api.example.com:443", "at [internet]"),
        # Not hosts: a file and line, a clock time, a version.
        ("see daemon.py:605", "see daemon.py:605"),
        ("at 12:30 today", "at 12:30 today"),
        ("v0.5.10:1", "v0.5.10:1"),
        ("x-request-id:42", "x-request-id:42"),
        ("retry-after:30", "retry-after:30"),
        ("gpt-4o-mini:1", "gpt-4o-mini:1"),
        # A dotted name on any port is taken for a host (the audit of 0.5.11
        # asked for named hosts under 1024): a module and line pays for it.
        ("tstd.session:123", "[internet]"),
        ("Cargo.lock:5", "Cargo.lock:5"),
        ("ssh user@gpu-box:22", "ssh user@[lan]"),
        ("request to http://[lan] failed", "request to http://[lan] failed"),
        # The audit of 0.5.11: a single label on a server's port, a named
        # host under 1024, an address with no port, a tailnet IPv6 address.
        ("box nas:8000 down", "box [lan] down"),
        ("mybox.lan:8080", "[lan]"),
        ("gitea.example.com:222", "[internet]"),
        ("host 192.168.1.50 timed out", "host [lan] timed out"),
        ("via 100.101.102.103 then", "via [tailnet] then"),
        ("[fd7a:115c::1]:8443 x", "[tailnet] x"),
        ("fd7a:115c:a1e0::7 answered", "[tailnet] answered"),
        ("at 12:30:45 today", "at 12:30:45 today"),
        ("version 1.2.3 out", "version 1.2.3 out"),
        ("retry-after:30", "retry-after:30"),
        # Review of TD-5402: a sentence's full stop or colon, mapped IPv6,
        # zone ids, and words a number follows that are not hosts.
        ("Connected to 192.168.1.5.", "Connected to [lan]."),
        ("connect 10.0.0.2: refused", "connect [lan]: refused"),
        ("peer=::ffff:10.0.0.2", "peer=[lan]"),
        ("[::ffff:10.0.0.2]:8080 x", "[lan] x"),
        ("fe80::1%eth0 up", "[lan] up"),
        ("pid:12345 tokens:4096", "pid:12345 tokens:4096"),
        ("std::fmt::Display", "std::fmt::Display"),
        ("aa:bb:cc:dd:ee:ff", "aa:bb:cc:dd:ee:ff"),
    ],
)
def test_a_host_and_port_without_a_scheme_is_logged_as_its_class(line: str, kept: str) -> None:
    assert _for_log(line) == kept


def test_a_remote_clients_address_is_logged_as_its_class() -> None:
    assert _for_log({"remote": "('100.64.1.2', 51234)"}) == {"remote": "tailnet"}
    # Cleaned twice (live, then at start), a class stays itself.
    assert _for_log({"remote": "tailnet", "host": "internet"}) == {
        "remote": "tailnet",
        "host": "internet",
    }


def test_an_old_log_line_with_a_remote_ip_is_scrubbed(tmp_path: Path) -> None:
    log = tmp_path / "tstd.log.1"
    log.write_text(
        json.dumps(
            {"logger": "tstd.ws", "message": "client connected", "remote": "('192.168.1.7', 5)"}
        )
        + "\n",
        encoding="utf-8",
    )
    _scrub_file(log)
    (entry,) = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert entry["remote"] == "lan"
    assert "192.168" not in log.read_text(encoding="utf-8")


def test_a_line_0_5_10_already_cleaned_is_cleaned_again(tmp_path: Path) -> None:
    # Review of TD-5397: urlsplit raises on "http://[lan]", which stopped
    # the start-time clean at the first such line.
    log = tmp_path / "tstd.log.2"
    line = {
        "message": "request to http://[lan] failed",
        "remote": "('192.168.1.7', 5)",
    }
    log.write_text(json.dumps(line) + "\n", encoding="utf-8")
    _scrub_file(log)
    (entry,) = [json.loads(row) for row in log.read_text(encoding="utf-8").splitlines()]
    assert entry == {"message": "request to http://[lan] failed", "remote": "lan"}


def test_an_old_log_with_a_bare_address_is_cleaned_again(tmp_path: Path) -> None:
    log = tmp_path / "tstd.log.3"
    log.write_text(json.dumps({"message": "host 192.168.1.50 timed out"}) + "\n", encoding="utf-8")
    _scrub_file(log)
    assert "192.168" not in log.read_text(encoding="utf-8")


def test_the_ws_connect_line_names_a_class_only() -> None:
    from tstd.net_log import host_class
    from tstd.ws import _peer_host

    assert host_class(_peer_host(("100.64.1.2", 51234))) == "tailnet"
    assert _peer_host(None) == ""


@pytest.mark.parametrize("body", ["{not json", "[1, 2]", ""])
def test_an_unreadable_stamp_is_left_as_it_is(tmp_path: Path, body: str) -> None:
    stamp = tmp_path / STAMP_NAME
    stamp.write_text(body, encoding="utf-8")
    assert check_and_stamp(tmp_path, "0.5.11") is None, "this build still runs"
    assert stamp.read_text(encoding="utf-8") == body, "not restamped as ours"
