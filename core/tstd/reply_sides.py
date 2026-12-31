"""What the engine knows of a reply when it sorts it, live and in an older log (TD-5607).

``quiet_reply.py`` holds the rule. Whether a reply may hold something for the app depends on
what was asked before it: :class:`ReplySides` follows the chat's events for that. A reply that
streams is sorted as it comes (:class:`SortedReply`); the log of an older version is sorted
when it is read (:func:`sort_log`), and its file stays as it is.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from .asks_note import NeededPrefix, asks_for_needed, without_needed
from .file_changes import WRITES
from .goal_end import asks_for_goal, says_nothing_new, without_goal_line
from .held_asks import HELD_CODE
from .progress_talk import split_progress
from .promise import says_next
from .protocol import (
    AssistantDelta,
    AssistantModel,
    AssistantReasoning,
    AssistantRetract,
    DaemonEvent,
    GoalCheck,
    HookRun,
    QuestionAnswered,
    StopCheck,
    TaskList,
    TodoLoop,
    ToolCall,
    ToolResult,
    TurnComplete,
    TurnWait,
    UserTurn,
)
from .provider import ChatMessage, content_as_text
from .quiet_reply import Asked, Pieces, QuietReply, answers_step, said, sort_reply
from .task_list import OPEN_STATUSES
from .todo_notes import NOTE_PREFIX
from .work_checks import GATE_CODE, changes_the_work

if TYPE_CHECKING:
    from .piece_join import PieceWriter
    from .session import Session, SessionEventLog

#: The ``todo_loop`` kinds that ask about the whole work at the job's end.
_LAST_CHECK = frozenset({"review_started", "compared"})
#: What of it is kept with the turn, for a log that was shortened meanwhile.
_PLACE = (
    *("goal", "noted", "spoken", "at_end", "here", "changed", "made", "news", "replied"),
    *("told", "wrote"),
)
#: Where in ``TurnFile.place`` that stands.
PLACE_KEY = "reply_sides"
#: The app's own words in an older version's notes, which a reply may hold again.
_OLD_NOTE = "Your reply before this note stands, and the user has it already."


#: How the question about a step ends, now and in older versions.
_ASKS_STEP = "first line of your next reply"


def _note(message: ChatMessage) -> str:
    """What the app wrote in *message*, a note of its own or one below a tool's result."""
    if message.role != "tool" and not message.check:
        return ""
    _, sign, note = content_as_text(message.content).partition(NOTE_PREFIX)
    return sign + note


def _someone_spoke(event: DaemonEvent) -> bool:
    """Whether the agent's next words answer somebody else than the app's last question: the
    person, the app when it holds a call for them or something woke the agent (TD-5602), a
    check of ``/goal`` that failed, or a stop hook."""
    if isinstance(event, UserTurn):
        return event.steer is not None
    if isinstance(event, TurnWait):
        return event.woken_by not in (None, "stop")
    if isinstance(event, QuestionAnswered):
        return event.outcome == "answered"
    if isinstance(event, ToolResult):
        # What the chat holds for the end (TD-5593) is news to them as well: the agent goes on
        # without it, on an answer it took for likely.
        return event.error_code in ("approval_denied", HELD_CODE) and event.worker_id is None
    if isinstance(event, StopCheck):
        return event.outcome == "retry"
    return isinstance(event, HookRun) and event.event == "stop" and event.result == "block"


def _answers(reply: str) -> bool:
    """Whether *reply* tells the person anything of what was made or found."""
    return bool(split_progress(without_goal_line(reply))[0].strip()) and not says_next(reply)


def has_been_asked(conversation: Iterable[ChatMessage]) -> bool:
    """Whether a note of the app's in *conversation* asked how the goal stands."""
    return any(asks_for_goal(_note(message)) for message in conversation)


