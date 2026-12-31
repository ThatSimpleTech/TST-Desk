"""TD-5589: after its first list the agent sends only what changed.

An item is named by its number on the list that the request ended with, and 0 is a new
one. The list, its events and the to-do loop are the same as when the whole list came
each time, and an agent that still sends it whole is read as before.
"""

from __future__ import annotations

import json
import random
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from tests.chat_turns import GOAL, Chat, call, listed, say, shell, write
from tests.test_ending_table import BUILD, project
from tests.test_task_list import _env
from tstd.compaction_text import FOLD_HEADER
from tstd.goal_steps import sets_goal
from tstd.mock import Script
from tstd.protocol import TaskList, TaskListItem
from tstd.provider import ChatMessage, FunctionCall, ToolCall, content_as_text
from tstd.task_list import (
    LIST_MAX_ITEMS,
    ListRefused,
    SentItem,
    branch_task_list,
    change_list,
    fold_summary,
    merge_left_out,
    merged_text,
    read_changes,
    render_pinned,
    render_tasks,
    set_task_list,
)
from tstd.todo_loop import TurnTodoLoop, request_messages
from tstd.tools.aliases import resolve_call
from tstd.tools.registry import create_registry

__all__ = ["project"]

HEADER, FOOTER, DEPLOY = "Write the header", "Write the footer", "Put it online"
MAP: dict[str, Any] = {"n": 0, "content": "Draw the map"}


@pytest.fixture
async def chat(project: Path) -> AsyncIterator[Chat]:
    chat = Chat(project)
    yield chat
    await chat.close()


def changed(*tasks: dict[str, Any], goal: Any = None) -> Script:
    """A ``task_list`` call as the agent sends it after the first one."""
    return call("task_list", tasks=list(tasks), **({"goal": goal} if goal else {}))


def _list(*items: tuple[str, str] | tuple[str, str, str]) -> list[TaskListItem]:
    keys = ("content", "status", "note")
    return [TaskListItem.model_validate(dict(zip(keys, i, strict=False))) for i in items]


THREE = _list((HEADER, "done", "Looked at it"), (FOOTER, "in_progress"), (DEPLOY, "pending"))


def _change(before: list[TaskListItem], *tasks: dict[str, Any], **more: Any) -> Any:
    merged = change_list(before, read_changes(tasks, None)[0], **more)
    assert merged is not None
    return merged


def _answers(chat: Chat) -> list[str]:
    """What the ``task_list`` calls of the chat came back with."""
    found, calls = [], set()
    for message in chat.session.conversation:
        for made in message.tool_calls or []:
            if made.function is not None and made.function.name == "task_list":
                calls.add(made.id)
        if message.role == "tool" and message.tool_call_id in calls:
            found.append(content_as_text(message.content).split("\n\n[TST Desk]")[0])
    return found


def _pinned(chat: Chat, request: int = -1) -> list[str]:
    """The lines of the list that one of the last turn's requests ended with."""
    text = content_as_text(chat.mock.calls[request].messages[-1].content)
    return text[text.index("[Todo list, kept in view") :].split("\n\n[TST Desk]")[0].splitlines()


# ── What a call changes ──────────────────────────────────────────────────


def test_what_a_change_leaves_out_stays() -> None:
    before = [THREE[0], THREE[1].model_copy(update={"check": "Open the page"}), THREE[2]]
    merged = _change(before, {"n": 2, "status": "done", "note": "It fits"}, {"n": 3, "check": "Go"})
    footer = TaskListItem(content=FOOTER, status="done", check="Open the page", note="It fits")
    deploy = TaskListItem(content=DEPLOY, status="pending", check="Go")
    assert merged.items == [THREE[0], footer, deploy]
    assert merged.named == [footer, deploy]
    assert (merged.kept, merged.reworded, merged.unknown) == ([], [], [])


@pytest.mark.parametrize("n", [{"n": 0}, {}, {"n": 4}, {"n": 9}])
def test_a_new_item_comes_at_the_end(n: dict[str, int]) -> None:
    """0 is the number for one. An agent may leave it out, or count on by itself."""
    merged = _change(THREE, {"n": 2, "status": "done"}, {**n, "content": "Draw the map"})
    assert [i.content for i in merged.items] == [HEADER, FOOTER, DEPLOY, "Draw the map"]
    assert merged.items[-1].status == "pending"
    assert merged.added == ([(n["n"], "Draw the map")] if n.get("n") else [])


