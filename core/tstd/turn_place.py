"""Where a chat's open turn stands, so that a restart goes on with it (TD-5587).

``sessions/<id>/turn.json`` says it: which turn, the place of its loops
(``TurnTodoLoop.place``), the cards that are open, and the step it is at. It is
written before each model call, before a reply's calls run, and before each call
that must not run twice. It goes when the turn has ended, and at once when the
person stops the turn: such a turn is not taken up again.

The steps, and what a restart does with each:

- ``start``: the message is there, nothing was done yet. The turn begins.
- ``call``: the model is asked. Its answer is either in the conversation, and the
  turn goes on from it, or it is lost: what the chat showed of it is withdrawn and
  the model is asked again.
- ``reply``: the same, for an answer that the output limit cut: the conversation
  alone does not say so.
- ``batch``: the calls of an answer run. Those that have a result keep it. One that
  was running is not run again: the agent reads that it was cut and looks for itself.
  One that waits for the person is asked anew, and those that only read run again.

A file that cannot be read, or that does not fit the conversation, takes nothing up:
the turn is sealed as before (``turn_seal.py``), and the chat opens either way. An
older version does not know the file and seals the turn; its end makes the file void.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal, cast, get_args

from .clip_text import keep_start
from .cost import CallRecord
from .logging import get_logger
from .protocol import (
    ApprovalAnswered,
    ApprovalRequest,
    AssistantDelta,
    AssistantReasoning,
    AssistantRetract,
    CostUpdate,
    DaemonEvent,
    PlanReview,
    PlanReviewed,
    QuestionAnswered,
    QuestionRequest,
    ToolCall,
    ToolResult,
    TurnComplete,
    TurnResumed,
    UserTurn,
)
from .protocol import SessionState as SessionStateEvent
from .provider import ChatMessage, content_as_text
from .reply_sides import PLACE_KEY, sides_of
from .tools.results import TURN_STOPPED
from .tools.results import ToolResult as CallResult
from .turn_retry import last_turn
from .turn_seal import (
    CUT_BY_RESTART,
    CUT_CODE,
    NOT_BEGUN,
    NOT_BEGUN_CODE,
    SHUTDOWN_REASON,
    cut_calls,
)

if TYPE_CHECKING:
    from .session import Session

log = get_logger(__name__)

#: What this version writes. A file with another number is not read.
VERSION = 1
#: After this many crashes in a row at one step the turn waits for the person.
CRASHES_AT_ONE_STEP = 2

Kind = Literal["chat", "autonomy", "scheduled", "tst_run"]
#: Whose turn goes on after a restart. The command behind a ``tst_run`` has ended.
GOES_ON = frozenset({"chat", "autonomy", "scheduled"})
At = Literal["start", "call", "reply", "batch"]
#: Writes ``turn.json`` for the chat, or removes it on None.
Keep = Callable[[dict[str, Any] | None], Awaitable[None]]


@dataclass
class TurnFile:
    """What ``turn.json`` holds."""

    turn_id: str
    kind: str = "chat"
    #: ``TurnTodoLoop.place``, with that of its steps.
    place: dict[str, Any] = field(default_factory=dict)
    #: The calls whose card, question or plan is open.
    asks: list[str] = field(default_factory=list)
    #: Calls that wait for the turn's end, exactly as the model sent them.
    held: list[dict[str, Any]] = field(default_factory=list)
    #: What a parked turn waits for (``turn_wait.AgentWait.row``).
    wait_for: dict[str, Any] | None = None
    #: ``step`` and ``count``: how often a crash cut the turn at one step.
    cuts: dict[str, Any] = field(default_factory=dict)
    #: ``for`` and ``why``: whom the turn waits for before it goes on, and what the
    #: chat says about it.
    waiting: dict[str, Any] | None = None
    #: ``at``, and what belongs to it.
    step: dict[str, Any] = field(default_factory=dict)
    #: What the turn has used so far, and the loop's own counts.
    spent: dict[str, Any] = field(default_factory=dict)

    @property
    def began_with_message(self) -> bool:
        """The turn was at its start, with a message of its own: nothing followed from it yet."""
        return self.step["at"] == "start" and not self.step.get("again")

    def row(self) -> dict[str, Any]:
        """It as the file has it."""
        return {"v": VERSION, **asdict(self)}

    @classmethod
    def read(cls, row: object) -> TurnFile | None:
        """A file's content, or None when it is not what this version writes."""
        if not isinstance(row, dict) or row.get("v") != VERSION:
            return None
        kinds: dict[str, type | tuple[type, ...]] = {
            **{"turn_id": str, "kind": str, "place": dict, "asks": list, "held": list},
            **{"cuts": dict, "step": dict, "spent": dict},
            **{"wait_for": (dict, type(None)), "waiting": (dict, type(None))},
        }
        found = {name: row.get(name) for name in kinds}
        if not all(isinstance(found[name], kind) for name, kind in kinds.items()):
            return None
        if not found["turn_id"] or found["step"].get("at") not in get_args(At):  # type: ignore[union-attr]
            return None
        return cls(**cast("dict[str, Any]", found))