class ReplySides:
    """What the app has asked in this chat, and what the running turn has done since."""

    def __init__(self, root: Path | None = None, *, goal: bool = False) -> None:
        self._root = root
        #: The app has asked for the goal line in this chat.
        self.goal = goal
        self._start()

    def _start(self) -> None:
        self.here = False  # it asked for the goal line in this turn
        self.at_end = False  # its last question was one of those, and the person wrote nothing
        self.noted = False  # it asked at the job's end, and nobody has spoken since
        self.spoken = False  # the same, and somebody has
        self.wrote = False  # the person wrote during the turn, and no reply came since
        self.report = 0  # how many letters the report has: the last reply without calls
        self.changed = False  # a file changed since it asked
        self.made = False  # a file changed in this turn
        self.news = False  # a file changed since the person last read something
        self._saying: str | None = None  # the reply that may turn out to be a report
        self._words: list[str] = []  # what the person has of it
        self._beside = ""  # what the person read beside the calls that run now
        self._changing: dict[str, str] = {}  # the calls that may be changing a file
        self._open = True  # the list has a step to tick off, or none is known yet
        self.replied = False  # the agent's last response made no call
        self.beside_tick = 0  # how long the report was that stood beside the last tick
        self.told = False  # the person has read an answer in this turn (:attr:`answered`)
        self._said_before = False  # visible text was already emitted before a restart
        self._visible_ids: set[str] = set()  # un-retracted response_ids with visible text

    def take(self, event: DaemonEvent) -> None:
        """The chat's next event."""
        self._read(event)
        if _someone_spoke(event):
            self._said()
            self.spoken, self.noted, self.news = self.spoken or self.noted, False, True
            if isinstance(event, UserTurn):  # what they ask may be how far the work is
                self.spoken = self.at_end = False
                self.wrote = True

    def _read(self, event: DaemonEvent) -> None:
        if isinstance(event, AssistantModel | AssistantDelta):
            self.replied = True
        if isinstance(event, AssistantDelta):
            if event.delta.strip():
                self._visible_ids.add(event.response_id or "")
            if event.response_id is not None and event.delta.strip():
                if event.response_id != self._saying:
                    self._saying, self._words = event.response_id, []
                self._words.append(event.delta)
        elif isinstance(event, ToolCall):
            if event.worker_id is not None:
                return
            self.replied = False
            if self._saying is not None:
                self._saying, self._beside = None, "".join(self._words)
            if changes_the_work(event.name, event.arguments, self._root):
                self.changed = self.news = True
                self._changing[event.tool_call_id] = event.name
        elif isinstance(event, ToolResult):
            name = self._changing.pop(event.tool_call_id, None)
            # A command may have written before it failed, unless it came back unrun.
            if name is not None and (
                event.status == "success" or (name not in WRITES and event.error_code != GATE_CODE)
            ):
                self.made = True
        elif isinstance(event, TaskList):
            self._ticked(event)
        elif isinstance(event, AssistantRetract):
            self._visible_ids.discard(event.response_id or "")
            if event.response_id == self._saying:
                self._saying = None
        elif isinstance(event, AssistantModel):
            if event.response_id != self._saying and not event.continues:
                self._said()
                self._beside, self.beside_tick = "", 0
        elif isinstance(event, UserTurn):
            self._said()
            if event.steer is None:
                self._start()
        elif isinstance(event, TurnComplete):
            self._said()
        elif isinstance(event, TodoLoop):
            self._said()
            if event.kind in _LAST_CHECK:
                # The tick of a job of one step asks beside its calls (TD-5594). No report
                # stands then, and the answer is it, unless one stood beside the tick.
                if not self.replied and self.beside_tick:
                    self.replied, self.report = True, self.beside_tick
                self.noted, self.changed = self.replied, False
                self.spoken, self.goal, self.here, self.at_end = False, True, True, True
            elif event.asks_goal:
                self.noted = False
                self.spoken, self.goal, self.here, self.at_end = False, True, True, True
            elif event.kind == "sent_back":
                # Non-review send-back asks for open steps, not a Goal: line (W3B-9).
                self.noted = self.spoken = False
                self.at_end = True
            else:
                return

    @property
    def answered(self) -> bool:
        """Whether the person has read a reply in this turn, or a report beside the last tick.
        Words beside other calls are none, nor is a reply that only says how far the work is or
        what comes next (W2B-8)."""
        return self.told or (self._saying is not None and _answers("".join(self._words)))

    @property
    def said_any(self) -> bool:
        """Whether any un-retracted visible text has reached the user in this turn."""
        return self._said_before or bool(self._visible_ids)

    def _said(self) -> None:
        self.told = self.answered
        if self._saying is not None:
            self._saying, self.report, self.news = None, self._length(), False
            self.wrote = False

    def _length(self) -> int:
        return sum(map(len, self._words))

    def _ticked(self, event: TaskList) -> None:
        """What stands beside the call that ticks off the last open step is often the report
        (``turn_report.py``): the person has read it."""
        still = any(item.status in OPEN_STATUSES for item in event.items)
        beside, self._beside = self._beside, ""
        if self._open and event.items and not still and beside and not says_next(beside):
            self.news = False
            # Words that only tell of the checks are no report.
            self.beside_tick = len(beside) if split_progress(beside, checks=True)[0] else 0
            self.told = self.told or self.beside_tick > 0
        self._open = still

    def asked(self, *, step: bool) -> Asked:
        """How the reply is sorted whose ``assistant_model`` came last. *step*: a question
        about a step is open."""
        return Asked(
            step=step,
            goal=self.goal,
            last_check=self.noted and self.report > 0,
            spoken=self.spoken and self.report > 0,
            at_end=self.at_end,
            earlier=self.goal and not self.here,
            changed=self.changed,
            made=self.made,
            news=self.news,
            stands=self.report,
            wrote=self.wrote,
        )

    def place(self) -> dict[str, bool | int]:
        """It as ``turn.json`` keeps it."""
        report = self.report if self._saying is None else self._length()
        flags = {name: getattr(self, name) for name in _PLACE}
        so_far = {
            "told": self.answered,
            "said_any": self.said_any,
            "report": report,
            "beside_tick": self.beside_tick,
        }
        return {**flags, **so_far}

    def put_back(self, place: object) -> None:
        """What the turn had kept at that point of the log, which may have lost the events
        that told of it."""
        if not isinstance(place, dict):
            return
        for name in _PLACE:
            setattr(self, name, getattr(self, name) or place.get(name) is True)
        self._said_before = self._said_before or place.get("said_any") is True
        for name in ("report", "beside_tick"):
            length = place.get(name)
            setattr(self, name, getattr(self, name) or (length if isinstance(length, int) else 0))