def test_a_number_that_no_item_has_changes_nothing_else() -> None:
    merged = _change(THREE, {"n": 7, "status": "done"}, {"n": 2, "status": "done"})
    assert [i.status for i in merged.items] == ["done", "done", "pending"]
    assert merged.unknown == [7]


def test_a_reopened_step_loses_the_reason_it_was_closed_for() -> None:
    before = _list((HEADER, "dropped", "Not wanted"), (FOOTER, "blocked", "No text yet"))
    merged = _change(before, {"n": 1, "status": "pending"}, {"n": 2, "note": "Still no text"})
    assert merged.items == _list((HEADER, "pending"), (FOOTER, "blocked", "Still no text"))


@pytest.mark.parametrize("status", ["blocked", "dropped"])
def test_a_closed_step_needs_its_reason(status: str) -> None:
    with pytest.raises(ListRefused, match=r"the reason in note \(item 1, \"Map\"\)"):
        _change(THREE, {"n": 1, "status": status}, {"n": 0, "content": "Map", "status": status})


def test_a_new_text_for_a_number() -> None:
    """It names the step anew when it still says all of it. If not, it may be another one."""
    merged = _change(THREE, {"n": 2, "content": "Write the footer with the address"})
    assert [i.content for i in merged.items] == [
        HEADER,
        "Write the footer with the address",
        DEPLOY,
    ]
    assert merged.reworded == [(FOOTER, "Write the footer with the address")]
    merged = _change(THREE, {"n": 2, "content": "Draw a map", "status": "in_progress"})
    assert [i.content for i in merged.items] == [HEADER, FOOTER, DEPLOY, "Draw a map"]


@pytest.mark.parametrize("status", ["pending", "in_progress", "blocked", "done", "dropped"])
@pytest.mark.parametrize(
    ("old", "new"),
    [
        # From a paid run: "points" alone made one step of the two.
        (
            "Read points.md and project files; enumerate points",
            "Point 1: money.euros thousands comma and two decimals",
        ),
        ("Build the login page", "Fix the header of the page"),
        ("Build the about page", "Build the contact page"),
        ("Build the settings page and its tests", "Build the settings page"),
        ("Point 1", "Point 2"),
    ],
)
def test_no_step_goes_under_the_number_of_another(old: str, new: str, status: str) -> None:
    """Neither an open one nor a finished one, whose check and note aren't the new one's."""
    own = {"content": old, "status": status, "check": "Open it", "note": "It works"}
    before = [TaskListItem.model_validate(own), *THREE[1:]]
    merged = _change(before, {"n": 1, "content": new, "status": "in_progress"})
    assert merged.items[:3] == before
    assert merged.items[3:] == [TaskListItem(content=new, status="in_progress")]
    assert not merged.reworded and not merged.closed_reworded
    assert f'"{new}" is not item 1 on the list, so it was added as item 4.' in merged_text(merged)


def test_a_finished_step_is_not_begun_again_as_another_one() -> None:
    longer = f"{HEADER} with the new logo"
    begun = _change(THREE, {"n": 1, "content": longer, "status": "in_progress"})
    assert begun.items == [*THREE, TaskListItem(content=longer, status="in_progress")]
    # In its own words it is, and one that stays finished may say more.
    again = _change(THREE, {"n": 1, "content": HEADER, "status": "in_progress"})
    assert [i.status for i in again.items] == ["in_progress", "in_progress", "pending"]
    more = _change(THREE, {"n": 1, "content": longer})
    assert more.items == [THREE[0].model_copy(update={"content": longer}), *THREE[1:]]


def test_the_text_comes_before_a_wrong_number() -> None:
    """An agent that left the finished step out counted its own list from there."""
    sent = [
        {"n": 1, "content": FOOTER, "status": "done"},
        {"n": 2, "content": DEPLOY, "status": "in_progress"},
        {"n": 3, "content": "Write to the shop", "status": "pending"},
    ]
    merged = _change(THREE, *sent)
    assert [(i.content, i.status) for i in merged.items] == [
        (HEADER, "done"),
        (FOOTER, "done"),
        (DEPLOY, "in_progress"),
        ("Write to the shop", "pending"),
    ]


