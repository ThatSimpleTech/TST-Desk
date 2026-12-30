"""A password known by its name alone leaves the chat nowhere (TD-5612)."""

from __future__ import annotations

import importlib
import json
import pkgutil
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.test_dispatch import make_config
from tstd import notify
from tstd.alerts import alert_for
from tstd.clip_text import keep_end
from tstd.config import ModelConfig
from tstd.goal_end import NEVER_MADE
from tstd.logging import REDACTED, redact_secrets
from tstd.named_secrets import without_named_secrets
from tstd.notify import email_transport
from tstd.phone_alerts import _Kept
from tstd.protocol import (
    ApprovalRequest,
    GoalCheck,
    HeldAsk,
    PlanReview,
    Question,
    QuestionOption,
    QuestionRequest,
    TodoLoop,
    TurnCard,
    TurnComplete,
    TurnNeed,
)
from tstd.scheduler.models import normalize_summary
from tstd.scheduler.park import pending_tool_summary, waiting_line
from tstd.session import Session
from tstd.turn_card import card_line, first_version, make_card
from tstd.unmerged import UNMERGED

CASES: list[dict[str, str]] = json.loads(
    (Path(__file__).parent / "fixtures" / "named_secrets.json").read_text(encoding="utf-8")
)


@pytest.mark.parametrize("case", CASES, ids=[case["text"][:50] for case in CASES])
def test_a_value_goes_when_its_name_says_what_it_is(case: dict[str, str]) -> None:
    """The same file of cases as ``named-secrets.test.ts``: one rule, in two languages."""
    shown = case.get("shown", case["text"])
    assert without_named_secrets(case["text"]) == shown
    assert without_named_secrets(shown) == shown


# ── what a person gets outside the chat, or at a glance ──────────────────

PASSWORD = "madeuphorse"
#: The four kinds that no look for the shape of a key knows.
KINDS = {
    "a flag": f"deploy --password {PASSWORD}",
    "a variable": f"API_KEY={PASSWORD} npm start",
    "a key": f"make KEY={PASSWORD}",
    "a field": f'curl -d \'{{"password":"{PASSWORD}"}}\' example.com',
}
said_in = pytest.mark.parametrize("words", KINDS.values(), ids=KINDS)


def _approval(command: str) -> ApprovalRequest:
    return ApprovalRequest(
        session_id="s",
        tool_call_id="c",
        seq=1,
        tool_name="shell",
        arguments={"command": command},
        decision_class="B",
        summary=f"Run `{command}`",
        reason="class B",
    )


def _question(words: str) -> Question:
    answers = [QuestionOption(label="Yes"), QuestionOption(label="No")]
    return Question(question=words, options=answers)


@said_in
def test_the_agent_and_the_approval_card_have_it_whole(words: str) -> None:
    """The step that knows a key by its shape stays what it is: a page that the agent reads has
    its "password: ..." whole, and the card and the list show the call that will run."""
    assert redact_secrets(words) == words
    event = _approval(words)
    alert_for(event)
    assert (event.summary, event.arguments) == (f"Run `{words}`", {"command": words})


@said_in
def test_an_alert_has_none_and_no_approve(words: str) -> None:
    said = alert_for(_approval(words))
    assert said is not None and PASSWORD not in said.text and REDACTED in said.text
    assert not said.can_approve and said.can_deny
    ask = _question(f"Shall I run {words}")
    asked = alert_for(QuestionRequest(session_id="s", tool_call_id="c", seq=1, questions=[ask]))
    plan = alert_for(PlanReview(session_id="s", tool_call_id="c", seq=1, plan=f"First {words}"))
    ended = TurnComplete(
        **dict(session_id="s", tokens=1, cost=0.0, tier="brain", duration=1.0, seq=1),
        outcome="needs_you",
        card=TurnCard(state="needs_you", line=f"Shall I run {words}?"),
    )
    for other in (asked, plan, alert_for(ended)):  # the card of a chat from before this step
        assert other is not None and REDACTED in other.text and PASSWORD not in other.text


def test_an_ordinary_variable_stays_and_can_be_approved() -> None:
    said = alert_for(_approval("NODE_ENV=production npm start"))
    assert said is not None and said.text == "NODE_ENV=production npm start" and said.can_approve


@said_in
def test_the_card_at_the_end_has_none(words: str) -> None:
    held = HeldAsk(id="a", kind="call", tool_name="shell", summary=f"Run `{words}`")
    asked = [_question(f"Shall I run {words}?")]
    ask = HeldAsk(id="b", kind="question", tool_name="ask_user", summary="Ask", questions=asked)
    needs = [TurnNeed(kind="unclear", text="The goal", reason=f"It wants {words}")]
    goal = GoalCheck(session_id="s", scope="goal", answer="needs_user", seq=1)
    goal = goal.model_copy(update={"reason": f"A yes to {words}"})
    cards = [
        *(make_card("needs_you", [], [], held=[one]) for one in (held, ask)),
        make_card("needs_you", [], [], goal),
        make_card(None, needs, []),
    ]
    for card in cards:
        assert card is not None and REDACTED in (card.line or "") and PASSWORD not in str(card)
    # The list in the app shows what will run.
    assert held.summary == f"Run `{words}`"


@said_in
def test_the_name_of_a_chat_on_an_alert_has_none(words: str) -> None:
    said = alert_for(_approval("npm start"))
    assert said is not None
    assert PASSWORD not in str(_Kept("i", "s", said).card(f"Please run {words}"))


CHANNELS = sorted(
    module.name
    for module in pkgutil.iter_modules(notify.__path__)
    if (send := getattr(importlib.import_module(f"tstd.notify.{module.name}"), "send", None))
    and send.__module__ == f"tstd.notify.{module.name}"
)