def kind_of(session: Session) -> Kind:
    """Who is behind the running turn."""
    if session.autonomy:
        return "autonomy"
    if session.scheduled_run:
        return "scheduled"
    return "tst_run" if session.report_sent_on else "chat"


class TurnPlace:
    """The place of a chat's running turn, as ``turn.json`` keeps it.

    Without *keep* (a helper, a test without a data folder) nothing is written.
    *stood*: what a restart found; its step is the first that the loop does.
    """

    def __init__(
        self, session: Session, turn_id: str, keep: Keep | None, stood: TurnFile | None = None
    ) -> None:
        self._session = session
        self._keep = keep
        self._lock = asyncio.Lock()
        self._over = False
        self._written = ""
        self.file = stood or TurnFile(turn_id, kind_of(session))
        #: The step a restart cut, until the loop has done it.
        self.stood = stood
        #: Whether a restart brought the turn here.
        self.resumed = stood is not None
        #: The turn's name in the audit log, which gives it (``AuditWriter.goes_on``).
        self.audit_key = str(self.file.spent.get("key") or "")
        #: What the loop has used and counted (``spent``).
        self.spending: Callable[[], dict[str, Any]] = dict
        #: For the calls of the step that was cut: set once the card is open again, or the
        #: call needs none any more.
        self._settled: dict[str, asyncio.Event] = {}

    @property
    def kept(self) -> bool:
        """Whether a restart goes on with the turn: it stays open when the app stops."""
        return self._keep is not None and not self._over and self.file.kind in GOES_ON

    @property
    def stands(self) -> bool:
        """Whether a restart goes on from the step the turn is at now: the file says it."""
        return self.kept and bool(self._written)

    @property
    def leaves(self) -> bool:
        """TST Desk is stopping, and the turn goes on after it."""
        return self.kept and self._session.cancel_reason == SHUTDOWN_REASON

    # ── Writing ──────────────────────────────────────────────────────────

    async def at(self, at: At, **step: Any) -> None:
        """The turn is at *step* now: a restart does it from here."""
        if self._keep is None:
            return
        sides = sides_of(self._session)  # it reads the step that a restart found
        self.file.step = {"at": at, "seq": self._session.event_log.last_seq, **step}
        loop = self._session.todo_loop
        if at != "start" and loop is not None:
            # A copy: the loop goes on changing its lists while the calls run.
            place = json.loads(json.dumps(loop.place(midway=at == "batch")))
            self.file.place = {**place, PLACE_KEY: sides.place()}
        self.file.spent = {**self.spending(), "key": self.audit_key}
        if at != "batch":
            self.file.asks = []
            # The step that was cut is done.
            self.stood = None
            self._settle()
            self._session.event_log.expect_again(())
        await self._write()

    async def asks(self, tool_call_id: str) -> None:
        """A card, a question or a plan of this call opens."""
        self._settle(tool_call_id)
        if tool_call_id not in self.file.asks:
            self.file.asks.append(tool_call_id)
            await self._write()

    async def card_closed(self, tool_call_id: str) -> None:
        """A helper's card has its answer, or is gone: the turn works again. The agent's own
        calls say it themselves (``begins``, ``has_result``)."""
        if tool_call_id in self.file.asks:
            self.file.asks = [ident for ident in self.file.asks if ident != tool_call_id]
            await self._write()

    async def begins(self, tool_call_id: str, name: str, arguments: Mapping[str, Any]) -> None:
        """This call starts, and must not start again."""
        self._settle(tool_call_id)
        if tool_call_id not in self.file.step.get("ids", ()):
            return
        self.file.asks = [ident for ident in self.file.asks if ident != tool_call_id]
        self.file.step.setdefault("begun", {})[tool_call_id] = _same_call(name, arguments)
        await self._write()

    def has_result(self, tool_call_id: str, code: str | None) -> None:
        """This call has ended, and its result is in the chat."""
        self._settle(tool_call_id)
        self.file.asks = [ident for ident in self.file.asks if ident != tool_call_id]
        began = self.began(tool_call_id)
        if code != CUT_CODE and self.file.cuts and self.file.cuts.get("step") == began:
            self.file.cuts = {}  # what a crash had cut has gone through

    async def did_nothing(self, tool_call_id: str) -> None:
        """TST Desk's stop came before this call did anything: it runs after the restart."""
        if self.file.step.get("begun", {}).pop(tool_call_id, None) is not None:
            await self._write(also_leaving=True)

    async def was_cut(self) -> None:
        """TST Desk stops in the middle of a call: the calls behind it do not run by
        themselves afterwards."""
        self.file.step["cut"] = True
        await self._write(also_leaving=True)

    async def keep_now(self) -> None:
        """Write the file as it is, also when nothing changed since."""
        self._written = ""
        await self._write()

    async def waits_for_person(self, why: str) -> None:
        """The turn pauses until the person lets it go on, also after a restart."""
        self.file.waiting = {"for": "person", "why": why}
        await self._write()

    async def goes_on(self) -> None:
        """The person let the turn go on after it had waited for them."""
        self.file.waiting, self.file.cuts = None, {}
        await self._write()

    async def say_resumed(self) -> None:
        """The chat's line about the restart."""
        session = self._session
        await session.event_log.add(
            TurnResumed(session_id=session.id, turn_id=self.file.turn_id, seq=1)
        )

    def began(self, tool_call_id: str) -> str | None:
        """What names a call that was started and must not run twice, or None."""
        found = self.file.step.get("begun", {}).get(tool_call_id)
        return str(found) if found is not None else None

    async def over(self) -> None:
        """The turn ended or was stopped: nothing is left to take up."""
        if self._over:
            return
        self._over = True
        self._settle()
        await self._save(None)

    # ── A card from before the restart ───────────────────────────────────

    def will_ask(self, tool_call_id: str) -> bool:
        """The turn has yet to come to this call of the step that was cut: the card that the
        chat shows of it is from before the restart, and opens again."""
        if self.stood is None or self._over or tool_call_id not in self.file.step.get("ids", ()):
            return False
        settled = self._settled.get(tool_call_id)
        return self.began(tool_call_id) is None and (settled is None or not settled.is_set())

    async def asked_again(self, tool_call_id: str) -> None:
        """Until the card of this call is open again, or there will be none."""
        if self.will_ask(tool_call_id):
            await self._settled.setdefault(tool_call_id, asyncio.Event()).wait()

    def _settle(self, tool_call_id: str | None = None) -> None:
        """This call has its card or needs none; without a name, all of the step."""
        if tool_call_id is not None:
            self._settled.setdefault(tool_call_id, asyncio.Event()).set()
            return
        for settled in self._settled.values():
            settled.set()

    async def _write(self, *, also_leaving: bool = False) -> None:
        session = self._session
        if self._keep is None or self._over or session.stop_turn_requested:
            return
        if session.cancel_requested and not also_leaving:
            return
        row = self.file.row()
        # What was used and how far the log is change all the time and say nothing new.
        step = {name: value for name, value in row["step"].items() if name != "seq"}
        text = json.dumps({**row, "step": step, "spent": None})
        if text == self._written:
            return
        if await self._save(row):
            self._written = text

    async def _save(self, row: dict[str, Any] | None) -> bool:
        if self._keep is None:
            return False
        async with self._lock:
            if self._over and row is not None:
                return False
            try:
                await self._keep(row)
                return True
            except OSError as e:
                log.warning(
                    "a turn's place could not be saved",
                    extra={"extra_fields": {"session_id": self._session.id, "error": str(e)}},
                )
                if row is not None:
                    # An older place would start the turn at a step that is done.
                    self._written = ""
                    try:
                        await self._keep(None)
                    except OSError:
                        log.warning("and the older one could not be removed")
                return False


