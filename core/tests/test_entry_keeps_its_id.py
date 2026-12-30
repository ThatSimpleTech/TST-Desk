"""An entry of the list at the end keeps its id for as long as it waits (TD-5593).

The window and the phone keep what the person chose by that id until it is sent (TD-5611):
with another one a No would be forgotten, and under a used one it would stand at another call.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.free_chats import Desk, desk, ended, lines
from tests.machine_helpers import eventually
from tests.test_asks_at_end import Scripted, answer, at_end, call, folder, listed, run, say
from tests.test_yes_counts_for import Works, asks_about_files, writes
from tstd.protocol import AsksWaiting
from tstd.session import Session

__all__ = ["folder", "lines"]
pytestmark = pytest.mark.usefixtures("lines")

OPTIONS = [{"label": "Postgres"}, {"label": "SQLite"}]
#: One of each kind that is known again: a command, a write with its picture, a question.
ASKS = (
    run("touch one.txt"),
    writes("notes.md", "Run the tests.\n"),
    call("ask_user", questions=[{"question": "Which database?", "options": OPTIONS}]),
)


def ids(chat: Session) -> list[str]:
    return [ask.id for ask in chat.asks.waiting]


async def sends(d: Desk, chat: Session, kind: str, **more: Any) -> None:
    await d.ws.send(json.dumps({"type": kind, "session_id": chat.id, **more}))


@pytest.mark.parametrize("between", ["nothing", "a restart", "a compaction"])
async def test_a_second_attempt_finds_its_entry(tmp_path: Path, folder: Path, between: str) -> None:
    data = tmp_path / "data"
    (folder / "notes.md").write_text("Use tabs.\n")
    second = (*ASKS, say("All of it waits."), run("touch one.txt"), say("Made."))

    async def goes_on(d: Desk, chat: Session) -> None:
        assert ids(chat) == before
        asks_about_files(chat)
        await chat.add_user_message("Try it again.")
        await ended(chat, 3)
        assert ids(chat) == before == [ask.id for ask in listed(chat)]
        # What the person chose under the id is still for that call.
        await answer(d, chat, allow=[before[0]])
        await ended(chat, 4)
        assert (folder / "one.txt").exists() and ids(chat) == before[1:]

    model = Works(*ASKS, say("All of it waits."), say("Hello."))
    async with at_end(data, folder, model) as (d, chat):
        asks_about_files(chat)
        await chat.add_user_message("Make the file, write the notes, set up the database.")
        await ended(chat)
        before = ids(chat)
        assert len(set(before)) == 3
        await chat.add_user_message("Say hello.")
        await ended(chat, 2)
        if between == "a compaction":
            was = len(chat.conversation)
            await sends(d, chat, "compact_context")
            await eventually(lambda: len(chat.conversation) < was, within=20)
        if between != "a restart":
            model.steps = model._one_by_one(second)
            return await goes_on(d, chat)
        sid = chat.id
    async with desk(data, Works(*second)) as d:
        await goes_on(d, await d.reopen(sid))


async def test_no_id_is_used_twice(tmp_path: Path, folder: Path) -> None:
    """The same command again once it was answered is another call, and so is every other one."""
    data, touch = tmp_path / "data", run("touch one.txt")
    seen: list[str] = []

    async def asks_anew(chat: Session, turn: int) -> str:
        await chat.add_user_message("Make it.")
        await ended(chat, turn)
        new = ids(chat)[-1]
        assert new not in seen
        seen.append(new)
        return new

    first = Scripted(touch, say("Waits."), touch, say("Made."), touch, say("Waits."), say("No."))
    async with at_end(data, folder, first) as (d, chat):
        await answer(d, chat, allow=[await asks_anew(chat, 1)])
        await ended(chat, 2)
        await answer(d, chat, deny=[await asks_anew(chat, 3)])
        await ended(chat, 4)
        sid = chat.id
    async with desk(data, Scripted(touch, say("Waits."), run("rm one.txt"), say("Waits."))) as d:
        chat = await d.reopen(sid)
        await asks_anew(chat, 5)
        await asks_anew(chat, 6)
        assert ids(chat) == seen[-2:]
        shown = [e.asks for e in chat.event_log.all_events if isinstance(e, AsksWaiting)]
        assert {ask.id for asks in shown for ask in asks} == set(seen)


async def test_each_version_of_a_message_keeps_its_own(tmp_path: Path, folder: Path) -> None:
    """The person edits the message, and the new one asks for the very same command."""
    touch = run("touch one.txt")
    model = Scripted(touch, say("Waits."), touch, say("Waits."))
    async with at_end(tmp_path / "data", folder, model) as (d, chat):
        await chat.add_user_message("Make one.txt.")
        await ended(chat)
        [first] = ids(chat)
        await sends(d, chat, "fork_from", user_index=0, content="Make one.txt, please.")
        await ended(chat, 2)
        [second] = ids(chat)
        assert first != second
        for sibling, entry in ((0, first), (1, second), (0, first)):
            await sends(d, chat, "set_branch", user_index=0, sibling_index=sibling)
            await eventually(lambda entry=entry: _shown(chat) == [entry], within=20)  # type: ignore[misc]
            assert ids(chat) == [entry]


def _shown(chat: Session) -> list[str]:
    return [ask.id for ask in listed(chat)]
