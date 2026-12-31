"""The card of turns that really ran: the loop, the shell and the task list (TD-5607).

``test_turn_card.py`` has every row of the table. Here each kind of ending is brought about,
and what a chat's file holds of an older version gets its card when it is read.
"""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from tests.chat_turns import GOAL, Chat, call, listed, met, say, shell, write
from tests.test_ending_table import LINT, TEST, project
from tests.test_last_ending import _set
from tests.test_unmerged import _two_versions
from tstd.alerts import ending_card
from tstd.goal_end import COMES_BY_ITSELF, WRITE_WHEN_READY
from tstd.mock import Script
from tstd.protocol import DaemonEvent, ToolCall, TurnCard, TurnComplete
from tstd.session import SessionEventLog
from tstd.session_persist import SessionPersist
from tstd.turn_card import with_cards

__all__ = ["project"]
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX command lines")

PAGE, ONLINE = "Write the page", "Put the page online"
ASK = "Which phone number should be on the page?"
STILL_FAILS = "A test still fails, so it may not work."
LEFT = 'Some of it is left. Write "continue" to go on.'
BEGUN = [listed((PAGE, "in_progress"), goal=GOAL), write()]
DONE = listed((PAGE, "done"), goal=GOAL)


@pytest.fixture
async def chat(project: Path) -> AsyncIterator[Chat]:
    chat = Chat(project)
    yield chat
    await chat.close()


def _card(ended: TurnComplete) -> tuple[str, str | None, int] | None:
    return (ended.card.state, ended.card.line, ended.card.more) if ended.card else None


def _blocked(**says: str) -> Script:
    steps = [
        {"content": PAGE, "status": "done"},
        {"content": ONLINE, "status": "blocked", "note": "it is not on the list", **says},
    ]
    return call("task_list", tasks=steps, goal=GOAL)


def _ends(line: str) -> list[Script]:
    """The same end again and again, in other words each time."""
    return [say(f"The page is written. Look {n}.\n\n{line}") for n in range(6)]


async def test_a_question_is_the_card(chat: Chat) -> None:
    ended = await chat.send("Do it.", *BEGUN, _blocked(ask=ASK), *_ends("Goal: needs the user, it"))
    assert (ended.outcome, _card(ended)) == ("needs_you", ("needs_you", ASK, 0))


async def test_a_question_in_the_goal_line_is_the_card(chat: Chat) -> None:
    ended = await chat.send("Do it.", *BEGUN, DONE, *_ends(f"Goal: needs the user, {ASK}"))
    assert (ended.outcome, _card(ended)) == ("needs_you", ("needs_you", ASK, 0))


async def test_what_comes_by_itself_waits(chat: Chat) -> None:
    comes = {"waits_for": "The bank's list comes on Friday."}
    ended = await chat.send("Do it.", *BEGUN, _blocked(**comes), *_ends("Goal: waiting, the list"))
    # Who gets a mail is still decided by the outcome.
    assert ended.outcome == "needs_you"
    assert _card(ended) == ("waiting", "The bank's list comes on Friday.", 0)
    # What it waits for stands on the list.
    assert chat.session.task_list[-1].waits_for == comes["waits_for"]


@pytest.mark.parametrize("step", [None, _blocked()], ids=["alone", "beside a step"])
async def test_the_goal_line_alone_says_that_it_waits(chat: Chat, step: Script | None) -> None:
    line = "Goal: waiting, the third measurement ends at about 3 AM"
    ended = await chat.send("Do it.", *BEGUN, step or DONE, *_ends(line))
    assert _card(ended) == ("waiting", "The third measurement ends at about 3 AM.", 0)


async def test_who_does_not_say_what_for_is_to_be_written_to(chat: Chat) -> None:
    ended = await chat.send("Do it.", *BEGUN, DONE, *_ends("Goal: waiting"))
    assert _card(ended) == ("waiting", WRITE_WHEN_READY, 0)
    assert ended.card is not None and not ended.card.wakes
    # The list asks nothing of the person either.
    last = chat.session.task_list[-1]
    assert (last.content, last.note) == (COMES_BY_ITSELF, WRITE_WHEN_READY)


async def test_a_command_that_runs_on_wakes_the_chat(chat: Chat) -> None:
    long = call("shell", command="sleep 60", timeout_secs=1)
    waits = _blocked(waits_for="The build is running")
    ended = await chat.send("Do it.", *BEGUN, long, waits, *_ends("Goal: waiting, the build"))
    assert _card(ended) == ("waiting", "The build is running.", 0)
    assert ended.card is not None and ended.card.wakes and chat.session.at_work
    await chat.session.shell_jobs.stop_all()
    assert not chat.session.at_work