# ── A reply that streams ─────────────────────────────────────────────────


class SortedReply:
    """Logs one response of the model, each piece for whom it is."""

    def __init__(
        self,
        session: Session,
        author: AssistantModel,
        quiet: QuietReply,
        repeats: Callable[[str], bool],
        *,
        needed: bool = False,
    ) -> None:
        self._session = session
        self._author = author
        self._quiet = quiet
        self._repeats = repeats
        self._needed = NeededPrefix() if needed else None
        self._before = len(quiet.shown)
        self.corrects = False

    @property
    def shown(self) -> str:
        """What the person has of this response."""
        return self._quiet.shown[self._before :]

    def less_than(self, content: str) -> str | None:
        """What the person has of this response when that is less than *content*, else None."""
        shown = self.shown
        return None if shown.strip() == content.strip() else shown

    @property
    def quiet(self) -> QuietReply:
        return self._quiet

    async def feed(self, pieces: PieceWriter, text: str) -> None:
        if self._needed is not None:
            thought, text = self._needed.feed(text)
            if thought:
                await self._tell(pieces, [("think", thought)])
            if not text:
                return
        await self._tell(pieces, self._quiet.feed(text))

    async def close(self, pieces: PieceWriter, *, calls: bool, cut: bool) -> None:
        """The response ended, or broke off: nothing of it stays behind."""
        if self._needed is not None:
            thought, rest = self._needed.close()
            if thought:
                await self._tell(pieces, [("think", thought)])
            if rest:
                await self._tell(pieces, self._quiet.feed(rest))
        repeat = self._quiet.asked.last_check and self._repeats(self._quiet.whole)
        await self._tell(pieces, self._quiet.close(calls=calls, cut=cut, repeat=repeat))

    async def _tell(self, pieces: PieceWriter, sorted_pieces: Pieces) -> None:
        for kind, text in sorted_pieces:
            if kind == "new":
                self.corrects = True
                await pieces.close()
                await self._session.event_log.add(
                    self._author.model_copy(update={"corrects": True, "ts": None})
                )
                continue
            ids: dict[str, Any] = {
                "session_id": self._session.id,
                "response_id": self._author.response_id,
                "delta": text,
                "seq": 1,
            }
            await pieces.write(
                AssistantDelta(**ids) if kind == "say" else AssistantReasoning(**ids, for_app=True)
            )