def told_of_stop(result: CallResult) -> CallResult | None:
    """*result* of a call that TST Desk's own stop came into, as the agent reads it after the
    restart. None when the call did nothing: it runs then."""
    if result.error_code == TURN_STOPPED or result.output.startswith("cancelled — command not"):
        return None
    if not result.output.startswith("cancelled — "):
        return result  # it had ended, or says itself how far it came
    text = f"{CUT_BY_RESTART}\n\n{result.output}"
    return replace(result, status="error", output=text, error_code=CUT_CODE)


# ── After a restart ──────────────────────────────────────────────────────


@dataclass
class CutReply:
    """A reply that is in the conversation, and whose calls or end a restart cut."""

    content: str
    #: As the loop has them: by index, with ``id``, ``name`` and ``arguments``.
    tool_calls: dict[int, dict[str, str | int]]
    #: All its calls, with those the output limit cut, which are answered already.
    ids: list[str]
    #: What the conversation held before it.
    before: int
    step: dict[str, Any]


def cut_reply(messages: Sequence[ChatMessage], stood: TurnFile) -> CutReply | None:
    """The reply that the cut step is about, or None when the conversation has none."""
    step = stood.step
    before = step.get("n")
    if not isinstance(before, int) or step["at"] == "start" or not 0 <= before < len(messages):
        return None
    reply = messages[before]
    if reply.role != "assistant":
        return None
    answered = {m.tool_call_id for m in messages[before + 1 :] if m.role == "tool"}
    calls = [call for call in reply.tool_calls or [] if call.function is not None]
    in_batch = set(step.get("ids", ()))
    return CutReply(
        content=content_as_text(reply.content),
        tool_calls={
            index: {
                "id": call.id,
                "name": call.function.name,
                "arguments": call.function.arguments,
            }
            for index, call in enumerate(calls)
            if call.function is not None
            and (call.id in in_batch if in_batch else call.id not in answered)
        },
        ids=[call.id for call in calls],
        before=before,
        step=step,
    )