@pytest.mark.parametrize("channel", CHANNELS)
@said_in
async def test_no_channel_sends_it(
    channel: str, words: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whatever is sent there: an alert, the report of a job, the end of a run. A channel that
    is new comes into this list by itself."""
    sent: list[str] = []

    async def mail(config: ModelConfig, **parts: Any) -> None:
        sent.extend(str(part) for part in parts.values())

    def post(request: httpx.Request) -> httpx.Response:
        sent.append(request.content.decode())
        return httpx.Response(200)

    monkeypatch.setattr(email_transport, "deliver_report", mail)
    config = make_config()
    there = getattr(config.notify, channel)
    there.enabled = True
    message, send = f"Done\nI ran {words}", importlib.import_module(f"tstd.notify.{channel}").send
    if channel == "email":
        await send(config, message, to="ann@example.com", subject=words, title=words)
    else:
        there.host = "example.com"
        url = {"telegram": "bot_url", "ntfy": "topic_url"}.get(channel, "webhook_url")
        address = "https://example.com/bot1:x/sendMessage?chat_id=7"
        await send(config, message, transport=httpx.MockTransport(post), **{url: address})
    assert sent and any(REDACTED in part for part in sent)
    assert not [part for part in sent if PASSWORD in part]


@said_in
async def test_cards_cli_and_scheduled_receipts_strip_named_secrets(
    words: str, tmp_path: Path
) -> None:
    """W3B-1: NEVER_WRITTEN, CONFLICT, CHANGED, CLI card_line not_run, first_version, and
    scheduled receipts never expose low-entropy named secrets."""
    cards = [
        make_card("not_finished", [TurnNeed(kind="left", text=words, reason=NEVER_MADE)], []),
        make_card("not_finished", [TurnNeed(kind="left", text=words, reason=UNMERGED)], []),
        make_card("unchecked", [TurnNeed(kind="changed", text=words)], []),
    ]
    for card in cards:
        assert card is not None and card.line is not None
        assert REDACTED in card.line and PASSWORD not in card.line

    ended = TurnComplete(
        session_id="s",
        tokens=1,
        cost=0.0,
        tier="brain",
        duration=0.1,
        outcome="needs_you",
        card=cards[0],
        not_run=f"Did not run: {words}",
        seq=1,
    )
    cli = card_line(ended.model_dump())
    assert cli is not None and REDACTED in cli and PASSWORD not in cli

    first = first_version(TodoLoop(session_id="s", kind="review_started", result=[words], seq=1))
    assert first is not None and REDACTED in first and PASSWORD not in first

    sched = Session(str(tmp_path))
    await sched.event_log.add(_approval(words))
    receipt = pending_tool_summary(sched)
    line = waiting_line("UTC", None, receipt)
    assert REDACTED in receipt and PASSWORD not in receipt
    assert REDACTED in line and PASSWORD not in line
    norm = normalize_summary(f"Run `{words}`")
    assert norm is not None and REDACTED in norm and PASSWORD not in norm


def test_keep_end_redacts_named_secret_when_cut_slices_its_name() -> None:
    """W3B-1: keep_end never slices off a flag or variable name leaving a naked secret value,
    nor pushes the cut into an adjacent named secret."""
    long_cmd = f"mysql --password {PASSWORD} " + "x" * 120
    for limit in range(118, len(long_cmd) + 2):
        clipped = keep_end(long_cmd, limit)
        assert len(clipped) <= limit
        assert PASSWORD not in without_named_secrets(clipped)

    adjacent = f"--password a --token {PASSWORD} " + "x" * 100
    for limit in range(95, len(adjacent) + 2):
        clipped = keep_end(adjacent, limit)
        assert len(clipped) <= limit
        assert PASSWORD not in without_named_secrets(clipped)

    # Named secrets wholly after the cut keep their name so agent-facing callers still read them
    # and downstream without_named_secrets still redacts them.
    wholly_inside = "prefix " * 30 + f"API_KEY={PASSWORD} npm start"
    clipped = keep_end(wholly_inside, 80)
    assert f"API_KEY={PASSWORD}" in clipped
    assert PASSWORD not in without_named_secrets(clipped)


async def test_changed_later_redacts_named_secret_filenames(tmp_path: Path) -> None:
    """W3B-1 / 5c seam: 'Good enough' TurnCard.line never leaks a named-secret filename."""
    from tstd.grok_review import grok_changed_later
    from tstd.protocol import ToolCall, ToolResult
    from tstd.turn_result import Left, changed_later
    from tstd.undo_store import Change

    secret_file = f"password={PASSWORD}.txt"
    session = Session(str(tmp_path))

    class _FakePoints:
        async def changed(self, _before: str | None, _after: str | None) -> list[Change]:
            return [Change(path=secret_file, kind="file", how="changed", by="this")]

    grok_line = await grok_changed_later(session, _FakePoints(), "p1", "p2")  # type: ignore[arg-type]
    assert grok_line is not None and REDACTED in grok_line and PASSWORD not in grok_line

    await session.event_log.add(
        TodoLoop(session_id=session.id, kind="review_started", round=1, result=["a.txt"], seq=1)
    )
    await session.event_log.add(
        ToolCall(
            session_id=session.id,
            tool_call_id="c1",
            name="fs_write",
            arguments={"path": str(tmp_path / secret_file)},
            seq=1,
        )
    )
    await session.event_log.add(
        ToolResult(session_id=session.id, tool_call_id="c1", status="success", output="ok", seq=1)
    )
    native_line = await changed_later(session, Left())
    assert native_line is not None and REDACTED in native_line and PASSWORD not in native_line
