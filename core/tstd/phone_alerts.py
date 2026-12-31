"""The alerts a paired phone gets on its own quiet connection (TD-5599).

A phone keeps one connection for its alerts (``hello`` feature ``alerts``).
Each alert goes out on it as it comes, and stays here as well: a line that is
dead reports no error, so the engine never learns that an alert was lost.

- A question (an approval, an ``ask_user`` question, a plan) stays until it is
  over, whoever ended it and however. The phones are told how.
- So does a pause, and a wait for the model server, while the chat is in it.
- Of each chat the newest ending stays, for every phone that has not said
  ``alert_seen``. One that needs the person leaves with the chat's next turn,
  which is the answer.

A phone that connects is sent all of that in one list, after the ends of alerts
that it may have missed. Nothing is written to disk: after a restart of the
engine an ending from before it is only in the chat, and a phone finds by
``open`` what the list no longer names. A question that still waits is the same
question with the same id, and its notice on the phone stays. So the list waits
until the engine has looked which chats go on: its first one is the whole truth.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import secrets
import time
from collections.abc import Awaitable, Callable, Iterable, Iterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol

from .alerts import AlertText, alert_for, goes_on_unattended
from .approval_record import ApprovalResult, Approver
from .logging import get_logger
from .named_secrets import without_named_secrets
from .protocol import (
    Alert,
    AlertCard,
    AlertOver,
    Alerts,
    ApprovalRequest,
    DaemonEvent,
    PlanReviewed,
    ProviderRetry,
    QuestionAnswered,
    ToolResult,
    TurnComplete,
    TurnRetried,
    UserTurn,
    scrub_wire_json,
)
from .protocol import SessionState as SessionStateEvent

if TYPE_CHECKING:
    from .session import Session

log = get_logger("tstd.phone_alerts")

#: The end of an alert is told again to a phone each time it connects, until it was sent
#: on a line that still stands this long after: a line is found dead in about 8 minutes
#: (``ws.ALERT_PING_SECONDS``), so that phone has read it.
TELL_AGAIN_SECONDS = 20 * 60.0

How = Literal["approved", "denied", "over"]
Deliver = Callable[[Iterable[tuple[Any, str]]], Awaitable[int]]


class Elsewhere(Protocol):
    """Where the questions are asked besides the paired phones: ``telegram_alerts.py``."""

    def asks(self, alert_id: str, session_id: str, said: AlertText, event: DaemonEvent) -> None:
        """This question is open. It may be told again, with the same id."""

    def over(self, alert_id: str, text: str) -> None:
        """This alert is over, and how."""


NOBODY_WAITS = "Nobody waits for this answer any more."
_WENT_ON = "The chat went on."
_NEWER = "The chat sent a newer alert."
_STOPPED = "The work was stopped."
_AT_WORK = ("running", "awaiting_approval")
_QUESTION_ENDS: dict[str, tuple[How, str]] = {
    "answered": ("over", "Answered."),
    "declined": ("over", "Declined."),
    "approved": ("approved", "The plan is approved."),
    "rejected": ("denied", "The plan is rejected."),
    "stopped": ("over", _STOPPED),
    "timed_out": ("over", "The time to answer ran out."),
}


def approval_end(
    decided: tuple[ApprovalResult, Approver] | None, *, timed_out: bool = False
) -> tuple[How, str]:
    """How an approval ended, and the one sentence that says it."""
    if decided is None:
        return _QUESTION_ENDS["timed_out"] if timed_out else ("over", NOBODY_WAITS)
    result, by = decided
    if result in ("stopped", "timed_out"):
        return _QUESTION_ENDS[result]
    if result == "denied":
        return "denied", f"Denied{_where(by)}."
    return "approved", f"Approved{_where(by)}."


def _where(by: Approver) -> str:
    if by.kind in ("window", "os_notification", "cli"):
        return " on the computer"
    if by.kind in ("phone", "paired_computer") and by.name:
        return f" on {by.name}"
    if by.kind == "telegram":
        return " in Telegram"
    return " on another device" if by.kind == "remote_token" else ""


@dataclass
class _Kept:
    """One alert that is not over, or an ending that not every phone has seen."""

    id: str
    session_id: str
    said: AlertText
    #: What the chat is in, where the alert is about that: over once it is not.
    state: Literal["paused", "server_down"] | None = None
    #: An approval: the session itself says when it is over (``approval_over``).
    approval: bool = False
    #: The phones it was sent to, and those that have shown it.
    sent: set[str] = field(default_factory=set)
    seen: set[str] = field(default_factory=set)

    @property
    def open(self) -> bool:
        """It tells of what still is so. Any other is news, and done with once it was read."""
        return self.state is not None or self.said.tool_call_id is not None

    def card(self, chat_name: str | None) -> dict[str, Any]:
        said = self.said
        return {
            "id": self.id,
            "kind": said.kind,
            "title": said.title,
            "text": said.text,
            "session_id": self.session_id,
            "chat_name": chat_name and without_named_secrets(chat_name),
            "tool_call_id": said.tool_call_id,
            "can_approve": said.can_approve,
            "can_deny": said.can_deny,
            "open": self.open,
        }


@dataclass
class _Over:
    """The end of an alert, for each phone that had the alert until it has read this."""

    id: str
    frame: str
    owed: set[str]
    #: The lines it was sent on that still stand, and when.
    told: dict[Any, float] = field(default_factory=dict)


class PhoneAlerts:
    """Keeps the alerts and sends them to the phones that are connected for them."""

    def __init__(
        self,
        deliver: Deliver,
        begins: Callable[[str], bool],
        name: Callable[[str], str | None],
        clock: Callable[[], float] = time.monotonic,
        looked: asyncio.Event | None = None,
        elsewhere: Elsewhere | None = None,
    ) -> None:
        self._deliver = deliver
        #: Whether this is the phone's first alert connection since it was paired.
        self._begins = begins
        #: What a chat is called now. It gets its name after its first alert may be out.
        self._name = name
        self._clock = clock
        #: Set once the engine has found the chats that go on after its start.
        self._looked = looked
        self._elsewhere = elsewhere
        # What waits for an answer, by chat and call.
        self._questions: dict[tuple[str, str], _Kept] = {}
        # What tells of a chat as a whole: its newest ending, a pause, or that
        # it waits for its model server.
        self._chats: dict[str, _Kept] = {}
        self._over: list[_Over] = []
        self._lines: dict[Any, str] = {}
        self._sends: set[asyncio.Task[Any]] = set()

    # ── the phones ───────────────────────────────────────────────────

    async def connected(self, connection: Any, device_id: str, *, anew: bool = False) -> None:
        """A phone's alert connection has begun: send it all that is open.

        *anew*: its alerts were switched off meanwhile, and it shows none any more.
        """
        self._forget_read()
        if self._begins(device_id) or anew:
            # It rings for what comes now, not for every chat that ended today.
            for kept in self._chats.values():
                if not kept.open:
                    kept.seen.add(device_id)
            self._owe_nothing(device_id)
        self._lines[connection] = device_id
        frames = [self._told(over, [connection]) for over in self._over if device_id in over.owed]
        if self._looked is None or self._looked.is_set():
            frames.append(self._all(device_id))
        else:
            self._soon(self._all_later(connection))
        await self._deliver([(connection, frame) for frame in frames])

    async def _all_later(self, connection: Any) -> None:
        assert self._looked is not None
        await self._looked.wait()
        if (device_id := self._lines.get(connection)) is not None:
            await self._deliver([(connection, self._all(device_id))])

    def _all(self, device_id: str) -> str:
        """The list of all that this phone has to show."""
        now = [
            *self._questions.values(),
            *(kept for kept in self._chats.values() if kept.open or device_id not in kept.seen),
        ]
        for kept in now:
            kept.sent.add(device_id)
        cards = [AlertCard(**kept.card(self._name(kept.session_id))) for kept in now]
        return _frame(Alerts(alerts=cards))

    @property
    def listening(self) -> bool:
        """A paired phone hears of a question now, and can answer it."""
        return bool(self._lines)

    def closed(self, connection: Any) -> None:
        self._forget_read()
        self._lines.pop(connection, None)
        for over in self._over:
            over.told.pop(connection, None)

    def removed(self, device_id: str) -> None:
        """The person took this phone off the list. It does not come back."""
        for line in [line for line, device in self._lines.items() if device == device_id]:
            self.closed(line)
        self._owe_nothing(device_id)

    def seen(self, device_id: str | None, ids: Iterable[str]) -> None:
        """The phone has shown these. What is still so stays: the list names it each time."""
        if device_id is None:
            return
        named = set(ids)
        for kept in self._chats.values():
            if kept.id in named:
                kept.seen.add(device_id)

    # ── the chats ────────────────────────────────────────────────────

    def heard(self, session: Session, event: DaemonEvent, *, charter: bool) -> None:
        """An event of a chat: a new alert, the end of one, or neither."""
        with _on_its_own():
            self._heard(session, event, charter)

    def _heard(self, session: Session, event: DaemonEvent, charter: bool) -> None:
        if isinstance(event, QuestionAnswered | PlanReviewed):
            how, text = _QUESTION_ENDS.get(event.outcome, ("over", NOBODY_WAITS))
            self._end(self._questions.pop((session.id, event.tool_call_id), None), how, text)
            return
        # An answered question has the chat running again before it says how it ended.
        goes_on = isinstance(event, SessionStateEvent) and event.state in _AT_WORK
        if isinstance(event, TurnComplete | SessionStateEvent) and not goes_on:
            self._drop_cut_questions(session)
        if isinstance(event, ToolResult):
            # The call needed no answer when it was done again after a restart.
            self._end(self._questions.pop((session.id, event.tool_call_id), None), "over", _WENT_ON)
        said = None if goes_on_unattended(event, charter=charter) else alert_for(event)
        if said is None:
            self._chat_over(session, event)
            return
        kept = _Kept(_id_of(session.id, said), session.id, said)
        if said.tool_call_id is not None:
            kept.approval = isinstance(event, ApprovalRequest)
            self._ask(kept, said.tool_call_id, event)
        else:
            if isinstance(event, SessionStateEvent):
                kept.state = "paused"
            elif isinstance(event, ProviderRetry):
                kept.state = "server_down"
            before = self._chats.pop(session.id, None)
            if before is not None and (
                before.open or before.said.kind in ("needs_you", "first_version")
            ):
                self._end(before, "over", _NEWER)
            self._chats[session.id] = kept
        kept.sent.update(self._lines.values())
        frame = _frame(Alert(**kept.card(self._name(session.id))))
        self._send([(connection, frame) for connection in self._lines])

    def still_asks(self, session: Session, event: DaemonEvent) -> None:
        """After a restart: the chat goes on, and will ask this question of its log again. It
        is open until then too: an answer counts once the chat has come to it (TD-5587)."""
        with _on_its_own():
            said = alert_for(event)
            if said is not None and said.tool_call_id is not None:
                kept = _Kept(_id_of(session.id, said), session.id, said)
                self._ask(kept, said.tool_call_id, event)

    def _ask(self, kept: _Kept, tool_call_id: str, event: DaemonEvent) -> None:
        key = (kept.session_id, tool_call_id)
        before = self._questions.get(key)
        if before is not None and before.id == kept.id:
            kept.sent = before.sent
        else:
            self._end(before, "over", _NEWER)
        # Its end is not told any more: it is asked again.
        self._over = [over for over in self._over if over.id != kept.id]
        self._questions[key] = kept
        if self._elsewhere is not None:
            with _on_its_own():
                self._elsewhere.asks(kept.id, kept.session_id, kept.said, event)

    def _chat_over(self, session: Session, event: DaemonEvent) -> None:
        """Take the alert about the chat away once it needs nobody, or is so no longer."""
        kept = self._chats.get(session.id)
        if kept is None:
            return
        if kept.state == "paused":
            over = session.state != "paused"
        elif kept.state == "server_down":
            over = session.server_awaited is None
        elif kept.said.kind == "first_version":
            over = isinstance(event, TurnComplete | UserTurn | TurnRetried) or (
                isinstance(event, SessionStateEvent)
                and event.state in ("cancelled", "failed", "complete")
                and not session.leaves_turn_open
            )
        else:
            over = kept.said.kind == "needs_you" and isinstance(event, UserTurn | TurnRetried)
        if over:
            del self._chats[session.id]
            stopped = (
                session.stop_turn_requested
                or session.cancel_requested
                or (isinstance(event, TurnComplete) and event.error_code == "stopped")
                or (isinstance(event, SessionStateEvent) and event.state == "cancelled")
            )
            self._end(kept, "over", _STOPPED if stopped else _WENT_ON)

    def _drop_cut_questions(self, session: Session) -> None:
        """A question whose turn was cut off under it never says that it ended."""
        if session.leaves_turn_open:
            return  # it is asked again when TST Desk is back
        waiting = {*session.pending_questions, *session.pending_plans}
        for key, kept in list(self._questions.items()):
            if key[0] == session.id and not kept.approval and key[1] not in waiting:
                del self._questions[key]
                self._end(kept, "over", NOBODY_WAITS)

    def approval_over(
        self,
        session_id: str,
        tool_call_id: str,
        decided: tuple[ApprovalResult, Approver] | None,
        timed_out: bool,
    ) -> None:
        """An approval waits for nobody any more, however that came about."""
        with _on_its_own():
            kept = self._questions.pop((session_id, tool_call_id), None)
            how, text = approval_end(decided, timed_out=timed_out)
            self._end(kept, how, text)

    def forget(self, session_id: str) -> None:
        """The chat is deleted: nothing of it is left to open."""
        with _on_its_own():
            gone = [key for key in self._questions if key[0] == session_id]
            kept = [self._questions.pop(key) for key in gone]
            for alert in (*kept, self._chats.pop(session_id, None)):
                self._end(alert, "over", "The chat was deleted.")

    def _end(self, kept: _Kept | None, how: How, text: str) -> None:
        if kept is not None and kept.said.tool_call_id is not None and self._elsewhere is not None:
            with _on_its_own():
                self._elsewhere.over(kept.id, text)
        if kept is None or not kept.sent:
            return
        self._forget_read()
        frame = _frame(AlertOver(id=kept.id, how=how, text=text))
        over = _Over(kept.id, frame, set(kept.sent))
        self._over.append(over)
        lines = [line for line, device in self._lines.items() if device in over.owed]
        frame = self._told(over, lines)
        self._send([(line, frame) for line in lines])

    def _told(self, over: _Over, lines: Iterable[Any]) -> str:
        """The frame that goes out on *lines* now."""
        over.told.update(dict.fromkeys(lines, self._clock()))
        return over.frame

    def _forget_read(self) -> None:
        since = self._clock() - TELL_AGAIN_SECONDS
        for over in self._over:
            over.owed -= {self._lines[line] for line, at in over.told.items() if at < since}
        self._over = [over for over in self._over if over.owed]

    def _owe_nothing(self, device_id: str) -> None:
        for over in self._over:
            over.owed.discard(device_id)
        self._forget_read()

    def _send(self, frames: list[tuple[Any, str]]) -> None:
        """Send without waiting: a phone that reads slowly holds no chat up."""
        if not frames:
            return
        self._soon(self._deliver(frames))

    def _soon(self, work: Awaitable[Any]) -> None:
        task = asyncio.ensure_future(work)
        self._sends.add(task)
        task.add_done_callback(self._sends.discard)


def _id_of(session_id: str, said: AlertText) -> str:
    """A question has the same id each time it is asked, also after a restart: the phone rings
    once for it. One that says something else is another question."""
    if said.tool_call_id is None:
        return f"al_{secrets.token_hex(8)}"
    asked = "\0".join(
        (
            session_id,
            said.tool_call_id,
            said.title,
            said.text,
            "a" * said.can_approve + "d" * said.can_deny,
        )
    )
    return f"al_{hashlib.sha256(asked.encode('utf-8', 'surrogatepass')).hexdigest()[:16]}"


@contextlib.contextmanager
def _on_its_own() -> Iterator[None]:
    """A fault in an alert is logged and never takes the chat's own work down."""
    try:
        yield
    except Exception:
        log.exception("phone alert failed")


def _frame(event: DaemonEvent) -> str:
    return scrub_wire_json(event.model_dump_json())