def sides_of(session: Session) -> ReplySides:
    """What *session* has been asked, from its log and what the running turn had kept."""
    if session.reply_sides is None:
        root = Path(session.workspace_path) if session.workspace_path else None
        sides = ReplySides(root, goal=has_been_asked(session.conversation))
        stood = session.turn_place if session.turn_place and session.turn_place.resumed else None
        for event in session.event_log.all_events:
            if stood is not None and event.seq > int(stood.file.step.get("seq", 0)):
                sides.put_back(stood.file.place.get(PLACE_KEY))
                stood = None
            sides.take(event)
        if stood is not None:
            sides.put_back(stood.file.place.get(PLACE_KEY))

        async def told(event: DaemonEvent, log: SessionEventLog) -> None:
            sides.take(event)

        session.event_log.subscribe(told, first=True)
        session.reply_sides = sides
    return session.reply_sides


def sorting_of(
    session: Session, author: AssistantModel, messages: Sequence[ChatMessage]
) -> SortedReply:
    """How the response that *author* begins is sorted; *messages* are what the model reads."""
    steps, todo = session.goal_steps, session.todo_loop
    step = steps is not None and steps.waits_for_answer()
    asked = sides_of(session).asked(step=step)
    if todo is not None and todo.line_asked:
        asked = replace(asked, goal=True, earlier=False)
    before = session.cut_reply
    if not author.continues:
        quiet = QuietReply(asked)
    elif before is not None:
        quiet = before.going_on()
    else:
        cut = next((m for m in reversed(messages) if m.role == "assistant"), None)
        quiet = continued(asked, content_as_text(cut.content) if cut is not None else "")

    def repeats(text: str) -> bool:
        return todo is not None and todo.says_again(messages, text)

    needed = not author.continues and todo is not None and todo.awaits_needed
    return SortedReply(session, author, quiet, repeats, needed=needed)


def continued(asked: Asked, before: str) -> QuietReply:
    """The sorting that goes on from *before*, a reply cut at the output cap, when the one
    that sorted it is gone (a restart)."""
    quiet = QuietReply(asked)
    quiet.feed(before)
    quiet.close(cut=True)
    return quiet.going_on()


# ── A log or a conversation of an older version ──────────────────────────

_ENDS_REPLY = (
    *(ToolCall, GoalCheck, TodoLoop, TurnComplete, UserTurn, AssistantModel, AssistantRetract),
    *(StopCheck, HookRun),
)


def sort_log(
    events: Sequence[DaemonEvent], root: Path | None = None, *, goal: bool = False
) -> list[DaemonEvent]:
    """*events* with the replies of an older version sorted as they would be today.

    Each event keeps its number: of a reply's first two pieces one has all of its text for
    the person, the other what was for the app, and the rest are empty. A reply in one piece
    keeps only what is for the person. *goal*: the conversation
    says that the app had asked for the goal line before the log begins.
    """
    out = list(events)
    old = [
        at
        for at, event in enumerate(events)
        if isinstance(event, AssistantModel) and not event.clean
    ]
    if not old:
        return out
    clean = {e.response_id for e in events if isinstance(e, AssistantModel) and e.clean}
    authors = {
        event.response_id: at for at in old if isinstance(event := events[at], AssistantModel)
    }
    answered, calling, cut = _told_later(events)
    begins = events[0].seq if events else 1
    sides = ReplySides(
        root,
        goal=goal or (begins > 1 and any(isinstance(e, TodoLoop) and e.asks_goal for e in events)),
    )
    before: list[str] = []  # prior reports in this turn, as the agent wrote them
    mine: list[int] = []  # the events of the reply that is being read
    response: str | None = None

    def end() -> None:
        nonlocal response
        if response is None:
            return
        whole = "".join(e.delta for at in mine if isinstance(e := events[at], AssistantDelta))
        asked = sides.asked(step=response in answered)
        pieces = sort_reply(
            whole,
            asked,
            calls=response in calling,
            cut=response in cut,
            repeat=asked.last_check
            and any(says_nothing_new(whole, prior, _OLD_NOTE) for prior in before),
        )
        _put(out, mine, pieces, authors.get(response))
        for at in mine:
            sides.take(out[at])
        if response not in calling and said(pieces).strip():
            before.append(whole)
        mine.clear()
        response = None

    for at, event in enumerate(events):
        if (
            isinstance(event, AssistantDelta)
            and event.response_id in authors
            and event.response_id not in clean
        ):
            if event.response_id != response:
                end()
                response = event.response_id
            mine.append(at)
            continue
        if isinstance(event, _ENDS_REPLY) and getattr(event, "worker_id", None) is None:
            end()
        sides.take(event)
        if isinstance(event, UserTurn) and event.steer is None:
            before.clear()
    end()
    return out


