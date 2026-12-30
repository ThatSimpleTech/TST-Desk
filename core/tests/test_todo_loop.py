"""The todo loop: the model's task list drives a long turn (TD-5459).

Each test runs the real agent loop against the scripted mock provider and
reads what the model was sent and what the window was told.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from tests.test_dispatch import make_config, start_loop, wait_for_turn
from tests.test_shell_tools import _python, make_shell_dispatcher
from tstd.config import DEFAULT_REVIEW_ROUNDS, LoopConfig, LoopEnforcement, LoopReview
from tstd.goal_end import review_part
from tstd.job_checks import LeftCheck
from tstd.mock import MockProvider, Script
from tstd.protocol import SessionState as SessionStateEvent
from tstd.protocol import TaskListItem, TodoLoop
from tstd.provider import (
    ChatMessage,
    FunctionCall,
    FunctionDefinition,
    ToolCall,
    ToolDefinition,
    content_as_text,
)
from tstd.router import TierRouter
from tstd.session import Session
from tstd.task_list import carry_text, pinned_text, render_tasks, saved_text
from tstd.todo_loop import (
    LIST_ASK_AFTER_CALLS,
    REMIND_STALE_CALLS,
    TurnTodoLoop,
    changes_the_work,
    is_change,
    is_check,
    request_messages,
    sent_back_text,
    worded_for,
)
from tstd.todo_notes import (
    CHECK_NOT_RUN,
    CHECK_STILL_RUNS,
    END_CHECK,
    LIST_ASK,
    NOTE_PREFIX,
    PUNCH_CHECKS_UNENDED,
    PUNCH_END_CHECK,
    PUNCH_LIST_ASK,
    PUNCH_REVIEW,
    PUNCH_RUN_CHECKS,
    REMIND_NO_LIST,
    REMIND_STALE,
    REVIEW,
    RUN_CHECKS,
    checks_left_text,
)
from tstd.tools.task_list import (
    PUNCH_LIST_DESCRIPTIONS,
    TASK_LIST_DESCRIPTIONS,
    TASK_LIST_TOOL,
)
from tstd.work_checks import shown_command

# ── Helpers ──────────────────────────────────────────────────────────────


def _list(*items: tuple[str, str], **extra: Any) -> Script:
    tasks = [{"content": content, "status": status, **extra} for content, status in items]
    return Script(
        kind="tool_call", tool_name="task_list", tool_arguments=json.dumps({"tasks": tasks})
    )


def _call(name: str, **arguments: Any) -> Script:
    return Script(kind="tool_call", tool_name=name, tool_arguments=json.dumps(arguments))


def _say(text: str) -> Script:
    return Script(kind="text", content=text)


def _kinds(session: Session) -> list[str]:
    return [e.kind for e in session.event_log.all_events if isinstance(e, TodoLoop)]


def _loop_events(session: Session) -> list[TodoLoop]:
    return [e for e in session.event_log.all_events if isinstance(e, TodoLoop)]


def _notes(session: Session) -> list[str]:
    """Every note the loop gave the model: on a tool result, or as a user message."""
    found: list[str] = []
    for m in session.conversation:
        if m.role == "tool" or (m.role == "user" and m.check):
            found += [
                part
                for part in content_as_text(m.content).split("\n\n")
                if part.startswith(NOTE_PREFIX)
            ]
    return found


def _tail(request: Any) -> str:
    """The last message the model was sent, as text."""
    return content_as_text(request.messages[-1].content)


async def _run(
    tmp_path: Path,
    brain: list[Script],
    *,
    message: str = "Build the page: a header, a footer and a contact form.",
    plan: bool = False,
    seed: list[TaskListItem] | None = None,
    mode: LoopEnforcement = "enforce",
    review: LoopReview = "basic",
    review_rounds: int = DEFAULT_REVIEW_ROUNDS,
) -> tuple[Session, MockProvider]:
    """Run one turn. The tests before ``loop.review`` (TD-5482) pin the review
    as it was, which ``basic`` keeps; the ``loop.review`` tests pass ``punch_list``."""
    session = Session(str(tmp_path))
    if seed is not None:
        session.task_list = list(seed)
    dispatcher = make_shell_dispatcher(tmp_path)
    mock = MockProvider(sequences={"test-brain": brain})
    router = TierRouter(lead_turns=80)
    router.set_plan(plan)
    loop = LoopConfig(enforcement=mode, review=review, review_rounds=review_rounds)
    config = make_config().model_copy(update={"loop": loop})
    await start_loop(session, router, mock, config, dispatcher.registry, dispatcher)
    await session.add_user_message(message)
    return session, mock


def _brain(mock: MockProvider) -> list[Any]:
    return [call for call in mock.calls if call.model == "test-brain"]


# ── Asking for a list ────────────────────────────────────────────────────


async def test_a_first_write_with_no_list_asks_for_one(tmp_path: Path) -> None:
    session, mock = await _run(
        tmp_path,
        [_call("fs_write", path="index.html", content="<h1>hi</h1>"), _say("Written.")],
    )
    await wait_for_turn(session, 1)

    assert _kinds(session) == ["list_asked"]
    assert _notes(session) == [LIST_ASK]
    # The ask names the user's own items first, then the model's steps.
    assert "every deliverable or requirement the user's message names" in LIST_ASK
    second = _brain(mock)[1]
    # The ask joins the write's result, so nothing comes between the result
    # and a steer or the next step.
    assert second.messages[-1].role == "tool"
    assert content_as_text(second.messages[-1].content).endswith(LIST_ASK)


async def test_reads_ask_for_a_list_only_at_the_third_call(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("a")
    reads = [_call("fs_read", path="a.txt") for _ in range(LIST_ASK_AFTER_CALLS)]
    session, _ = await _run(tmp_path, [*reads, _say("Read it.")])
    await wait_for_turn(session, 1)

    assert LIST_ASK_AFTER_CALLS == 3
    assert _kinds(session) == ["list_asked"]
    # Asked once, on the third call's result.
    results = [content_as_text(m.content) for m in session.conversation if m.role == "tool"]
    assert len(results) == 3
    assert [LIST_ASK in text for text in results] == [False, False, True]


async def test_two_reads_and_an_answer_are_never_asked(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("a")
    session, _ = await _run(
        tmp_path,
        [_call("fs_read", path="a.txt"), _call("fs_read", path="a.txt"), _say("It says a.")],
        message="What does a.txt say?",
    )
    await wait_for_turn(session, 1)

    assert _kinds(session) == []
    assert _notes(session) == []


async def test_a_list_written_first_is_not_asked_for(tmp_path: Path) -> None:
    session, _ = await _run(
        tmp_path,
        [
            _list(("Header", "in_progress"), ("Footer", "pending")),
            _call("fs_write", path="index.html", content="<header></header>"),
            _list(("Header", "done"), ("Footer", "done")),
            _call("fs_list", path="."),
            _say("Done: both checked."),
        ],
    )
    await wait_for_turn(session, 1)

    assert "list_asked" not in _kinds(session)


# ── Pinning ──────────────────────────────────────────────────────────────


async def test_every_request_after_the_list_ends_with_it(tmp_path: Path) -> None:
    session, mock = await _run(
        tmp_path,
        [
            _list(("Header", "in_progress"), ("Footer", "pending")),
            _call("fs_list", path="."),
            _list(("Header", "done"), ("Footer", "done")),
            _call("fs_list", path="."),
            _say("All checked."),
        ],
    )
    await wait_for_turn(session, 1)

    requests = _brain(mock)
    assert NOTE_PREFIX not in _tail(requests[0])  # no list yet
    second = _tail(requests[1])
    assert second.startswith("[Todo list, kept in view by TST Desk]")
    assert "Next open item: 1. Header" in second
    assert "2. [pending] Footer" in second
    # The pin is added to each request and never stored.
    assert not any(
        "kept in view by TST Desk" in content_as_text(m.content) for m in session.conversation
    )


def test_the_pin_joins_a_trailing_user_message() -> None:
    session = Session("/tmp/ws")
    session.task_list = [TaskListItem(content="Header", status="pending")]
    user = ChatMessage(role="user", content="carry on")
    tool = ChatMessage(role="tool", content="ok", tool_call_id="c1")

    joined = request_messages(session, [user])
    assert len(joined) == 1
    assert content_as_text(joined[0].content).startswith("carry on\n\n[Todo list")
    assert content_as_text(user.content) == "carry on"  # the stored message is untouched

    appended = request_messages(session, [user, tool])
    assert [m.role for m in appended] == ["user", "tool", "user"]
    assert appended[-1].check

    images = ChatMessage(
        role="user", content=[{"type": "image_url", "image_url": {"url": "data:,"}}]
    )
    [with_images] = request_messages(session, [images])
    assert isinstance(with_images.content, list)
    assert with_images.content[-1]["type"] == "text"

    session.task_list = []
    assert request_messages(session, [user, tool]) == [user, tool]


async def test_the_list_stays_pinned_after_an_in_turn_trim(tmp_path: Path) -> None:
    from tstd.context.tokens import HeuristicTokenCounter
    from tstd.context_fit import fit_inflight_turn

    session = Session(str(tmp_path))
    session.task_list = [
        TaskListItem(content="Header", status="done"),
        TaskListItem(content="Footer", status="in_progress", check="screenshot at 1280"),
    ]
    big = "x" * 40_000
    messages = [
        ChatMessage(role="system", content="sys"),
        ChatMessage(role="user", content="build it"),
    ]
    for n in range(6):
        messages.append(
            ChatMessage(
                role="assistant",
                content=None,
                tool_calls=[
                    ToolCall(
                        id=f"c{n}",
                        type="function",
                        function=FunctionCall(name="fs_read", arguments="{}"),
                    )
                ],
            )
        )
        messages.append(ChatMessage(role="tool", content=big, tool_call_id=f"c{n}"))
    tier = make_config().tier("brain")
    fitted, fit = fit_inflight_turn(messages, tier, HeuristicTokenCounter(), 20_000)
    assert fit is not None and fit.elided_results > 0
    request = request_messages(session, fitted)
    tail = content_as_text(request[-1].content)
    assert "Next open item: 2. Footer (check: screenshot at 1280)" in tail


# ── Sending back and reviewing ───────────────────────────────────────────


async def test_an_early_stop_with_open_items_is_sent_back(tmp_path: Path) -> None:
    session, mock = await _run(
        tmp_path,
        [
            _list(("Header", "done"), ("Footer", "pending"), check="look at it"),
            _say("Next I'll do the footer."),
            _list(("Header", "done"), ("Footer", "done"), check="look at it"),
            _say("The footer is done."),
            _call("fs_list", path="."),
            _say("Both checked: the header and footer render."),
        ],
    )
    await wait_for_turn(session, 1)

    assert _kinds(session) == ["sent_back", "review_started", "review_clean"]
    sent = _notes(session)[0]
    assert "1 todo item still open (2)" in sent
    assert "Next: 2. Footer (check: look at it)" in sent
    events = [e for e in session.event_log.all_events if isinstance(e, TodoLoop)]
    assert events[0].open_items == 1 and events[0].next_item == "Footer"
    assert len(_brain(mock)) == 6


async def test_a_review_round_says_how_many_there_can_be(tmp_path: Path) -> None:
    """TD-5522: the window shows "round 1 of up to 5"; other notes count nothing."""
    session, _ = await _run(
        tmp_path,
        [_list(("Header", "done")), _say("Done."), _call("fs_list", path="."), _say("Good.")],
    )
    await wait_for_turn(session, 1)
    limits = {
        e.kind: e.round_limit for e in session.event_log.all_events if isinstance(e, TodoLoop)
    }
    assert limits["review_started"] == LoopConfig().review_rounds


async def test_a_finished_list_starts_a_review_and_a_clean_round_ends(tmp_path: Path) -> None:
    session, mock = await _run(
        tmp_path,
        [
            _list(("Header", "done"), ("Footer", "done")),
            _say("All done."),
            _call("fs_list", path="."),
            _say("Checked again: header and footer match the request."),
        ],
    )
    done = await wait_for_turn(session, 1)

    assert _kinds(session) == ["review_started", "review_clean"]
    review = _notes(session)[0]
    assert review.startswith(f"{NOTE_PREFIX} Review round 1:")
    assert "Check each item on the work as it is now" in review
    assert "Add a todo item for each problem you find" in review
    # The report stands: the round tells only what is new (TD-5607).
    assert "Tell the user only what is different since your last reply" in review
    assert "how each item was checked" not in review
    assert done.error_code is None
    # The review round is named on the pin, too.
    assert "review round 1" in _tail(_brain(mock)[2])


async def test_a_round_that_changes_the_work_starts_another(tmp_path: Path) -> None:
    session, _ = await _run(
        tmp_path,
        [
            _list(("Header", "done"), ("Footer", "done")),
            _say("All done."),
            # Round 1 finds a problem, adds it and fixes it.
            _call("fs_list", path="."),
            _list(("Header", "done"), ("Footer", "done"), ("Fix footer spacing", "in_progress")),
            _call("fs_write", path="footer.html", content="<footer></footer>"),
            _list(("Header", "done"), ("Footer", "done"), ("Fix footer spacing", "done")),
            _say("Fixed the spacing."),
            # Round 2 finds nothing.
            _call("fs_list", path="."),
            _say("Checked again: nothing left to fix."),
        ],
    )
    await wait_for_turn(session, 1)

    events = [e for e in session.event_log.all_events if isinstance(e, TodoLoop)]
    assert [(e.kind, e.round) for e in events] == [
        ("review_started", 1),
        ("review_started", 2),
        ("review_clean", 2),
    ]


def _rounds_that_keep_editing(clean_round: bool) -> list[Script]:
    """Two review rounds that each change a file, then (optionally) one that does not."""
    brain = [
        _list(("Header", "done")),
        _say("All done."),
        _call("fs_write", path="header.html", content="<h1>a</h1>"),
        _say("Tweaked the header."),
        _call("fs_write", path="header.html", content="<h1>b</h1>"),
        _say("Tweaked it again."),
    ]
    if clean_round:
        brain += [_call("fs_list", path="."), _say("Nothing left to fix.")]
    return brain


async def test_the_last_review_round_allowed_ends_the_turn_though_it_changed_files(
    tmp_path: Path,
) -> None:
    session, _ = await _run(tmp_path, _rounds_that_keep_editing(False), review_rounds=2)
    await wait_for_turn(session, 1)

    events = [e for e in session.event_log.all_events if isinstance(e, TodoLoop)]
    assert [(e.kind, e.round) for e in events] == [
        ("review_started", 1),
        ("review_started", 2),
        ("review_limit", 2),
    ]
    assert (tmp_path / "header.html").read_text() == "<h1>b</h1>"


async def test_review_rounds_zero_means_no_count(tmp_path: Path) -> None:
    session, _ = await _run(tmp_path, _rounds_that_keep_editing(True), review_rounds=0)
    await wait_for_turn(session, 1)

    events = [e for e in session.event_log.all_events if isinstance(e, TodoLoop)]
    assert [(e.kind, e.round) for e in events] == [
        ("review_started", 1),
        ("review_started", 2),
        ("review_started", 3),
        ("review_clean", 3),
    ]


def test_review_rounds_defaults_to_five_and_cannot_be_negative() -> None:
    assert LoopConfig().review_rounds == DEFAULT_REVIEW_ROUNDS == 5
    with pytest.raises(ValidationError):
        LoopConfig(review_rounds=-1)


async def test_a_reopened_item_fixed_earns_another_round(tmp_path: Path) -> None:
    session, _ = await _run(
        tmp_path,
        [
            _list(("Header", "done")),
            _say("All done."),
            _call("fs_list", path="."),
            _list(("Header", "in_progress")),
            _call("fs_edit", path="header.html", old_string="<h1>", new_string="<h1 class=x>"),
            _list(("Header", "done")),
            _say("Fixed it."),
            _call("fs_list", path="."),
            _say("Checked again."),
        ],
    )
    (tmp_path / "header.html").write_text("<h1>hi</h1>")
    await wait_for_turn(session, 1)

    assert _kinds(session) == ["review_started", "review_started", "review_clean"]


async def test_a_round_that_changed_no_file_ends_whatever_it_did_to_the_list(
    tmp_path: Path,
) -> None:
    """A model may add an item for the review itself each round: that alone earns no round."""
    session, _ = await _run(
        tmp_path,
        [
            _list(("Header", "done")),
            _say("All done."),
            _list(("Header", "done"), ("Review round 1: re-verify every item", "in_progress")),
            _call("fs_list", path="."),
            _list(("Header", "done"), ("Review round 1: re-verify every item", "done")),
            _say("Checked again: the header matches the request."),
        ],
    )
    await wait_for_turn(session, 1)

    assert _kinds(session) == ["review_started", "review_clean"]


async def test_a_round_that_only_wrote_a_check_script_in_scratch_ends(tmp_path: Path) -> None:
    """A new check script in the scratch folder every round is checking, not changing the work."""
    session, _ = await _run(
        tmp_path,
        [
            _list(("Header", "done")),
            _say("All done."),
            _call("fs_write", path=".tst/scratch/chat/r1-check.py", content="print('ok')\n"),
            _call("fs_list", path="."),
            _say("Checked again: the header matches the request."),
        ],
    )
    await wait_for_turn(session, 1)

    assert _kinds(session) == ["review_started", "review_clean"]


@pytest.mark.parametrize(
    ("name", "arguments", "changes"),
    [
        ("fs_write", {"path": "index.html"}, True),
        ("fs_edit", {"path": "src/app.js"}, True),
        ("fs_write", {"path": ".tst/scratch/chat/check.py"}, False),
        ("fs_edit", {"path": "ABS/.tst/scratch/chat/check.js"}, False),
        ("fs_write", {"path": ".tst/scratch/../../index.html"}, True),
        ("fs_write", {"path": ".tst/scratchy/a.txt"}, True),
        ("delegate", {"task": "fix it"}, True),
        ("workflow", {}, True),
        ("shell", {"command": "python3 -m pytest -q"}, False),
        ("fs_read", {"path": "index.html"}, False),
        ("task_list", {"tasks": []}, False),
    ],
)
def test_what_changes_the_work_for_a_review_round(
    tmp_path: Path, name: str, arguments: dict[str, Any], changes: bool
) -> None:
    if isinstance(arguments.get("path"), str):
        arguments = {**arguments, "path": arguments["path"].replace("ABS", str(tmp_path))}
    assert changes_the_work(name, arguments, tmp_path) is changes


async def test_a_round_that_runs_no_check_is_asked_to(tmp_path: Path) -> None:
    session, _ = await _run(
        tmp_path,
        [
            _list(("Header", "done")),
            _say("All done."),
            _say("Still all done."),
            _call("fs_list", path="."),
            _say("Checked: the header renders."),
        ],
    )
    await wait_for_turn(session, 1)

    assert RUN_CHECKS in _notes(session)
    assert _kinds(session) == ["review_started", "review_clean"]


async def test_two_idle_stops_with_open_items_end_the_turn(tmp_path: Path) -> None:
    """It says which items are open, and waits for nobody (TD-5580)."""
    session, _ = await _run(
        tmp_path,
        [
            _list(("Header", "pending")),
            _say("I'll start soon."),
            _say("Still thinking."),
            # After "continue", it finishes.
            _list(("Header", "done")),
            _call("fs_list", path="."),
            _say("Done and checked."),
        ],
    )
    ended = await wait_for_turn(session, 1)
    assert _kinds(session) == ["sent_back"]
    assert (ended.failed, ended.outcome) == (False, "needs_you")
    assert [(need.kind, need.text) for need in ended.needs] == [("open", "Header")]
    states = [e.state for e in session.event_log.all_events if isinstance(e, SessionStateEvent)]
    assert "paused" not in states

    await session.add_user_message("continue")
    await wait_for_turn(session, 2)
    # The review ran nothing, so it is not checked (TD-5520).
    assert _kinds(session)[1:] == ["review_started", "review_unchecked"]


async def test_a_blocked_item_closes_the_list(tmp_path: Path) -> None:
    session, _ = await _run(
        tmp_path,
        [
            Script(
                kind="tool_call",
                tool_name="task_list",
                tool_arguments=json.dumps(
                    {
                        "tasks": [
                            {"content": "Header", "status": "done"},
                            {
                                "content": "Deploy",
                                "status": "blocked",
                                "note": "Needs the user's server login",
                            },
                        ]
                    }
                ),
            ),
            _say("Header done; deploy is blocked."),
            _call("fs_list", path="."),
            _say("Checked the header. Not done: deploy, which needs your login."),
        ],
    )
    await wait_for_turn(session, 1)

    assert _kinds(session) == ["review_started", "review_clean"]


# ── Left alone ───────────────────────────────────────────────────────────


async def test_an_old_list_does_not_send_a_new_question_back(tmp_path: Path) -> None:
    seed = [TaskListItem(content="Footer", status="pending")]
    session, mock = await _run(
        tmp_path, [_say("It's a contact page.")], message="What is this page?", seed=seed
    )
    await wait_for_turn(session, 1)

    assert _kinds(session) == []
    assert len(_brain(mock)) == 1
    # The old list is still in view, as work from before this message.
    tail = _tail(_brain(mock)[0])
    assert "1. [pending] Footer" in tail and "from before the user's message" in tail
    assert "Next open item" not in tail


async def test_plan_mode_is_left_alone(tmp_path: Path) -> None:
    session, _ = await _run(
        tmp_path,
        [_list(("Read the code", "pending")), _say("Here is the plan.")],
        plan=True,
    )
    await wait_for_turn(session, 1)

    assert _kinds(session) == []


def test_workflow_checkers_are_left_alone_and_unattended_runs_are_active() -> None:
    # TD-5604: workflow checkers are left alone, research helpers get no list,
    # while writing helpers and unattended charter runs own their lists.
    checker = Session("/tmp/ws")
    checker.delegate_depth = 1
    checker.helper_kind = "check"
    checker.task_list = [TaskListItem(content="x", status="pending")]
    assert not TurnTodoLoop(checker).active()
    assert request_messages(checker, [ChatMessage(role="user", content="go")])[0].content == "go"

    reader = Session("/tmp/ws")
    reader.delegate_depth = 1
    reader.helper_kind = "reads"
    reader.task_list = [TaskListItem(content="x", status="pending")]
    assert request_messages(reader, [ChatMessage(role="user", content="go")])[0].content == "go"

    run = Session("/tmp/ws")
    run.autonomy = True  # type: ignore[assignment]
    assert TurnTodoLoop(run).active()


# ── What counts as a change ──────────────────────────────────────────────


@pytest.mark.parametrize(
    ("name", "arguments", "changes"),
    [
        ("fs_write", {"path": "a"}, True),
        ("fs_edit", {"path": "a"}, True),
        ("delegate", {"task": "x"}, True),
        ("fs_read", {"path": "a"}, False),
        ("fs_list", {"path": "."}, False),
        ("task_list", {"tasks": []}, False),
        ("shell", {"command": "ls"}, False),
        ("shell", {"command": "grep -n foo a.txt"}, False),
        ("shell", {"command": "rm a.txt"}, True),
        ("shell", {"command": "pytest -q"}, True),
        ("shell", {"command": "ls > out.txt"}, True),
        ("shell", {}, True),
    ],
)
def test_what_counts_as_a_change(
    tmp_path: Path, name: str, arguments: dict[str, Any], changes: bool
) -> None:
    assert is_change(name, arguments, tmp_path) is changes


# ── The list's text ──────────────────────────────────────────────────────


def test_checks_notes_and_blocked_items_render() -> None:
    items = [
        TaskListItem(content="Header", status="done", note="Matches the mockup"),
        TaskListItem(content="Footer", status="in_progress", check="screenshot at 375 and 1280"),
        TaskListItem(content="Deploy", status="blocked", note="Needs the user's login"),
    ]
    assert render_tasks(items).splitlines() == [
        "1. [done] Header | note: Matches the mockup",
        "2. [in progress] Footer | check: screenshot at 375 and 1280",
        "3. [blocked] Deploy | reason: Needs the user's login",
    ]
    assert saved_text(items).splitlines()[0] == "Task list saved: 1 of 3 done, 1 blocked."
    assert saved_text(items).splitlines()[-1] == "Next: 2. Footer"
    assert "| check: screenshot at 375 and 1280" in carry_text(items)
    pin = pinned_text(items, review_round=2)
    assert "(1 of 3 done, 1 blocked, review round 2)" in pin
    assert pin.endswith(
        "Next open item: 2. Footer (check: screenshot at 375 and 1280). "
        "Work it, and keep the list current with task_list."
    )
    assert "No item is left to work." in pinned_text(items[:1] + items[2:])


def test_the_sent_back_note_names_the_next_item() -> None:
    items = [
        TaskListItem(content="A", status="done"),
        TaskListItem(content="B", status="pending"),
        TaskListItem(content="C", status="in_progress", check="run it"),
    ]
    text = sent_back_text(items)
    assert "2 todo items still open (2, 3)" in text
    assert "Next: 3. C (check: run it)." in text
    assert "mark it blocked with the reason in note" in text


def test_the_tool_offers_blocked_check_and_note() -> None:
    item = TASK_LIST_TOOL.parameters["properties"]["tasks"]["items"]
    statuses = ["pending", "in_progress", "done", "blocked", "dropped"]
    assert item["properties"]["status"]["enum"] == statuses
    asked = {"n", "content", "status", "check", "note", "ask", "waits_for"}  # TD-5607
    assert set(item["properties"]) == asked
    assert "required" not in item  # a change names only what is new in it (TD-5589)
    description = TASK_LIST_TOOL.description
    assert "every concrete thing the user names as its own item" in description
    assert "check is the real check that shows the item works" in description
    # The full guide rides once, on the ask, not on every request.
    for kind in ("Code, library or service", "App (desktop", "Website, UI, visual or 3D"):
        for ask in (LIST_ASK, PUNCH_LIST_ASK):
            assert kind in ask
        assert kind not in description
        assert kind not in TASK_LIST_DESCRIPTIONS["enforce"]
    assert "R&D, experiment or data" in LIST_ASK
    assert "R&D, experiment or data" in PUNCH_LIST_ASK


# ── loop.enforcement ─────────────────────────────────────────────────────


def test_enforce_is_the_default_and_the_modes_are_four() -> None:
    assert LoopConfig().enforcement == "enforce"
    for mode in ("enforce", "remind", "off", "end_check"):
        assert LoopConfig(enforcement=mode).enforcement == mode
    with pytest.raises(ValueError):
        LoopConfig.model_validate({"enforcement": "strict"})


async def test_off_offers_the_tool_and_nothing_more(tmp_path: Path) -> None:
    session, mock = await _run(
        tmp_path,
        [
            _call("fs_write", path="index.html", content="<h1>hi</h1>"),
            _list(("Header", "pending")),
            _say("Next I'll do the header."),
        ],
        mode="off",
    )
    await wait_for_turn(session, 1)

    assert _kinds(session) == []
    assert _notes(session) == []
    requests = _brain(mock)
    assert len(requests) == 3  # not sent back
    assert "kept in view by TST Desk" not in _tail(requests[2])
    [tool] = [d for d in requests[0].tools or [] if d.function and d.function.name == "task_list"]
    assert tool.function is not None
    assert tool.function.description == TASK_LIST_DESCRIPTIONS["off"]


async def test_remind_reminds_and_blocks_nothing(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("a")
    reads = [_call("fs_read", path="a.txt") for _ in range(LIST_ASK_AFTER_CALLS)]
    session, mock = await _run(
        tmp_path,
        [*reads, _list(("Header", "pending")), _say("Next I'll do the header.")],
        mode="remind",
    )
    await wait_for_turn(session, 1)

    requests = _brain(mock)
    assert REMIND_NO_LIST not in _tail(requests[2])
    assert _tail(requests[3]).endswith(REMIND_NO_LIST)  # after the third call
    assert REMIND_NO_LIST not in _tail(requests[4])  # a list now exists
    assert "kept in view by TST Desk" not in _tail(requests[4])
    assert len(requests) == 5  # the open item did not send it back
    assert _kinds(session) == []
    assert not any(REMIND_NO_LIST in content_as_text(m.content) for m in session.conversation)


def test_remind_calls_a_list_stale_after_ten_calls() -> None:
    session = Session("/tmp/ws")
    session.task_list = [TaskListItem(content="Header", status="in_progress")]
    loop = TurnTodoLoop(session, "remind")
    session.todo_loop = loop
    loop.work_began = True
    loop.calls_since_list = REMIND_STALE_CALLS - 1
    assert loop.reminder() is None
    loop.calls_since_list = REMIND_STALE_CALLS
    assert loop.reminder() == REMIND_STALE
    [request] = request_messages(session, [ChatMessage(role="user", content="go")])[-1:]
    assert content_as_text(request.content).endswith(REMIND_STALE)


async def test_end_check_checks_once_and_ends(tmp_path: Path) -> None:
    session, mock = await _run(
        tmp_path,
        [
            _list(("Header", "done"), ("Footer", "pending")),
            _say("Done for now."),
            _call("fs_list", path="."),
            _say("Checked: the header works; the footer is not done."),
        ],
        mode="end_check",
    )
    await wait_for_turn(session, 1)

    assert _kinds(session) == ["review_started", "review_clean"]
    assert _notes(session) == [END_CHECK]
    assert len(_brain(mock)) == 4  # the open footer did not send it back again
    assert "Next open item: 2. Footer" in _tail(_brain(mock)[1])


def test_the_tool_is_worded_for_each_mode() -> None:
    plain = ToolDefinition(function=FunctionDefinition(name="fs_read", description="read"))
    tool = ToolDefinition(
        function=FunctionDefinition(name="task_list", description=TASK_LIST_TOOL.description)
    )
    for mode in ("enforce", "remind", "off", "end_check"):
        worded = worded_for([plain, tool], mode, "basic")  # type: ignore[arg-type]
        assert worded is not None
        assert worded[0] is plain
        assert worded[1].function is not None
        assert worded[1].function.description == TASK_LIST_DESCRIPTIONS[mode]
        # The arguments ask for the same as the description: a whole list each time, or
        # only what changed (TD-5589).
        item = worded[1].function.parameters["properties"]["tasks"]["items"]
        whole = "Send the whole list every time" in TASK_LIST_DESCRIPTIONS[mode]
        assert whole == (mode in ("off", "remind"))
        assert ("n" not in item["properties"]) == whole
        assert item.get("required") == (["content", "status"] if whole else None)
    assert "The turn cannot end" in TASK_LIST_DESCRIPTIONS["enforce"]
    for mode in ("off", "remind", "end_check"):
        assert "The turn cannot end" not in TASK_LIST_DESCRIPTIONS[mode]
    assert "review round" not in TASK_LIST_DESCRIPTIONS["off"]
    assert worded_for(None, "off") is None


# ── loop.review (TD-5482) ────────────────────────────────────────────────


def test_punch_list_is_the_default_review() -> None:
    assert LoopConfig().review == "punch_list"
    assert LoopConfig(review="basic").review == "basic"
    with pytest.raises(ValueError):
        LoopConfig.model_validate({"review": "strict"})


async def test_punch_list_asks_for_every_concrete_thing(tmp_path: Path) -> None:
    session, _ = await _run(
        tmp_path,
        [
            _call("fs_write", path="index.html", content="<h1>hi</h1>"),
            _say("Written.\n\nGoal: met"),
        ],
        review="punch_list",
    )
    await wait_for_turn(session, 1)

    # The other note is the comparison with the request (TD-5563).
    assert _kinds(session) == ["list_asked", "compared"]
    assert _notes(session)[0] == PUNCH_LIST_ASK
    assert "every concrete thing the user's message names, each as its own item" in PUNCH_LIST_ASK
    assert "detail and placement" in PUNCH_LIST_ASK
    assert "close-ups of each named part" in PUNCH_LIST_ASK
    assert "script the scene to measure the gaps and contacts" in PUNCH_LIST_ASK


async def test_punch_list_review_checks_each_item_by_kind(tmp_path: Path) -> None:
    session, _ = await _run(
        tmp_path,
        [
            _list(("Header", "done"), ("Footer", "done")),
            _say("All done."),
            _quick(0),
            _say("Checked each item: nothing to fix.\n\nGoal: met"),
        ],
        review="punch_list",
    )
    await wait_for_turn(session, 1)

    assert _kinds(session) == ["review_started", "review_clean"]
    review = _notes(session)[0]
    assert review == PUNCH_REVIEW.format(round=1) + review_part("")
    assert review.startswith(f"{NOTE_PREFIX} Review round 1:")
    # Missing details are added, then each item is checked by its kind.
    assert "Re-read the user's request" in review
    assert "add any that are missing" in review
    assert "close-ups of each named part from several angles" in review
    assert "compared with your earlier screenshots" in review
    assert "gaps and contacts between objects (bounding boxes)" in review
    assert "run the tests that cover each item" in review
    assert "launch it, use each flow and read its output" in review
    # The person has the reply before this note: nothing asks for it again.
    assert "nothing that would make the whole clearly better, end the turn." in review
    assert "final reply" not in PUNCH_REVIEW


@pytest.mark.parametrize("note", [PUNCH_REVIEW, PUNCH_END_CHECK])
def test_what_people_look_at_is_judged_as_a_whole_first(note: str) -> None:
    """TD-5555: checking part after part never asked whether the whole could look better. Since
    TD-5600 this holds for every kind of work, each with a line of its own."""
    whole, request, parts = (
        note.index(words)
        for words in ("Judge the whole of it", "Re-read the user's request", "close-ups of each")
    )
    assert whole < request < parts
    assert "the view a person opens on" in note
    assert "composition, light and colour, depth, and everything around the main subject" in note
    assert "Add a todo item for each change that would make it clearly better" in note
    assert "keep the better version" in note
    assert "The surroundings count even where the request does not spell them out" in note
    # A round that changed files leads to another, so the parts must not wait for the next one.
    assert "Then do steps 2 to 4 in this same round" in note
    # Not for work with nothing to see, and no redesign after a small change.
    assert "- Visual (" in note
    assert "a small change to something that exists, make no such changes" in note


def test_a_review_ends_only_when_the_whole_needs_nothing_either() -> None:
    assert "nothing to fix and nothing that would make the whole clearly better" in PUNCH_REVIEW


def test_the_list_plans_a_look_at_the_whole_before_close_ups() -> None:
    ask = PUNCH_LIST_ASK
    assert ask.index("the whole view a person opens on") < ask.index("close-ups of each named part")


async def test_punch_list_a_read_is_not_a_check(tmp_path: Path) -> None:
    script = [
        _list(("Header", "done")),
        _say("All done."),
        _call("fs_list", path="."),
        _say("Looked at the files: all good.\n\nGoal: met"),
        _call("browser_screenshot"),
        _say("Checked the screenshot: all good.\n\nGoal: met"),
    ]
    (tmp_path / "punch").mkdir()
    (tmp_path / "basic").mkdir()
    session, mock = await _run(tmp_path / "punch", list(script), review="punch_list")
    await wait_for_turn(session, 1)

    # The read did not count, so the round was asked to run its checks.
    assert _notes(session)[1:] == [PUNCH_RUN_CHECKS]
    assert "Reading files is not a check" in PUNCH_RUN_CHECKS
    assert _kinds(session) == ["review_started", "review_clean"]
    assert len(_brain(mock)) == 6

    # ``basic`` counts any call, as before: the read ends the round.
    basic, basic_mock = await _run(tmp_path / "basic", list(script), review="basic")
    await wait_for_turn(basic, 1)
    assert _notes(basic) == [REVIEW.format(round=1)]
    assert len(_brain(basic_mock)) == 4


def _failed(command: str, code: int) -> str:
    """The note about one check that failed: it names the command (TD-5521)."""
    left = LeftCheck(
        shown_command(command), f"exited with code {code}", names=frozenset(), left=frozenset()
    )
    return checks_left_text([left])


async def test_punch_list_a_failing_command_is_not_the_rounds_check(tmp_path: Path) -> None:
    """TD-5502: a round whose only check exits non-zero is asked once, naming the code."""
    fails = _call("shell", command=_python("import sys; sys.exit(4)"))
    script = [
        _list(("Header", "done")),
        _say("All done."),
        fails,
        _say("Ran the check: all good."),
        fails,
        _say("It still fails, and here is why.\n\nGoal: met"),
    ]
    session, mock = await _run(tmp_path, script, review="punch_list")
    await wait_for_turn(session, 1)

    assert _notes(session)[1:] == [_failed(_python("import sys; sys.exit(4)"), 4)]
    # It still failed, so the round is not one that found nothing (TD-5520).
    assert _kinds(session) == ["review_started", "review_failed"]
    ended = _loop_events(session)[-1]
    assert ended.check is not None and "sys.exit(4)" in ended.check
    assert len(_brain(mock)) == 6


def _quick(code: int, **extra: Any) -> Script:
    return _call("shell", command=_python(f"import sys; sys.exit({code})"), **extra)


@pytest.mark.parametrize(
    ("round_calls", "kind"),
    [
        ([_quick(0)], "review_clean"),
        ([_quick(0), _quick(5)], "review_failed"),
        ([], "review_unchecked"),
    ],
    ids=["passed", "failed-last", "nothing-ran"],
)
@pytest.mark.parametrize("mode", ["enforce", "end_check"])
async def test_only_a_check_that_passed_ends_the_review_clean(
    tmp_path: Path, mode: LoopEnforcement, round_calls: list[Script], kind: str
) -> None:
    """TD-5520: a failed check, or none, never reads as nothing to fix."""
    says = [_say("All good."), _say("Nothing more to do.")]
    script = [
        _list(("Header", "done"), ("Deploy", "blocked"), note="Needs the login"),
        _say("All done."),
        *round_calls,
        *says,
    ]
    session, _ = await _run(tmp_path, script, mode=mode, review="punch_list")
    await wait_for_turn(session, 1)

    assert _kinds(session) == ["review_started", kind]
    ended = _loop_events(session)[-1]
    assert ended.blocked_items == ["Deploy"]
    assert (ended.check is None) == (kind != "review_failed")


_SLOW = _python("import time; time.sleep(20)")
_POLL = _call("shell_job_output", job_id="job-1", wait_secs=10)
# One check, run again and again: each run ends with the next code in ``codes``.
_AGAIN = _python(
    "import pathlib, sys; left = pathlib.Path('codes'); code, *rest = left.read_text().split(); "
    "left.write_text(' '.join(rest)); sys.exit(int(code))"
)
_RERUN = _call("shell", command=_AGAIN)


@pytest.mark.parametrize(
    ("checks", "codes", "note"),
    [
        # It never ran: there is no such folder.
        ([_quick(0, cwd="gone")], "0", PUNCH_CHECKS_UNENDED.format(state=CHECK_NOT_RUN)),
        # Stopped at its time limit.
        (
            [_call("shell", command=_SLOW, timeout_secs=1, on_timeout="kill")],
            "0",
            PUNCH_CHECKS_UNENDED.format(state=CHECK_NOT_RUN),
        ),
        # It goes on after its time (TD-5602), and nobody looked.
        (
            [_call("shell", command=_SLOW, timeout_secs=1)],
            "0",
            PUNCH_CHECKS_UNENDED.format(state=CHECK_STILL_RUNS),
        ),
        # Started in the background, and nobody looked.
        (
            [_call("shell", command=_SLOW, background=True)],
            "0",
            PUNCH_CHECKS_UNENDED.format(state=CHECK_STILL_RUNS),
        ),
        # Looked at, and it failed.
        (
            [_call("shell", command=_AGAIN, background=True), _POLL],
            "3 0",
            _failed(_AGAIN, 3),
        ),
        # The last word on the work is that it fails.
        ([_RERUN, _RERUN], "0 5 0", _failed(_AGAIN, 5)),
    ],
    ids=[
        "no-such-folder",
        "timed-out",
        "outlived",
        "still-running",
        "failed-in-background",
        "failed-last",
    ],
)
async def test_punch_list_a_round_needs_a_check_that_passed(
    tmp_path: Path, checks: list[Script], codes: str, note: str
) -> None:
    """TD-5502: a check that did not end, or did not pass, leaves the round without one."""
    (tmp_path / "codes").write_text(codes)
    script = [_list(("Header", "done")), _say("All done."), *checks, _say("All good."), _RERUN]
    session, _ = await _run(tmp_path, [*script, _say("Checked.\n\nGoal: met")], review="punch_list")
    await wait_for_turn(session, 1)
    await session.shell_jobs.stop_all()

    assert _notes(session)[1:] == [note]
    assert _kinds(session) == ["review_started", "review_clean"]


@pytest.mark.parametrize(
    "checks", [[_quick(0, background=True), _POLL], [_RERUN, _RERUN]], ids=["job", "rerun"]
)
async def test_punch_list_a_check_that_passed_in_the_end_is_the_rounds_check(
    tmp_path: Path, checks: list[Script]
) -> None:
    (tmp_path / "codes").write_text("5 0")
    script = [_list(("Header", "done")), _say("All done."), *checks, _say("All good.\n\nGoal: met")]
    session, _ = await _run(tmp_path, script, review="punch_list")
    await wait_for_turn(session, 1)

    assert _notes(session)[1:] == []
    assert _kinds(session) == ["review_started", "review_clean"]


@pytest.mark.parametrize(
    ("name", "arguments", "checks"),
    [
        ("shell", {"command": "pytest -q"}, True),
        ("shell", {"command": "node measure.js"}, True),
        ("shell", {"command": "cat index.html"}, False),
        ("shell", {"command": "ls"}, False),
        ("browser_screenshot", {}, True),
        ("browser_navigate", {"url": "http://127.0.0.1:8000"}, True),
        ("desktop_screenshot", {}, True),
        ("desktop_launch", {"app": "Notes"}, True),
        ("fs_read", {"path": "a"}, False),
        ("fs_list", {"path": "."}, False),
        ("fs_grep", {"pattern": "x"}, False),
        ("fs_write", {"path": "a"}, False),
        ("fs_edit", {"path": "a"}, False),
        ("task_list", {"tasks": []}, False),
        ("web_fetch", {"url": "https://example.com"}, False),
    ],
)
def test_what_counts_as_a_check(
    tmp_path: Path, name: str, arguments: dict[str, Any], checks: bool
) -> None:
    assert is_check(name, arguments, tmp_path) is checks


async def test_punch_list_end_check_goes_through_the_request(tmp_path: Path) -> None:
    session, _ = await _run(
        tmp_path,
        [
            _list(("Header", "done")),
            _say("Done for now."),
            _call("fs_list", path="."),
            _say("Checked: the header works."),
        ],
        mode="end_check",
        review="punch_list",
    )
    await wait_for_turn(session, 1)

    assert _notes(session) == [PUNCH_END_CHECK]
    assert "Re-read the user's request" in PUNCH_END_CHECK
    assert "gaps and contacts between objects" in PUNCH_END_CHECK
    # A folder listing runs nothing and looks at nothing (TD-5520).
    assert _kinds(session) == ["review_started", "review_unchecked"]


async def test_the_tool_is_worded_for_the_review(tmp_path: Path) -> None:
    tool = ToolDefinition(
        function=FunctionDefinition(name="task_list", description=TASK_LIST_TOOL.description)
    )
    for mode in ("enforce", "end_check"):
        [punch] = worded_for([tool], mode, "punch_list") or []  # type: ignore[arg-type]
        assert punch.function is not None
        assert punch.function.description == PUNCH_LIST_DESCRIPTIONS[mode]
        assert PUNCH_LIST_DESCRIPTIONS[mode] != TASK_LIST_DESCRIPTIONS[mode]
        assert "every concrete thing the user names" in PUNCH_LIST_DESCRIPTIONS[mode]
        assert "measured gaps and contacts for 3D" in PUNCH_LIST_DESCRIPTIONS[mode]
    # The modes with no list to check read the same under either review.
    for mode in ("off", "remind"):
        [same] = worded_for([tool], mode, "punch_list") or []  # type: ignore[arg-type]
        assert same.function is not None
        assert same.function.description == TASK_LIST_DESCRIPTIONS[mode]

    # The setting reaches the request the model is sent.
    for review, expected in (
        ("punch_list", PUNCH_LIST_DESCRIPTIONS["enforce"]),
        ("basic", TASK_LIST_DESCRIPTIONS["enforce"]),
    ):
        (tmp_path / review).mkdir()
        session, mock = await _run(
            tmp_path / review,
            [_say("Hello.")],
            message="Hi",
            review=review,  # type: ignore[arg-type]
        )
        await wait_for_turn(session, 1)
        [offered] = [
            d for d in _brain(mock)[0].tools or [] if d.function and d.function.name == "task_list"
        ]
        assert offered.function is not None
        assert offered.function.description == expected