def test_numbers_are_those_the_agent_read() -> None:
    """The first call of a reply moved the steps; the second one could not know."""
    shown = [item.content for item in THREE]
    now = [*THREE[1:], TaskListItem(content="Draw the map")]
    merged = _change(now, {"n": 2, "status": "done"}, shown=shown)
    assert (merged.items[0].content, merged.items[0].status) == (FOOTER, "done")
    assert _change(now, {"n": 1, "status": "done"}, shown=shown).unknown == [1]


def test_a_full_list_gives_up_finished_steps_for_new_ones() -> None:
    before = _list(*((f"Part {n}", "done" if n <= 3 else "pending") for n in range(1, 51)))
    new = [{"n": 0, "content": f"More {n}"} for n in range(1, 6)]
    merged = _change(before, *new)
    assert len(merged.items) == LIST_MAX_ITEMS
    names = [item.content for item in merged.items]
    # The three finished ones went; no open one did, and what has no room is named.
    assert names == [*(f"Part {n}" for n in range(4, 51)), "More 1", "More 2", "More 3"]
    assert [item.content for item in merged.no_room] == ["More 4", "More 5"]
    said = "the oldest finished ones made room (3), so the others have new numbers."
    assert said in merged_text(merged)
    assert "made room" not in merged_text(_change(before[:40], *new))


def test_what_a_call_finished_stays_on_a_full_list() -> None:
    """The app asks about it, and the person sees it done. The next call has its place."""
    before = _list(("Part 1", "in_progress"), *((f"Part {n}", "pending") for n in range(2, 51)))
    more = {"n": 0, "content": "One more"}
    merged = _change(before, {"n": 1, "status": "done"}, more)
    assert [i.content for i in merged.items] == [f"Part {n}" for n in range(1, 51)]
    assert merged.items[0].status == "done"
    assert merged_text(merged).splitlines() == [
        "The list is full (50 items), so these are not on it: One more",
        "Send them with your next call: what you finished now makes room then.",
    ]
    merged = _change(merged.items, more)
    assert [i.content for i in merged.items][-2:] == ["Part 50", "One more"]
    # One that was finished before goes first.
    before = _list(("Part 1", "done"), *((f"Part {n}", "pending") for n in range(2, 51)))
    merged = _change(before, {"n": 2, "status": "done"}, more)
    assert [i.content for i in merged.items][::49] == ["Part 2", "One more"]
    assert merged.no_room == [] and "Send them" not in merged_text(merged)


def test_the_list_of_another_job_is_only_changed_by_its_steps() -> None:
    """A small model numbers the list of the next job from 1: that names no step before it."""
    own = [SentItem(1, "Write the prices", "in_progress"), SentItem(2, "Write the hours")]
    assert change_list(THREE, own, other_job=True) is None
    merged = change_list(THREE, [SentItem(3, status="done"), own[1]], other_job=True)
    assert merged is not None and [i.status for i in merged.items][:3] == [
        "done",
        "in_progress",
        "done",
    ]


@pytest.mark.parametrize("seed", range(20))
def test_changes_lead_to_the_list_that_whole_lists_lead_to(seed: int) -> None:
    """A long job played twice, item for item: once each call has the whole list, once
    only what is new in it, with the numbers as the list is at that moment."""
    dice = random.Random(seed)
    whole: list[TaskListItem] = []
    by_change: list[TaskListItem] = []
    for step in range(60):
        sent, tasks = list(whole), []
        for at in sorted(dice.sample(range(len(sent)), min(len(sent), dice.randint(0, 3)))):
            status = dice.choice(["in_progress", "done", "done", "blocked", "pending"])
            update: dict[str, Any] = {"status": status}
            if status in ("blocked", "done") or sent[at].status == "blocked":
                update["note"] = f"Seen in step {step}"
            sent[at] = sent[at].model_copy(update=update)
            tasks.append({"n": at + 1, **update})
        for one in range(dice.randint(0, 2) if len(sent) < 45 else 0):
            item = {"content": f"Piece {step} {one}", "status": "pending", "check": "Look"}
            sent.append(TaskListItem.model_validate(item))
            tasks.append({"n": 0, **item})
        whole = merge_left_out(whole, sent, lambda item: item.status != "done").items
        if tasks:
            by_change = _change(by_change, *tasks).items
        assert by_change == whole
    assert len(whole) > 20