@pytest.mark.parametrize("named", [", the build", ""], ids=["named", "not named"])
async def test_a_wait_in_the_goal_line_alone_asks_nobody_to_write(chat: Chat, named: str) -> None:
    """A command wakes the chat, so neither the card nor the list may say to write."""
    long = call("shell", command="sleep 60", timeout_secs=1)
    ended = await chat.send("Do it.", *BEGUN, long, DONE, *_ends(f"Goal: waiting{named}"))
    assert _card(ended) == ("waiting", "The build." if named else None, 0)
    assert ended.card is not None and ended.card.wakes
    last = chat.session.task_list[-1]
    assert (last.content, last.note) == ("the build" if named else COMES_BY_ITSELF, None)
    await chat.session.shell_jobs.stop_all()


async def test_what_the_agent_says_is_missing_is_the_card(chat: Chat) -> None:
    missing = "the prices are missing on the drinks page"
    ended = await chat.send("Do it.", *BEGUN, DONE, *_ends(f"Goal: not met, {missing}") * 6)
    said = "The prices are missing on the drinks page."
    assert (ended.outcome, _card(ended)) == ("needs_you", ("not_finished", said, 0))


async def test_a_step_left_open_is_not_finished(chat: Chat) -> None:
    ended = await chat.send("Do it.", *BEGUN, say("So."), *[say(f"Look {n}.") for n in range(9)])
    assert (ended.outcome, _card(ended)) == ("needs_you", ("not_finished", LEFT, 0))


async def test_a_failing_test_and_then_an_older_one(chat: Chat, project: Path) -> None:
    _set(project, "test", 1)
    fails = ("not_finished", "A test still fails, so it may not work.", 0)
    ended = await chat.send("Do it.", *BEGUN, DONE, shell(TEST), *met("Done.", 9))
    assert _card(ended) == fails
    ended = await chat.send("continue", shell(TEST), say("It still fails."), *met("So.", 6))
    assert _card(ended) == ("not_finished", "An older test still fails.", 0)
    # Another job is done, and says once that the older test fails.
    script = [write(path="hours.py"), shell(LINT), say("The hours are in."), shell(LINT)]
    ended = await chat.send("Write the opening hours into hours.py.", *script, *met("Done.", 6))
    assert (ended.outcome, _card(ended)) == ("checked", ("done", "An older test still fails.", 0))


async def test_checked_changed_and_never_checked(chat: Chat) -> None:
    tested = [shell(TEST), DONE, say("The page is there."), shell(TEST)]
    ended = await chat.send("Do it.", *BEGUN, *tested, *met("Done.", 9))
    assert (ended.outcome, _card(ended)) == ("checked", ("done", None, 0))
    log = write("- VAT", "CHANGELOG.md")
    ended = await chat.send("Again.", *BEGUN, shell(TEST), DONE, log, *met("Done.", 9))
    assert _card(ended) == ("unchecked", "CHANGELOG.md was changed after the last test.", 0)
    ended = await chat.send("Once more.", *BEGUN, DONE, *met("Done.", 9))
    assert _card(ended) == ("unchecked", "No test shows yet that it is right.", 0)


async def test_a_plain_answer_has_no_card(chat: Chat) -> None:
    ended = await chat.send("What is a port?", say("A number."))
    assert (ended.outcome, ended.card) == (None, None)
    # An older engine sends no such field at all, so a window can tell the two apart.
    assert "card" in ended.model_dump()


async def _alone(root: Path, *script: Script) -> TurnComplete:
    """How the same job ends when nobody writes."""
    chat = Chat(root)
    try:
        return await chat.send("Do it.", *script)
    finally:
        await chat.close()


async def _second(chat: Chat, message: str, *script: Script) -> TurnComplete:
    """How the job ends when *message* comes while its test runs, and waits for its turn."""

    async def told(event: DaemonEvent, _log: SessionEventLog) -> None:
        if isinstance(event, ToolCall) and event.name == "shell":
            chat.session.event_log.unsubscribe(told)
            await chat.session.add_user_message(message)

    chat.session.event_log.subscribe(told)
    return await chat.send("Do it.", *script)


