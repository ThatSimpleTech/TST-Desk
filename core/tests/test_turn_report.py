"""What a turn says outside its chat: once, and without the talk about the goal."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

import pytest

from tests.test_dispatch import make_config, wait_for_turn
from tests.test_dispatch import start_loop as start_dispatch_loop
from tstd.cli import _visible_event_line
from tstd.cli_turn import _TurnReader
from tstd.config import ProviderRetryConfig
from tstd.mock import MockProvider, Script
from tstd.output_cap import cut_text_note
from tstd.protocol import (
    AssistantDelta,
    DaemonEvent,
    StopCheck,
    StopCheckItem,
    TaskList,
    TaskListItem,
    TaskStatus,
    TodoLoop,
    ToolCall,
    UserTurn,
)
from tstd.router import TierRouter
from tstd.scheduler.email_delivery import final_assistant_text
from tstd.session import Session
from tstd.turn_report import TurnReport

REPORT = "Top three sellers: lamp, chair, table."
NOTHING = "I compared the work with the request and nothing is missing."

Event = dict[str, Any]


def _say(text: str, response: str | None = None) -> Event:
    return {
        "type": "assistant_delta",
        "delta": text,
        "response_id": response or f"r-{text[:20]}",
    }


def _call(name: str, call: str = "c1", *, status: str = "success", **args: Any) -> list[Event]:
    return [
        {"type": "tool_call", "tool_call_id": call, "name": name, "arguments": args},
        {"type": "tool_result", "tool_call_id": call, "status": status, "output": ""},
    ]


def _note(kind: str, *, asks_goal: bool | None = None) -> Event:
    """One of the app's notes; those that compare the work ask for the line about the goal."""
    asks = kind in ("review_started", "compared") if asks_goal is None else asks_goal
    return {"type": "todo_loop", "kind": kind, "asks_goal": asks}


def _taken_back(response: str, reason: str = "nothing_new") -> Event:
    return {"type": "assistant_retract", "response_id": response, "reason": reason}


def _list(*status: str) -> list[Event]:
    """A ``task_list`` call, and the list as it stands after it."""
    items = [{"content": f"step {n}", "status": state} for n, state in enumerate(status, 1)]
    call, result = _call("task_list", tasks=items)
    return [call, {"type": "task_list", "items": items}, result]


EDIT = _call("fs_write", path="report.md", content="x")
CHECK = _call("shell", command="python check.py")
SCRATCH = _call("fs_write", path=".tst/scratch/check.py", content="x")
#: What the agent said of a step it had marked done.
ANSWERED: Event = {"type": "goal_check", "scope": "item", "answer": "closer"}
#: The app asked, and gave up on an answer.
UNANSWERED: Event = {"type": "goal_check", "scope": "item", "answer": "unanswered"}
#: The next response begins.
MODEL: Event = {"type": "assistant_model", "response_id": "next"}