def fits(stood: TurnFile, events: Sequence[DaemonEvent], messages: Sequence[ChatMessage]) -> bool:
    """Whether *stood* is the place of the chat's open turn, and its conversation is there."""
    turn = last_turn(events)
    if stood.kind not in GOES_ON or (turn is not None and turn.turn_id != stood.turn_id):
        return False
    before, step = stood.step.get("n"), stood.step
    if not isinstance(before, int):
        return False
    if step["at"] == "start" and before > len(messages):
        return False  # before a call it may be shorter: the conversation is summed up for it
    if step["at"] == "batch":
        reply = cut_reply(messages, stood)
        return reply is not None and set(step.get("ids", ())) <= set(reply.ids)
    return True


@dataclass
class CallsLeft:
    """What a restart left of a reply's calls."""

    #: Those that have a result, the ones that were cut among them.
    results: dict[str, CallResult] = field(default_factory=dict)
    #: Those of them that the conversation has, and those that the log has.
    told: set[str] = field(default_factory=set)
    logged: set[str] = field(default_factory=set)


def calls_left(
    stood: TurnFile,
    reply: CutReply,
    events: Sequence[DaemonEvent],
    messages: Sequence[ChatMessage],
) -> CallsLeft:
    """Which calls of *reply* have a result, and which were cut. The others are to run."""
    step, left = stood.step, CallsLeft()
    begun = step.get("begun", {})
    said = {m.tool_call_id: m for m in messages[reply.before + 1 :] if m.role == "tool"}
    ids = {str(call["id"]): str(call["name"]) for call in reply.tool_calls.values()}
    first = {
        e.tool_call_id: e.seq for e in events if isinstance(e, ToolCall) and e.worker_id is None
    }
    came = {
        e.tool_call_id: e
        for e in events
        if isinstance(e, ToolResult)
        and e.worker_id is None
        and e.tool_call_id in ids
        and e.seq > first.get(e.tool_call_id, 0)
    }
    left.logged = set(came)
    cut = bool(step.get("cut"))
    for ident, name in ids.items():
        event, message = came.get(ident), said.get(ident)
        if message is not None or (event is not None and ident in begun):
            left.results[ident] = (
                _logged(name, event)
                if event is not None
                else CallResult(ident, name, "success", content_as_text(message.content))  # type: ignore[union-attr]
            )
            if message is not None:
                left.told.add(ident)
        elif ident in begun:
            cut = True
            left.results[ident] = _error(ident, name, CUT_BY_RESTART, CUT_CODE)
    if cut:
        # They were planned on what the cut call was to do. One that waits for the
        # person had its turn already: it is asked anew. One before the cut call that
        # may run again has its result in the log, though not in the conversation yet.
        for ident, name in ids.items():
            if ident not in left.results and ident not in stood.asks:
                event = came.get(ident)
                left.results[ident] = (
                    _logged(name, event)
                    if event is not None
                    else _error(ident, name, NOT_BEGUN, NOT_BEGUN_CODE)
                )
    return left