# ── The tool ─────────────────────────────────────────────────────────────


async def test_the_answer_says_what_a_number_did_not_find(tmp_path: Path) -> None:
    env = _env(tmp_path)
    await set_task_list(env.session, THREE)
    result = await env.call({"tasks": [{"n": 7, "status": "done"}, {"n": 2, "status": "done"}]})
    assert result.status == "success"
    assert "There is no item 7 on the list, so nothing was saved for it." in result.output
    assert render_tasks(env.session.task_list) in result.output
    assert [i.status for i in env.session.task_list] == ["done", "done", "pending"]

    result = await env.call({"tasks": [{"n": 7, "status": "done"}]})
    assert (result.status, result.error_code) == ("error", "task_list_invalid")
    assert "There is no item 7" in result.output and f"3. [pending] {DEPLOY}" in result.output
    assert len(env.lists()) == 2


async def test_a_new_item_says_where_it_went(tmp_path: Path) -> None:
    env = _env(tmp_path)
    await set_task_list(env.session, THREE)
    result = await env.call({"tasks": [{"n": 1, "content": "Draw a map"}]})
    assert '"Draw a map" is not item 1 on the list, so it was added as item 4.' in result.output
    result = await env.call({"tasks": [{"n": 5, "content": "Draw a plan"}]})
    assert "was added" not in result.output


async def test_a_change_needs_a_number_or_a_text(tmp_path: Path) -> None:
    env = _env(tmp_path)
    await set_task_list(env.session, THREE)
    result = await env.call({"tasks": [{"n": 2, "status": "done"}, {"n": 0, "status": "done"}]})
    assert result.error_code == "task_list_invalid"
    assert env.session.task_list == THREE


async def test_a_field_cut_short_is_named_by_its_number(tmp_path: Path) -> None:
    env = _env(tmp_path)
    await set_task_list(env.session, THREE)
    long = [{"n": 3, "note": "n" * 501}, {"n": 0, "content": "c" * 201}]
    said = (await env.call({"tasks": long})).output
    assert "Saved cut short: item 3's note (501 characters, 500 fit), new item 2's content" in said


def test_a_small_model_writes_a_number_as_text() -> None:
    sent = {"tasks": [{"n": "2", "status": "completed", "note": None}]}
    _, real = resolve_call(create_registry(), "todo_write", sent)
    assert real == {"tasks": [{"n": 2, "status": "done"}]}


# ── In a chat ────────────────────────────────────────────────────────────


def _start(*more: dict[str, Any]) -> Script:
    items = [{"content": HEADER, "status": "in_progress", "check": BUILD}, {"content": FOOTER}]
    return call("task_list", goal=GOAL, tasks=[{"status": "pending", **i} for i in (*items, *more)])


CLOSE = [{"n": 1, "status": "done", "note": "It builds"}, {"n": 2, "status": "in_progress"}]


async def test_a_turn_that_sends_only_changes(chat: Chat) -> None:
    """The answers are one line, and each request ends with the open steps whole."""
    work = [write(path="a.py"), changed(*CLOSE), write(path="b.py"), shell(BUILD)]
    end = [changed({"n": 2, "status": "done"}), say("Yes, it builds."), shell(BUILD)]
    ended = await chat.send("Write a page.", _start(), *work, *end, say("Goal: met"))
    assert ended.outcome == "checked"
    assert chat.steps() == [(HEADER, "done"), (FOOTER, "done")]
    assert _answers(chat) == [
        f"Task list saved: 0 of 2 done. Next: 1. {HEADER}\n"
        "(The goal is new or changed; the user sees the change.)",
        f"Saved: 1 of 2 done. Next: 2. {FOOTER}",
        "Saved: all 2 done.",
    ]
    assert f"1. [in progress] {HEADER} | check: {BUILD}" in _pinned(chat, 1)
    pinned = _pinned(chat, 3)
    assert f"1. [done] {HEADER}" in pinned and f"2. [in progress] {FOOTER}" in pinned
    assert f"Goal: {GOAL['request']}" in pinned
    # The review has the checks and notes again.
    [review] = [note for note in chat.asked() if "Review round 1" in note]
    whole = f"The whole list:\n1. [done] {HEADER} | check: {BUILD} | note: It builds\n"
    assert whole + f"2. [done] {FOOTER}\n" in review
    # Every event has the whole list.
    lists = [e.items for e in chat.session.event_log.all_events if isinstance(e, TaskList)]
    assert all(len(items) == 2 for items in lists)