CASES: list[Any] = [
    pytest.param([_say(REPORT)], REPORT, id="no note"),
    pytest.param([_say("Let me look."), *CHECK, _say(REPORT)], REPORT, id="words before a call"),
    pytest.param(
        [_say(f"{REPORT}\n\nGoal: not met, 40 of 50 lamps")],
        f"{REPORT}\n\nGoal: not met, 40 of 50 lamps",
        id="a goal line nobody asked for",
    ),
    pytest.param(
        [
            _say(f"{REPORT}\n\nGoal: not met, 40 of 50 lamps"),
            _note("compared"),
            _say("Nothing is missing.\n\nGoal: met"),
        ],
        f"{REPORT}\n\nGoal: not met, 40 of 50 lamps\n\nNothing is missing.",
        id="a line of its own, and then the one that was asked for",
    ),
    pytest.param(
        [_say(f"{REPORT}\n\nGoal: met"), _note("compared"), _say("**Goal: met.**")],
        REPORT,
        id="the line before it was asked for",
    ),
    pytest.param(
        [
            _say(REPORT),
            _note("compared"),
            _say("Last week:\nGoal: not met, 40 of 50 lamps\n\nNothing is missing.\n\nGoal: met"),
        ],
        f"{REPORT}\n\nLast week:\nGoal: not met, 40 of 50 lamps\n\nNothing is missing.",
        id="only the line that was asked for goes",
    ),
    pytest.param(
        [_say(REPORT), _note("compared"), _say(f"{NOTHING}\n\n**The goal is met.** \u2705")],
        f"{REPORT}\n\n{NOTHING}",
        id="the line in other words",
    ),
    pytest.param(
        [_say(REPORT), _note("review_started", asks_goal=False), _say("Checked.\n\nGoal: met")],
        f"{REPORT}\n\nChecked.\n\nGoal: met",
        id="a round that does not ask for the line",
    ),
    pytest.param(
        [
            *[_say(REPORT, "r1"), _note("sent_back", asks_goal=True)],
            *[_say("Step 3 is part of step 1.\n\nGoal: met", "r2")],
        ],
        f"{REPORT}\n\nStep 3 is part of step 1.",
        id="asked about its steps by name",
    ),
    pytest.param(
        [
            *[_say(REPORT, "r1"), _say("The chair is third now.\n\nGoal: met", "r2"), UNANSWERED],
            *[_note("review_started"), _say("The chair is third now.\n\nGoal: met", "r3")],
            _taken_back("r3"),
        ],
        f"{REPORT}\n\nThe chair is third now.",
        id="said to the question about a step, and again after the note",
    ),
    pytest.param(
        [
            *[_say(REPORT, "r1"), _say("Yes, it passed.", "r2"), ANSWERED],
            *[_note("review_started"), _say("Yes, it passed.\n\nGoal: met", "r3")],
            _taken_back("r3"),
        ],
        REPORT,
        id="an answer about a step again after the note",
    ),
    pytest.param(
        [
            *[_say(REPORT, "r1"), _note("compared"), _say("The user has it already.", "r2")],
            _taken_back("r2"),
        ],
        REPORT,
        id="the app's own words",
    ),
    pytest.param(
        [_say(REPORT), _note("compared"), _say(f"{NOTHING}\n\nGoal: met")],
        f"{REPORT}\n\n{NOTHING}",
        id="compared, nothing changed",
    ),
    pytest.param(
        [_say(REPORT), _note("review_started"), *CHECK, _say("Yes, the check passed.")],
        f"{REPORT}\n\nYes, the check passed.",
        id="a round that only checks",
    ),
    pytest.param(
        [_say(REPORT), _note("review_started"), *SCRATCH, *CHECK, _say("It passed.")],
        f"{REPORT}\n\nIt passed.",
        id="a check script in the scratch folder",
    ),
    pytest.param(
        [
            _say(REPORT),
            _note("compared"),
            *_call("fs_write", status="error", path="a.md"),
            _say(NOTHING),
        ],
        f"{REPORT}\n\n{NOTHING}",
        id="an edit that failed",
    ),
    pytest.param(
        [
            _say(REPORT),
            _note("review_started"),
            _say("One number is wrong."),
            *EDIT,
            _say("Checking again."),
            *CHECK,
            _say("I corrected the chair.\n\nGoal: met"),
            _note("review_started"),
            _say("Goal: met"),
        ],
        f"{REPORT}\n\nI corrected the chair.",
        id="changed after the note",
    ),
    pytest.param(
        [_say(REPORT), _note("compared"), *EDIT, _say(REPORT, "r2")],
        REPORT,
        id="the same report again",
    ),
    pytest.param(
        [_say(REPORT), _note("compared"), _say("I will fix the chair."), *EDIT, _say("Goal: met")],
        REPORT,
        id="only words before the change",
    ),
    pytest.param([_note("compared"), _say(REPORT)], REPORT, id="nothing before the note"),
    pytest.param(
        [_say("I stop here."), _note("sent_back"), _say(REPORT), _note("compared"), _say(NOTHING)],
        f"{REPORT}\n\n{NOTHING}",
        id="sent back to an open step first",
    ),
    pytest.param(
        [
            _say(REPORT),
            _note("older_asked"),
            _say("Not asked for", "r2"),
            {"type": "assistant_retract", "response_id": "r2", "reason": "not_asked_for"},
        ],
        REPORT,
        id="a withdrawn answer",
    ),
    pytest.param(
        [_say(REPORT, "r1"), _say("Yes, I read it again.", "r2"), ANSWERED],
        REPORT,
        id="a finished step asked about again",
    ),
    pytest.param(
        [_say(REPORT, "r1"), _say("It is done.", "r2"), _say("Yes, it is.", "r3"), ANSWERED],
        REPORT,
        id="asked about twice again",
    ),
    pytest.param(
        [_say("Looking.", "r1"), *CHECK, _say(f"Yes, it passed.\n\n{REPORT}", "r2"), ANSWERED],
        REPORT,
        id="a report that begins with the answer",
    ),
    pytest.param(
        [_say("Done.", "r1"), _say("Not sure.", "r2"), ANSWERED, *CHECK, _say(REPORT, "r3")],
        REPORT,
        id="work after the answer",
    ),
    pytest.param(
        [*CHECK, _say("Yes, it passed.", "r1"), ANSWERED, _note("review_started"), _say(REPORT)],
        REPORT,
        id="only an answer before the note",
    ),
    pytest.param(
        [_say("Looking."), *CHECK, _say("Yes, it passed.", "r2"), ANSWERED, _note("compared")],
        "Yes, it passed.",
        id="an answer and nothing after it",
    ),
    pytest.param(
        [
            *[_say(REPORT), _note("review_started"), *EDIT],
            *[_say("Yes, the total is right now.", "r2"), ANSWERED, _say("Goal: met", "r3")],
        ],
        REPORT,
        id="an answer after the note",
    ),
    pytest.param([_note("compared"), _say("**Goal: met**")], "", id="no report"),
    pytest.param(
        [*_list("in_progress"), _say(REPORT, "r1"), *_list("done"), _say("Yes.", "r2"), ANSWERED],
        REPORT,
        id="beside the last tick",
    ),
    pytest.param(
        [
            *[*_list("in_progress", "pending"), _say("One down.", "r1")],
            *[*_list("done", "in_progress"), _say("Yes.", "r2"), ANSWERED],
        ],
        "Yes.",
        id="beside a tick that leaves a step open",
    ),
    pytest.param(
        [_say("I look at it once more.", "r1"), *_list("done"), *_list("done"), _say(REPORT)],
        REPORT,
        id="a later reply than the one beside the tick",
    ),
    pytest.param(
        [
            *[*_list("done"), _say(REPORT, "r1"), _note("sent_back")],
            *[_say("Once more.", "r2"), *_list("done"), _say("Yes.", "r3"), ANSWERED],
        ],
        REPORT,
        id="beside a list with nothing left to tick off",
    ),
    pytest.param(
        [
            *[_say(f"Yes, I did.\n\n{REPORT}", "r1"), *_list("done"), ANSWERED],
            *[_say("Yes.", "r2"), ANSWERED],
        ],
        REPORT,
        id="an answer and the report beside a tick",
    ),
    pytest.param(
        [_say(REPORT, "r1"), _note("sent_back"), *EDIT, _say("Yes, it is.", "r2"), ANSWERED],
        REPORT,
        id="sent back, and then only an answer",
    ),
    pytest.param(
        [_say("Done.", "r1"), _say(f"Here it is.\n\n{REPORT}", "r2"), _say("Yes.", "r3"), ANSWERED],
        f"Here it is.\n\n{REPORT}",
        id="the report when asked again",
    ),
    pytest.param(
        [_say(REPORT, "r1"), _say("It is done.", "r2"), _say("I said so.", "r3"), UNANSWERED],
        REPORT,
        id="asked again and never answered",
    ),
    pytest.param(
        [_say(REPORT, "r1"), MODEL, *CHECK, _say("Yes, it passed.", "r2"), ANSWERED],
        REPORT,
        id="a check in the next response",
    ),
    pytest.param(
        [
            *[_say("Yes, it adds up.\n\nTop three sellers: ", "r1"), ANSWERED],
            *[{**MODEL, "continues": True}, _say("lamp, chair, table.", "r2")],
        ],
        REPORT,
        id="cut at the output cap after the answer",
    ),
    pytest.param(
        [_say(REPORT), _note("compared"), _say(f"Checked again.\n\n{REPORT} No change.", "r2")],
        f"Checked again.\n\n{REPORT} No change.",
        id="the report again inside a longer one",
    ),
    pytest.param(
        [_say(f"{REPORT} The table is in report.md."), _note("compared"), _say(REPORT, "r2")],
        f"{REPORT} The table is in report.md.",
        id="a part of the report again",
    ),
    pytest.param(
        [_say("40"), _note("compared"), _say("I read all 40 rows again.")],
        "40\n\nI read all 40 rows again.",
        id="a word of the later reply is no repeat",
    ),
    pytest.param(
        [_say(REPORT), _note("compared"), _say("The chair is third."), _say(REPORT, "r3")],
        f"{REPORT}\n\nThe chair is third.",
        id="a repeat after something new",
    ),
    pytest.param(
        [*CHECK, _say("Yes, it passed."), ANSWERED, _note("compared"), _say("I look."), *CHECK],
        "Yes, it passed.",
        id="only an answer, and words before a call",
    ),
    pytest.param([_say("I look."), *CHECK], "I look.", id="only words before a call"),
    pytest.param(
        [_say(REPORT), _note("promise_asked"), _say("That was my whole answer.")],
        f"{REPORT}\n\nThat was my whole answer.",
        id="taken for a promise",
    ),
    pytest.param(
        [_say("I'll save it now."), _note("promise_asked"), *EDIT, _say(REPORT)],
        REPORT,
        id="a promise that was kept",
    ),
    pytest.param(
        [
            _say("Yesterday's."),
            _note("compared"),
            {"type": "user_turn", "content": "again", "steer": None},
            _say(REPORT),
        ],
        REPORT,
        id="the turn before is another",
    ),
]