def _logged(name: str, event: ToolResult) -> CallResult:
    """What came back for a call, as the log has it."""
    return CallResult(
        tool_call_id=event.tool_call_id,
        name=name,
        status=event.status,
        output=event.output,
        truncated=event.truncated,
        error_code=event.error_code,
        diff=event.diff,
        check_code=event.check_code,
    )


def _error(ident: str, name: str, text: str, code: str) -> CallResult:
    return CallResult(ident, name, "error", text, error_code=code)


def _same_call(name: str, arguments: Mapping[str, Any]) -> str:
    """The same for the same call, also in a later step."""
    words = json.dumps([name, arguments], sort_keys=True, default=str)
    return f"run:{name}:{hashlib.sha256(words.encode()).hexdigest()[:16]}"


def was_working(stood: TurnFile, events: Sequence[DaemonEvent], *, waited: bool) -> bool:
    """Whether a crash cut work off. Not when TST Desk was stopped, and not when the turn
    only waited: for the person (a card, a pause), with ``wait_for`` (TD-5602) or, *waited*,
    for its model server."""
    states = [e for e in events if isinstance(e, SessionStateEvent)]
    last = states[-1] if states else None
    if waited or stood.waiting is not None or (last is not None and last.state == "paused"):
        return False
    if stood.wait_for is not None:
        return False
    if last is not None and last.reason == SHUTDOWN_REASON:
        return False
    return not stood.asks


def cut_step(
    stood: TurnFile, events: Sequence[DaemonEvent], messages: Sequence[ChatMessage]
) -> tuple[str, str]:
    """What names the step that was cut, the same when it is cut again, and it in words."""
    reply = cut_reply(messages, stood)
    begun = stood.step.get("begun", {})
    if reply is not None and stood.step["at"] == "batch":
        done = calls_left(stood, reply, events, messages).results
        for call in reply.tool_calls.values():
            ident = str(call["id"])
            if ident in begun and done[ident].error_code == CUT_CODE:
                return str(begun[ident]), _in_words(str(call["name"]), str(call["arguments"]))
        return f"batch:{stood.spent.get('step', 0)}", "the calls of one answer"
    words = "an answer of the model" if reply is None else "what follows an answer of the model"
    return f"call:{stood.spent.get('step', 0)}", words


def _in_words(name: str, arguments: str) -> str:
    try:
        found = json.loads(arguments)
    except ValueError:
        found = None
    said = found.get("command") or found.get("path") if isinstance(found, dict) else None
    words = f"{name}: {said}" if said else name
    return keep_start(words, 120)


