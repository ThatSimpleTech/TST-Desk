"""Money spent is on disk after each model call, not when the turn ends (TD-5525).

The first test is the row's own: a real engine killed with SIGKILL in the middle of a
turn, then started again on the same data folder. The rest pin what a call
written before its turn's row must keep: which turn it belongs to, and that
nothing is counted twice.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest
from websockets.asyncio.client import ClientConnection, connect

from tests.audit_chain_helpers import as_build
from tests.catalog_helpers import catalog_config_yaml
from tests.test_audit_writer import make_record
from tstd.audit import MIGRATIONS, AuditStore, audit_db_path
from tstd.audit_queries import cost_by_turn, export_rows, session_spend, usage_rollup
from tstd.audit_schema import LATE_STEPS
from tstd.audit_spend import cut_turn_spend
from tstd.audit_writer import AuditWriter
from tstd.daemon import Daemon
from tstd.mock import MockProvider, Script
from tstd.protocol import PROTOCOL_VERSION, SessionState, TurnComplete
from tstd.provider import ChatCompletionRequest, ProviderError, StreamChunk
from tstd.session import Session
from tstd.turn_seal import INTERRUPTED_BY_RESTART
from tstd.ws import create_port_file_path

_CORE = Path(__file__).resolve().parent.parent
_FINISHED = 3
_WAITING = "still thinking"


class _StopsInTheFourthCall(MockProvider):
    """Three tool calls, then a reply that starts and never ends."""

    def __init__(self) -> None:
        look = Script(kind="tool_call", tool_name="fs_list", tool_arguments='{"path": "."}')
        super().__init__(default=look)
        self._made = 0

    async def chat_completion_stream(
        self, request: ChatCompletionRequest
    ) -> AsyncIterator[StreamChunk | ProviderError]:
        self._made += 1
        started = False
        if self._made > _FINISHED:
            self._default = Script(kind="stream", content=_WAITING)
        async for item in super().chat_completion_stream(request):
            yield item
            if self._made > _FINISHED and not started:
                started = True
                await asyncio.Event().wait()


def _child() -> None:
    mode, data_dir = sys.argv[1], Path(sys.argv[2])
    provider = (
        _StopsInTheFourthCall()
        if mode == "stops"
        else MockProvider(default=Script(kind="stream", content="done"))
    )
    asyncio.run(Daemon(data_dir=data_dir, provider=provider).run())


def _engine(mode: str, data_dir: Path) -> subprocess.Popen[bytes]:
    with (data_dir / "engine.log").open("ab") as out:
        return subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), mode, str(data_dir)],
            stdout=out,
            stderr=subprocess.STDOUT,
            cwd=str(_CORE),
            env={**os.environ, "PYTHONPATH": str(_CORE)},
        )


def _kill(proc: subprocess.Popen[bytes]) -> None:
    try:
        proc.kill()
    except PermissionError:
        pytest.skip("the OS vetoed the test's own kill (TD-605)")
    proc.wait(timeout=10)


def _port_file(data_dir: Path, proc: subprocess.Popen[bytes]) -> dict[str, Any]:
    """The port file *proc* writes; until then the killed engine's own is still there."""
    until = time.monotonic() + 30
    while proc.poll() is None and time.monotonic() < until:
        with contextlib.suppress(OSError, ValueError):
            info = json.loads(create_port_file_path(data_dir).read_text(encoding="utf-8"))
            if info.get("pid") == proc.pid:
                return dict(info)
        time.sleep(0.05)
    raise RuntimeError((data_dir / "engine.log").read_text(encoding="utf-8")[-2000:])


async def _join(data_dir: Path, proc: subprocess.Popen[bytes]) -> ClientConnection:
    info = await asyncio.to_thread(_port_file, data_dir, proc)
    ws = await connect(f"ws://127.0.0.1:{info['port']}")
    await _send(ws, type="hello", token=info["token"], version=PROTOCOL_VERSION)
    assert json.loads(await ws.recv())["type"] == "hello_ack"
    return ws


async def _send(ws: ClientConnection, **message: object) -> None:
    await ws.send(json.dumps(message))


async def _read_to(
    ws: ClientConnection, last: Callable[[dict[str, Any]], bool]
) -> list[dict[str, Any]]:
    """Every event up to and with the first that *last* accepts."""
    seen: list[dict[str, Any]] = []
    async with asyncio.timeout(30):
        while not seen or not last(seen[-1]):
            seen.append(json.loads(await ws.recv()))
    return seen