@pytest.mark.parametrize(("events", "said"), CASES)
def test_a_report_goes_out_once(events: Sequence[Event], said: str) -> None:
    report = TurnReport()
    for event in events:
        report.take(event)
    assert report.text() == said


def _ticked(status: TaskStatus) -> TaskList:
    return TaskList(session_id="s", seq=1, items=[TaskListItem(content="Report", status=status)])


def test_a_message_says_which_text_the_done_check_sent_back() -> None:
    """TD-5579: the mail held the refused report beside the new one, as if both had passed."""

    def check(outcome: Literal["retry", "passed"], *, passed: bool) -> StopCheck:
        item = StopCheckItem(item="name the sources", source="goal", via="worker", passed=passed)
        return StopCheck(
            session_id="s", outcome=outcome, attempt=1, max_retries=3, items=[item], seq=1
        )

    events: list[DaemonEvent] = [
        _ticked("in_progress"),
        AssistantDelta(session_id="s", seq=1, delta=REPORT, response_id="r1"),
        TodoLoop(session_id="s", seq=2, kind="review_started", round=1),
        AssistantDelta(session_id="s", seq=3, delta=NOTHING, response_id="r2"),
        check("retry", passed=False),
        AssistantDelta(session_id="s", seq=4, delta="Sources: the two pages.", response_id="r3"),
        check("passed", passed=True),
    ]
    assert final_assistant_text(events) == (
        f"The done-check sent this text back (name the sources):\n\n{REPORT}\n\n"
        "Written after that:\n\nSources: the two pages."
    )
    # The next message begins anew.
    events += [
        UserTurn(session_id="s", seq=5, turn_id="t", content="and tomorrow?"),
        AssistantDelta(session_id="s", seq=6, delta=REPORT, response_id="r4"),
    ]
    assert final_assistant_text(events) == REPORT