@pytest.mark.parametrize("edits", [True, False], ids=["a file written", "nothing written"])
async def test_a_second_message_that_is_only_answered_leaves_the_card(
    chat: Chat, project: Path, edits: bool
) -> None:
    """The step is still open and the test still fails, whoever was answered last (TD-5612)."""
    _set(project, "test", 1)
    begun = BEGUN if edits else BEGUN[:1]
    answers = [say(f"It is a quarter past nine. Look {n}.") for n in range(8)]
    ended = await _second(chat, "What time is it?", *begun, shell(TEST), *answers)
    alone = await _alone(project, *begun, shell(TEST), *answers)
    assert _card(ended) == _card(alone) == ("not_finished", STILL_FAILS, 0)
    assert (ended.outcome, ended.needs, ended.before) == ("needs_you", alone.needs, alone.before)
    assert ending_card(ended) == ("Not finished", STILL_FAILS)


async def test_a_second_message_can_be_the_work_too(chat: Chat) -> None:
    """The steps count as this job's only for as long as they are open."""
    looks = [say(f"I will look. Look {n}.") for n in range(2)]
    rest = [DONE, *met("The page is there.", 6)]
    ended = await _second(chat, "Add a footer.", *BEGUN, shell(TEST), *looks, *rest)
    assert (ended.outcome, ended.needs, ended.before) == ("unchecked", [], [])


@pytest.mark.goal_gate
async def test_a_page_never_written(tmp_path: Path) -> None:
    chat = Chat(tmp_path)
    ended = await chat.send("Build menu.html.", write("<h1>", "menu.html"), say("I built it."))
    assert _card(ended) == ("not_finished", "menu.html was never written.", 0)
    await chat.close()


async def test_a_conflict_of_this_job_and_from_before(tmp_path: Path) -> None:
    _two_versions(tmp_path, "page.html")
    chat = Chat(tmp_path, mode="off")
    said = ("not_finished", "page.html exists in two versions that must become one.", 0)
    ended = await chat.send("Merge it.", shell("git merge feature"), say("I merged it."))
    assert _card(ended) == said
    ended = await chat.send("continue", say("All is done."))
    assert (ended.outcome, _card(ended)) == (None, said)
    ended = await chat.send("Write the hours into h.py.", write(path="h.py"), say("There."))
    assert _card(ended) == said
    ended = await chat.send("Write the prices into p.py.", write(path="p.py"), say("There."))
    assert _card(ended) == ("unchecked", "No test shows yet that it is right.", 0)
    await chat.close()


# ── A chat of an older version ───────────────────────────────────────────


def _as_older(events: list[DaemonEvent]) -> list[str]:
    """The lines of the file as an engine from before the card wrote them."""
    ends = [e for e in events if isinstance(e, TurnComplete)]
    assert ends and all(e.card is not None for e in ends)
    return [e.model_dump_json(exclude={"card"} if e in ends else None) for e in events]


async def test_an_older_file_gets_its_cards_when_it_is_read(chat: Chat, tmp_path: Path) -> None:
    await chat.send("Do it.", *BEGUN, _blocked(ask=ASK), *_ends("Goal: needs the user, it"))
    await chat.send("Do the other.", *BEGUN, DONE, *met("Done.", 9))
    events = chat.session.event_log.all_events
    disk = SessionPersist(tmp_path / "sessions")
    folder = disk.dir_for(chat.session.id)
    folder.mkdir(parents=True)
    file = folder / "events.jsonl"
    file.write_text("\n".join(_as_older(events)) + "\n", encoding="utf-8")
    before = file.read_bytes()
    loaded = disk.load(chat.session.id)
    assert loaded is not None
    made = [e.card for e in loaded.events if isinstance(e, TurnComplete)]
    assert made == [e.card for e in events if isinstance(e, TurnComplete)]
    assert made[0] == TurnCard(state="needs_you", line=ASK)
    assert file.read_bytes() == before


async def test_a_file_of_this_version_is_left_as_it_is(chat: Chat) -> None:
    await chat.send("What is a port?", say("A number."))
    events = chat.session.event_log.all_events
    assert with_cards(events) is events


def test_an_older_ending_that_failed_has_a_card_only_when_its_job_ended() -> None:
    plain = TurnComplete(
        session_id="s", seq=1, tokens=1, cost=0, tier="brain", duration=1, failed=True
    )
    ended = plain.model_copy(update={"outcome": "needs_you", "needs": [], "seq": 2})
    older: list[DaemonEvent] = [
        TurnComplete.model_validate(e.model_dump(exclude={"card"})) for e in (plain, ended)
    ]
    made = [e.card for e in with_cards(older) if isinstance(e, TurnComplete)]
    assert made == [None, TurnCard(state="unchecked", line="No test shows yet that it is right.")]
