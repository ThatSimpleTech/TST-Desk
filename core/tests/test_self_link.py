"""A link that points to itself is an error the agent reads, not the turn's end (TD-5579)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.test_dispatch import make_config, start_loop, wait_for_turn
from tests.test_shell_tools import make_shell_dispatcher
from tstd.mock import MockProvider, Script
from tstd.policy import summarize_arguments
from tstd.protocol import ToolResult
from tstd.router import TierRouter
from tstd.session import Session
from tstd.tools.registry import create_registry


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("fs_write", {"path": "loop", "content": "x"}),
        ("fs_edit", {"path": "loop", "old_string": "a", "new_string": "b"}),
        ("fs_write", {"path": "HERE/loop", "content": "x"}),
        ("fs_edit", {"path": "HERE/loop", "old_string": "a", "new_string": "b"}),
        ("fs_read", {"path": "HERE/loop"}),
        ("search", {"pattern": "x", "path": "HERE/loop"}),
        ("fs_read", {"path": "loop"}),
        ("fs_read", {"path": "loop/inner.txt"}),
        ("search", {"pattern": "x", "path": "loop"}),
        ("search", {"pattern": "x"}),
        ("shell", {"command": "cat loop; echo x > loop"}),
    ],
)
async def test_the_turn_goes_on(tmp_path: Path, tool: str, arguments: dict[str, str]) -> None:
    (tmp_path / "loop").symlink_to("loop")
    arguments = {k: v.replace("HERE", str(tmp_path)) for k, v in arguments.items()}
    session = Session(str(tmp_path))
    dispatcher = make_shell_dispatcher(tmp_path)
    mock = MockProvider(
        sequences={
            "test-brain": [
                Script(kind="tool_call", tool_name=tool, tool_arguments=json.dumps(arguments)),
                Script(kind="text", content="It is a broken link."),
            ]
        }
    )
    runner = await start_loop(
        session, TierRouter(), mock, make_config(), dispatcher.registry, dispatcher
    )
    await session.add_user_message("write it")
    turn = await wait_for_turn(session, 1, 15.0)
    await runner.cancel()
    assert (turn.failed, turn.error_code) == (False, None)
    assert [e for e in session.event_log.all_events if isinstance(e, ToolResult)]


def test_a_rule_still_matches_it_by_its_place(tmp_path: Path) -> None:
    (tmp_path / "loop").symlink_to("loop")
    tool = create_registry().get("fs_write")
    assert tool is not None
    said = summarize_arguments(tool, {"path": str(tmp_path / "loop")}, tmp_path)
    assert said == "loop"


def test_what_another_agent_touched_is_passed_over(tmp_path: Path) -> None:
    (tmp_path / "loop").symlink_to("loop")
    session = Session(str(tmp_path))
    session.record_touched([str(tmp_path / "loop"), "src/app.py"])
    assert session.touched_paths == {"src/app.py"}
