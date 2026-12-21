"""TD-5496: a reply's tool calls run in the order the model gave them.

Reads used to run first, whatever their place, so an edit and a read of the
same file in one reply returned the text from before the edit.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.test_dispatch import make_mixed_dispatcher
from tests.test_shell_tools import _python, make_shell_dispatcher
from tstd.policy import ApprovalOutcome
from tstd.session import Session
from tstd.tools import ToolDispatcher
from tstd.tools.results import ToolResult


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    root = (tmp_path / "ws").resolve()
    root.mkdir()
    (root / "a.txt").write_text("OLD\n")
    return root


async def _until(ready: Callable[[], bool]) -> None:
    for _ in range(2000):
        if ready():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("it never happened")


def _read(ws: Path, call_id: str = "read") -> tuple[str, str, dict[str, Any]]:
    return (call_id, "fs_read", {"path": str(ws / "a.txt")})


def _edit(ws: Path) -> tuple[str, str, dict[str, Any]]:
    path = str(ws / "a.txt")
    return ("edit", "fs_edit", {"path": path, "old_string": "OLD", "new_string": "NEW"})


async def test_an_edit_then_a_read_returns_the_new_text(ws: Path) -> None:
    edited, read = await make_shell_dispatcher(ws).dispatch_many(
        [_edit(ws), _read(ws)], Session(str(ws))
    )
    assert edited.status == "success", edited.output
    assert "NEW" in read.output and "OLD" not in read.output


async def test_a_read_on_each_side_of_an_edit_sees_its_own_moment(ws: Path) -> None:
    before, _, after = await make_shell_dispatcher(ws).dispatch_many(
        [_read(ws, "r1"), _edit(ws), _read(ws, "r2")], Session(str(ws))
    )
    assert "OLD" in before.output
    assert "NEW" in after.output


async def test_a_command_then_a_read_returns_what_the_command_wrote(ws: Path) -> None:
    command = _python("open('a.txt', 'w').write('FROM THE COMMAND')")
    _, read = await make_shell_dispatcher(ws).dispatch_many(
        [("c1", "shell", {"command": command}), _read(ws)], Session(str(ws))
    )
    assert "FROM THE COMMAND" in read.output


def _traced() -> tuple[ToolDispatcher, list[str]]:
    """The mixed dispatcher, writing each call's start and end to a list."""
    dispatcher, trace = make_mixed_dispatcher(), []

    async def handler(session: object, delay: float = 0.0, tool_call_id: str = "") -> str:
        trace.append(f"+{tool_call_id}")
        await asyncio.sleep(delay)
        trace.append(f"-{tool_call_id}")
        return f"ran {tool_call_id}"

    dispatcher.register_handler("par_tool", handler)
    dispatcher.register_handler("seq_tool", handler)
    return dispatcher, trace


async def test_neighbours_run_together_and_every_other_call_in_its_place() -> None:
    dispatcher, trace = _traced()
    batch = [("a", "par_tool"), ("b", "par_tool"), ("C", "seq_tool"), ("d", "par_tool")]
    batch += [("e", "par_tool"), ("F", "seq_tool"), ("G", "seq_tool"), ("h", "par_tool")]

    results = await dispatcher.dispatch_many([(c, tool, {"delay": 0.01}) for c, tool in batch])

    assert [r.tool_call_id for r in results] == [c for c, _ in batch]
    assert trace[:2] == ["+a", "+b"]  # b starts before a has ended
    assert sorted(trace[2:4]) == ["-a", "-b"]
    assert trace[4:6] == ["+C", "-C"]
    assert trace[6:8] == ["+d", "+e"]
    assert sorted(trace[8:10]) == ["-d", "-e"]
    assert trace[10:] == ["+F", "-F", "+G", "-G", "+h", "-h"]


async def test_a_refused_command_is_asked_in_its_place_and_stops_only_itself(ws: Path) -> None:
    dispatcher, asked = make_shell_dispatcher(ws), []

    async def deny(call_id: str, *_: Any, **__: Any) -> ApprovalOutcome:
        asked.append((call_id, (ws / "a.txt").read_text()))
        return ApprovalOutcome(approved=False, message="denied by the user")

    dispatcher.approval_handler = deny
    command = _python("open('a.txt', 'w').write('FROM THE COMMAND')")
    _, refused, read = await dispatcher.dispatch_many(
        [_edit(ws), ("c1", "shell", {"command": command}), _read(ws)], Session(str(ws))
    )
    assert asked == [("c1", "NEW\n")]  # the edit before it had already run
    assert refused.status == "error"
    assert "NEW" in read.output


async def test_stop_during_a_batch_ends_the_command_and_starts_no_later_one(ws: Path) -> None:
    session = Session(str(ws))
    await session.set_state("running")
    await session.add_user_message("go")
    slow = _python("open('began', 'w').close(); import time; time.sleep(60)")
    later = _python("open('later', 'w').close()")
    batch = asyncio.create_task(
        make_shell_dispatcher(ws).dispatch_many(
            [("c1", "shell", {"command": slow}), _read(ws), ("c3", "shell", {"command": later})],
            session,
        )
    )
    await _until(lambda: (ws / "began").exists())
    await session.stop_turn()
    results = await asyncio.wait_for(batch, timeout=20)

    assert [r.tool_call_id for r in results] == ["c1", "read", "c3"]
    assert results[0].output.startswith("stopped")
    assert results[2].output == "stopped — command not started"
    assert not (ws / "later").exists()


async def test_a_cancelled_batch_reported_what_ran_and_starts_nothing_more() -> None:
    dispatcher, trace = _traced()
    reported: list[str] = []

    async def on_result(result: ToolResult) -> None:
        reported.append(result.tool_call_id)

    calls = [("a", "par_tool", {}), ("B", "seq_tool", {"delay": 60}), ("c", "par_tool", {})]
    batch = asyncio.create_task(dispatcher.dispatch_many(calls, on_result=on_result))
    await _until(lambda: "+B" in trace)
    batch.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await batch
    assert batch.cancelled()
    assert reported == ["a"]
    assert trace == ["+a", "-a", "+B"]