def _told_later(events: Sequence[DaemonEvent]) -> tuple[set[str], set[str], set[str]]:
    """The responses that answered a question about a step, those with calls, and those that
    the output limit cut: the engine knew it, the log says it a little later."""
    answered: set[str] = set()
    calling: set[str] = set()
    cut: set[str] = set()
    last: str | None = None
    for event in events:
        if isinstance(event, AssistantDelta):
            last = event.response_id or last
        elif isinstance(event, AssistantModel):
            if event.continues and last is not None:
                cut.add(last)
            last = event.response_id  # it may only make calls
        elif last is None:
            continue
        elif isinstance(event, GoalCheck):
            if event.scope != "goal" and event.answer != "unanswered":
                answered.add(last)
        elif isinstance(event, ToolCall) and event.worker_id is None:
            calling.add(last)
        elif isinstance(event, AssistantRetract) and "output_cap" in event.reason:
            cut.add(event.response_id)
    return answered, calling, cut


def _put(out: list[DaemonEvent], mine: Sequence[int], pieces: Pieces, author: int | None) -> None:
    """Write *pieces* over the events *mine* of one reply, in *out*."""
    say = said(pieces)
    think = "".join(text for kind, text in pieces if kind == "think")
    if author is not None:
        corrects = any(kind == "new" for kind, _ in pieces)
        out[author] = out[author].model_copy(update={"clean": True, "corrects": corrects})
    if not think.strip():
        return
    texts: list[tuple[Literal["say", "think"], str]] = [("think", think)]
    if say.strip():
        texts.insert(1 if len(mine) > 1 and pieces[0][0] == "think" else 0, ("say", say))
    for n, at in enumerate(mine):
        kind, text = texts[n] if n < len(texts) else (texts[-1][0], "")
        if kind == "say":
            out[at] = out[at].model_copy(update={"delta": text})
            continue
        event = out[at]
        assert isinstance(event, AssistantDelta)
        out[at] = AssistantReasoning(
            session_id=event.session_id,
            delta=text,
            response_id=event.response_id,
            for_app=True,
            seq=event.seq,
            ts=event.ts,
        )


def show_again(conversation: Sequence[ChatMessage]) -> None:
    """Say of an older version's saved replies what of them the chat shows.

    They hold less than the log does, so only what the app had asked for by name goes: the
    goal line, and what answers the question about a step.
    """
    goal = step = wrote = needed = False
    for message in conversation:
        if message.role == "assistant":
            text = content_as_text(message.content)
            if message.shown is None and (goal or step or needed) and text:
                body = without_needed(text) if needed else text
                asked = Asked(step=step, goal=goal, wrote=wrote)
                pieces = sort_reply(body, asked, calls=bool(message.tool_calls))
                shown = said(pieces) if body else ""
                message.shown = None if shown.strip() == text.strip() else shown
            step = step and not answers_step(text)
            wrote = wrote and (not text or bool(message.tool_calls))
            needed = needed and bool(message.tool_calls)
        elif note := _note(message):
            goal = goal or asks_for_goal(note)
            step = step or _ASKS_STEP in note.lower()
            needed = needed or asks_for_needed(note)
        elif message.role == "user":
            wrote = message.steer
            step = step and wrote
            if not message.steer:
                needed = False
