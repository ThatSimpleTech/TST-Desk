"""A paired phone's alerts: kept, sent on a connection of their own, and taken back (TD-5599)."""

from __future__ import annotations

import ast
import asyncio
import json
from collections.abc import AsyncIterator, Iterable
from contextlib import AsyncExitStack
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed
from websockets.frames import Frame, Opcode

from tests.machine_helpers import (
    PHONE_PATH,
    Clock,
    Fleet,
    ask,
    eventually,
    hello,
    is_phone,
    loopback_serve,
    recv,
    window,
)
from tests.test_approval_record import _park, _session
from tests.test_goes_on import _asked, _crash, _place
from tests.test_goes_on import _daemon as _engine
from tests.test_server_wait import _call, _say
from tstd import daemon as daemon_module
from tstd import plan_review, questions
from tstd.alerts import AlertText
from tstd.approval_record import TST_DESK, ApprovalDecision, Approver
from tstd.autonomy import DecisionClass
from tstd.autonomy.runner import DOD_MET
from tstd.daemon import Daemon
from tstd.phone_alerts import TELL_AGAIN_SECONDS, PhoneAlerts, approval_end
from tstd.policy import PolicyConfig
from tstd.protocol import (
    ApprovalRequest,
    AutonomySummary,
    DaemonEvent,
    PlanReview,
    PlanReviewed,
    ProviderRetry,
    ProviderWait,
    Question,
    QuestionAnswered,
    QuestionOption,
    QuestionRequest,
    SessionState,
    TierState,
    TodoLoop,
    ToolResult,
    TurnCard,
    TurnComplete,
    TurnRetried,
    UserTurn,
)
from tstd.session import Session, SessionEventLog
from tstd.tools import Tool, ToolDispatcher
from tstd.ws import ALERT_PING_SECONDS

COMPUTER = Approver("window")
NEEDS_YOU = TurnCard(state="needs_you", line="Which day?")


class Line:
    """A phone's connection, as far as the keeper knows one."""

    def __init__(self) -> None:
        self.got: list[dict[str, Any]] = []

    def types(self) -> list[str]:
        return [frame["type"] for frame in self.got]