async def test_two_calls_in_one_reply_mean_the_same_list(chat: Chat) -> None:
    both = [{"n": 1, "content": f"{HEADER} and the menu"}], [{"n": 1, "status": "done"}, MAP]
    batch = tuple(("task_list", json.dumps({"tasks": tasks})) for tasks in both)
    reply = Script(kind="tool_call", tool_batch=batch)
    drop = {"status": "dropped", "note": "Later"}
    rest = [changed({"n": 2, **drop}, {"n": 3, **drop}), say("Yes, it is there.")]
    await chat.send("Write a page.", _start(), write(), reply, *rest, shell(BUILD))
    names = [HEADER + " and the menu", FOOTER, "Draw the map"]
    assert chat.steps() == list(zip(names, ["done", "dropped", "dropped"], strict=True))


async def test_after_a_number_a_call_without_one_adds(chat: Chat) -> None:
    """The step it does not name is not left out: it stays the agent's own, with no note."""
    new = changed({"content": "Draw the map", "status": "pending"})
    await chat.send("Write a page.", _start(), changed(CLOSE[0]), new, *[say("Later.")] * 3)
    assert [name for name, _ in chat.steps()] == [HEADER, FOOTER, "Draw the map"]
    assert not any(item.kept_open for item in chat.session.task_list)
    assert _answers(chat)[-1] == f"Saved: 1 of 3 done. Next: 2. {FOOTER}"
    loop = chat.session.todo_loop
    assert loop is not None and loop.by_number and loop.place()["by_number"]
    # Tried again after a failure, the turn still knows it; another message starts anew.
    assert TurnTodoLoop(chat.session, retry=True).by_number
    assert not TurnTodoLoop(chat.session, message="And now?").by_number


async def test_a_whole_list_after_a_number_is_told_what_it_left_out(chat: Chat) -> None:
    """Nobody can tell it from changes without their numbers: the list stays as for those,
    and the answer names the open steps, as after any whole list."""
    more = f"{FOOTER} with a map"
    again = listed((HEADER, "done"), (more, "in_progress"))
    await chat.send("Write a page.", _start(), changed(CLOSE[0]), again, *[say("Later.")] * 3)
    assert chat.steps() == [(HEADER, "done"), (FOOTER, "pending"), (more, "in_progress")]
    first, *notes = _answers(chat)[-1].splitlines()
    assert first == f"Saved: 1 of 3 done. Next: 3. {more}"
    assert notes[0].startswith(
        "Still on the list, because your list left them out while they were not finished: item 2."
    )
    assert [item.kept_open for item in chat.session.task_list] == [False, True, False]


async def test_a_finished_step_in_new_words_keeps_its_number(chat: Chat) -> None:
    """The second call of a reply counts as the agent read the list, before the first one."""
    both = [{"n": 1, "content": f"{HEADER} and the menu"}], [{"n": 1, "note": "Seen on a phone"}]
    batch = tuple(("task_list", json.dumps({"tasks": tasks})) for tasks in both)
    reply = Script(kind="tool_call", tool_batch=batch)
    await chat.send("Write a page.", _start(), changed(CLOSE[0]), reply, *[say("Later.")] * 3)
    item = chat.session.task_list[0]
    assert (item.content, item.status) == (f"{HEADER} and the menu", "done")
    assert item.note == "Seen on a phone"