def count_time(stood: TurnFile, events: Sequence[DaemonEvent]) -> None:
    """Add the time that the cut step had worked, as far as the log shows it: the limits
    of a turn hold over a restart. *events* are those before it."""
    spent = stood.spent
    seen = int(spent.get("to", stood.step.get("seq", 0)))
    times = [event.ts for event in events if event.seq > seen and event.ts]
    more = max(0.0, times[-1] - times[0]) if times else 0.0
    for name in ("lasted", "worked"):
        spent[name] = round(float(spent.get(name, 0)) + more, 3)
    spent["to"] = events[-1].seq if events else seen


#: How the reason begins, wherever it is shown.
CRASHED_TWICE = "TST Desk crashed twice at the same step"


def count_cut(
    stood: TurnFile,
    events: Sequence[DaemonEvent],
    messages: Sequence[ChatMessage],
    *,
    waited: bool = False,
) -> None:
    """Note the crash in *stood*. The second one at the same step makes the turn wait."""
    if not was_working(stood, events, waited=waited):
        return
    step, words = cut_step(stood, events, messages)
    before = int(stood.cuts.get("count", 0)) if stood.cuts.get("step") == step else 0
    stood.cuts = {"step": step, "count": before + 1}
    if before + 1 >= CRASHES_AT_ONE_STEP:
        why = f"{CRASHED_TWICE} ({words}). Resume to go on, or stop the turn"
        stood.waiting = {"for": "person", "why": why}


#: What waits for the person, and what says that it no longer does.
_ASKS = ApprovalRequest | QuestionRequest | PlanReview
_ANSWERS = QuestionAnswered | PlanReviewed | ToolResult

#: What the end of a step logs. Done again from the same place it comes again, and the
#: chat has it already.
SAID_AGAIN = frozenset(
    {"todo_loop", "goal_check", "task_list", "session_goal", "stop_check", "assistant_retract"}
)


async def take_up(session: Session, place: TurnPlace) -> None:
    """Make the chat ready to go on with its open turn, and say so in it.

    The part of a lost answer that the chat shows is withdrawn, and the calls it had
    asked for are closed. The loop does the rest at the step itself.
    """
    stood = place.file
    events = session.event_log.events_from(int(stood.step.get("seq", 0)) + 1)
    # A helper's own calls and answers went with it.
    mine = [e for e in events if getattr(e, "worker_id", None) is None]
    again = [e for e in mine if e.type in SAID_AGAIN]
    if cut_reply(session.conversation, stood) is None:
        shown = dict.fromkeys(
            e.response_id
            for e in mine
            if isinstance(e, AssistantDelta | AssistantReasoning) and e.response_id
        )
        gone = {e.response_id for e in mine if isinstance(e, AssistantRetract)}
        for response_id in shown:
            if response_id not in gone:
                await session.event_log.add(
                    AssistantRetract(
                        session_id=session.id, response_id=response_id, reason="restart", seq=1
                    )
                )
        ended = {e.tool_call_id for e in mine if isinstance(e, ToolResult)}
        for call in mine:
            if isinstance(call, ToolCall) and call.tool_call_id not in ended:
                await _close(session, call.tool_call_id, NOT_BEGUN, NOT_BEGUN_CODE)
    # One that waits goes on once the person says so, or its model server is back: the
    # chat shows that already.
    if stood.waiting is None and session.server_wait.code is None:
        await place.say_resumed()
    session.event_log.expect_again(again)


def asks_again(session: Session, place: TurnPlace) -> list[DaemonEvent]:
    """What the chat asked the person before the restart, and will ask them again as soon as
    the turn has come to it. Nothing while the turn itself waits for them."""
    if place.file.waiting is not None:
        return []
    left = {call for call in place.file.asks if place.will_ask(call)}
    found: list[DaemonEvent] = []
    for event in reversed(session.event_log.all_events):
        if not left:
            break
        if isinstance(event, _ASKS | _ANSWERS) and event.tool_call_id in left:
            left.remove(event.tool_call_id)
            if isinstance(event, _ASKS):
                found.append(event)
    return found[::-1]