@pytest.mark.parametrize(
    ("since", "last", "said"),
    [
        # It mends the work and says the same report again, or says nothing new.
        ([REPORT], "passed", REPORT),
        (["Goal: met"], "passed", REPORT),
        ([REPORT, NOTHING], "passed", f"{REPORT}\n\n{NOTHING}"),
        # Nothing accepted it.
        ([REPORT], "unchecked", f"The done-check sent this text back (name them):\n\n{REPORT}"),
        # To the end: the card says how the job ended, and the Plan pane why (TD-5607).
        ([REPORT], "failed", REPORT),
    ],
)
def test_a_report_that_the_done_check_took_after_all_goes_out_as_it_is(
    since: list[str], last: Literal["passed", "unchecked", "failed"], said: str
) -> None:
    """TD-5605: "sent this text back" stood above the report that it had accepted."""

    def check(outcome: Literal["retry", "passed", "unchecked", "failed"]) -> StopCheck:
        item = StopCheckItem(
            item="name them",
            source="goal",
            via="worker",
            passed=outcome == "passed",
            decided=outcome != "unchecked",
        )
        return StopCheck(
            session_id="s", outcome=outcome, attempt=1, max_retries=3, items=[item], seq=1
        )

    events: list[DaemonEvent] = [
        AssistantDelta(session_id="s", seq=1, delta=REPORT, response_id="r1"),
        TodoLoop(session_id="s", seq=2, kind="review_started", round=1, asks_goal=True),
        AssistantDelta(session_id="s", seq=3, delta="Goal: met", response_id="r2"),
        check("retry"),
    ]
    for text in since:
        if text is NOTHING:  # the app asked once more
            events.append(TodoLoop(session_id="s", seq=4, kind="compared", asks_goal=True))
        events.append(AssistantDelta(session_id="s", seq=4, delta=text, response_id=text))
    events.append(check(last))
    assert final_assistant_text(events) == said


