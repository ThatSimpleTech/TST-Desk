"""What an alert says, when there is one, and when Approve may stand on it (TD-5599)."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from tstd.alert_text import message_for
from tstd.alerts import alert_for, ending_card, goes_on_unattended
from tstd.autonomy.runner import DOD_MET, WAITS_FOR_YOU
from tstd.browser.sites import site_reason
from tstd.protocol import (
    ApprovalRequest,
    AutonomySummary,
    DaemonEvent,
    PlanReview,
    ProviderRetry,
    ProviderWait,
    Question,
    QuestionOption,
    QuestionRequest,
    SessionState,
    TodoLoop,
    TurnCard,
    TurnComplete,
    TurnNeed,
)

CASES: list[dict[str, Any]] = json.loads(
    (Path(__file__).parent / "fixtures" / "alert_buttons.json").read_text(encoding="utf-8")
)


def _approval(**more: Any) -> ApprovalRequest:
    fields: dict[str, Any] = {
        "tool_name": "shell",
        "arguments": {"command": "npm publish"},
        "decision_class": "B",
        "summary": "Run `npm publish`",
        "reason": "class B",
        **more,
    }
    return ApprovalRequest(session_id="s1", tool_call_id="c1", seq=1, **fields)


def _turn(**more: Any) -> TurnComplete:
    return TurnComplete(
        session_id="s1", tokens=1, cost=0.0, tier="brain", duration=1.0, seq=1, **more
    )


def _wait(tries: int) -> ProviderRetry:
    now = datetime(2026, 1, 2, tzinfo=UTC)
    waiting = ProviderWait(failure="It said no.", since=now, next_try=now, tries=tries)
    return ProviderRetry(session_id="s1", attempt=4, of=4, code="connect", waiting=waiting, seq=1)


def _summary(reason: str) -> AutonomySummary:
    return AutonomySummary(session_id="s1", reason=reason, branch="b", ledger_path="l", seq=1)


def _question(text: str) -> QuestionRequest:
    options = [QuestionOption(label="main"), QuestionOption(label="next")]
    asked = [Question(question=text, options=options)]
    return QuestionRequest(session_id="s1", tool_call_id="c2", questions=asked, seq=1)


@pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])
def test_the_buttons_are_the_windows(case: dict[str, Any]) -> None:
    """The same file of cases as ``os-notify.test.ts``: one rule, in two languages."""
    given = (
        "arguments",
        "summary",
        "diff",
        "sandbox",
        "decision_class",
        "reason",
        "always_allow_label",
    )
    said = alert_for(_approval(**{key: case[key] for key in given if key in case}))
    assert said is not None
    assert (said.can_approve, said.can_deny) == (case["approve"], case["deny"])
    if "text" in case:
        assert said.text == case["text"]
    if said.can_approve:
        # Below the first line each argument has one of its own, and nothing is cut.
        assert all(re.match(r"[^:\n]+: .", line) for line in said.text.split("\n")[1:])
        assert len(said.text.encode("utf-16-le")) // 2 <= 100


def test_a_site_where_they_are_signed_in_is_named_by_the_card_alone() -> None:
    """The yes to such a call counts for that site, which stands in no argument of it."""
    (case,) = [case for case in CASES if "reason" in case]
    assert case["reason"] == site_reason("example.com")


def test_signed_in_site_blocks_approve_with_prefixed_rule_or_hook_reason() -> None:
    """W5A-2: Approve stays off when a workspace rule or hook reason prefixes site_reason."""
    for reason, label in (
        (f"policy rule `browser_navigate: **` \u2192 ask. {site_reason('github.com')}", None),
        (f"A hook asked for approval: check. {site_reason('github.com')}", None),
        ("policy rule `browser_navigate: **` \u2192 ask", "Always allow on github.com"),
    ):
        said = alert_for(
            _approval(
                tool_name="browser_navigate",
                arguments={"url": "https://github.com/settings"},
                summary='Call browser_navigate({"url":"https://github.com/settings"})',
                reason=reason,
                always_allow_label=label,
            )
        )
        assert said is not None
        assert (said.can_approve, said.can_deny) == (False, True)
        assert said.text == "Open github.com in the browser"


def test_an_approval_asks_with_the_command_alone() -> None:
    said = alert_for(_approval())
    assert said is not None
    assert (said.kind, said.title, said.text) == ("needs_you", "Approve?", "npm publish")
    assert said.tool_call_id == "c1"
    bare = alert_for(_approval(summary="", arguments={}))
    assert bare is not None
    assert (bare.text, bare.can_approve) == ("The agent wants to run shell", False)


@pytest.mark.parametrize(
    ("event", "kind", "title"),
    [
        (_turn(outcome="checked", card=TurnCard(state="done")), "ended", "Done"),
        (
            _turn(outcome="unchecked", card=TurnCard(state="unchecked")),
            "ended",
            "Done, not checked",
        ),
        (
            _turn(outcome="needs_you", card=TurnCard(state="needs_you")),
            "needs_you",
            "Needs you",
        ),
        (_turn(), "ended", "Turn complete"),
        (_turn(failed=True, error_code="auth_failed"), "failed", "Turn failed"),
        (_summary(DOD_MET), "ended", "Unattended run complete"),
        (_summary(WAITS_FOR_YOU), "needs_you", "Unattended run stopped"),
        (_wait(1), "failed", "Waiting for the model server"),
        (SessionState(session_id="s1", state="paused", seq=1), "needs_you", "Paused"),
        (_question("Which branch?"), "needs_you", "Question from the agent"),
        (
            PlanReview(session_id="s1", tool_call_id="c3", plan="# Add greet()\n1. x", seq=1),
            "needs_you",
            "Plan ready for review",
        ),
    ],
)
def test_the_kinds(event: DaemonEvent, kind: str, title: str) -> None:
    said = alert_for(event)
    assert said is not None
    assert (said.kind, said.title, said.can_approve, said.can_deny) == (kind, title, False, False)


def test_a_stop_a_second_try_and_an_end_that_goes_on_ring_nobody() -> None:
    for event in (
        _turn(failed=True, error_code="stopped"),
        _wait(2),
        SessionState(session_id="s1", state="running", seq=1),
        # TD-5602: a command wakes the chat, and the turn that begins then rings.
        _turn(outcome="needs_you", card=TurnCard(state="waiting", line="The build.", wakes=True)),
    ):
        assert alert_for(event) is None
        assert message_for(event) is None


@pytest.mark.parametrize(
    ("card", "kind", "title", "text"),
    [
        (
            TurnCard(state="needs_you", line="Which day?", more=2),
            "needs_you",
            "Needs you",
            "Which day? 2 more things.",
        ),
        (
            TurnCard(state="not_finished", line="A test still fails."),
            "ended",
            "Not finished",
            "A test still fails.",
        ),
        (TurnCard(state="waiting", line="The parcel."), "ended", "Waiting", "The parcel."),
        (TurnCard(state="done"), "ended", "Done", ""),
        (None, "ended", "Turn complete", "The agent finished a turn"),
    ],
)
def test_an_ending_says_what_its_card_says(
    card: TurnCard | None, kind: str, title: str, text: str
) -> None:
    """The outcome is what the loop and an older window need: the card decides (TD-5607)."""
    needs = [TurnNeed(kind="check", text="pytest")]
    event = _turn(outcome="needs_you" if card else None, needs=needs, card=card)
    said = alert_for(event)
    assert said is not None
    assert (said.kind, said.title) == (kind, title)
    assert ending_card(event) == (title, text)


@pytest.mark.parametrize("reason", ["breaker:no_dod_progress", "breaker:drift", "iteration cap 3"])
def test_nothing_tells_how_the_work_gets_on(reason: str) -> None:
    """The reason of a pause, and of a run's stop, can be a guess: no alert carries it."""
    paused = SessionState(session_id="s1", state="paused", reason=reason, seq=1)
    for event in (_summary(reason), paused):
        said = alert_for(event)
        assert said is not None
        assert reason not in said.title + said.text
        assert "progress" not in (said.title + said.text).lower()


def test_a_long_question_is_cut_as_on_the_banner() -> None:
    said = alert_for(_question("w" * 500))
    assert said is not None
    assert said.text == "w" * 199 + "\u2026"


def test_a_round_of_an_unattended_run_is_no_news_but_a_failed_one_is() -> None:
    review = TodoLoop(session_id="s1", kind="review_started", round=1, result=["out.txt"], seq=1)
    assert goes_on_unattended(_turn(), charter=True)
    assert goes_on_unattended(review, charter=True)
    assert not goes_on_unattended(_turn(), charter=False)
    assert not goes_on_unattended(review, charter=False)
    assert not goes_on_unattended(_turn(failed=True, error_code="x"), charter=True)
    assert not goes_on_unattended(_summary(DOD_MET), charter=True)
