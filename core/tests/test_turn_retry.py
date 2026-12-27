"""What the log says of the last turn, for one that goes on after a restart."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import ANY

import pytest

from tests.chat_turns import GOAL, Chat, listed, met, named, say, shell, write
from tests.test_goal_end import _until
from tstd.mock import Script
from tstd.protocol import DaemonEvent, ToolCall, ToolResult, TurnComplete, UserTurn
from tstd.turn_retry import DONE_CHECK_ID, calls_of_last_turn


def _said(seq: int) -> UserTurn:
    return UserTurn(session_id="s", turn_id=f"t{seq}", content="go", seq=seq)


def _call(seq: int, ident: str, name: str = "shell", worker: str | None = None) -> ToolCall:
    return ToolCall(
        session_id="s", tool_call_id=ident, name=name, arguments={}, worker_id=worker, seq=seq
    )


def _back(seq: int, ident: str, output: str, worker: str | None = None) -> ToolResult:
    return ToolResult(
        session_id="s",
        tool_call_id=ident,
        status="success",
        output=output,
        truncated=False,
        worker_id=worker,
        seq=seq,
    )


def _calls(*events: DaemonEvent) -> list[tuple[str, str]]:
    return [(call.name, back.output) for call, back in calls_of_last_turn(events)]


def test_only_the_last_turns_calls_with_a_result_are_there() -> None:
    assert _calls() == []
    earlier = [_said(1), _call(2, "a"), _back(3, "a", "earlier")]
    now = [_said(4), _call(5, "a", "fs_write"), _back(6, "a", "now"), _call(7, "b")]
    assert _calls(*earlier, *now) == [("fs_write", "now")]


def test_an_id_used_again_belongs_to_the_latest_call() -> None:
    first = [_call(2, "a", "fs_read"), _back(3, "a", "one")]
    again = [_call(4, "a", "fs_write"), _back(5, "a", "two")]
    assert _calls(_said(1), *first, *again) == [("fs_read", "one"), ("fs_write", "two")]


def test_a_helpers_calls_and_the_done_checks_are_not_the_agents() -> None:
    helper = [_call(2, "h", worker="w"), _back(3, "h", "helper", worker="w")]
    check = [_call(4, f"{DONE_CHECK_ID}1"), _back(5, f"{DONE_CHECK_ID}1", "check")]
    assert _calls(_said(1), *helper, *check) == []


# ── What the turn did before it failed is its work ───────────────────────

MET = "Goal: met"
DOWN = Script(kind="error", status_code=401, error_code="auth_failed")
PAGE = write("<h1>Bread</h1>", "page.html")
FAILS = "python3 -m pytest nothing_here.py"


async def _again(chat: Chat, *script: Script) -> TurnComplete:
    """The failed turn is tried again with *script*, and ends."""
    before = len(chat._ends())
    chat._play(list(script))
    assert chat.session.retry_turn() is None
    return await chat._turn(before)


@pytest.mark.parametrize("had_goal", [False, True], ids=["a first job", "a later one"])
@pytest.mark.parametrize(
    ("work", "outcome", "needs"),
    [
        ([PAGE], "unchecked", []),
        ([PAGE, shell("python3 -m unittest test_page")], "checked", []),
        ([PAGE, shell(FAILS)], "needs_you", [("check", FAILS)]),
        ([shell("ls")], None, []),
    ],
    ids=["a page", "and a check that passed", "and one that failed", "only looked"],
)
async def test_tried_again_the_work_from_before_the_failure_counts(
    tmp_path: Path,
    work: list[Script],
    outcome: str | None,
    needs: list[tuple[str, str]],
    had_goal: bool,
) -> None:
    """The page was written, the server went away, and the second try only had to say so."""
    test = "import unittest\n\nclass T(unittest.TestCase):\n    def test(self): pass\n"
    (tmp_path / "test_page.py").write_text(test)
    chat = Chat(tmp_path)
    if had_goal:
        await chat.send("Write the prices.", listed(("Prices", "done"), goal=GOAL), say(MET))
    assert (await chat.send("Build the page.", *work, DOWN)).failed
    ended = await _again(chat, say("The page is there."), *met("It is there.", 3))
    assert (ended.outcome, named(ended)) == (outcome, needs)
    assert chat.asked() == ([] if outcome is None else [ANY])
    await chat.close()


@pytest.mark.goal_gate
async def test_tried_again_a_change_that_came_back_unrun_is_still_to_do(tmp_path: Path) -> None:
    chat = Chat(tmp_path)
    assert (await chat.send("Build the page.", PAGE, DOWN)).failed
    assert not (tmp_path / "page.html").exists()
    ended = await _again(chat, *[say(f"The page is there, look {n}.") for n in range(9)])
    assert ended.outcome == "unchecked"
    assert ("left", "page.html") in named(ended)
    await chat.close()


@pytest.mark.goal_gate
@pytest.mark.parametrize("replies", [1, 5], ids=["in one reply", "one at a time"])
async def test_tried_again_its_changes_are_counted_by_reply(tmp_path: Path, replies: int) -> None:
    """The first five replies with changes need no goal of their own."""
    files = [("fs_write", json.dumps({"path": f"{n}.html", "content": "x"})) for n in range(5)]
    each = 5 // replies
    work = [
        Script(kind="tool_call", tool_batch=files[n * each : (n + 1) * each])
        for n in range(replies)
    ]
    chat = Chat(tmp_path)
    await chat.send("Write the prices.", listed(("Prices", "done"), goal=GOAL), say(MET))
    assert (await chat.send("Now write five pages for the shop.", *work, DOWN)).failed
    assert (tmp_path / "4.html").exists()
    await _again(chat, PAGE, listed(("Pages", "done"), goal=GOAL), *met("All there.", 9))
    assert (tmp_path / "page.html").exists() is (replies == 1)
    await chat.close()


async def test_tried_again_it_is_not_asked_a_second_time_about_words(tmp_path: Path) -> None:
    soon = say("I'll write the footer now.")
    chat = Chat(tmp_path)
    todo = listed(("Write the footer", "pending"), goal=GOAL)
    ended = await chat.send("Build the page.", soon, todo, PAGE, DOWN)
    assert (ended.failed, chat.kinds()[0]) == (True, "promise_asked")
    chat._play([soon, soon, say("No answer.")])
    assert chat.session.retry_turn() is None
    await _until(lambda: chat.pauses() > 0)
    await chat.close()
    assert chat.kinds().count("promise_asked") == 1
    assert chat.kinds()[-2:] == ["sent_back", "paused"]