async def test_a_whole_list_is_read_as_before(chat: Chat) -> None:
    """An agent that never sends a number: what it leaves out is kept, and it is told."""
    second = listed((HEADER, "done"), ("Draw the map", "in_progress"))
    await chat.send("Write a page.", _start(), write(), second, *[say("Later.")] * 3)
    assert chat.steps() == [(HEADER, "done"), ("Draw the map", "in_progress"), (FOOTER, "pending")]
    assert [item.kept_open for item in chat.session.task_list] == [False, False, True]
    first, *notes = _answers(chat)[-1].splitlines()
    assert first == "Task list saved: 1 of 3 done. Next: 2. Draw the map"
    assert notes[0].startswith("Still on the list, because your list left them out")


async def test_a_goal_alone_is_a_new_goal_for_the_list(chat: Chat) -> None:
    more = {**GOAL, "request": "Write a page with a map."}
    await chat.send("Write a page.", _start(), changed(goal=more), *[say("Later.")] * 3)
    assert chat.goal() == more["request"]
    assert chat.steps() == [(HEADER, "in_progress"), (FOOTER, "pending")]
    assert sets_goal([("task_list", {"goal": more, "tasks": []})], chat.session)
    await set_task_list(chat.session, [])
    assert not sets_goal([("task_list", {"goal": more, "tasks": []})], chat.session)


async def test_a_new_job_may_number_its_own_list(chat: Chat) -> None:
    """The steps before it go as they do for a whole list: finished ones, and only those."""
    await chat.send("Write a page.", _start(), changed(CLOSE[0]), *[say("Later.")] * 3)
    own = [{"n": 1, "content": "Write the prices", "status": "in_progress"}]
    own.append({"n": 2, "content": "Write the hours", "status": "pending"})
    await chat.send("Now a price list.", changed(*own, goal=GOAL), *[say("Later.")] * 3)
    names = [name for name, _ in chat.steps()]
    assert names == ["Write the prices", "Write the hours", FOOTER]


# ── Where the list is not pinned ─────────────────────────────────────────


@pytest.mark.parametrize("mode", ["off", "remind"])
async def test_without_a_pinned_list_the_answer_has_it(project: Path, mode: Any) -> None:
    chat = Chat(project, mode=mode)
    try:
        await chat.send("Write a page.", _start(), changed(*CLOSE), say("Later."))
        whole = render_tasks(chat.session.task_list)
        assert len(chat.session.task_list) == 2
        assert _answers(chat)[-1].startswith("Saved: 1 of 2 done.\n")
        assert whole in _answers(chat)[-1]
        assert render_tasks(chat.session.task_list) in fold_summary(chat.session)
    finally:
        await chat.close()


async def test_a_helper_gets_the_whole_list(chat: Chat) -> None:
    await chat.send("Write a page.", _start(), *[say("Later.")] * 3)
    chat.session.delegate_depth = 1
    chat.session.helper_kind = "reads"
    assert render_tasks(chat.session.task_list) in fold_summary(chat.session)
    ask = [ChatMessage(role="user", content="go")]
    assert request_messages(chat.session, ask) == ask


def test_the_pinned_list_shortens_only_what_is_closed() -> None:
    items = [
        TaskListItem(content="A", status="done", check="Run it", note="It ran"),
        TaskListItem(content="B", status="dropped", check="Run it", note="Not wanted"),
        TaskListItem(content="C", status="blocked", check="Run it", note="No key"),
        TaskListItem(content="D", status="pending", check="Run it", note="Half done"),
    ]
    assert render_pinned(items).splitlines() == [
        "1. [done] A",
        "2. [dropped] B | reason: Not wanted",
        "3. [blocked] C | check: Run it | reason: No key",
        "4. [pending] D | check: Run it | note: Half done",
    ]


# ── A folded turn, an edited message, a restart ──────────────────────────


async def test_a_fold_leaves_the_pinned_list_out(chat: Chat) -> None:
    await chat.send("Write a page.", _start(), changed(CLOSE[0]), *[say("Later.")] * 3)
    folded = fold_summary(chat.session)
    assert f"Goal: {GOAL['request']}" in folded
    assert HEADER not in folded and "end of every request" in folded
    # A review looks at the finished steps: their checks and notes stay in view.
    loop = chat.session.todo_loop
    assert loop is not None
    loop.review_round = 1
    assert f"1. [done] {HEADER} | check: {BUILD} | note: It builds" in fold_summary(chat.session)