def shown_as(events: Sequence[DaemonEvent]) -> str | None:
    """The ``response_id`` that the turn's last answer has in the chat, also when all of it
    was for the app (TD-5607): the report above it stays when the app takes that back."""
    for event in reversed(events):
        if isinstance(event, UserTurn) and event.steer is None:
            return None
        if not isinstance(event, AssistantDelta | AssistantReasoning):
            continue
        said = isinstance(event, AssistantDelta) or event.for_app
        if said and event.response_id is not None:
            return event.response_id
    return None


def turn_spend(spent: Mapping[str, Any], events: Sequence[DaemonEvent]) -> CallRecord:
    """What the turn had cost before the restart, as one call. The log has the sum of money
    after each call; the tokens are from the last step that was written down."""
    said = 0.0
    for event in reversed(events):
        if isinstance(event, UserTurn):
            break
        if isinstance(event, CostUpdate):
            said = event.turn_cost
            break
    cached = spent.get("cached")
    prompt, words = int(spent.get("prompt", 0)), int(spent.get("words", 0))
    return CallRecord(
        tier="",
        model="",
        prompt_tokens=prompt,
        cached_prompt_tokens=int(cached) if cached is not None else None,
        completion_tokens=words,
        uncached_prompt_tokens=max(0, prompt - int(cached or 0)),
        prompt_cost=0.0,
        cached_cost=0.0,
        completion_cost=0.0,
        cost=max(said, float(spent.get("cost", 0))),
    )


#: Output for an unanswered pre-restart approval that is no longer asked after restart.
APPROVAL_CUT_BY_RESTART = "Not run: TST Desk restarted while this call waited for approval."


async def close_unasked_approvals(session: Session) -> None:
    """Close any main-agent ``approval_request`` in the open turn with no waiter left.

    When a restart resumes a turn and a pre-restart approval (such as ``external_import``
    whose ``@import`` was removed while stopped) is not re-asked, its ``approval_request``
    would otherwise remain open in the event log and resurface on every reload.
    """
    open_ids: list[str] = []
    seen: set[str] = set()
    for event in session.event_log.all_events:
        if isinstance(event, TurnComplete):
            open_ids.clear()
            seen.clear()
        elif isinstance(event, ApprovalRequest) and event.worker_id is None:
            if event.tool_call_id not in seen:
                open_ids.append(event.tool_call_id)
                seen.add(event.tool_call_id)
        elif (
            isinstance(event, ApprovalAnswered | ToolResult)
            and getattr(event, "worker_id", None) is None
        ):
            if event.tool_call_id in seen:
                seen.remove(event.tool_call_id)
                open_ids.remove(event.tool_call_id)
    place = session.turn_place
    for tool_call_id in open_ids:
        if session.get_pending_approval(tool_call_id) is not None:
            continue
        await _close(session, tool_call_id, APPROVAL_CUT_BY_RESTART, "approval_stopped")
        if place is not None:
            await place.card_closed(tool_call_id)


async def close_cut_calls(session: Session) -> None:
    """The turn ends before the calls that a restart cut were taken up: each gets its
    answer, or the next request would be refused."""
    open_calls = cut_calls(session.conversation)
    if open_calls:
        place = session.turn_place
        for call in open_calls:
            begun = place is None or place.began(call.id) is not None
            text, code = (CUT_BY_RESTART, CUT_CODE) if begun else (NOT_BEGUN, NOT_BEGUN_CODE)
            session.conversation.append(
                ChatMessage(role="tool", content=text, tool_call_id=call.id)
            )
            await _close(session, call.id, text, code)
        await session.conversation_changed()
    await close_unasked_approvals(session)


async def _close(session: Session, tool_call_id: str, text: str, code: str) -> None:
    await session.event_log.add(
        ToolResult(
            session_id=session.id,
            tool_call_id=tool_call_id,
            status="error",
            output=text,
            error_code=code,
            seq=1,
        )
    )
