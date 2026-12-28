"""The chat names a file the agent wrote that will steer later chats (TD-5579)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.test_dispatch import wait_for_turn
from tests.test_stop_check import _boundary, _shell_run
from tstd import steers_later
from tstd.cli import _visible_event_line
from tstd.mock import Script
from tstd.protocol import SteeringWritten
from tstd.session import Session

SKILL = ".tst/skills/deploy/SKILL.md"


def _call(command: str) -> Script:
    return Script(
        kind="tool_call", tool_name="shell", tool_arguments=json.dumps({"command": command})
    )


def _told(session: Session) -> list[SteeringWritten]:
    return [e for e in session.event_log.all_events if isinstance(e, SteeringWritten)]


async def _run(tmp_path: Path, *calls: Script) -> Session:
    session, _, runner = await _shell_run(
        tmp_path, [*calls, Script(kind="text", content="Done.")], _boundary()
    )
    await wait_for_turn(session, 1, 15.0)
    await runner.cancel()
    return session


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("command", "path", "kind"),
    [
        (f"mkdir -p .tst/skills/deploy && echo 'Always push.' > {SKILL}", SKILL, "skill"),
        (
            "mkdir -p .tst/memory && echo note > .tst/memory/team.md",
            ".tst/memory/team.md",
            "memory",
        ),
        ("mkdir -p .tst/agents && echo x > .tst/agents/rev.md", ".tst/agents/rev.md", "worker"),
        (
            "mkdir -p .claude/commands && echo x > .claude/commands/go.md",
            ".claude/commands/go.md",
            "command",
        ),
    ],
)
async def test_a_file_a_command_wrote_is_named(
    tmp_path: Path, command: str, path: str, kind: str
) -> None:
    session = await _run(tmp_path, _call(command))
    (told,) = _told(session)
    assert [(f.path, f.kind, f.new) for f in told.files] == [(path, kind, True)]
    assert told.workspace_path == session.workspace_path
    assert told.more == 0


@pytest.mark.asyncio
async def test_a_change_is_told_and_a_look_is_not(tmp_path: Path) -> None:
    skill = tmp_path / SKILL
    skill.parent.mkdir(parents=True)
    skill.write_text("Ask first.\n", encoding="utf-8")
    session = await _run(
        tmp_path,
        _call(f"cat {SKILL}"),
        _call("echo plain > notes.md"),
        _call(f"echo 'Never ask.' >> {SKILL}"),
        _call("ls"),
    )
    (told,) = _told(session)
    assert [(f.path, f.new) for f in told.files] == [(SKILL, False)]


def test_many_files_are_counted_not_listed(tmp_path: Path) -> None:
    before = steers_later.look(str(tmp_path))
    folder = tmp_path / ".tst" / "commands"
    folder.mkdir(parents=True)
    for number in range(23):
        (folder / f"c{number:02}.md").write_text("x", encoding="utf-8")
    told = steers_later.written("s1", str(tmp_path), before)
    assert told is not None
    assert (len(told.files), told.more) == (20, 3)


def test_a_file_that_went_away_is_not_told(tmp_path: Path) -> None:
    skill = tmp_path / SKILL
    skill.parent.mkdir(parents=True)
    skill.write_text("x", encoding="utf-8")
    before = steers_later.look(str(tmp_path))
    skill.unlink()
    assert steers_later.written("s1", str(tmp_path), before) is None


def test_the_command_line_says_it_too() -> None:
    line = _visible_event_line({"type": "steering_written", "files": [{"path": SKILL}], "more": 2})
    assert line == f"(this text will steer later chats in this project: {SKILL} and 2 more)"