def _of(events: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [e for e in events if e["type"] == kind]


def _until_on_disk(data_dir: Path, calls: int) -> None:
    """Wait until the log holds *calls* model calls, or ten seconds."""
    until = time.monotonic() + 10
    with contextlib.closing(sqlite3.connect(audit_db_path(data_dir))) as db:
        while time.monotonic() < until:
            if db.execute("SELECT COUNT(*) FROM model_calls").fetchone()[0] >= calls:
                return
            time.sleep(0.01)


@pytest.mark.parametrize("goes_on", [True, False])
async def test_a_kill_in_mid_turn_loses_no_finished_calls_cost(
    tmp_path: Path, goes_on: bool
) -> None:
    """SIGKILL during the fourth call: after a restart the spend is the first three's, and
    the turn goes on from there. Without its place it is closed with that spend (TD-5587)."""
    data_dir, workspace = tmp_path / "data", tmp_path / "ws"
    data_dir.mkdir()
    workspace.mkdir()
    (data_dir / "config.yaml").write_text(catalog_config_yaml(), encoding="utf-8")

    first = _engine("stops", data_dir)
    try:
        ws = await _join(data_dir, first)
        await _send(ws, type="open_workspace", path=str(workspace))
        sid = json.loads(await ws.recv())["session_id"]
        await _send(ws, type="attach", session_id=sid, from_seq=1)
        await _send(ws, type="user_message", session_id=sid, content="look around")
        before = await _read_to(ws, lambda e: e["type"] == "assistant_delta")
    finally:
        _kill(first)
    meter = _of(before, "cost_update")
    assert len(meter) == _FINISHED
    spent = meter[-1]["session_cost"]
    assert spent > 0

    if not goes_on:
        (data_dir / "sessions" / sid / "turn.json").unlink()
    second = _engine("answers", data_dir)
    try:
        ws = await _join(data_dir, second)
        await _send(ws, type="attach", session_id=sid, from_seq=1)
        replay = await _read_to(ws, lambda e: e["type"] == "turn_complete")
        # The turn that goes on ends as one that was never cut: the app's own two
        # questions at its end are calls, too.
        calls = _FINISHED + (3 if goes_on else 1)
        if goes_on:
            assert replay[-1]["error_code"] is None
            total = _of(replay, "cost_update")[-1]["session_cost"]
            assert total > spent
            assert replay[-1]["cost"] == pytest.approx(total)
        else:
            assert replay[-1]["error_code"] == INTERRUPTED_BY_RESTART
            assert replay[-1]["cost"] == pytest.approx(spent)

            await _send(ws, type="user_message", session_id=sid, content="go on")
            ended = await _read_to(ws, lambda e: e["type"] == "turn_complete")
            assert ended[-1]["error_code"] is None
            total = _of(ended, "cost_update")[-1]["session_cost"]
            assert total == pytest.approx(spent + ended[-1]["cost"])
        await ws.close()
        # Only the first engine dies at work. The writer is a moment behind the
        # events, so this one is stopped once its call is on disk.
        await asyncio.to_thread(_until_on_disk, data_dir, calls)
    finally:
        _kill(second)

    store = AuditStore(audit_db_path(data_dir))
    try:
        assert store.verify_chain().ok
        assert store._conn.execute("SELECT COUNT(*) FROM model_calls").fetchone() == (calls,)
        assert session_spend(store, sid).total == pytest.approx(total)
        assert sum(row.cost for row in usage_rollup(store, "day")) == pytest.approx(total)
    finally:
        store.close()


# ── A call written before its turn's row ───────────────────────────────


def _turn_ends(cost: float) -> TurnComplete:
    return TurnComplete(session_id="s", tokens=1, cost=cost, tier="brain", duration=1, seq=1)


async def test_each_call_is_on_disk_before_its_turn_ends(tmp_path: Path) -> None:
    db = audit_db_path(tmp_path)
    writer, session = AuditWriter(AuditStore(db)), Session("/ws")
    writer.start()
    writer.attach_session(session)
    for made in (1, 2, 3):
        writer.record_model_call(session.id, make_record(cost=0.5), is_classifier=False)
        await writer._queue.join()
        with contextlib.closing(sqlite3.connect(db)) as other:
            assert other.execute("SELECT COUNT(*), SUM(cost) FROM model_calls").fetchone() == (
                made,
                made * 0.5,
            )
    await writer.close()


async def test_a_finished_turns_calls_are_its_own_and_counted_once(tmp_path: Path) -> None:
    """Reading the spend in mid-turn, and a turn cancelled before, change neither."""
    store = AuditStore(audit_db_path(tmp_path))
    writer, session = AuditWriter(store), Session("/ws")
    writer.start()
    writer.attach_session(session)
    writer.record_model_call(session.id, make_record(cost=1.0), is_classifier=False)
    await session.event_log.add(
        SessionState(session_id=session.id, state="cancelled", reason="test", seq=1)
    )
    writer.record_model_call(session.id, make_record(cost=2.0), is_classifier=False)
    assert (await writer.read_spend(session.id, tmp_path)).total == 3.0
    writer.record_model_call(session.id, make_record(cost=4.0), is_classifier=False)
    writer.record_model_call(session.id, make_record(cost=8.0), is_classifier=True)
    await session.event_log.add(_turn_ends(6.0))
    writer.record_model_call(session.id, make_record(cost=16.0), is_classifier=False)
    await session.event_log.add(_turn_ends(16.0))

    assert (await writer.read_spend(session.id, tmp_path)).total == 23.0
    assert [(t.cost, t.classifier_cost) for t in cost_by_turn(store, session.id)] == [
        (6.0, 0.0),
        (16.0, 0.0),
    ]
    turns = dict(store._conn.execute("SELECT turn_index, id FROM turns"))
    named = [(row["cost"], row["turn_id"]) for row in export_rows(store, tmp_path)]
    assert sorted(named, key=lambda n: float(str(n[0]))) == [
        (1.0, None),
        (2.0, turns[1]),
        (4.0, turns[1]),
        (8.0, None),
        (16.0, turns[2]),
    ]
    assert store.verify_chain().ok
    await writer.close()


async def test_a_cut_turns_spend_is_not_a_finished_turns(tmp_path: Path) -> None:
    """Also when the clock was set back before the finished turn's row was written."""
    store = AuditStore(audit_db_path(tmp_path))
    store.append_session("s1", "/ws", 1000.0)

    def call(cost: float, ts: float, key: str) -> None:
        store.append_model_call("s1", None, "brain", "m", 5, 0, 5, cost, ts=ts, turn_key=key)

    call(1.0, 2000.0, "finished")
    store.append_turn("s1", 1, "brain", 10, 1.0, 1.0, ts=1500.0, turn_key="finished")
    call(2.0, 1600.0, "cut")
    call(4.0, 2100.0, "cut")
    assert cut_turn_spend(store, "s1", tmp_path, since=1550.0) == (6.0, 20)
    store.close()


def test_a_finished_turn_split_over_two_files_is_not_a_cut_one(tmp_path: Path) -> None:
    """The log was set aside during the turn: its calls are in one file, its row in the next."""
    db = audit_db_path(tmp_path)
    old = AuditStore(db)
    old.append_session("s1", "/ws", 1000.0)
    old.append_model_call("s1", None, "brain", "m", 5, 0, 5, 1.0, ts=2000.0, turn_key="finished")
    old.close()
    db.rename(db.with_name("audit.db.tampered-20261224T000000Z"))
    store = AuditStore(db)
    try:
        store.append_session("s1", "/ws", 1000.0)
        store.append_turn("s1", 1, "brain", 10, 1.0, 1.0, ts=1500.0, turn_key="finished")
        store.append_model_call("s1", None, "brain", "m", 5, 0, 5, 2.0, ts=2100.0, turn_key="cut")
        assert cut_turn_spend(store, "s1", tmp_path) == (2.0, 10)
    finally:
        store.close()


def test_a_log_from_before_v12_keeps_its_links_and_its_chain(tmp_path: Path) -> None:
    db = audit_db_path(tmp_path)
    with as_build(11):
        old = AuditStore(db)
        old.append_session("s1", "/ws", 1000.0)
        turn = old.append_turn("s1", 1, "brain", 10, 0.5, 1.0, ts=1001.0)
        old.append_model_call("s1", turn, "brain", "m", 5, 0, 5, 0.5, ts=1000.5)
        old.append_model_call("s1", None, "brain", "m", 5, 0, 5, 0.25, ts=1002.0)
        old.close()
        assert "turn_key" not in {r[1] for r in _columns(db, "turns")}
    # Read as a kept file (an update set it aside), then as the live log.
    kept = db.with_name("audit.db.newer-20261224T000000Z")
    shutil.copyfile(db, kept)
    store = AuditStore(db)
    try:
        assert store.schema_version == len(MIGRATIONS)
        assert store.verify_chain().first_bad is None
        assert [t.cost for t in cost_by_turn(store, "s1")] == [0.5]
        named = [(r["source"], r["cost"], r["turn_id"]) for r in export_rows(store, tmp_path)]
        assert named == [
            ("audit.db", 0.5, turn),
            (kept.name, 0.5, turn),
            ("audit.db", 0.25, None),
            (kept.name, 0.25, None),
        ]
        assert cut_turn_spend(store, "s1", tmp_path) == (0.5, 20)
    finally:
        store.close()


def _columns(db: Path, table: str) -> list[tuple[Any, ...]]:
    with contextlib.closing(sqlite3.connect(db)) as conn:
        return conn.execute(f"PRAGMA table_info({table})").fetchall()


def test_each_schema_step_adds_the_late_columns_listed_under_it() -> None:
    for step, added in LATE_STEPS.items():
        for table, columns in added.items():
            for column in columns:
                assert f"ALTER TABLE {table} ADD COLUMN {column} TEXT;" in MIGRATIONS[step - 1]


if __name__ == "__main__":
    _child()
