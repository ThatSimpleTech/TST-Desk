"""A tool call in plain words: no card and no alert shows JSON (TD-5612)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tstd.alert_text import message_for
from tstd.alerts import alert_for
from tstd.call_words import call_words
from tstd.protocol import ApprovalRequest, HeldAsk
from tstd.turn_card import make_card

CASES: list[dict[str, str]] = json.loads(
    (Path(__file__).parent / "fixtures" / "call_words.json").read_text(encoding="utf-8")
)
CALLS = [case for case in CASES if case["summary"] != case["words"]]


@pytest.mark.parametrize("case", CASES, ids=[case["summary"][:40] for case in CASES])
def test_the_words_are_the_windows(case: dict[str, str]) -> None:
    """The same file of cases as ``call-words.test.ts``: one rule, in two languages."""
    assert call_words(case["summary"]) == case["words"]


@pytest.mark.parametrize("case", CALLS, ids=[case["summary"][:40] for case in CALLS])
def test_no_card_and_no_alert_shows_json(case: dict[str, str]) -> None:
    summary, words = case["summary"], case["words"]
    name, _, rest = summary.partition("Call ")[2].partition("(")
    ask = HeldAsk(id="a", kind="call", tool_name=name, summary=summary)
    card = make_card("needs_you", [], [], held=[ask])
    assert card is not None
    assert card.line == f"May the agent {words[:1].lower()}{words[1:]}?"
    event = ApprovalRequest(
        session_id="s",
        tool_call_id="c",
        seq=1,
        tool_name=name,
        arguments=json.loads(rest.rpartition(")")[0]),
        decision_class="B",
        summary=summary,
        reason="class B",
    )
    said = alert_for(event)
    assert said is not None
    first, *lines = said.text.split("\n")
    assert first == words and not [line for line in lines if "{" in line or "[" in line]
    assert message_for(event) == f"Approval needed: {words}"
    # A yes from the alert needs all that the call does with them (``alert_buttons.json``).
    assert not said.can_approve or len(lines) == len(event.arguments)