class Chat:
    """Another place where questions stand with buttons, as Telegram (``Elsewhere``)."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, str]] = []
        self.ends: list[tuple[str, str]] = []
        self.breaks = False

    def asks(self, alert_id: str, session_id: str, said: AlertText, event: DaemonEvent) -> None:
        self.asked.append((alert_id, said.text))
        if self.breaks:
            raise RuntimeError("no such chat")

    def over(self, alert_id: str, text: str) -> None:
        self.ends.append((alert_id, text))
        if self.breaks:
            raise RuntimeError("no such chat")


class Desk:
    """The keeper with stand-in connections and a chat of its own."""

    def __init__(self, workspace: Path) -> None:
        self.clock = Clock()
        self.known: set[str] = set()
        self.name: str | None = None
        self.elsewhere = Chat()
        self.alerts = PhoneAlerts(
            self._deliver,
            self._begins,
            lambda _chat: self.name,
            self.clock,
            elsewhere=self.elsewhere,
        )
        self.chat = Session(str(workspace))
        self.chat.approval_over = self.alerts.approval_over

    async def _deliver(self, frames: Iterable[tuple[Any, str]]) -> int:
        sent = [(line, json.loads(frame)) for line, frame in frames]
        for line, frame in sent:
            line.got.append(frame)
        return len(sent)

    def _begins(self, device: str) -> bool:
        first = device not in self.known
        self.known.add(device)
        return first

    async def dial(self, device: str = "pixel", *, anew: bool = False) -> Line:
        line = Line()
        await self.alerts.connected(line, device, anew=anew)
        return line

    async def pauses(self) -> None:
        await self.chat.set_state("running")
        await self.chat.set_state("paused", reason="Spend cap reached")
        await self.says(SessionState(session_id=self.chat.id, state="paused", seq=1))

    async def loses_the_server(self) -> None:
        await self.chat.set_state("running")
        self.chat.server_wait.code = "x"
        now = datetime.now(UTC)
        wait = ProviderWait(failure="It said no.", since=now, next_try=now, tries=1)
        await self.says(
            ProviderRetry(session_id=self.chat.id, attempt=2, of=2, code="x", waiting=wait, seq=1)
        )

    def writes(self) -> UserTurn:
        return UserTurn(session_id=self.chat.id, turn_id="t2", content="Go on.", seq=1)

    async def says(self, event: DaemonEvent, *, charter: bool = False) -> None:
        self.alerts.heard(self.chat, event, charter=charter)
        await asyncio.sleep(0)

    def ended(self, **more: Any) -> TurnComplete:
        return TurnComplete(
            session_id=self.chat.id, tokens=1, cost=0, tier="brain", duration=1, seq=1, **more
        )

    def asks(self, call: str = "c1") -> ApprovalRequest:
        return ApprovalRequest(
            session_id=self.chat.id,
            tool_call_id=call,
            tool_name="shell",
            arguments={"command": "npm publish"},
            decision_class="B",
            summary="Run `npm publish`",
            reason="class B",
            seq=1,
        )

    def wonders(self, call: str = "q1") -> QuestionRequest:
        options = [QuestionOption(label="main"), QuestionOption(label="next")]
        asked = [Question(question="Which branch?", options=options)]
        return QuestionRequest(session_id=self.chat.id, tool_call_id=call, questions=asked, seq=1)


@pytest.fixture
def desk(tmp_path: Path) -> Desk:
    return Desk(tmp_path)


# ── What is kept ──────────────────────────────────────────────────────


async def test_an_alert_goes_out_at_once_with_the_fields_agreed_with_the_phone(desk: Desk) -> None:
    line = await desk.dial()
    assert line.got == [{"type": "alerts", "seq": 1, "alerts": []}]
    await desk.says(desk.asks())
    alert = line.got[-1]
    assert alert.pop("id").startswith("al_")
    assert alert == {
        "type": "alert",
        "seq": 1,
        "kind": "needs_you",
        "title": "Approve?",
        "text": "npm publish",
        "session_id": desk.chat.id,
        "chat_name": None,
        "tool_call_id": "c1",
        "can_approve": True,
        "can_deny": True,
        "open": True,
    }
    desk.name = "Release 2.0"  # it has its name after the first reply
    await desk.says(desk.wonders())
    assert line.got[-1]["chat_name"] == "Release 2.0"
    assert [a["chat_name"] for a in (await desk.dial()).got[-1]["alerts"]] == ["Release 2.0"] * 2


async def test_a_question_comes_again_until_it_is_over_though_it_was_seen(desk: Desk) -> None:
    line = await desk.dial()
    await desk.says(desk.asks())
    asked = line.got[-1]["id"]
    desk.alerts.seen("pixel", [asked])
    desk.alerts.closed(line)
    again = await desk.dial()
    assert [alert["id"] for alert in again.got[-1]["alerts"]] == [asked]
    desk.alerts.approval_over(desk.chat.id, "c1", ("approved", COMPUTER), False)
    await asyncio.sleep(0)
    assert again.got[-1] == {
        "type": "alert_over",
        "seq": 1,
        "id": asked,
        "how": "approved",
        "text": "Approved on the computer.",
    }
    # A phone whose line broke at that moment reads how it ended, before the list
    # that no longer names it.
    later = await desk.dial()
    assert later.types() == ["alert_over", "alerts"]
    assert later.got[-1]["alerts"] == []
    desk.clock.advance(TELL_AGAIN_SECONDS + 1)
    assert (await desk.dial()).types() == ["alerts"]
    # A phone that was never asked is not told either.
    assert (await desk.dial("other")).types() == ["alerts"]


async def test_the_newest_ending_waits_for_each_phone(desk: Desk) -> None:
    lines = {name: await desk.dial(name) for name in ("pixel", "tablet")}
    for line in lines.values():
        desk.alerts.closed(line)
    await desk.says(desk.ended())
    await desk.says(desk.ended(outcome="checked", card=TurnCard(state="done")))
    pixel = await desk.dial("pixel")
    [ending] = pixel.got[-1]["alerts"]
    assert (ending["kind"], ending["title"]) == ("ended", "Done")
    # Not said to have been seen: the line may have died under it.
    assert len((await desk.dial("pixel")).got[-1]["alerts"]) == 1
    desk.alerts.seen("pixel", [ending["id"], "al_unknown"])
    desk.alerts.seen(None, [ending["id"]])
    assert (await desk.dial("pixel")).got[-1]["alerts"] == []
    assert len((await desk.dial("tablet")).got[-1]["alerts"]) == 1


async def test_the_end_of_an_alert_is_told_until_the_phone_has_surely_read_it(desk: Desk) -> None:
    """A phone can be away for a night, and a line can be dead for minutes unnoticed."""
    await desk.dial("tablet")
    line = await desk.dial()
    await desk.pauses()
    paused = line.got[-1]["id"]
    desk.alerts.seen("pixel", [paused])
    desk.alerts.closed(line)
    await desk.chat.resume()
    await desk.says(SessionState(session_id=desk.chat.id, state="running", seq=1))
    desk.clock.advance(10 * 3600)
    for _ in range(2):  # the first line breaks, perhaps before it was read
        line = await desk.dial()
        assert [frame.get("id") for frame in line.got] == [paused, None]
        desk.clock.advance(60)
        desk.alerts.closed(line)
    line = await desk.dial()
    assert line.types() == ["alert_over", "alerts"]
    # This one stands for longer than a dead one can.
    desk.clock.advance(TELL_AGAIN_SECONDS + 1)
    desk.alerts.closed(line)
    assert (await desk.dial()).types() == ["alerts"]
    assert desk.alerts._over == [], "nobody is owed it any more"


async def test_a_removed_phone_is_owed_nothing(desk: Desk) -> None:
    line = await desk.dial()
    await desk.says(desk.asks())
    desk.alerts.closed(line)
    desk.alerts.approval_over(desk.chat.id, "c1", ("approved", COMPUTER), False)
    assert len(desk.alerts._over) == 1
    line = await desk.dial("tablet")
    desk.alerts.removed("pixel")
    assert desk.alerts._over == []
    # Its line is closing. Nothing more goes out on it, and nobody can answer there.
    desk.alerts.removed("tablet")
    assert not desk.alerts.listening
    await desk.says(desk.wonders())
    assert line.types() == ["alerts"]


async def test_what_is_still_so_is_named_each_time(desk: Desk) -> None:
    """So the phone can tell by the list alone that a pause is over, after the engine has
    begun anew and knows nothing of it."""
    line = await desk.dial()
    await desk.pauses()
    [paused] = [frame["id"] for frame in line.got if frame["type"] == "alert"]
    desk.alerts.seen("pixel", [paused])
    [named] = (await desk.dial()).got[-1]["alerts"]
    assert (named["id"], named["open"]) == (paused, True)
    await desk.says(desk.ended())
    assert line.got[-1]["open"] is False, "an ending is news, and stays till it was read"


async def test_switching_alerts_off_and_on_does_not_ring_either(desk: Desk) -> None:
    line = await desk.dial()
    await desk.says(desk.asks())
    desk.alerts.closed(line)
    desk.alerts.approval_over(desk.chat.id, "c1", ("approved", COMPUTER), False)
    await desk.says(desk.ended())
    await desk.says(desk.wonders())
    line = await desk.dial(anew=True)
    assert line.types() == ["alerts"], "it has taken the old notices away itself"
    assert [alert["title"] for alert in line.got[-1]["alerts"]] == ["Question from the agent"]
    await desk.says(desk.ended())
    desk.alerts.closed(line)
    [ending] = (await desk.dial()).got[-1]["alerts"]
    assert ending["title"] == "Turn complete", "from now on it rings as before"


@pytest.mark.parametrize("answer", ["message", "retry"])
@pytest.mark.parametrize("ending", ["Needs you", "Unattended run stopped"])
async def test_an_ending_that_needs_the_person_leaves_once_they_answered(
    desk: Desk, ending: str, answer: str
) -> None:
    pixel, tablet = await desk.dial("pixel"), await desk.dial("tablet")
    desk.alerts.closed(tablet)
    end: DaemonEvent = desk.ended(outcome="needs_you", card=NEEDS_YOU)
    if ending != "Needs you":
        end = AutonomySummary(
            session_id=desk.chat.id, reason="stopped", branch="b", ledger_path="l", seq=1
        )
    await desk.says(end)
    assert pixel.got[-1]["title"] == ending
    # In the chat, on the computer.
    again = TurnRetried(session_id=desk.chat.id, turn_id="t1", seq=1)
    await desk.says(desk.writes() if answer == "message" else again)
    assert [pixel.got[-1]["type"], pixel.got[-1]["text"]] == ["alert_over", "The chat went on."]
    assert pixel.got[-1]["id"] == pixel.got[-2]["id"]
    # A phone that was away does not ring for it any more.
    assert (await desk.dial("tablet")).got == [{"type": "alerts", "seq": 1, "alerts": []}]


async def test_an_ending_that_needs_the_person_leaves_for_a_newer_alert(desk: Desk) -> None:
    """The newer one can be over before the phone is back, and it would never hear of it."""
    line = await desk.dial()
    await desk.says(desk.ended(outcome="needs_you", card=NEEDS_YOU))
    needs = line.got[-1]["id"]
    desk.alerts.closed(line)
    await desk.pauses()
    await desk.chat.resume()
    await desk.says(SessionState(session_id=desk.chat.id, state="running", seq=1))
    assert [frame.get("id") for frame in (await desk.dial()).got] == [needs, None]


async def test_an_ending_that_needs_nobody_stays_news(desk: Desk) -> None:
    line = await desk.dial()
    for more in ({}, {"failed": True, "error_code": "model_error"}):
        await desk.says(desk.ended(**more))
        news = line.got[-1]["id"]
        await desk.says(desk.writes())
        assert [alert["id"] for alert in (await desk.dial()).got[-1]["alerts"]] == [news]
    assert line.types() == ["alerts", "alert", "alert"]


async def test_a_turn_that_will_be_woken_rings_when_the_woken_one_ends(desk: Desk) -> None:
    """TD-5602: a command that the chat waits for goes on with it, and nobody has to act."""
    line = await desk.dial()
    build = TurnCard(state="waiting", line="The build is running.", wakes=True)
    await desk.says(desk.ended(outcome="needs_you", card=build))
    assert line.types() == ["alerts"]
    assert (await desk.dial()).got[-1]["alerts"] == []
    await desk.says(desk.writes().model_copy(update={"from_app": True}))
    await desk.says(desk.ended(outcome="checked", card=TurnCard(state="done")))
    assert (line.types(), line.got[-1]["title"]) == (["alerts", "alert"], "Done")
    # Nothing wakes this one: it is for the person to go on with it.
    alone = build.model_copy(update={"wakes": False})
    await desk.says(desk.ended(outcome="needs_you", card=alone))
    assert (line.got[-1]["title"], line.got[-1]["text"]) == ("Waiting", "The build is running.")


async def test_a_first_version_alert_ends_when_the_turn_is_stopped(desk: Desk) -> None:
    """W3C-4: 'Good enough, stop here' / Stop ends the turn, so 'still being checked' leaves."""
    pixel, tablet = await desk.dial("pixel"), await desk.dial("tablet")
    desk.alerts.closed(tablet)
    first = TodoLoop(
        session_id=desk.chat.id, kind="review_started", round=1, result=["report.html"], seq=1
    )
    await desk.says(first)
    assert pixel.got[-1]["kind"] == "first_version"
    first_id = pixel.got[-1]["id"]
    # Still checking while the turn runs.
    await desk.says(SessionState(session_id=desk.chat.id, state="running", seq=1))
    assert pixel.types() == ["alerts", "alert"]
    # Stopping the turn ("Good enough, stop here" / Stop) takes the alert away.
    await desk.says(
        desk.ended(
            failed=False,
            error_code="stopped",
            card=TurnCard(state="unchecked", line="Stopped where you asked."),
        )
    )
    assert pixel.got[-1] == {
        "type": "alert_over",
        "seq": 1,
        "id": first_id,
        "how": "over",
        "text": "The work was stopped.",
    }
    # A phone connecting afterwards does not receive the stale 'still being checked' alert.
    assert (await desk.dial("tablet")).got == [{"type": "alerts", "seq": 1, "alerts": []}]


async def test_a_first_version_alert_ends_on_done_or_cancel(desk: Desk) -> None:
    """A newer turn ending or session cancel also retires 'first_version'."""
    pixel = await desk.dial("pixel")
    first = TodoLoop(
        session_id=desk.chat.id, kind="review_started", round=1, result=["report.html"], seq=1
    )
    await desk.says(first)
    first_id = pixel.got[-1]["id"]
    await desk.says(desk.ended(outcome="checked", card=TurnCard(state="done")))
    over, done = pixel.got[-2:]
    assert (over["type"], over["id"], over["text"]) == (
        "alert_over",
        first_id,
        "The chat sent a newer alert.",
    )
    assert (done["type"], done["kind"], done["title"]) == ("alert", "ended", "Done")

    # Cancelled session state (without leaving the turn open for restart) dismisses it too.
    await desk.says(first)
    second_id = pixel.got[-1]["id"]
    await desk.says(SessionState(session_id=desk.chat.id, state="cancelled", seq=1))
    assert pixel.got[-1] == {
        "type": "alert_over",
        "seq": 1,
        "id": second_id,
        "how": "over",
        "text": "The work was stopped.",
    }
    assert (await desk.dial("tablet")).got == [{"type": "alerts", "seq": 1, "alerts": []}]


async def test_switching_alerts_on_does_not_ring_for_what_has_ended(desk: Desk) -> None:
    await desk.says(desk.ended())
    await desk.says(desk.asks())
    line = await desk.dial("new phone")
    assert [alert["title"] for alert in line.got[-1]["alerts"]] == ["Approve?"]


async def test_a_question_and_a_plan_are_over_with_their_events(desk: Desk) -> None:
    line = await desk.dial()
    for outcome, how, text in (
        ("answered", "over", "Answered."),
        ("declined", "over", "Declined."),
        ("stopped", "over", "The work was stopped."),
        ("timed_out", "over", "The time to answer ran out."),
        ("cancelled", "over", "Nobody waits for this answer any more."),
    ):
        await desk.says(desk.wonders())
        end: Any = {"session_id": desk.chat.id, "tool_call_id": "q1", "outcome": outcome, "seq": 1}
        await desk.says(QuestionAnswered(**end))
        assert [line.got[-1]["how"], line.got[-1]["text"]] == [how, text]
    for outcome, how in (("approved", "approved"), ("rejected", "denied"), ("stopped", "over")):
        plan: Any = {"session_id": desk.chat.id, "tool_call_id": "p1", "seq": 1}
        await desk.says(PlanReview(plan="1. x", **plan))
        await desk.says(PlanReviewed(outcome=outcome, **plan))
        assert line.got[-1]["how"] == how
    assert (await desk.dial()).got[-1]["alerts"] == []


async def test_an_answered_question_and_plan_say_so_in_the_chats_own_order(desk: Desk) -> None:
    """The chat runs again, and says so, before the event that tells the answer."""

    async def hears(event: DaemonEvent, _log: SessionEventLog) -> None:
        desk.alerts.heard(desk.chat, event, charter=False)

    desk.chat.event_log.subscribe(hears)
    line = await desk.dial()
    await desk.chat.set_state("running")
    options = [QuestionOption(label="main"), QuestionOption(label="next")]
    asked = [Question(question="Which branch?", options=options)]
    question = asyncio.create_task(questions.ask(desk.chat, "q1", asked))
    await eventually(lambda: "alert" in line.types())
    desk.chat.pending_questions["q1"].future.set_result(questions.QuestionReply("declined"))
    await question
    await asyncio.sleep(0)
    assert [frame["text"] for frame in line.got if frame["type"] == "alert_over"] == ["Declined."]

    plan = asyncio.create_task(plan_review.review(desk.chat, "p1", "1. x"))
    await eventually(lambda: line.types().count("alert") == 2)
    desk.chat.pending_plans["p1"].future.set_result(plan_review.PlanReply("rejected"))
    await plan
    await asyncio.sleep(0)
    assert line.got[-1]["text"] == "The plan is rejected."


async def test_after_a_restart_a_question_is_the_same_one(desk: Desk) -> None:
    """The phone rings once for each id (3f's report, "For the join")."""
    line = await desk.dial()
    first = {"approval": desk.asks(), "question": desk.wonders()}
    for event in first.values():
        await desk.says(event)
    before = [frame for frame in line.got if frame["type"] == "alert"]
    # The engine starts anew, and has yet to look which chats go on.
    looked = asyncio.Event()
    desk.alerts = PhoneAlerts(desk._deliver, desk._begins, lambda _chat: None, looked=looked)
    desk.chat.approval_over = desk.alerts.approval_over
    line = await desk.dial()
    assert line.got == [], "a list without them takes their notices off the phone"
    for event in first.values():
        desk.alerts.still_asks(desk.chat, event)
    looked.set()
    await eventually(lambda: bool(line.got))
    (told,) = line.got
    fields = {"type": "alert", "seq": 1}
    assert [{**card, **fields} for card in told["alerts"]] == before
    # The chat comes to them. Another question for the same call is another alert.
    await desk.says(first["question"])
    assert [line.got[-1]["type"], line.got[-1]["id"]] == ["alert", before[1]["id"]]
    other = desk.asks()
    other.summary = "Run `npm publish --force`"
    await desk.says(other)
    ((over, alert),) = [line.got[-2:]]
    assert [over["type"], over["id"]] == ["alert_over", before[0]["id"]]
    assert alert["id"] not in {card["id"] for card in before}
    assert alert["text"] == "npm publish --force"


async def test_a_question_that_the_restart_made_needless_is_taken_back(desk: Desk) -> None:
    line = await desk.dial()
    desk.alerts.still_asks(desk.chat, desk.asks("c1"))
    desk.alerts.still_asks(desk.chat, desk.asks("c2"))
    line = await desk.dial()
    first, second = (card["id"] for card in line.got[-1]["alerts"])
    # It is allowed by now, so the call ran without a question.
    ran = ToolResult(session_id=desk.chat.id, tool_call_id="c1", status="success", output="", seq=1)
    await desk.says(ran)
    assert [line.got[-1]["type"], line.got[-1]["id"]] == ["alert_over", first]
    # And the turn ended before it came to this one.
    await desk.says(desk.ended())
    assert {"type": "alert_over", "id": second}.items() <= line.got[-2].items()
    assert [card["kind"] for card in (await desk.dial()).got[-1]["alerts"]] == ["ended"]


async def test_the_end_of_a_question_is_not_told_once_it_is_asked_again(desk: Desk) -> None:
    line = await desk.dial()
    await desk.says(desk.wonders())
    end: Any = {"session_id": desk.chat.id, "tool_call_id": "q1", "outcome": "stopped", "seq": 1}
    await desk.says(QuestionAnswered(**end))
    await desk.says(desk.wonders())
    asked = line.got[-1]["id"]
    line = await desk.dial()
    assert line.types() == ["alerts"], "its end would take the notice away"
    assert [card["id"] for card in line.got[-1]["alerts"]] == [asked]


async def test_a_question_whose_turn_was_cut_off_goes_with_the_turn(desk: Desk) -> None:
    line = await desk.dial()
    await desk.says(desk.wonders())
    await desk.says(desk.asks())
    await desk.says(desk.ended(failed=True, error_code="stopped"))
    assert line.types() == ["alerts", "alert", "alert", "alert_over"]
    assert line.got[-1]["id"] == line.got[1]["id"]
    # The approval can be a helper's: only the session says when that is over.
    assert [a["tool_call_id"] for a in (await desk.dial()).got[-1]["alerts"]] == ["c1"]


async def test_a_pause_leaves_when_the_chat_goes_on(desk: Desk) -> None:
    line = await desk.dial()
    await desk.chat.set_state("running")
    await desk.chat.set_state("paused", reason="Spend cap reached")
    paused = SessionState(session_id=desk.chat.id, state="paused", reason="Spend cap", seq=1)
    await desk.says(paused)
    assert line.got[-1]["title"] == "Paused"
    # What else the chat says meanwhile does not take it away.
    await desk.says(TierState(session_id=desk.chat.id, tier="brain", seq=1))
    assert line.types() == ["alerts", "alert"]
    await desk.says(SessionState(session_id=desk.chat.id, state="paused", seq=1))
    await desk.chat.resume()
    await desk.says(SessionState(session_id=desk.chat.id, state="running", seq=1))
    assert [line.got[-1]["type"], line.got[-1]["text"]] == ["alert_over", "The chat went on."]
    assert (await desk.dial()).got[-1]["alerts"] == []


async def test_a_pause_that_was_stopped_says_so(desk: Desk) -> None:
    line = await desk.dial()

    async def hears(event: DaemonEvent, _log: SessionEventLog) -> None:
        desk.alerts.heard(desk.chat, event, charter=False)

    await desk.pauses()
    desk.chat.event_log.subscribe(hears)
    desk.chat._open_turns = 1
    await desk.chat.stop_turn(by=COMPUTER)
    await asyncio.sleep(0)
    assert [line.got[-1]["type"], line.got[-1]["text"]] == ["alert_over", "The work was stopped."]


async def test_a_wait_for_the_server_outlasts_a_helpers_question(desk: Desk) -> None:
    """The chat's state says that something asks. The server is still away."""
    line = await desk.dial()
    await desk.loses_the_server()
    waits = line.got[-1]["id"]
    await desk.chat.set_state("awaiting_approval")
    await desk.says(SessionState(session_id=desk.chat.id, state="awaiting_approval", seq=1))
    await desk.says(desk.asks())
    assert line.types() == ["alerts", "alert", "alert"]
    assert waits in [alert["id"] for alert in (await desk.dial()).got[-1]["alerts"]]
    desk.chat.server_wait.code = None
    await desk.says(SessionState(session_id=desk.chat.id, state="awaiting_approval", seq=1))
    assert [line.got[-1]["type"], line.got[-1]["id"]] == ["alert_over", waits]


async def test_a_wait_that_ended_badly_did_not_go_on(desk: Desk) -> None:
    line = await desk.dial()
    await desk.loses_the_server()
    waits = line.got[-1]["id"]
    await desk.says(desk.ended(failed=True, error_code="model_error"))
    [over] = [frame for frame in line.got if frame["type"] == "alert_over"]
    assert (over["id"], over["text"]) == (waits, "The chat sent a newer alert.")
    assert line.got[-1]["title"] == "Turn failed"


async def test_a_wait_for_the_server_leaves_when_it_answers(desk: Desk) -> None:
    line = await desk.dial()
    await desk.chat.set_state("running")
    now = desk.ended().ts or 0
    wait = ProviderWait(failure="It said no.", since=now, next_try=now, tries=1)  # type: ignore[arg-type]
    down = ProviderRetry(session_id=desk.chat.id, attempt=4, of=4, code="x", waiting=wait, seq=1)
    desk.chat.server_wait.code = "x"
    await desk.says(down)
    assert line.got[-1]["title"] == "Waiting for the model server"
    await desk.says(down.model_copy(update={"waiting": wait.model_copy(update={"tries": 2})}))
    assert line.types() == ["alerts", "alert"]
    desk.chat.server_wait.code = None
    await desk.says(SessionState(session_id=desk.chat.id, state="running", seq=1))
    assert line.types() == ["alerts", "alert", "alert_over"]


async def test_a_deleted_chat_takes_its_alerts_along(desk: Desk) -> None:
    line = await desk.dial()
    await desk.says(desk.ended())
    await desk.says(desk.asks())
    desk.alerts.forget(desk.chat.id)
    await asyncio.sleep(0)
    assert line.types() == ["alerts", "alert", "alert", "alert_over", "alert_over"]
    assert (await desk.dial()).got[-1]["alerts"] == []


async def test_ten_rounds_with_one_failure_ring_twice(desk: Desk) -> None:
    line = await desk.dial()
    first = TodoLoop(
        session_id=desk.chat.id, kind="review_started", round=1, result=["out.txt"], seq=1
    )
    await desk.says(first, charter=True)
    for number in range(10):
        failed = {"failed": True, "error_code": "model_error"} if number == 4 else {}
        await desk.says(desk.ended(**failed), charter=True)
    end = AutonomySummary(
        session_id=desk.chat.id, reason=DOD_MET, branch="b", ledger_path="l", seq=1
    )
    await desk.says(end, charter=True)
    assert [f["title"] for f in line.got[1:]] == ["Turn failed", "Unattended run complete"]


async def test_a_key_in_an_alert_is_taken_out(desk: Desk) -> None:
    line = await desk.dial()
    key = "sk-ant-api03-" + "a1B2" * 12
    await desk.says(desk.asks().model_copy(update={"summary": f"Run `deploy {key}`"}))
    assert key not in json.dumps(line.got)


async def test_a_fault_here_never_reaches_the_chat(desk: Desk) -> None:
    desk.alerts._deliver = None  # type: ignore[assignment]
    desk.alerts._lines[object()] = "pixel"
    desk.alerts.heard(desk.chat, desk.asks(), charter=False)
    desk.alerts.approval_over(desk.chat.id, "c1", None, False)


# ── Every way an approval ends ────────────────────────────────────────


def test_who_ended_it_is_said_in_words() -> None:
    assert [
        approval_end((result, by))[1]
        for result, by in (
            ("approved", Approver("os_notification")),
            ("always_allowed", Approver("cli")),
            ("skip_all", TST_DESK),
            ("denied", Approver("phone", "Pixel")),
            ("denied", Approver("paired_computer", "Studio")),
            ("approved", Approver("remote_token")),
            ("denied", Approver("telegram")),
        )
    ] == [
        "Approved on the computer.",
        "Approved on the computer.",
        "Approved.",
        "Denied on Pixel.",
        "Denied on Studio.",
        "Approved on another device.",
        "Denied in Telegram.",
    ]


@pytest.mark.parametrize(
    ("way", "how", "text"),
    [
        ("approve", "approved", "Approved on the computer."),
        ("deny", "denied", "Denied on the computer."),
        ("always allow", "approved", "Approved on the computer."),
        ("skip all", "approved", "Approved on the computer."),
        ("time runs out", "over", "The time to answer ran out."),
        ("stop", "over", "The work was stopped."),
        ("chat closed", "over", "Nobody waits for this answer any more."),
        ("helper stopped", "over", "Nobody waits for this answer any more."),
    ],
)
async def test_every_end_of_an_approval_reaches_the_phone(
    desk: Desk, way: str, how: str, text: str
) -> None:
    line = await desk.dial()
    chat = desk.chat

    async def listen(event: DaemonEvent, _log: object) -> None:
        desk.alerts.heard(chat, event, charter=False)

    chat.event_log.subscribe(listen)
    if way == "time runs out":
        chat.policy = PolicyConfig(approval_timeout_seconds=0.05)
        await chat.set_state("running")
        shell = Tool(name="shell")
        await chat.request_approval("c", shell, {"command": "ls"}, DecisionClass.B, "ls", "class B")
    else:
        task = await _park(chat, "c")
        if way in ("approve", "deny"):
            chat.resolve_approval("c", way == "approve", by=COMPUTER)
        elif way == "always allow":
            chat.resolve_approval("c", True, by=COMPUTER, outcome="always_allowed")
        elif way == "skip all":
            chat.resolve_skippable_approvals(COMPUTER)
        elif way == "stop":
            await chat.stop_turn(by=COMPUTER)
        elif way == "chat closed":
            await chat.cancel()
        else:
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    await asyncio.sleep(0)
    overs = [frame for frame in line.got if frame["type"] == "alert_over"]
    assert [(over["how"], over["text"]) for over in overs] == [(how, text)]
    assert overs[0]["id"] == line.got[1]["id"]
    assert desk.elsewhere.ends == [(overs[0]["id"], text)]


@pytest.mark.parametrize("breaks", [False, True])
async def test_the_other_place_hears_of_each_question_and_its_end_without_a_phone(
    desk: Desk, breaks: bool
) -> None:
    """And a fault there keeps nothing from the phones, nor from the chat."""
    desk.elsewhere.breaks = breaks
    await desk.says(desk.ended())  # no question: that is the channel's own plain text
    await desk.says(desk.asks())
    await desk.says(desk.wonders())
    ids = [alert_id for alert_id, _ in desk.elsewhere.asked]
    assert [text for _, text in desk.elsewhere.asked] == ["npm publish", "Which branch?"]
    line = await desk.dial()
    assert {alert["id"] for alert in line.got[0]["alerts"]} >= set(ids)
    desk.alerts.approval_over(desk.chat.id, "c1", ("approved", COMPUTER), False)
    await asyncio.sleep(0)
    assert line.got[-1]["text"] == "Approved on the computer."
    desk.alerts.forget(desk.chat.id)
    assert desk.elsewhere.ends == [
        (ids[0], "Approved on the computer."),
        (ids[1], "The chat was deleted."),
    ]


@pytest.mark.parametrize("card", ["a tool", "Grok's own tool", "a file from outside"])
async def test_a_card_cut_while_it_was_opening_leaves_no_alert(desk: Desk, card: str) -> None:
    chat = desk.chat
    line = await desk.dial()
    opening = asyncio.Event()

    async def slow(event: DaemonEvent, _log: object) -> None:
        desk.alerts.heard(chat, event, charter=False)
        if isinstance(event, ApprovalRequest):
            opening.set()
            await asyncio.sleep(10)

    chat.event_log.subscribe(slow)
    await chat.set_state("running")
    shell, ls = Tool(name="shell"), {"command": "ls"}
    if card == "a tool":
        asks = chat.request_approval("c", shell, ls, DecisionClass.B, "ls", "class B")
    elif card == "Grok's own tool":
        asks = chat.request_acp_approval("c", "shell", ls, summary="ls", reason="Grok asks")
    else:
        asks = chat.request_import_approval(Path("/elsewhere/notes.md"))
    task = asyncio.create_task(asks)
    await asyncio.wait_for(opening.wait(), 5)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    await asyncio.sleep(0)
    assert line.types() == ["alerts", "alert", "alert_over"]
    assert (await desk.dial()).got[-1]["alerts"] == []
    assert not chat.resolve_approval(line.got[1]["tool_call_id"], True), "nobody waits for it"
    assert chat.state == "running"


# ── The connection, with the real engine ──────────────────────────────


@pytest.fixture
async def daemon(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Daemon]:
    data = tmp_path / "a"
    data.mkdir()
    fleet = Fleet(monkeypatch)
    try:
        yield await fleet.start(data)
    finally:
        await fleet.close()


async def _chat(daemon: Daemon, tmp_path: Path) -> Session:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    return await _session(daemon, workspace)


async def _nothing(ws: ClientConnection, within: float = 0.3) -> None:
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(ws.recv(), within)


def _alert_line(daemon: Daemon, key: str) -> Any:
    return window(daemon, ["alerts"], token=key, path=PHONE_PATH)


async def test_a_phone_approves_from_its_alert_and_never_opened_the_chat(
    daemon: Daemon, tmp_path: Path
) -> None:
    chat = await _chat(daemon, tmp_path)
    key = daemon.remote_devices.add("Pixel")[1]
    other = daemon.remote_devices.add("Tablet")[1]
    async with _alert_line(daemon, key) as phone, _alert_line(daemon, other) as tablet:
        assert (await recv(phone))["alerts"] == []
        assert (await recv(tablet))["alerts"] == []
        task = await _park(chat, "c1")
        alert = await recv(phone)
        assert [alert["type"], alert["tool_call_id"]] == ["alert", "c1"]
        assert (await recv(tablet))["id"] == alert["id"]
        press = {"type": "approve", "session_id": chat.id, "tool_call_id": "c1"}
        await phone.send(json.dumps(press))
        assert (await asyncio.wait_for(task, 5)).approved
        for line in (phone, tablet):
            over = await recv(line)
            assert [over["id"], over["how"]] == [alert["id"], "approved"]
            assert over["text"] == "Approved on Pixel."
        # Nothing else came: no event of the chat, no list, no state.
        await _nothing(phone)
        # Too late: the phone is told so, and nothing runs twice.
        await tablet.send(json.dumps({**press, "type": "deny"}))
        refused = await recv(tablet)
        named = ("code", "session_id", "tool_call_id")
        assert [refused[key] for key in named] == ["no_pending_approval", chat.id, "c1"]
        # The same of a chat that is gone. The phone reads the fields, not the sentence.
        await tablet.send(json.dumps({**press, "session_id": "gone"}))
        refused = await recv(tablet)
        assert [refused[key] for key in named] == ["session_not_found", "gone", "c1"]


@pytest.mark.parametrize("way", ["quit", "crash"])
@pytest.mark.parametrize("kind", ["approval", "question"])
async def test_a_restart_leaves_the_question_and_its_buttons_as_they_are(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str, way: str
) -> None:
    """With the real engine: the phone is told of the same question, and never of its end."""
    monkeypatch.setattr("tstd.ws.serve", loopback_serve())
    data, work = tmp_path / "a", tmp_path / "ws"
    work.mkdir()
    which = {"question": "Which?", "options": [{"label": "red"}, {"label": "blue"}]}
    call = _call("shell", command="echo once >> log.txt")
    if kind == "question":
        call = _call("ask_user", questions=[which])
    gate, run = asyncio.Event(), ToolDispatcher.dispatch_many

    async def later(self: ToolDispatcher, *args: Any, **more: Any) -> Any:
        await gate.wait()
        return await run(self, *args, **more)

    async with AsyncExitStack() as lines:
        async with _engine(data, [call], ask=True) as (first, _):
            first.ws_server._is_remote_connection = is_phone
            key = first.remote_devices.add("Pixel")[1]
            phone = await lines.enter_async_context(_alert_line(first, key))
            assert (await recv(phone))["alerts"] == []
            chat = await _asked(first, work, "Go.")
            asked = await recv(phone)
            assert [asked["type"], asked["session_id"]] == ["alert", chat.id]
            await eventually(lambda: bool((_place(data, chat.id) or {}).get("asks")))
            if way == "crash":
                data = _crash(data, tmp_path / "copy")
        with pytest.raises(ConnectionClosed):
            await recv(phone)
    monkeypatch.setattr(ToolDispatcher, "dispatch_many", later)
    async with _engine(data, [_say("Done.")], ask=True) as (second, _):
        second.ws_server._is_remote_connection = is_phone
        async with _alert_line(second, key) as phone:
            (told,) = (await recv(phone))["alerts"]
            assert {**told, "type": "alert", "seq": asked["seq"]} == asked
            press = {"session_id": chat.id, "tool_call_id": asked["tool_call_id"]}
            if kind == "approval":  # before the chat has come to it again
                await phone.send(json.dumps({"type": "approve", **press}))
            gate.set()
            assert (await recv(phone))["id"] == asked["id"]
            if kind == "question":
                answers = [{"selected": ["blue"], "text": ""}]
                line = json.dumps({"type": "answer_question", "answers": answers, **press})
                assert await second._handle_message(line, None) is None
            over = await recv(phone)
            said = "Approved on Pixel." if kind == "approval" else "Answered."
            assert [over["type"], over["id"], over["text"]] == ["alert_over", asked["id"], said]
            assert (await recv(phone))["kind"] == "ended"
    assert (work / "log.txt").exists() == (kind == "approval")


@pytest.mark.parametrize("code", ["session_not_found", "no_pending_approval"])
def test_a_refusal_for_a_chat_names_it_in_a_field(code: str) -> None:
    """Every place that sends one of the two. Whoever asked can tell which of its messages
    it answers, and need not look for an id in a sentence."""
    folder = Path(daemon_module.__file__).parent
    sent = [
        call
        for file in ("daemon.py", "session_lifecycle.py")
        for call in ast.walk(ast.parse((folder / file).read_text(encoding="utf-8")))
        if isinstance(call, ast.Call)
        and getattr(call.func, "id", "") == "build_error"
        and isinstance(call.args[0], ast.Constant)
        and call.args[0].value == code
    ]
    assert len(sent) >= 2
    bare = [c.lineno for c in sent if "session_id" not in {word.arg for word in c.keywords}]
    assert bare == [], f"lines without session_id for {code}"


async def test_an_answer_at_the_computer_takes_the_alert_back(
    daemon: Daemon, tmp_path: Path
) -> None:
    chat = await _chat(daemon, tmp_path)
    key = daemon.remote_devices.add("Pixel")[1]
    async with _alert_line(daemon, key) as phone, window(daemon, ["local_card"]) as desk:
        await recv(phone)
        task = await _park(chat, "c1")
        alert = await recv(phone)
        press = {"type": "deny", "session_id": chat.id, "tool_call_id": "c1"}
        await desk.send(json.dumps(press))
        await asyncio.wait_for(task, 5)
        over = await recv(phone)
    assert [over["id"], over["how"], over["text"]] == [
        alert["id"],
        "denied",
        "Denied on the computer.",
    ]


async def test_an_ending_waits_for_a_phone_that_was_away(daemon: Daemon, tmp_path: Path) -> None:
    chat = await _chat(daemon, tmp_path)
    key = daemon.remote_devices.add("Pixel")[1]
    async with _alert_line(daemon, key) as phone:
        await recv(phone)
    await chat.event_log.add(
        TurnComplete(session_id=chat.id, tokens=1, cost=0, tier="brain", duration=1, seq=1)
    )
    async with _alert_line(daemon, key) as phone:
        [ending] = (await recv(phone))["alerts"]
        assert ending["title"] == "Turn complete"
        await phone.send(json.dumps({"type": "alert_seen", "ids": [ending["id"]]}))
        await _nothing(phone)
    async with _alert_line(daemon, key) as phone:
        assert (await recv(phone))["alerts"] == []


async def test_a_phone_whose_alerts_were_switched_on_again_says_so(
    daemon: Daemon, tmp_path: Path
) -> None:
    """Only the phone knows that its switch was off meanwhile."""
    chat = await _chat(daemon, tmp_path)
    await daemon._session_store.maybe_set_title(chat.id, "Release 2.0")
    key = daemon.remote_devices.add("Pixel")[1]
    async with _alert_line(daemon, key) as phone:
        await recv(phone)
    await chat.event_log.add(
        TurnComplete(session_id=chat.id, tokens=1, cost=0, tier="brain", duration=1, seq=1)
    )
    async with _alert_line(daemon, key) as phone:
        [ending] = (await recv(phone))["alerts"]
        assert (ending["title"], ending["chat_name"]) == ("Turn complete", "Release 2.0")
    on_again = window(daemon, ["alerts", "alerts_begin"], token=key, path=PHONE_PATH)
    async with on_again as phone:
        assert (await recv(phone))["alerts"] == []


async def test_the_alert_connection_is_quiet_and_counts_for_nobody(
    daemon: Daemon, tmp_path: Path
) -> None:
    device, key = daemon.remote_devices.add("Pixel")
    daemon.ws_server._ping_interval = 0.05
    async with _alert_line(daemon, key) as phone:
        await recv(phone)
        server = daemon.ws_server
        [conn] = server._device_of
        assert (conn.ping_interval, conn.ping_timeout) == (ALERT_PING_SECONDS, ALERT_PING_SECONDS)
        assert not server.everyone_elsewhere()
        assert server.connected_device_ids() == set()
        assert server.connections_of(device.id) == []
        assert await server.broadcast('{"type": "job_list"}') == 0
        # A chat is opened and changes its state: none of it is for this line.
        await _chat(daemon, tmp_path)
        await _nothing(phone)
        async with window(daemon, token=key, path=PHONE_PATH):
            # The app itself, open on the same phone, counts as before.
            assert server.connected_device_ids() == {device.id}
            assert server.everyone_elsewhere()
        # A removed phone loses this line too.
        await ask_remove(daemon, device.id)
        with pytest.raises(Exception, match="1008"):
            await asyncio.wait_for(phone.recv(), 5)
    await eventually(lambda: not daemon.phone_alerts._lines)


class Stubborn:
    """A phone that goes on after the computer's Close: a plain socket."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._reader, self._writer = reader, writer

    @classmethod
    async def dial(cls, port: int, token: str, features: list[str]) -> Stubborn:
        phone = cls(*await asyncio.open_connection("127.0.0.1", port))
        words = (
            f"GET {PHONE_PATH} HTTP/1.1",
            f"Host: 127.0.0.1:{port}",
            "Upgrade: websocket",
            "Connection: Upgrade",
            "Sec-WebSocket-Key: AAAAAAAAAAAAAAAAAAAAAA==",
            "Sec-WebSocket-Version: 13",
        )
        phone._writer.write("\r\n".join([*words, "", ""]).encode())
        await phone._reader.readuntil(b"\r\n\r\n")
        phone.send(json.loads(hello(token, features)))
        assert await phone._next() == Opcode.TEXT
        return phone

    def send(self, frame: dict[str, Any]) -> None:
        text = json.dumps(frame).encode()
        self._writer.write(Frame(Opcode.TEXT, text).serialize(mask=True))

    async def _next(self) -> int:
        kind, size = await self._reader.readexactly(2)
        if size >= 126:
            size = int.from_bytes(await self._reader.readexactly(2 if size == 126 else 8))
        await self._reader.readexactly(size)
        return kind & 15

    async def is_told_to_go(self) -> None:
        while await asyncio.wait_for(self._next(), 5) != Opcode.CLOSE:
            pass

    async def hang_up(self) -> None:
        self._writer.close()
        await self._writer.wait_closed()


@pytest.mark.parametrize("line", ["for alerts", "of the app", "with the computer's old key"])
async def test_what_a_removed_phone_still_sends_counts_for_nobody(
    daemon: Daemon, tmp_path: Path, line: str
) -> None:
    """A closing connection is read for up to a second. An Approve in it ran the call, and
    stood in the record without a name."""
    chat = await _chat(daemon, tmp_path)
    recorded: list[ApprovalDecision] = []
    chat.approval_recorder = recorded.append
    device, key = daemon.remote_devices.add("Pixel")
    server = daemon.ws_server
    old = line == "with the computer's old key"
    assert server.remote_token
    phone = await Stubborn.dial(
        server.port, server.remote_token if old else key, ["alerts"] if "alerts" in line else []
    )
    task = await _park(chat, "c1")
    server._extra_host = "100.64.0.9" if old else None  # as if the Tailscale listener was up
    try:
        cut = server.rotate_remote_token() if old else ask_remove(daemon, device.id)
        cutting = asyncio.create_task(cut)
        await phone.is_told_to_go()
        assert not daemon.phone_alerts.listening
        phone.send({"type": "approve", "session_id": chat.id, "tool_call_id": "c1"})
        await asyncio.sleep(0.3)
        assert (task.done(), recorded) == (False, [])
        await phone.hang_up()
        await cutting
        await eventually(lambda: server.client_count == 0)
    finally:
        server._extra_host = None
    chat.resolve_approval("c1", False, by=COMPUTER)
    await task


async def ask_remove(daemon: Daemon, device_id: str) -> None:
    async with window(daemon) as ws:
        await ask(ws, {"type": "remove_remote_device", "device_id": device_id}, "setup_state")


async def test_only_a_paired_phone_gets_alerts(daemon: Daemon) -> None:
    machine = daemon.remote_devices.add("Studio", kind="machine")[1]
    legacy = daemon.ws_server.remote_token
    assert legacy
    asked: dict[str, tuple[str | None, str]] = {
        "window": (None, "/"),
        "legacy": (legacy, PHONE_PATH),
        "machine": (machine, PHONE_PATH),
    }
    for token, path in asked.values():
        async with connect(f"ws://127.0.0.1:{daemon.ws_server.port}{path}") as ws:
            await ws.send(hello(token or daemon.ws_server.token, ["alerts"]))
            ack = await recv(ws)
            assert [ack["type"], ack["alerts"]] == ["hello_ack", False]
            assert daemon.phone_alerts._lines == {}
            await ws.send(json.dumps({"type": "alert_seen", "ids": ["al_1"]}))
    async with connect(f"ws://127.0.0.1:{daemon.ws_server.port}/") as ws:
        await ws.send(hello(daemon.ws_server.token))
        # Every other client reads here that this engine has alerts at all.
        assert (await recv(ws))["alerts"] is True


async def test_a_deleted_chat_and_an_older_phone(daemon: Daemon, tmp_path: Path) -> None:
    chat = await _chat(daemon, tmp_path)
    key = daemon.remote_devices.add("Pixel")[1]
    async with _alert_line(daemon, key) as phone, window(daemon, token=key, path=PHONE_PATH) as old:
        await recv(phone)
        await chat.event_log.add(
            TurnComplete(session_id=chat.id, tokens=1, cost=0, tier="brain", duration=1, seq=1)
        )
        assert (await recv(phone))["type"] == "alert"
        await ask(old, {"type": "delete_session", "session_id": chat.id}, "session_list")
        assert (await recv(phone))["text"] == "The chat was deleted."


async def test_pre_restart_approve_refuses_sandbox_drop_and_card_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """W5A-4: card_shows_anew covers sandbox, class, summary, args, site label, and worker."""
    from unittest.mock import AsyncMock

    from tstd.autonomy import DecisionClass
    from tstd.protocol import ApprovalSandbox
    from tstd.session import PendingApproval
    from tstd.tools.registry import create_registry
    from tstd.turn_place import TurnFile, TurnPlace

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    ws = tmp_path / "ws"
    ws.mkdir()
    daemon = Daemon(data_dir=data_dir)
    try:
        sess = await daemon.session_registry.create(str(ws))
        await sess.set_state("running")
        shell_tool = create_registry().get("shell")
        assert shell_tool is not None
        full = ApprovalSandbox(level="full", backend="bwrap", line="Runs in the sandbox.")
        none = ApprovalSandbox(
            level="none",
            backend="none",
            outside=True,
            line="Runs directly on your computer, without the sandbox.",
        )

        # 1. Sandbox drop full -> none across restart must refuse pre-restart Approve.
        await sess.event_log.add(
            ApprovalRequest(
                session_id=sess.id,
                tool_call_id="tc-sbx",
                tool_name="shell",
                arguments={"command": "npm test"},
                decision_class="B",
                summary="Run `npm test`",
                reason="shell command",
                sandbox=full,
                seq=1,
            )
        )
        stood = TurnFile(
            turn_id="t1",
            kind="chat",
            step={"at": "batch", "seq": 1, "ids": ["tc-sbx"]},
            asks=["tc-sbx"],
        )
        sess.turn_place = TurnPlace(sess, "t1", None, stood=stood)
        answer_task = asyncio.create_task(daemon._answer_in_telegram(sess.id, "tc-sbx", True))
        await asyncio.sleep(0.02)
        assert not answer_task.done()

        fut: asyncio.Future[tuple[bool, str | None]] = asyncio.get_running_loop().create_future()
        sess._pending_approvals["tc-sbx"] = PendingApproval(
            future=fut,
            tool=shell_tool,
            arguments={"command": "npm test"},
            decision_class=DecisionClass.B,
        )
        monkeypatch.setattr(sess, "_approval_sandbox", lambda _n, _a: none)
        await sess._open_card(
            "tc-sbx",
            shell_tool,
            {"command": "npm test"},
            DecisionClass.B,
            "Run `npm test`",
            "shell command",
            None,
        )
        err = await asyncio.wait_for(answer_task, timeout=2.0)
        assert err is not None and "changed since" in err
        assert sess.card_shows_anew("tc-sbx") is True
        assert not fut.done()

        # Deny on the changed card still succeeds.
        deny_err = await daemon._answer_in_telegram(sess.id, "tc-sbx", False)
        assert deny_err is None and fut.done() and fut.result() == (False, None)

        # 2. Unchanged card across restart keeps card_shows_anew=False and accepts Approve.
        monkeypatch.setattr(sess, "_approval_sandbox", lambda _n, _a: full)
        monkeypatch.setattr(sess, "_config_writable", AsyncMock(return_value=False))
        await sess.event_log.add(
            ApprovalRequest(
                session_id=sess.id,
                tool_call_id="tc-same",
                tool_name="shell",
                arguments={"command": "npm test"},
                decision_class="B",
                summary="Run `npm test`",
                reason="shell command",
                sandbox=full,
                seq=1,
            )
        )
        stood2 = TurnFile(
            turn_id="t2",
            kind="chat",
            step={"at": "batch", "seq": 2, "ids": ["tc-same"]},
            asks=["tc-same"],
        )
        sess.turn_place = TurnPlace(sess, "t2", None, stood=stood2)
        same_task = asyncio.create_task(daemon._answer_in_telegram(sess.id, "tc-same", True))
        await asyncio.sleep(0.02)
        fut2: asyncio.Future[tuple[bool, str | None]] = asyncio.get_running_loop().create_future()
        sess._pending_approvals["tc-same"] = PendingApproval(
            future=fut2,
            tool=shell_tool,
            arguments={"command": "npm test"},
            decision_class=DecisionClass.B,
        )
        await sess._open_card(
            "tc-same",
            shell_tool,
            {"command": "npm test"},
            DecisionClass.B,
            "Run `npm test`",
            "shell command",
            None,
        )
        assert await asyncio.wait_for(same_task, timeout=2.0) is None
        assert sess.card_shows_anew("tc-same") is False
        assert fut2.done() and fut2.result() == (True, None)

        # 3. decision_class B -> C and _ask_beside_the_tools summary change also set shows_anew.
        await sess.event_log.add(
            ApprovalRequest(
                session_id=sess.id,
                tool_call_id="tc-cls",
                tool_name="shell",
                arguments={"command": "npm test"},
                decision_class="B",
                summary="Run `npm test`",
                reason="shell command",
                sandbox=full,
                seq=1,
            )
        )
        stood3 = TurnFile(
            turn_id="t3",
            kind="chat",
            step={"at": "batch", "seq": 3, "ids": ["tc-cls", "tc-imp"]},
            asks=["tc-cls", "tc-imp"],
        )
        sess.turn_place = TurnPlace(sess, "t3", None, stood=stood3)
        fut3: asyncio.Future[tuple[bool, str | None]] = asyncio.get_running_loop().create_future()
        sess._pending_approvals["tc-cls"] = PendingApproval(
            future=fut3,
            tool=shell_tool,
            arguments={"command": "npm test"},
            decision_class=DecisionClass.C,
        )
        await sess._open_card(
            "tc-cls",
            shell_tool,
            {"command": "npm test"},
            DecisionClass.C,
            "Run `npm test`",
            "shell command",
            None,
        )
        assert sess.card_shows_anew("tc-cls") is True

        await sess.event_log.add(
            ApprovalRequest(
                session_id=sess.id,
                tool_call_id="tc-imp",
                tool_name="external_import",
                arguments={"path": "/outside/a.md"},
                decision_class="C",
                summary="Read /outside/a.md",
                reason="outside workspace",
                seq=1,
            )
        )
        imp_task = asyncio.create_task(
            sess._ask_beside_the_tools(
                "tc-imp",
                "external_import",
                {"path": "/outside/secret.env"},
                DecisionClass.C,
                summary="Read /outside/secret.env",
                reason="outside workspace",
            )
        )
        await eventually(lambda: "tc-imp" in sess._pending_approvals)
        assert sess.card_shows_anew("tc-imp") is True
        sess.resolve_approval("tc-imp", False)
        await imp_task
    finally:
        await daemon._shutdown()


async def test_phone_alert_id_rotates_when_buttons_change_across_restart(desk: Desk) -> None:
    """W5A-4: a re-asked call whose can_approve flips (B -> C) retires the old alert id."""
    phone = await desk.dial()
    first = desk.asks("c1")
    await desk.says(first)
    first_frame = phone.got[-1]
    assert first_frame["type"] == "alert" and first_frame["can_approve"] is True

    second = first.model_copy(update={"decision_class": "C"})
    await desk.says(second)
    over_frame, next_frame = phone.got[-2:]
    assert over_frame["type"] == "alert_over" and over_frame["id"] == first_frame["id"]
    assert next_frame["type"] == "alert" and next_frame["id"] != first_frame["id"]
    assert next_frame["can_approve"] is False and next_frame["can_deny"] is False