def test_the_daemons_own_events_read_the_same() -> None:
    events = [
        _ticked("in_progress"),
        AssistantDelta(session_id="s", seq=1, delta=REPORT, response_id="r1"),
        ToolCall(session_id="s", seq=1, tool_call_id="c1", name="task_list", arguments={}),
        _ticked("done"),
        TodoLoop(session_id="s", seq=2, kind="review_started", round=1),
        AssistantDelta(session_id="s", seq=3, delta=NOTHING, response_id="r2"),
    ]
    assert final_assistant_text(events) == f"{REPORT}\n\n{NOTHING}"


async def test_a_report_cut_at_the_output_cap_is_sent_whole(tmp_path: Path) -> None:
    """The agent goes on in a second response from where the first one stopped."""
    session = Session(str(tmp_path))
    mock = MockProvider(
        sequences={
            "test-brain": [
                Script(kind="text", content="Top three sellers: lamp,", finish_reason="length"),
                Script(kind="text", content=" chair, table."),
            ]
        }
    )
    config = make_config().model_copy(update={"provider_retry": ProviderRetryConfig()})
    runner = await start_dispatch_loop(session, TierRouter(lead_turns=80), mock, config)
    try:
        await session.add_user_message("What sells best?")
        assert not (await wait_for_turn(session, 1)).failed
    finally:
        await runner.cancel()
    assert len(mock.calls) == 2
    assert str(mock.calls[1].messages[-1].content).startswith(cut_text_note(0)[:40])
    assert final_assistant_text(session.event_log.all_events) == REPORT


# ── ``tst run`` ──────────────────────────────────────────────────────────


async def _run(events: Sequence[Event], output: Any, capsys: pytest.CaptureFixture[str]) -> Any:
    """What reached stdout by the end of each event, and the outcome."""
    reader = _TurnReader(session_id="s", output=output, ours=True, content=None)
    outcome, shown = None, []
    for event in [*events, {"type": "turn_complete", "cost": 0.0}]:
        outcome = await reader.feed(None, {"session_id": "s", **event})
        shown.append(capsys.readouterr().out)
    assert outcome is not None
    return outcome.as_json()["reply"], shown


