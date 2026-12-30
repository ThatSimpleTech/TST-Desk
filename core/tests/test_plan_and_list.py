"""An approved plan ends plan mode for the model too, and an open step cannot vanish.

Each test runs the real agent loop against the scripted mock provider and reads what the
model was sent and what the window was told.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from tests.chat_turns import left_before
from tests.test_dispatch import make_config, start_loop, wait_for_turn
from tests.test_shell_tools import make_shell_dispatcher
from tests.test_todo_loop import _brain, _call, _kinds, _list, _notes, _quick, _run, _say
from tstd.compaction_text import FOLD_HEADER
from tstd.config import CompactionConfig
from tstd.goal_end import says_go_on
from tstd.mock import MockProvider, Script
from tstd.plan_mode import PLAN_NOTE
from tstd.plan_review import answer
from tstd.protocol import (
    PlanPinned,
    ReviewPlan,
    TaskList,
    TaskListItem,
    TurnCard,
    TurnNeed,
    WorkGoal,
)
from tstd.provider import ChatMessage, content_as_text
from tstd.router import TierRouter
from tstd.session import Session
from tstd.task_list import branch_task_list
from tstd.todo_loop import FREE_CHANGES
from tstd.turn_card import make_card

# The goal gate runs here as it does in the app.
pytestmark = pytest.mark.goal_gate

PLAN = "1. Write the page.\n2. Test it."
ON = "Plan mode is on. You are planning"
GOAL = {"request": "Build the page", "quality": "It looks right", "check": "Open it"}


SECOND = {"content": "Second letter", "status": "done"}
DEPLOY = {"content": "Deploy", "status": "blocked", "note": "Needs a login"}


def _text(call: Any) -> str:
    return "\n".join(content_as_text(m.content) for m in call.messages)


def _said(session: Session) -> str:
    return "\n".join(content_as_text(m.content) for m in session.conversation)


def _items(session: Session) -> list[tuple[str, str]]:
    return [(i.content, i.status) for i in session.task_list]


def _goal_list(*items: tuple[str, str], **extra: Any) -> Script:
    tasks = [{"content": content, "status": status, **extra} for content, status in items]
    return _call("task_list", goal=GOAL, tasks=tasks)


async def _review(session: Session, n: int = 1, **decision: Any) -> None:
    for _ in range(300):
        if session.pending_plans:
            break
        await asyncio.sleep(0.02)
    call_id = next(iter(session.pending_plans))
    said = ReviewPlan(session_id=session.id, tool_call_id=call_id, **decision)
    assert answer(session, said) is None


async def _planning(
    tmp_path: Path, brain: list[Script], *, fold_at: int = 0
) -> tuple[Session, MockProvider, TierRouter]:
    session = Session(str(tmp_path))
    dispatcher = make_shell_dispatcher(tmp_path)
    mock = MockProvider(sequences={"test-brain": brain})
    router = TierRouter(lead_turns=80)
    router.set_plan(True)
    session.router = router
    config = make_config()
    if fold_at:
        config = config.model_copy(update={"compaction": CompactionConfig(fold_at_tokens=fold_at)})
    await start_loop(session, router, mock, config, dispatcher.registry, dispatcher)
    return session, mock, router


# ── The planning note ────────────────────────────────────────────────────


async def test_after_approval_no_request_says_plan_mode_is_on(tmp_path: Path) -> None:
    for n in range(14):
        (tmp_path / f"part{n}.txt").write_text(f"part {n} " * 3000)
    reads = [_call("fs_read", path=f"part{n}.txt") for n in range(14)]
    session, mock, _ = await _planning(
        tmp_path,
        [_call("exit_plan_mode", plan=PLAN), *reads, _say("done")],
        fold_at=20_000,
    )
    await session.add_user_message("Are these next steps right? Please look them over.")
    await _review(session, decision="approve")
    await wait_for_turn(session, 1, 10.0)

    first, *after = _brain(mock)
    assert ON in _text(first)
    assert any(FOLD_HEADER in _text(call) for call in after)
    assert [n for n, call in enumerate(after) if ON in _text(call)] == []
    # The plan itself stays readable in every one of them, the folded ones too.
    assert all("Write the page." in _text(call) for call in after)
    assert ON not in _said(session)


async def test_the_note_follows_the_switch(tmp_path: Path) -> None:
    session, mock, router = await _planning(tmp_path, [_say("a"), _say("b"), _say("c"), _say("d")])
    seen = []
    for n, on in enumerate((True, False, True, False), start=1):
        router.set_plan(on)
        await session.add_user_message(f"message {n}")
        await wait_for_turn(session, n)
        seen.append(ON in _text(_brain(mock)[-1]))
    assert seen == [True, False, True, False]


async def test_a_rejected_plan_keeps_the_note_and_an_edited_one_ends_it(
    tmp_path: Path,
) -> None:
    session, mock, _ = await _planning(
        tmp_path,
        [
            _call("exit_plan_mode", plan=PLAN),
            _call("exit_plan_mode", plan=PLAN),
            _say("ok"),
            _say("Goal: met"),
        ],
    )
    await session.add_user_message("Plan it.")
    await _review(session, decision="reject", feedback="Shorter.")
    await asyncio.sleep(0.2)
    await _review(session, decision="approve", plan="1. Only write the page.")
    await wait_for_turn(session, 1)
    calls = [_text(call) for call in _brain(mock)]
    assert [ON in text for text in calls[:3]] == [True, True, False]
    assert "1. Only write the page." in calls[2]


async def test_no_message_the_model_was_sent_changes_when_the_plan_is_approved(
    tmp_path: Path,
) -> None:
    """What a host has cached of a request is still the start of the next one."""
    session, mock, _ = await _planning(
        tmp_path,
        [
            _call("fs_list", path="."),
            _call("exit_plan_mode", plan=PLAN),
            _say("a"),
            _say("b"),
        ],
    )
    await session.add_user_message("Plan it.")
    await _review(session, decision="approve")
    await wait_for_turn(session, 1)
    await session.add_user_message("And now?")
    await wait_for_turn(session, 2)
    stored = [content_as_text(m.content) for m in session.conversation if m.role != "system"]
    for call in _brain(mock):
        sent = [content_as_text(m.content) for m in call.messages if m.role != "system"]
        for old, now in zip(sent, stored, strict=False):
            assert old.startswith(now) or ON in old, "only the end of a request may differ"
    assert not any(ON in text for text in stored)


async def test_asking_for_the_approval_again_says_it_still_holds(tmp_path: Path) -> None:
    """What an agent reads that is about to wait for an approval it has."""
    session, _, _ = await _planning(
        tmp_path,
        [
            _call("exit_plan_mode", plan=PLAN),
            _call("exit_plan_mode", plan="1. Another plan."),
            *[_say("Goal: met")] * 4,
        ],
    )
    await session.add_user_message("Are these next steps right? Please look them over.")
    await _review(session, decision="approve")
    await wait_for_turn(session, 1)
    refused = [content_as_text(m.content) for m in session.conversation if m.role == "tool"][1]
    assert "The user has approved the plan already and plan mode is off" in refused
    assert "that approval still holds. Carry the plan out now." in refused
    assert "there is no plan to approve" not in refused


async def test_with_no_approved_plan_open_the_refusal_is_the_old_one(tmp_path: Path) -> None:
    session, _, router = await _planning(tmp_path, [_call("exit_plan_mode", plan=PLAN), _say("ok")])
    router.set_plan(False)
    await session.add_user_message("Plan it.")
    await wait_for_turn(session, 1)
    assert "there is no plan to approve" in _said(session)


async def test_a_fold_after_the_approval_says_plan_mode_is_off(tmp_path: Path) -> None:
    """The fold keeps what the model said while it planned, and not the approval."""
    for n in range(14):
        (tmp_path / f"part{n}.txt").write_text(f"part {n} " * 3000)
    planning = replace(_call("fs_list", path="."), narration="I'm in plan mode, so I only read.")
    session, mock, _ = await _planning(
        tmp_path,
        [
            planning,
            _call("exit_plan_mode", plan=PLAN),
            *[_call("fs_read", path=f"part{n}.txt") for n in range(14)],
            *[_say("Goal: met")] * 4,
        ],
        fold_at=20_000,
    )
    await session.add_user_message("Are these next steps right? Please look them over.")
    await _review(session, decision="approve")
    await wait_for_turn(session, 1, 10.0)
    folded = [text for call in _brain(mock) if FOLD_HEADER in (text := _text(call))]
    assert folded and all("I'm in plan mode" in text for text in folded)
    assert all("Plan mode is off." in text for text in folded)


async def test_a_plan_is_open_only_when_this_version_marked_it() -> None:
    from tstd.plan_review import close_plan, plan_carry_text, restore_pinned_plan

    session = Session("/tmp/ws")
    old = PlanPinned(session_id=session.id, plan=PLAN, seq=1)
    restore_pinned_plan(session, [old])
    assert session.pinned_plan == PLAN and not session.plan_open
    assert not plan_carry_text(session).startswith("Plan mode is off.")
    marked = old.model_copy(update={"open": True, "seq": 2})
    restore_pinned_plan(session, [old, marked])
    assert session.plan_open and plan_carry_text(session).startswith("Plan mode is off.")
    await close_plan(session)
    restore_pinned_plan(session, [old, marked, *session.event_log.all_events])
    assert session.pinned_plan == PLAN and not session.plan_open


def test_the_plan_of_an_earlier_job_is_not_an_order() -> None:
    from tstd.plan_review import plan_carry_text

    session = Session("/tmp/ws")
    assert plan_carry_text(session) == ""
    session.pinned_plan = PLAN
    text = plan_carry_text(session)
    assert "carry it out" not in text and "unless the plan is finished" in text


async def test_a_chat_saved_with_the_note_loses_it_on_its_next_turn(
    tmp_path: Path,
) -> None:
    session, mock, router = await _planning(tmp_path, [_say("on it")])
    router.set_plan(False)
    session.conversation.extend(
        [
            ChatMessage(role="user", content=f"Verify the steps.\n\n{PLAN_NOTE}"),
            ChatMessage(role="assistant", content="Approved, working."),
        ]
    )
    await session.add_user_message("continue")
    await wait_for_turn(session, 1)
    text = _text(_brain(mock)[0])
    assert ON not in text and "Verify the steps." in text


async def test_the_walk_model_plans_once_and_takes_the_rejection(
    tmp_path: Path,
) -> None:
    from tstd.e2e_ui import _WalkModel
    from tstd.protocol import PlanReview

    session = Session(str(tmp_path))
    dispatcher = make_shell_dispatcher(tmp_path)
    router = TierRouter(lead_turns=80)
    router.set_plan(True)
    session.router = router
    config = make_config()
    await start_loop(session, router, _WalkModel(), config, dispatcher.registry, dispatcher)
    await session.add_user_message("Plan the greeting.")
    await _review(session, decision="reject")
    await wait_for_turn(session, 1)
    assert router.plan_mode
    assert len([e for e in session.event_log.all_events if isinstance(e, PlanReview)]) == 1


def test_clearing_old_results_keeps_the_approval_and_the_plan() -> None:
    from tests.test_clear_stale_results import COUNTER, ON, TIER, _conversation
    from tstd.context_clear import CLEARED_PREFIX, clear_stale_tool_results

    messages = _conversation(8, t1="exit_plan_mode")
    out, stats = clear_stale_tool_results(messages, TIER, COUNTER, ON)
    results = [content_as_text(m.content) for m in out if m.role == "tool"]
    assert stats is not None and results[1].startswith(CLEARED_PREFIX)
    assert not results[0].startswith(CLEARED_PREFIX)


# ── Steps a new list leaves out ──────────────────────────────────────────


async def test_a_verify_list_does_not_replace_the_steps_before_it(
    tmp_path: Path,
) -> None:
    session, _ = await _run(
        tmp_path,
        [
            _goal_list(
                ("Refactor score and stats", "in_progress"),
                ("Run the whole test suite and mend it", "pending"),
                ("Make the morning backup by hand", "pending"),
                ("Make the evening backup by hand", "pending"),
            ),
            _list(
                ("Read the plan", "in_progress"),
                ("Compare the code with the plan", "pending"),
            ),
            _list(("Read the plan", "done"), ("Compare the code with the plan", "done")),
            _say("yes, I read both. The plan is right."),
            _say("Everything is verified."),
            _say("Everything is verified."),
        ],
        message="Carry out the approved plan.",
        review="punch_list",
    )
    await asyncio.sleep(1.0)
    assert _items(session) == [
        ("Read the plan", "done"),
        ("Compare the code with the plan", "done"),
        ("Refactor score and stats", "pending"),
        ("Run the whole test suite and mend it", "pending"),
        ("Make the morning backup by hand", "pending"),
        ("Make the evening backup by hand", "pending"),
    ]
    assert "Still on the list, because your list left them out" in _said(session)
    # It is sent back, and then ends with them named: it is not done.
    assert _kinds(session)[-1] == "sent_back"
    ended = await _done(session)
    assert ended.outcome == "needs_you"
    assert [need.text for need in ended.needs if need.kind == "open"] == [
        "Refactor score and stats",
        "Run the whole test suite and mend it",
        "Make the morning backup by hand",
        "Make the evening backup by hand",
    ]


async def test_the_same_words_are_the_same_step_and_leave_no_double(tmp_path: Path) -> None:
    session, _ = await _run(
        tmp_path,
        [
            _goal_list(("Write the form", "in_progress"), ("Run pytest", "pending")),
            _list(("1. Write the form", "done"), ("Pytest: run it", "done")),
            *[_say("yes, done")] * 4,
        ],
    )
    await wait_for_turn(session, 1)
    assert _items(session) == [("1. Write the form", "done"), ("Pytest: run it", "done")]
    assert 'Taken as the same step in new words: "Run pytest" is now' in _said(session)


@pytest.mark.parametrize(
    ("step", "sent"),
    [
        ("Build the settings page, the export button and the tests", "Settings page"),
        (
            "Run the evening backup",
            "Check that the plan says how to run the evening backup",
        ),
        ("Write the form", "Write the contact form"),
    ],
)
async def test_a_longer_or_a_shorter_text_does_not_finish_a_step(
    tmp_path: Path, step: str, sent: str
) -> None:
    session, _ = await _run(
        tmp_path,
        [_goal_list((step, "pending")), _list((sent, "done")), *[_say("yes, done")] * 6],
    )
    await _done(session)
    assert _items(session) == [(sent, "done"), (step, "pending")]
    assert "Still on the list, because your list left them out" in _said(session)


async def test_two_steps_with_nearly_the_same_letters_are_two(tmp_path: Path) -> None:
    session, _ = await _run(
        tmp_path,
        [
            _goal_list(("Add tests for login", "pending"), ("Check phase 2 results", "pending")),
            _list(("Add tests for logout", "done"), ("Check phase 3 results", "done")),
            *[_say("yes, done")] * 6,
        ],
    )
    await asyncio.sleep(0.8)
    assert [c for c, s in _items(session) if s == "pending"] == [
        "Add tests for login",
        "Check phase 2 results",
    ]


async def test_a_dropped_step_needs_a_reason_and_the_person_reads_it(
    tmp_path: Path,
) -> None:
    dropped = {"content": "Footer", "status": "dropped", "note": "The page has none."}
    session, _ = await _run(
        tmp_path,
        [
            _goal_list(("Header", "in_progress"), ("Footer", "pending")),
            _list(("Header", "done"), ("Footer", "dropped")),
            _call("task_list", tasks=[{"content": "Header", "status": "done"}, dropped]),
            *[_say("yes, it opens")] * 5,
        ],
    )
    done = await wait_for_turn(session, 1)
    assert "needs the reason in note (item 2)" in _said(session)
    assert _items(session) == [("Header", "done"), ("Footer", "dropped")]
    assert [(n.kind, n.text, n.reason) for n in done.needs] == [
        ("dropped", "Footer", "The page has none.")
    ]
    assert done.outcome == "unchecked"


async def test_an_empty_list_does_not_wipe_open_steps(tmp_path: Path) -> None:
    session, _ = await _run(
        tmp_path,
        [
            _goal_list(("Header", "done"), ("Footer", "pending")),
            _list(),
            *[_say("yes")] * 4,
        ],
    )
    await asyncio.sleep(0.6)
    assert _items(session) == [("Footer", "pending")]


async def test_a_weak_model_that_never_sends_the_kept_steps_ends_with_them_named(
    tmp_path: Path,
) -> None:
    short = [_list((f"Round {n}", "done")) for n in range(3)]
    session, _ = await _run(
        tmp_path,
        [
            _goal_list(("Header", "pending"), ("Footer", "pending")),
            *[s for one in short for s in (one, _say("yes. All done."))],
            _say("All done."),
            _say("All done."),
        ],
    )
    ended = await _done(session)
    assert ended.outcome == "needs_you"
    assert [n.text for n in ended.needs if n.kind == "open"] == ["Header", "Footer"]
    assert [c for c, s in _items(session) if s == "pending"] == ["Header", "Footer"]
    # Nothing was refused, and a step is on the list once.
    assert len({c for c, _ in _items(session)}) == len(_items(session))


async def test_edits_of_a_plan_in_the_making_do_not_pile_up(tmp_path: Path) -> None:
    session, _ = await _run(
        tmp_path,
        [
            _list(("Read the code", "pending"), ("Ask about colours", "pending")),
            _list(("Write the parser", "pending")),
            _say("Here is the plan."),
        ],
        plan=True,
        seed=[TaskListItem(content="Footer", status="pending")],
    )
    await wait_for_turn(session, 1)
    assert _items(session) == [("Write the parser", "pending"), ("Footer", "pending")]


async def test_a_branch_gets_the_kept_steps_back(tmp_path: Path) -> None:
    session, _ = await _run(
        tmp_path,
        [
            _goal_list(
                ("Header", "pending"),
                ("Footer", "pending"),
                check="Open it",
                note="a | b",
            ),
            _list(("Tests", "in_progress")),
            *[_say("ok")] * 5,
        ],
    )
    await asyncio.sleep(0.8)
    assert len(session.task_list) == 3
    assert branch_task_list(session.conversation, []) == session.task_list
    # A restart reads the newest event, which has them too.
    newest = [e for e in session.event_log.all_events if isinstance(e, TaskList)][-1]
    assert newest.items == session.task_list


async def test_a_message_in_the_middle_of_the_work_loses_no_step(
    tmp_path: Path,
) -> None:
    session, _ = await _run(
        tmp_path,
        [
            _goal_list(("Header", "in_progress"), ("Footer", "pending")),
            _call("shell", command="sleep 0.4"),
            _list(("Blue button", "in_progress")),
            _say("The button is next."),
            _say("The button is next."),
        ],
    )
    for _ in range(200):
        if session.task_list:
            break
        await asyncio.sleep(0.01)
    await session.add_user_message("Also make the button blue.", steer=True)
    await asyncio.sleep(1.5)
    assert _items(session) == [
        ("Blue button", "in_progress"),
        ("Header", "pending"),
        ("Footer", "pending"),
    ]


async def test_dropping_every_step_is_reviewed_and_said(tmp_path: Path) -> None:
    out = [
        {"content": name, "status": "dropped", "note": "Not needed."} for name in ("Header", "Foot")
    ]
    session, mock = await _run(
        tmp_path,
        [
            _goal_list(("Header", "pending"), ("Foot", "pending")),
            _call("task_list", tasks=out),
            *[_say("I am finished.")] * 6,
        ],
        review="punch_list",
    )
    done = await wait_for_turn(session, 1)
    assert "review_started" in _kinds(session)
    assert any("reopen any you dropped" in _text(request) for request in _brain(mock))
    assert done.outcome == "unchecked"
    assert [n.kind for n in done.needs] == ["unclear", "dropped", "dropped"]


# ── A new message, and a list from before it ─────────────────────────────

OPEN = [
    TaskListItem(content="Header", status="done"),
    TaskListItem(content="Footer", status="pending"),
]
DONE = [TaskListItem(content="Header", status="done")]
OLD_GOAL = WorkGoal(request="The old job", quality="q", check="c")
WRITE = _call("fs_write", path="index.html", content="<h1>hi</h1>")
FROM_BEFORE = "These open items are from before the user's message."


async def _chat(
    tmp_path: Path,
    seed: list[TaskListItem],
    message: str,
    brain: list[Script],
    goal: WorkGoal | None = OLD_GOAL,
) -> tuple[Session, MockProvider]:
    """A chat that has *seed* on its list from an earlier job, and gets *message*."""
    session = Session(str(tmp_path))
    session.task_list = list(seed)
    session.work_goal = goal
    dispatcher = make_shell_dispatcher(tmp_path)
    mock = MockProvider(sequences={"test-brain": brain})
    router = TierRouter(lead_turns=80)
    await start_loop(session, router, mock, make_config(), dispatcher.registry, dispatcher)
    await session.add_user_message(message)
    return session, mock


async def _until(found: Callable[[], Any]) -> None:
    for _ in range(1000):
        if found():
            return
        await asyncio.sleep(0.02)
    raise TimeoutError


def _needs(ended: Any) -> list[tuple[str, str]]:
    return [(need.kind, need.text) for need in ended.needs]


def _done(session: Session, n: int = 1) -> Any:
    return wait_for_turn(session, n, 20)


@pytest.mark.parametrize("seed", [DONE, OPEN], ids=["finished", "still open"])
async def test_a_new_job_gets_its_own_goal_and_list(
    tmp_path: Path, seed: list[TaskListItem]
) -> None:
    files = [f"page{n}.html" for n in range(4)]
    session, mock = await _chat(
        tmp_path,
        seed,
        "Now build a settings page, a help page, a price page and an about page.",
        [
            # The first changes run as for a small follow-up; the next shows that it is a job.
            *[WRITE] * (FREE_CHANGES + 1),
            _goal_list(*[(name, "in_progress") for name in files]),
            *[_call("fs_write", path=name, content="x") for name in files],
            _quick(0),
            _list(*[(name, "done") for name in files]),
            _say("Yes, the check passed."),
            _quick(0),
            *[_say("All four pages are there.\n\nGoal: met")] * 4,
        ],
    )
    done = await _done(session)
    calls = [_text(call) for call in _brain(mock)]
    # The old goal is on no request; the old list is, only while it has a step open.
    assert not any("The old job" in text for text in calls)
    assert (FROM_BEFORE in calls[0]) == (seed is OPEN)
    results = [content_as_text(m.content) for m in session.conversation if m.role == "tool"]
    came_back = [n for n, text in enumerate(results, 1) if "Not run: write the goal" in text]
    assert came_back == [FREE_CHANGES + 1]
    assert session.work_goal is not None and session.work_goal.request == "Build the page"
    left = [("Footer", "pending")] if seed is OPEN else []
    assert _items(session) == [*[(name, "done") for name in files], *left]
    # The ending is this job's; the old step is named, and changes nothing.
    assert done.outcome == "checked"
    assert (done.needs, left_before(done)) == ([], [("open", text) for text, _ in left])
    assert "sent_back" not in _kinds(session)


async def test_a_new_list_without_a_goal_does_not_take_over_the_old_one(tmp_path: Path) -> None:
    session, _ = await _chat(
        tmp_path,
        DONE,
        "Now build a settings page.",
        [
            _list(("Settings page", "in_progress")),
            *[WRITE] * (FREE_CHANGES + 1),
            _goal_list(("Settings page", "in_progress")),
            WRITE,
            _say("Later."),
            _say("Later."),
        ],
    )
    await _done(session)
    results = [content_as_text(m.content) for m in session.conversation if m.role == "tool"]
    assert "The old job" not in results[0]
    assert "Not run: write the goal first" in results[FREE_CHANGES + 1]
    assert "Not run" not in results[FREE_CHANGES + 3]


async def test_the_ask_for_a_list_says_that_the_old_steps_stay(tmp_path: Path) -> None:
    """In a chat that never had a goal, as an older version saved it. The app writes it."""
    change, words = _call("fs_write", path="b.txt", content="b"), _say("I write b.txt.")
    session, _ = await _chat(
        tmp_path, OPEN, "Write b.txt.", [change, words, words, change, *[words] * 3], goal=None
    )
    await _done(session)
    assert _kinds(session).count("list_asked") == 1
    ask = next(text for text in _notes(session) if "has no todo list yet" in text)
    assert "stay on the list by themselves" in ask
    assert "answer it and leave the list as it is" in ask


async def test_a_new_list_that_copies_an_old_step_does_not_take_it_up(tmp_path: Path) -> None:
    """A model told to send the whole list often copies the old steps as they are."""
    session, mock = await _chat(
        tmp_path,
        OPEN,
        "Write me a letter.",
        [
            _goal_list(("Letter", "in_progress"), ("Footer", "pending")),
            _goal_list(("Letter", "done"), ("Footer", "pending")),
            *[_say("The letter is written.\n\nGoal: met")] * 4,
        ],
    )
    done = await _done(session)
    assert _items(session) == [("Letter", "done"), ("Footer", "pending")]
    assert "sent_back" not in _kinds(session) and done.outcome == "unchecked"
    assert left_before(done) == [("open", "Footer")]
    last = _text(_brain(mock)[-1])
    assert "No item of this job is left to work. From before the user's message: item 2." in last
    assert "Next open item" not in last


@pytest.mark.parametrize(
    "sent",
    [
        [("Header", "done"), ("Footer", "pending")],
        [("Footer", "in_progress"), ("Test the footer", "pending")],
    ],
    ids=["the old list again", "at work on it"],
)
async def test_an_old_step_the_agent_works_on_is_this_turns(
    tmp_path: Path, sent: list[tuple[str, str]]
) -> None:
    session, _ = await _chat(
        tmp_path,
        OPEN,
        "The footer first, then the rest.",
        [_list(*sent), WRITE, _say("The footer is next."), _say("The footer is next.")],
    )
    ended = await _done(session)
    # "The footer is next." is asked for the work once more before the end.
    assert _kinds(session) == ["sent_back", "promise_asked"]
    assert ended.outcome == "needs_you" and ("open", "Footer") in _needs(ended)
    # The goal is still the one of the job it goes on with, so the edit ran.
    assert session.work_goal == OLD_GOAL and (tmp_path / "index.html").exists()


@pytest.mark.parametrize("message", ["Continue.", "please go on", "Finish the rest"])
async def test_continue_with_open_steps_is_held_to_them(tmp_path: Path, message: str) -> None:
    session, mock = await _chat(
        tmp_path, OPEN, message, [_say("I will do the footer next."), _say("Next: the footer.")]
    )
    ended = await _done(session)
    assert _kinds(session) == ["sent_back"]
    assert (ended.outcome, _needs(ended)) == ("needs_you", [("open", "Footer")])
    first = _text(_brain(mock)[0])
    assert "Next open item: 2. Footer" in first and "The old job" in first


async def test_continue_keeps_a_blocked_step_that_a_new_list_leaves_out(tmp_path: Path) -> None:
    seed = [*OPEN, TaskListItem(content="Deploy", status="blocked", note="Needs a login")]
    session, _ = await _chat(
        tmp_path,
        seed,
        "continue",
        [_list(("Footer", "done")), _say("yes"), *[_say("Goal: needs the user, a login")] * 6],
    )
    done = await _done(session)
    assert _items(session) == [("Footer", "done"), ("Deploy", "blocked")]
    assert [(n.kind, n.text) for n in done.needs] == [("blocked", "Deploy")]


@pytest.mark.parametrize(
    "message", ["ok", "Shorten the title. Do it.", "Add a dark mode switch. Go ahead."]
)
async def test_a_small_job_beside_an_old_step_is_not_held_to_it(
    tmp_path: Path, message: str
) -> None:
    session, _ = await _chat(
        tmp_path,
        OPEN,
        message,
        [
            _goal_list(("The title", "in_progress")),
            WRITE,
            _quick(0),
            _list(("The title", "done")),
            _say("Yes, that is done."),
            *[_say("Goal: met")] * 5,
        ],
    )
    done = await _done(session)
    assert not {"sent_back", "paused"} & set(_kinds(session))
    assert done.outcome == "unchecked"
    assert (done.needs, left_before(done)) == ([], [("open", "Footer")])


async def test_a_message_that_replaces_the_work(tmp_path: Path) -> None:
    """The new list leaves the old step out; the model closes it when the result names it."""
    footer = {
        "content": "Footer",
        "status": "dropped",
        "note": "The user wants a letter instead.",
    }
    letter = {"content": "Letter", "status": "in_progress"}
    session, _ = await _chat(
        tmp_path,
        OPEN,
        "Forget the page. Write me a letter.",
        [
            _call("task_list", goal=GOAL, tasks=[letter]),
            _call("task_list", tasks=[letter | {"status": "done"}, footer]),
            _say("Yes, I read it again."),
            *[_say("Goal: met")] * 5,
        ],
    )
    done = await _done(session)
    assert "Still on the list from before the user's message: item 2." in _said(session)
    assert "sent_back" not in _kinds(session)
    assert _items(session) == [("Letter", "done"), ("Footer", "dropped")]
    assert [n.kind for n in done.needs] == ["dropped"] and done.outcome == "unchecked"


async def test_a_blocked_step_stays_beside_a_later_job_and_is_named_under_it(
    tmp_path: Path,
) -> None:
    """It waits for the person, so no other job takes it off or is held up by it."""
    seed = [TaskListItem(content="Deploy", status="blocked", note="Needs a login")]
    session, mock = await _chat(
        tmp_path,
        seed,
        "Write me a letter.",
        [
            _goal_list(("Letter", "in_progress")),
            WRITE,
            _quick(0),
            _list(("Letter", "done")),
            _say("Yes, I read it again."),
            _quick(0),
            _say("Goal: met"),
            # Done or dropped takes it off.
            _goal_list(("Second letter", "done")),
            _call("task_list", tasks=[SECOND, DEPLOY | {"status": "dropped", "note": "No site"}]),
            _say("Yes, I read it again."),
            *[_say("Goal: met")] * 5,
        ],
    )
    done = await _done(session)
    assert _items(session) == [("Letter", "done"), ("Deploy", "blocked")]
    assert session.task_list[1].note == "Needs a login"
    assert done.outcome == "checked"
    assert done.needs == []
    assert [(n.kind, n.text, n.reason) for n in done.before] == [
        ("blocked", "Deploy", "Needs a login")
    ]
    assert not {"sent_back", "paused"} & set(_kinds(session))
    assert "Still on the list from before the user's message: item 2." in _said(session)
    # The model has it in view from the first request on.
    assert "1. [blocked] Deploy | reason: Needs a login" in _text(_brain(mock)[0])

    await session.add_user_message("Write a second letter. There will be no site.")
    done = await _done(session, 2)
    assert _items(session) == [("Second letter", "done"), ("Deploy", "dropped")]
    assert [n.kind for n in done.needs] == ["dropped"]


async def test_a_fold_in_another_job_carries_neither_the_old_goal_nor_the_plan(
    tmp_path: Path,
) -> None:
    from tstd.plan_review import pin_plan
    from tstd.task_list import fold_summary
    from tstd.todo_loop import TurnTodoLoop

    session = Session(str(tmp_path))
    session.task_list, session.work_goal = list(OPEN), OLD_GOAL
    await pin_plan(session, PLAN)
    for message, own in (("Write me a letter.", False), ("Continue.", True)):
        session.todo_loop = TurnTodoLoop(session, message=message)
        assert session.todo_loop.owns_plan == own
        assert ("The old job" in fold_summary(session)) == own


# ── Stop, and trying again ───────────────────────────────────────────────


async def test_stop_keeps_the_list_and_go_on_picks_it_up(tmp_path: Path) -> None:
    session, _ = await _run(
        tmp_path,
        [
            _goal_list(("Header", "in_progress"), ("Footer", "pending")),
            Script(kind="stream", content="Working on the header, one part at a time. " * 200),
            _say("I will carry on with the header."),
            _say("Next: the header."),
        ],
    )
    await _until(lambda: session.task_list)
    await session.stop_turn()
    await _done(session)
    kinds = _kinds(session)
    await session.add_user_message("go on")
    await _done(session, 2)
    assert [c for c, _ in _items(session)] == ["Header", "Footer"]
    # Stopping asks nothing; "go on" holds the agent to the steps again.
    assert "sent_back" not in kinds
    assert _kinds(session)[len(kinds) :] == ["sent_back"]


@pytest.mark.parametrize(
    ("listed", "held"), [(True, True), (False, False)], ids=["its own list", "an older list"]
)
async def test_a_failed_turn_tried_again_owns_the_list_it_had_written(
    tmp_path: Path, listed: bool, held: bool
) -> None:
    down = Script(kind="error", status_code=401, error_code="auth_failed")
    before = [_goal_list(("Footer", "in_progress"), ("Test it", "pending"))] if listed else []
    session, _ = await _chat(
        tmp_path,
        OPEN,
        "Make the footer and test it.",
        [*before, down, *[_say("I will do the footer next.")] * 2],
    )
    assert (await _done(session)).failed
    assert session.retry_turn() is None
    if held:
        done = await _done(session, 2)
        assert _kinds(session)[-2:] == ["sent_back", "promise_asked"]
        assert done.outcome == "needs_you" and ("open", "Footer") in _needs(done)
    else:
        done = await _done(session, 2)
        assert not done.failed and "sent_back" not in _kinds(session)


async def test_a_failed_continue_tried_again_still_goes_on(tmp_path: Path) -> None:
    down = Script(kind="error", status_code=401, error_code="auth_failed")
    session, _ = await _chat(
        tmp_path, OPEN, "Continue.", [down, *[_say("I will do the footer next.")] * 2]
    )
    assert (await _done(session)).failed
    assert session.retry_turn() is None
    ended = await _done(session, 2)
    assert _kinds(session) == ["sent_back", "promise_asked"]
    assert (ended.outcome, _needs(ended)) == ("needs_you", [("open", "Footer")])


# ── New functions and fields ─────────────────────────────────────────────


def test_the_event_can_say_dropped() -> None:
    raw = json.dumps({"content": "x", "status": "dropped", "note": "why"})
    assert TaskListItem.model_validate_json(raw).status == "dropped"


def test_a_full_list_makes_room_with_finished_steps_and_names_the_rest() -> None:
    from tstd.task_list import merge_left_out, merged_text

    before = [TaskListItem(content=f"Old {n}") for n in range(3)]
    sent = [
        TaskListItem(content=f"New {n}", status="done" if n < 2 else "pending") for n in range(50)
    ]
    merged = merge_left_out(before, sent, lambda _: True)
    assert len(merged.items) == 50
    assert [i.content for i in merged.kept] == ["Old 0", "Old 1"]
    assert [i.content for i in merged.no_room] == ["Old 2"]
    assert "The list is full (50 items), so these are not on it: Old 2" in merged_text(merged)


def test_an_older_step_changes_no_ending_and_is_on_no_card() -> None:
    need = TurnNeed(kind="open", text="Footer")
    assert make_card("checked", [], [need]) == TurnCard(state="done")


@pytest.mark.parametrize(
    "message",
    [
        "continue",
        "Go on.",
        "keep going",
        "Carry on, please",
        "resume",
        "go ahead with the plan",
        "Continue where you left off.",
        "finish the rest",
        "Now continue, please",
        "Yes, proceed",
        "yes, continue",
        "finish it",
        # What the button of the card "Waiting" sends (TD-5602).
        "It's finished. Continue.",
        "It\u2019s finished, go on",
        "it is finished. please continue with the next step",
    ],
)
def test_a_whole_message_that_says_to_go_on(message: str) -> None:
    assert says_go_on(message)


@pytest.mark.parametrize(
    "message",
    [
        "ok",
        "yes",
        "sure",
        "next",
        "do it",
        "go ahead",
        "Yes, build it",
        # It may answer the agent's last question.
        "ok, continue",
        "Okay, go on.",
        "sure, keep going",
        "yep continue",
        "Shorten the title. Do it.",
        "Add a dark mode switch. Go ahead.",
        "Continue, but make the footer blue.",
        "Why did you stop? Keep going.",
        "continue the story about the dog",
        "It's finished.",
        "Is it finished? Continue.",
        "The letter says it's finished. Continue.",
        "It's finished. Continue with a blue footer.",
    ],
)
def test_any_other_message_does_not(message: str) -> None:
    assert not says_go_on(message)