async def _two_versions(chat: Chat) -> list[tuple[str, str]]:
    """A list, changes to it in a second message, and then that message edited."""
    await chat.send("Write a page.", _start(), changed(CLOSE[0]), *[say("Later.")] * 3)
    before = chat.steps()
    more = changed({"n": 2, "status": "in_progress"}, MAP)
    await chat.send("continue", more, *[say("Later.")] * 3)
    after = [(HEADER, "done"), (FOOTER, "in_progress"), ("Draw the map", "pending")]
    assert chat.steps() == after
    await chat.edit(1, "What is a footer?", say("The end of a page."))
    assert (chat.steps(), chat.goal()) == (before, GOAL["request"])
    return after


async def test_the_list_follows_the_branch(chat: Chat) -> None:
    after = await _two_versions(chat)
    await chat.branch(1, 0)
    assert (chat.steps(), chat.goal()) == (after, GOAL["request"])


async def test_the_calls_say_it_where_the_log_does_not(chat: Chat) -> None:
    """The changes are played on the last whole list. The log lost its start here."""
    after = await _two_versions(chat)
    log = chat.session.event_log
    log.replace(log.all_events[-1:])
    await chat.branch(1, 0)
    assert (chat.steps(), chat.goal()) == (after, GOAL["request"])


async def test_the_list_goes_on_after_a_restart(chat: Chat) -> None:
    await chat.send("Write a page.", _start(), changed(CLOSE[0]), *[say("Later.")] * 3)
    await chat.restart()
    assert chat.steps() == [(HEADER, "done"), (FOOTER, "pending")]
    done = [changed({"n": 2, "status": "done"}), say("Yes, it is there."), shell(BUILD)]
    await chat.send("continue", write(), *done, say("Goal: met"))
    assert chat.steps() == [(HEADER, "done"), (FOOTER, "done")]


def _played(*calls: tuple[list[dict[str, Any]], str]) -> list[ChatMessage]:
    """A conversation with these ``task_list`` calls, each with its result."""
    messages = []
    for n, (tasks, result) in enumerate(calls):
        arguments = json.dumps({"tasks": tasks})
        made = ToolCall(id=f"c{n}", function=FunctionCall(name="task_list", arguments=arguments))
        messages.append(ChatMessage(role="assistant", content=None, tool_calls=[made]))
        messages.append(ChatMessage(role="tool", content=result, tool_call_id=f"c{n}"))
    return messages


FIRST = [{"content": HEADER, "status": "in_progress"}, {"content": FOOTER, "status": "pending"}]


def test_reading_the_calls_back() -> None:
    long = "Task list saved: 0 of 2 done.\n1. [in progress] A\n2. [pending] B"
    kept = [{"content": HEADER, "status": "done"}]
    refused = (
        [{"n": 9, "status": "done"}],
        "There is no item 9 on the list. The list is:\n1. [done]",
    )
    said = _played(
        (FIRST, long.replace("A", HEADER).replace("B", FOOTER)),
        ([{"n": 1, "status": "done"}], f"Saved: 1 of 2 done. Next: 2. {FOOTER}"),
        refused,
        ([{"n": 0, "content": "Map"}], "Saved: 1 of 3 done. Next: 2. Write the footer"),
        (kept, "Task list saved: 1 of 3 done. Next: 2. Write the footer\nStill on the list"),
    )
    items = [(i.content, i.status, i.kept_open) for i in branch_task_list(said[:-2], [])]
    assert items == [(HEADER, "done", False), (FOOTER, "pending", False), ("Map", "pending", False)]
    # A whole list that left steps out: the answer no longer has them, the calls before do.
    items = [(i.content, i.status, i.kept_open) for i in branch_task_list(said, [])]
    assert items == [(HEADER, "done", False), (FOOTER, "pending", True), ("Map", "pending", True)]


def test_a_change_after_a_summary_goes_on_from_what_it_carried() -> None:
    note = ChatMessage(role="system", content=f"{FOLD_HEADER}\nYour todo list is at the end")
    said = [note, *_played(([{"n": 2, "status": "done"}], "Saved: 2 of 3 done. Next: 3. x"))]
    assert [i.status for i in branch_task_list(said, THREE)] == ["done", "done", "pending"]