@pytest.mark.parametrize(("events", "said"), CASES)
async def test_the_json_reply_is_the_report(
    events: Sequence[Event], said: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert await _run(events, "json", capsys) == (said, [""] * (len(events) + 1))


@pytest.mark.parametrize(
    ("events", "said"),
    [
        ([_say(REPORT)], f"{REPORT}\n"),
        # Before the note everything the agent says is shown as it comes.
        ([_say("Let me look. "), *CHECK, _say(REPORT)], f"Let me look. {REPORT}\n"),
        ([_say("Wrote it."), _note("compared"), _say("Goal: met")], "Wrote it.\n"),
        ([_say("Sold 40 of 50."), _say("\n\nGoal: not met")], "Sold 40 of 50.\n\nGoal: not met\n"),
        (
            [_say("Sold 40."), _say("\nGoal: not met"), _note("compared"), _say("Goal: met")],
            "Sold 40.\n\nGoal: not met\n",
        ),
        (
            [_say("Sold 40."), _say("\nGoal: met"), *CHECK, _say(" Sent.")],
            "Sold 40.\nGoal: met Sent.\n",
        ),
        (
            [_say(f"{REPORT}\n\nGoal: met"), _note("compared"), *EDIT, _say("Corrected.")],
            f"{REPORT}\n\nGoal: met\n\nCorrected.\n",
        ),
        (
            [_say("Wrote it."), _say("\nGoal: met"), _note("compared"), _say("Goal: met")],
            "Wrote it.\n",
        ),
        (
            [
                *[_say("Wrote it."), _note("sent_back", asks_goal=True), *CHECK],
                *[_say("Step 3 is part of step 1.\n\nGoal: met", "r2")],
            ],
            "Wrote it.\n\nStep 3 is part of step 1.\n",
        ),
        (
            [_say(REPORT), _note("review_started"), *CHECK, _say("It passed.")],
            f"{REPORT}\n\nIt passed.\n",
        ),
        (
            [_say(REPORT), _note("compared"), *EDIT, _say("Corrected.\n\nGoal: met")],
            f"{REPORT}\n\nCorrected.\n",
        ),
        ([_note("compared"), _say(REPORT)], f"{REPORT}\n"),
        ([_note("compared"), _say("Goal: met")], ""),
        (
            [*CHECK, _say("No, a sum."), ANSWERED, _note("review_started"), _say(REPORT)],
            f"{REPORT}\n",
        ),
        ([*CHECK, _say(f"Yes, it passed.\n\n{REPORT}"), ANSWERED], f"{REPORT}\n"),
        ([*CHECK, _say("Yes, it passed."), ANSWERED, *CHECK, _say(REPORT)], f"{REPORT}\n"),
        # No question about a step: a reply that begins the same way stays whole.
        ([*CHECK, _say("Yes, it is.\nBlue.")], "Yes, it is.\nBlue.\n"),
        ([*CHECK, _say("No. "), *EDIT, _say("Done.", "r2")], "No. Done.\n"),
        (
            [_say(REPORT), _note("compared"), _say(f"{REPORT} The table is there.", "r2")],
            f"{REPORT}\n\nThe table is there.\n",
        ),
        (
            [_say("Yes, it passed.", "r1"), ANSWERED, _note("compared"), _say("Goal: met", "r2")],
            "Yes, it passed.\n",
        ),
        (
            [
                _say("Blue."),
                _note("older_asked"),
                _say("Not asked for", "r2"),
                {"type": "assistant_retract", "response_id": "r2", "reason": "not_asked_for"},
            ],
            "Blue.\n",
        ),
        (
            [_say("Blue."), _note("older_asked"), _say(" On it."), *EDIT, _say(" Done.")],
            "Blue. On it. Done.\n",
        ),
        (
            [
                _say("I'll fix it."),
                _note("promise_asked"),
                _say("Nothing to do now", "r2"),
                {"type": "assistant_retract", "response_id": "r2", "reason": "nothing_to_do"},
            ],
            "I'll fix it.\n",
        ),
        (
            [_say("I'll fix it."), _note("promise_asked"), *EDIT, _say(" Fixed.")],
            "I'll fix it. Fixed.\n",
        ),
        # TD-5605: replies stood against each other without a gap.
        ([_say("Let me look."), *CHECK, _say(REPORT)], f"Let me look.\n\n{REPORT}\n"),
        (
            [_say("Wrote it."), _note("sent_back"), _say("Step 2 too.")],
            "Wrote it.\n\nStep 2 too.\n",
        ),
        (
            [
                _say("I'll fix it."),
                _note("promise_asked"),
                _say("It is right."),
                *EDIT,
                _say("So."),
            ],
            "I'll fix it.\n\nIt is right.\n\nSo.\n",
        ),
        ([_say("One", "r1"), *CHECK, _say("Two", "r1")], "One\n\nTwo\n"),
        # The second goes on from the first, which was cut at the output cap.
        (
            [
                *[{"type": "assistant_model", "response_id": "r1"}, _say("Top thr", "r1")],
                {"type": "assistant_model", "response_id": "r2", "continues": True},
                _say("ee sellers.", "r2"),
            ],
            "Top three sellers.\n",
        ),
    ],
)
async def test_text_output_is_the_report(
    events: Sequence[Event], said: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _, shown = await _run(events, "text", capsys)
    assert "".join(shown) == said


async def test_text_is_still_shown_as_it_arrives(capsys: pytest.CaptureFixture[str]) -> None:
    pieces = ["Top ", "three.\n", "\nGo", "ld sells.\n\n", "**Go", "al:** m", "et\n"]
    _, shown = await _run([_say(p, "r1") for p in pieces], "text", capsys)
    # What may be the goal line waits until the report says whom it is for.
    assert shown == ["Top", " three.", "", "\n\nGold sells.", "", "", "", "\n\n**Goal:** met\n"]
    pieces = ["Sold 40.\nGoal: not met, ", "we sold 40 of 50\n", "Returns: 2"]
    _, shown = await _run([_say(p, "r1") for p in pieces], "text", capsys)
    assert shown == ["Sold 40.", "", "\nGoal: not met, we sold 40 of 50\nReturns: 2", "\n"]


async def test_only_what_may_answer_about_a_step_waits(
    capsys: pytest.CaptureFixture[str],
) -> None:
    pieces = ["Not", " only", " the lamp", " sells well.", " So does the chair."]
    _, shown = await _run([*CHECK, *[_say(p, "r1") for p in pieces]], "text", capsys)
    assert shown == [
        "",
        "",
        "",
        "",
        "",
        "Not only the lamp sells well.",
        " So does the chair.",
        "\n",
    ]
    pieces = ["Yes", ", it", " passed.\n", "\nTop three", " sellers."]
    _, shown = await _run([*CHECK, *[_say(p, "r1") for p in pieces], ANSWERED], "text", capsys)
    assert shown == [""] * 7 + ["Top three sellers.", "\n"]


async def test_the_withdrawn_answer_leaves_no_word_on_stderr(
    capsys: pytest.CaptureFixture[str],
) -> None:
    reader = _TurnReader(session_id="s", output="text", ours=True, content=None)
    for reason in ("not_asked_for", "goal_met"):
        for event in (
            _note("older_asked"),
            _say("Not asked for", "r2"),
            {"type": "assistant_retract", "response_id": "r2", "reason": reason},
        ):
            await reader.feed(None, {"session_id": "s", **event})
    assert capsys.readouterr() == ("", "")
    assert json.dumps(reader.outcome("success").as_json()["reply"]) == '""'


@pytest.mark.parametrize(
    ("asked", "answer", "reason"),
    [
        ("older_asked", "Not asked for", "not_asked_for"),
        ("older_asked", "Goal: met", "goal_met"),
        # Asked about the steps a later list left out, with no end-of-turn note yet.
        ("sent_back", "Goal: met", "goal_met"),
        ("promise_asked", "Nothing to do now", "nothing_to_do"),
    ],
)
async def test_the_app_takes_its_own_answers_back_without_a_word(
    asked: str, answer: str, reason: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """No server went quiet, and the reply before the question stands."""
    withdrawn = {"type": "assistant_retract", "response_id": "r2", "reason": reason}
    reader = _TurnReader(session_id="s", output="text", ours=True, content=None)
    note = _note(asked, asks_goal=asked == "sent_back")
    for event in (_say("Built.", "r1"), note, _say(answer, "r2"), withdrawn):
        await reader.feed(None, {"session_id": "s", **event})
    assert json.dumps(reader.outcome("success").as_json()["reply"]) == '"Built."'
    assert capsys.readouterr() == ("Built.\n", "")
    assert _visible_event_line(withdrawn) is None
