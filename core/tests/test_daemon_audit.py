"""``get_audit_rows`` / ``export_audit`` and ``tst audit export`` over a real socket (TD-5421).

The window pages the log, newest first, the chain check on the first page;
the export lands in the exports folder headed by the check; ``tst audit
export`` copies it out. A phone and a paired computer get nothing.
"""

from __future__ import annotations

import argparse
import json
import os
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from tests.audit_chain_helpers import fill
from tests.machine_helpers import Fleet, ask, window
from tstd.audit import AuditStore, audit_db_path
from tstd.cli import parse_args
from tstd.cli_audit import _export, export_frame
from tstd.cli_pairing import _with_daemon
from tstd.daemon import Daemon

SECRET = "sk-ant-api03-" + "Z" * 40


@pytest.fixture
async def daemon(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Daemon]:
    data = tmp_path / "a"
    data.mkdir()
    store = AuditStore(audit_db_path(data))
    try:
        fill(store)
        store.append_decision("s1", "B", f"saw {SECRET}", "why", None, ts=1009)
    finally:
        store.close()
    fleet = Fleet(monkeypatch)
    try:
        yield await fleet.start(data)
    finally:
        await fleet.close()


async def test_the_window_pages_the_log_with_the_chain_check_first(daemon: Daemon) -> None:
    async with window(daemon) as ws:
        first = await ask(ws, {"type": "get_audit_rows", "page_size": 4}, "audit_rows")
        assert first["type"] == "audit_rows", first
        assert first["chain"]["status"] == "ok"
        assert len(first["rows"]) == 4 and first["next_cursor"]
        assert first["sources"] == ["audit.db"]
        frame = {"type": "get_audit_rows", "page_size": 4, "cursor": first["next_cursor"]}
        second = await ask(ws, frame, "audit_rows")
    assert second["chain"] is None and second["cursor"] == first["next_cursor"]
    rows = first["rows"] + second["rows"]
    assert second["next_cursor"] is None and len(rows) == 8
    assert [r["ts"] for r in rows] == sorted((r["ts"] for r in rows), reverse=True)
    assert SECRET not in json.dumps(rows)


async def test_filters_reach_the_query(daemon: Daemon) -> None:
    frame = {"type": "get_audit_rows", "filters": {"decision_class": "B", "since": 1000}}
    async with window(daemon) as ws:
        reply = await ask(ws, frame, "audit_rows")
    assert [r["kind"] for r in reply["rows"]] == ["decision", "decision"]


async def test_a_cursor_the_daemon_never_made_is_a_bad_request(daemon: Daemon) -> None:
    async with window(daemon) as ws:
        reply = await ask(ws, {"type": "get_audit_rows", "cursor": "nope"}, "audit_rows")
    assert reply["type"] == "error" and reply["code"] == "bad_request"
    assert reply["in_reply_to"] == "get_audit_rows"


async def test_the_export_lands_in_the_exports_folder_headed_by_the_check(
    daemon: Daemon,
) -> None:
    frame = {"type": "export_audit", "format": "jsonl", "filters": {"tool": "shell"}}
    async with window(daemon) as ws:
        reply = await ask(ws, frame, "audit_exported")
    assert reply["type"] == "audit_exported", reply
    path = Path(reply["path"])
    assert path.parent == daemon.data_dir / "exports" and reply["rows"] == 1
    lines = _read(path).splitlines()
    assert json.loads(lines[0])["chain"]["status"] == reply["chain"]["status"] == "ok"
    assert json.loads(lines[1])["tool"] == "shell"


async def test_a_phone_gets_neither_rows_nor_an_export(daemon: Daemon) -> None:
    phone_key = daemon.remote_devices.add("Pixel")[1]
    exports = daemon.data_dir / "exports"
    async with window(daemon, token=phone_key, path="/phone") as phone:
        for frame in ({"type": "get_audit_rows"}, {"type": "export_audit", "format": "csv"}):
            reply = await ask(phone, frame, "audit_rows")
            assert reply["type"] == "error" and reply["code"] == "loopback_only", reply
            assert reply["in_reply_to"] == frame["type"]
    assert _empty(exports)


async def test_a_paired_computer_gets_neither_rows_nor_an_export(daemon: Daemon) -> None:
    machine_key = daemon.remote_devices.add("other", kind="machine")[1]
    async with window(daemon, ["bridge"], token=machine_key, path="/phone") as other:
        for frame in ({"type": "get_audit_rows"}, {"type": "export_audit"}):
            reply = await ask(other, frame, "audit_rows")
            assert reply["type"] == "error" and reply["code"] == "loopback_only", reply


def _read(path: Path) -> str:
    """Sync on purpose: blocking file calls do not belong in an async body (ASYNC240)."""
    return path.read_text(encoding="utf-8")


def _empty(folder: Path) -> bool:
    return not folder.exists() or not any(folder.iterdir())


def _cli_args(tmp: Path, *extra: str) -> argparse.Namespace:
    return parse_args(["audit", "export", "--data-dir", str(tmp), *extra])


def test_cli_flags_become_the_export_frame(tmp_path: Path) -> None:
    args = _cli_args(
        tmp_path, "--format", "csv", "--since", "2026-11-01", "--session", "s1", "--class", "C"
    )
    frame = export_frame(args)
    assert frame["type"] == "export_audit" and frame["format"] == "csv"
    assert frame["filters"]["session_id"] == "s1" and frame["filters"]["decision_class"] == "C"
    assert isinstance(frame["filters"]["since"], float) and "tool" not in frame["filters"]
    with pytest.raises(SystemExit):
        _cli_args(tmp_path, "--since", "last tuesday")


async def test_tst_audit_export_writes_the_file_it_is_given(
    daemon: Daemon, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "out.csv"
    args = _cli_args(daemon.data_dir, "--format", "csv", "--class", "B", "-o", str(out))

    async def body(ws: Any) -> int:
        return await _export(ws, args)

    assert await _with_daemon(daemon.data_dir, body) == 0
    text = _read(out)
    lines = text.splitlines()
    assert lines[0].startswith("chain_status,") and lines[1].startswith("ok,")
    assert lines[2].startswith("ts,kind,") and len(lines) == 3 + 2
    assert SECRET not in text
    if os.name == "posix":
        assert os.stat(out).st_mode & 0o777 == 0o600
    assert "2 audit rows" in capsys.readouterr().err
