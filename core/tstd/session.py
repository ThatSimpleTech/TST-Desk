"""Session model, event log, and registry.

The session owns the agent loop. The socket is only a viewer.
The daemon owns sessions; the window is only a viewer (prime directive §2.5).
"""

from __future__ import annotations

import asyncio
import bisect
import contextlib
import math
import time
import uuid
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from contextlib import AbstractAsyncContextManager
from copy import deepcopy
from dataclasses import dataclass, field, replace
from functools import partial
from itertools import chain, pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Literal, Protocol, TypeVar, cast

from .abortable import TurnAborted, call_until_abort
from .approval_record import (
    TST_DESK,
    ApprovalDecision,
    ApprovalResult,
    Approver,
    decision_for,
)
from .ask_ahead import ASKS_AT_ONCE, not_now
from .asked_about import asked_about, file_changed
from .autonomy.charter import Charter
from .autonomy.classifier import DecisionClass
from .autonomy.containers import Containers
from .autonomy.judgment import JudgmentBackend
from .autonomy.kept import run_over
from .boundary_config import BoundaryConfig
from .compaction import ContextMeter, window_user_turns
from .event_memory import share_repeated
from .held_asks import HELD, HELD_CODE, IMPORT_HELD, REFUSED, CallKey, HeldAsks, call_key
from .hooks import HookRunner
from .in_time import in_time
from .local_time import SentAt, sent_now
from .logging import KeyStreams, get_logger, redact_structure
from .message_ids import AcceptedMessages
from .plan_review import PendingPlan, carry_for, restore_older_work
from .plan_review import resolve_all as resolve_plans
from .policy import (
    ApprovalOutcome,
    PolicyConfig,
    propose_allow_tool,
    propose_always_allow,
    rule_summary,
    stricter_rule,
)
from .protocol import (
    ApprovalAnswered,
    ApprovalWorker,
    AssistantDelta,
    AssistantReasoning,
    AssistantRetract,
    ChatPermissions,
    ConversationReset,
    DaemonEvent,
    HeldAsk,
    LiftedRule,
    LineCommentAnchor,
    PlanReviewed,
    QuestionAnswered,
    RunPermissions,
    ShellJobInfo,
    ShellOutput,
    TaskListItem,
    ToolCall,
    ToolResult,
    TurnAttachment,
    TurnComplete,
    WorkerJobInfo,
    WorkerResult,
    WorkGoal,
)
from .protocol import ApprovalRequest as ApprovalRequestEvent
from .protocol import SessionState as SessionStateEvent
from .protocol import ShellJobs as ShellJobsEvent
from .protocol import WorkerJobs as WorkerJobsEvent
from .provider import ChatMessage, content_as_text
from .questions import PendingQuestion, resolve_all
from .reasoning_echo import ReasoningEcho
from .reply_limit import ReplyLimits
from .scratch import scratch_dir
from .server_wait import Outage, ServerWait, no_server
from .shell_jobs import ShellJobs
from .size_recovery import SizeLimits
from .strands import Strand, here, one_works, strand
from .task_list import follow_branch
from .turn_fold import FoldState
from .turn_retry import ends_in_failure_line, last_turn, last_turn_failed
from .turn_seal import (
    CUT_BY_CRASH,
    SHUTDOWN_REASON,
    TASK_CANCELLED,
    crashed_turn,
    repair_cut_conversation,
)
from .valid_text import valid_structure
from .worker_jobs import WorkerJobs, stopper
from .workspace_trust import TrustStore, WorkspaceConfigView
from .worktree import SessionWorktree

if TYPE_CHECKING:
    from .closed_space import ClosedSpace
    from .compaction_model import CompactionSummarizer
    from .config import ModelConfig, SandboxDefaults
    from .context.memory_loader import MemoryLoad
    from .context.tokens import TokenCounter
    from .cost import CostTracker, PriorSpend
    from .drain_hold import DrainHold
    from .fallback import TurnBackups
    from .goal_steps import TurnGoalSteps
    from .quiet_reply import QuietReply
    from .reply_sides import ReplySides
    from .router import TierName, TierRouter
    from .scheduler.line import JobTurn
    from .scheduler.proposals import ParkedSchedule
    from .steering_proposals import ParkedSteering
    from .todo_loop import TurnTodoLoop
    from .tools.registry import Tool
    from .turn_place import Keep, TurnFile, TurnPlace
    from .turn_wait import AgentWait
    from .undo_calls import ChatUndo

log = get_logger("tstd.session")

#: So long a cancelled chat's loop has to end by itself: to write down what its open call came
#: to. The agent reads that when the turn goes on after a restart (TD-5602).
LAST_WORDS_SECONDS = 1.0

#: What the person says to a card of the agent's own.
_Said = TypeVar("_Said", QuestionAnswered, PlanReviewed, ApprovalRequestEvent)


@dataclass(frozen=True)
class QueuedUserMessage:
    """A user turn waiting for the loop (TD-4705).

    ``display`` feeds the event log, memory loader, and assembler;
    ``provider`` is what the OpenAI-compatible client sends (plain text
    or multimodal parts when images are attached).
    """

    display: str
    provider: str | list[dict[str, Any]]
    # TD-5155: the id the message is stored under until its turn starts.
    # The loop logs it as the user_turn's turn_id, so a restart can tell a
    # message whose turn began from one that was still waiting.
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    # Images the queue file could not keep (TD-5155); 0 for a live send.
    images_dropped: int = 0
    # TD-5112: the running turn this message was sent to steer. The loop
    # hands it to that turn, and only that turn, at its next tool-batch
    # boundary. A turn that ends first leaves it a turn of its own.
    steer_into: str | None = None
    # TD-5118: ``tst run`` rules for the turn this message starts. A
    # restart keeps only the deny rules (TD-5161): a message it holds is
    # sent again by a person in the window, who can answer what it asks,
    # but never under a wider gate than the run's.
    run_permissions: RunPermissions | None = None
    # TD-5132: the diff comments this message carries. The loop logs them
    # on the user_turn, so the window can tell when a write resolves one.
    line_comments: list[LineCommentAnchor] | None = None
    # CHAT-02: the text as typed and the files it carried, when it carried
    # any. ``display`` folds text files in; the window shows these instead.
    typed: str | None = None
    attachments: list[TurnAttachment] | None = None
    # JOURNEY1-10: an unattended run's continue prompt, not the person's
    # message. Kept in the queue file, so it stays one after a restart.
    autonomy_step: bool = False
    # TD-5534: when it was sent and where; the model reads it as a line after
    # the message. None for text no person sent.
    sent: SentAt | None = None
    # TD-5530: the failed last turn again. Its message is in the
    # conversation already, so the loop adds none.
    retry: bool = False
    # With ``retry``: the turn did not fail. It waited for its model server
    # when TST Desk stopped, and goes on waiting (server_wait.py).
    resumed: bool = False
    # ``tst run``: somebody waits for the command, so the turn does not wait
    # for a model server that is down. It ends with the server's error.
    wait_for_server: bool = True
    # TD-5602: no person sent it. The app starts the turn, because a background
    # command ended (turn_wait.py). Never in the queue file: a restart tells the
    # agent of the command itself.
    from_app: bool = False
    # A restart brought it back, and it waits for the person's Send (TD-5155).
    held: bool = False
    # TD-5603: it came while TST Desk was about to restart. Nobody has to send it again:
    # what a restart finds of it in the queue begins by itself.
    came_in_hold: bool = False

    @classmethod
    def plain(cls, text: str) -> QueuedUserMessage:
        return cls(display=text, provider=text)

    @property
    def prompt_text(self) -> str:
        """The text an engine that is sent ``display`` gets instead (TD-5155).

        ``display`` names images a restart did not keep as attached; the
        held message's ``provider`` text says they were dropped.
        """
        if self.images_dropped and isinstance(self.provider, str):
            return self.provider
        return self.display


@dataclass
class ConsultTally:
    """``consult`` calls made in the running turn (TD-5119).

    One object, shared with a delegate child, so the child's consults
    count against the turn that spawned it. The loop zeroes it when a
    turn starts.
    """

    used: int = 0


def unattended_denial_message(reason: str) -> str:
    """What the model reads for a call a deny-and-continue run would have asked about."""
    return (
        f"Refused: this call needs approval ({reason}), and this run answers every "
        "approval with no (tst run --on-ask deny-and-continue). Nothing ran. Carry on "
        "without it, or finish and say what needs approving."
    )


class SessionError(Exception):
    """Session-related error."""


@dataclass
class PendingApproval:
    """A parked approval and the metadata needed to act on it (TD-802/803).

    Carries the call's tool, arguments, and decision class so the daemon can
    generate the "always allow" rule without re-deriving them (TD-803).
    ``tool`` is ``None`` for external-import approvals (TD-505), which are
    class-C and can never be always-allowed.
    """

    future: asyncio.Future[tuple[bool, str | None]]
    tool: Tool | None
    arguments: dict[str, Any]
    decision_class: DecisionClass
    #: A delegate or workflow child is asking (TD-5281). Always allow saves
    #: a rule for the whole workspace, so it is never offered from, nor
    #: saved for, a child's call.
    from_worker: bool = False
    #: The card shows something else than the one of this call from before a restart: the
    #: file has changed since, or it is another page (TD-5593).
    shows_anew: bool = False
    #: How it was decided and by whom, set by whoever resolves it (TD-5421).
    decided: tuple[ApprovalResult, Approver] | None = None
    #: Which of the things the turn does at the same time asks (strands.py).
    strand: Strand | None = field(default_factory=here)


#: The chat's id, the call's, who decided it and how (None: nobody), and whether its
#: time ran out (TD-5599).
ApprovalOver = Callable[[str, str, tuple[ApprovalResult, Approver] | None, bool], None]


def _same_messages(a: list[ChatMessage], b: list[ChatMessage]) -> bool:
    """Whether *b* holds the very messages of *a*, in order (TD-5128)."""
    return len(a) == len(b) and all(x is y for x, y in zip(a, b, strict=True))


# How long a command prints nothing before what its output holds goes out
# (TD-5569). The pieces of one line come at most 12 ms apart from one program
# and 175 ms from many (each a new Python, on one crowded processor), so a key
# that is still being written is not cut; and a person does not yet wonder.
_QUIET_SECONDS = 0.5


def _ends(event: DaemonEvent, stream: object) -> bool:
    """Whether *event* ends *stream* (a key in tuple form, its kind first)."""
    if isinstance(event, TurnComplete):
        return True
    if not isinstance(stream, tuple):
        return False
    if stream[0] == "shell":
        return isinstance(event, ToolResult) and event.tool_call_id == stream[1]
    # The reply's own tool call ends the text before it; one a worker made,
    # relayed onto this log, comes between its chunks.
    return isinstance(event, ToolCall) and event.worker_id is None


#: The streams of one reply: its thinking, what it holds for the app (TD-5607), its answer.
_REPLY_STREAMS: tuple[tuple[str, str | None], ...] = (
    ("assistant_reasoning", None),
    ("assistant_reasoning", "app"),
    ("assistant_delta", None),
)


def _same_reply(stream: object, other: object) -> bool:
    """Whether both are text of one reply: its thinking and its answer."""
    return (
        isinstance(stream, tuple)
        and isinstance(other, tuple)
        and "shell" not in (stream[0], other[0])
        and stream[1] == other[1]
    )


def _stream_text(event: DaemonEvent) -> str:
    """A streamed chunk's text."""
    if isinstance(event, ShellOutput):
        return event.chunk
    assert isinstance(event, AssistantDelta | AssistantReasoning)
    return event.delta


def _with_text(event: DaemonEvent, text: str) -> DaemonEvent:
    """A copy of a streamed chunk with *text* in place of its own."""
    field = "chunk" if isinstance(event, ShellOutput) else "delta"
    return event.model_copy(update={field: text})


def _redact_event(event: DaemonEvent) -> DaemonEvent:
    """Scrub secret-shaped text before an event is stored or broadcast (TD-1405).

    The event log is the single pipeline feeding client replay, the
    WebSocket broadcast, and the audit writer — redacting at insertion
    covers all three at once.  The model's conversation is built from
    dispatch results, not logged events, so execution is unaffected, and
    the caller's own event object is left untouched (a copy is stored).

    The scrub is whole-event (TD-4802): every string field of every event
    type passes through ``redact_structure``.  The per-type field list this
    replaced let ``ApprovalRequest.summary``, ``DecisionLogged.what/why``,
    and the assistant deltas through raw — each added after TD-1405 by
    authors who reasonably assumed the chokepoint was categorical.
    Shape-constrained fields (Literals, enums, generated ids) never match
    the patterns; a field that does match is carrying a secret and must be
    scrubbed wherever it sits.

    The union's contract is path-not-bytes (``ScreenFrame``, ``Artifact``):
    no event carries bulk payload text such as a data URL, where a regex
    hit would corrupt the payload.  A future event that carries one needs
    a targeted exemption here, not a bypass of the scrub.
    """
    dumped = event.model_dump()
    scrubbed = redact_structure(valid_structure(dumped))
    if scrubbed == dumped:
        return event
    # The mask is only on the screen: the model reads the value (TD-5581).
    for shown in ("output", "content"):
        if scrubbed.get("masked", ...) is None and scrubbed.get(shown) != dumped.get(shown):
            scrubbed["masked"] = True
    return type(event).model_validate(scrubbed)


def _card_shown(card: ApprovalRequestEvent) -> dict[str, Any]:
    """What an approval card shows of a call, after the log's own redaction (TD-5593, W5A-4)."""
    scrubbed = cast(ApprovalRequestEvent, _redact_event(card))
    shown = scrubbed.model_dump(
        include={
            "tool_name",
            "summary",
            "arguments",
            "diff",
            "reason",
            "decision_class",
            "proposed_always_allow",
            "proposed_allow_tool",
            "always_allow_label",
            "sandbox",
            "worker",
            "worker_id",
            "parent_call_id",
        }
    )
    shown["diff"] = shown["diff"] or None
    label = shown["always_allow_label"]
    shown["always_allow_label"] = label.strip() or None if isinstance(label, str) else None
    return shown


# ── Event log ──────────────────────────────────────────────────────────


class EventSubscriber(Protocol):
    """Protocol for event subscribers."""

    async def __call__(self, event: DaemonEvent, log: SessionEventLog) -> None: ...


class SessionEventLog:
    """Monotonic event log with a seq per session.

    Every event is stamped with the next seq number on insertion.
    Seq numbers never rewind. The durable window may drop a prefix
    (``drop_before``) so memory matches the on-disk cap; ``last_seq``
    stays the highest seq ever assigned.

    Subscribers are notified of every new event after it is appended.
    A subscriber is a callable that receives the event and the log.
    """

    def __init__(self) -> None:
        self._events: list[DaemonEvent] = []
        # ``_events`` is in seq order, so a tail is a bisect (TD-5193).
        # ``add`` stamps each event above every stored one; anything that
        # ever breaks the order turns this off and reads go back to a sort.
        self._ordered = True
        self._seq = 0
        self._lock = asyncio.Lock()
        self._new_event = asyncio.Event()
        # The numbers of the events a window is told only once they are saved
        # (TD-5574). What comes after one waits with it: a window reads the
        # log in order.
        self._unsaved: set[int] = set()
        self._first: list[EventSubscriber] = []
        self._subscribers: list[EventSubscriber] = []
        # A key split across a stream's chunks (TD-5451): each chunk is read
        # after what came before it in its stream.
        self._key_streams = KeyStreams()
        # Each stream's last chunk: what its held text goes out as.
        self._stream_events: dict[tuple[str, str | None, str | None], DaemonEvent] = {}
        # Gives the pieces of an answer that wait to be joined (piece_join.py).
        # They came before the next event, whatever that is.
        self.waiting: Callable[[], DaemonEvent | None] | None = None
        # What a restart does again and the log has from before it (TD-5587).
        self._again: list[tuple[str, DaemonEvent]] = []
        # A command's streams that hold text: when each has been quiet long
        # enough for it to go out, and the sends of that text (TD-5569).
        self._quiet: dict[tuple[str, str | None, str | None], asyncio.TimerHandle] = {}
        self._quiet_sends: set[asyncio.Task[None]] = set()

    def subscribe(self, callback: EventSubscriber, *, first: bool = False) -> None:
        """Register a callback to be notified of new events, *first* before the others.

        A list of its own for those: put at the front of the others while they are
        being told of an event, it would have one of them told twice.
        """
        (self._first if first else self._subscribers).append(callback)

    def unsubscribe(self, callback: EventSubscriber) -> None:
        """Remove a previously registered callback."""
        for told in (self._first, self._subscribers):
            with contextlib.suppress(ValueError):
                told.remove(callback)

    async def add(self, event: DaemonEvent) -> DaemonEvent:
        """Append an event, stamping it with the next monotonic seq.

        Args:
            event: The event to append. Its seq field is overwritten.

        Returns:
            The event with its seq set, for convenience.
        """
        if self._again and (known := self._logged_before(event)) is not None:
            return known
        # Before the first await, so a stream's chunks are read in the order
        # they are added.
        waiting = self.waiting() if self.waiting is not None else None
        ahead = self._scrubbed(waiting) if waiting is not None else []
        events = self._scrubbed(event)
        # A stream's held text and the event go in together, under one hold
        # of the lock: no other add() comes between them.
        if ahead or events:
            await self._append([*ahead, *events])
        if isinstance(event, ShellOutput):
            self._wait_for_quiet(event)
        # All of it held back: it goes out with a later chunk.
        return events[-1] if events else _redact_event(_with_text(event, ""))

    def expect_again(self, events: Iterable[DaemonEvent]) -> None:
        """The step a restart cut is done again (TD-5587): what it logged before, *events*,
        comes again, and each is logged once."""
        self._again = [(_without_place(event), event) for event in events]

    def _logged_before(self, event: DaemonEvent) -> DaemonEvent | None:
        """The event that a cut step logged already, when it is the same as *event*."""
        text = _without_place(_redact_event(event))
        for index, (known, logged) in enumerate(self._again):
            if known == text:
                del self._again[index]
                return logged
        return None

    def _scrubbed(self, event: DaemonEvent) -> list[DaemonEvent]:
        """What goes into the log for *event*: what its stream lets go, and itself."""
        flushed, scrubbed = self._scrub_stream(event)
        events = [_redact_event(held) for held in flushed]
        if scrubbed is not None:
            events.append(_redact_event(scrubbed))
        return events

    def _wait_for_quiet(self, last: ShellOutput) -> None:
        """A command that printed *last* may wait now, and what its stream holds
        may be all it says: "open http://localhost:3000" showed without its end
        until more came (TD-5569). It goes out once nothing came for a while."""
        stream = ("shell", last.tool_call_id, last.stream)
        if (waiting := self._quiet.pop(stream, None)) is not None:
            waiting.cancel()
        if stream not in self._key_streams.holding() or self._stream_events.get(stream) is not last:
            return
        loop = asyncio.get_running_loop()
        due = loop.time() + _QUIET_SECONDS

        async def send() -> None:
            if self._stream_events.get(stream) is last:
                text = self._key_streams.flush_quiet(stream)
                if text:
                    await self._append([_redact_event(_with_text(last, text))])

        def quiet() -> None:
            self._quiet.pop(stream, None)
            if loop.time() - due > _QUIET_SECONDS / 2:
                # The loop itself was held up: what came meanwhile is not read yet.
                self._wait_for_quiet(last)
                return
            task = loop.create_task(send(), name="quiet-output")
            self._quiet_sends.add(task)
            task.add_done_callback(self._quiet_sends.discard)

        self._quiet[stream] = loop.call_at(due, quiet)

    async def end_reply(self, response_id: str | None = None) -> None:
        """A model's reply is all there (TD-5568): what its thinking and its text
        still hold goes out, as one more chunk each. Without this the last
        letters of an answer that may be the start of a key ("...it asks")
        came only with the turn's end. A note the app writes whole is a reply
        without an id."""
        events: list[DaemonEvent] = []
        for kind, side in _REPLY_STREAMS:
            stream = (kind, response_id, side)
            text = self._key_streams.flush(stream)
            self._key_streams.end(stream)
            last = self._stream_events.pop(stream, None)
            if text and last is not None:
                events.append(_redact_event(_with_text(last, text)))
        if events:
            await self._append(events)

    async def _append(self, events: list[DaemonEvent]) -> None:
        async with self._lock:
            for event in events:
                self._stamp(event)
            seqs = [event.seq for event in events]
        # Notify subscribers outside the lock so they can read the log
        try:
            for event in events:
                for sub in chain(self._first, self._subscribers):
                    try:
                        await sub(event, self)
                    except Exception:
                        log.exception("event subscriber failed")
                self.saved(event)
        finally:
            # Also when nothing saves this log, or the write was given up.
            if not self._unsaved.isdisjoint(seqs):
                self._unsaved.difference_update(seqs)
                self._wake()

    def saved(self, event: DaemonEvent) -> None:
        """*event* is on disk, so the windows may be told (TD-5574)."""
        if event.seq in self._unsaved:
            self._unsaved.discard(event.seq)
            self._wake()

    @property
    def shown_seq(self) -> int:
        """The last number a window may be told: that event and all before it are saved.

        A kill between the two lost a message that the person had seen in the chat
        (TD-5574). And with a piece of an answer shown and not saved, the engine counts on
        from before it after the restart: the window kept the piece, and took the first
        lines of what came next for ones it had (TD-5587).
        """
        return min(self._unsaved) - 1 if self._unsaved else self._seq

    def _wake(self) -> None:
        self._new_event.set()
        self._new_event = asyncio.Event()

    def _stamp(self, event: DaemonEvent) -> None:
        """Give *event* the next seq and store it (the lock held)."""
        self._seq += 1
        if self._ordered and self._holds(event):
            # Already stored: the new seq moves it where it sits.
            self._ordered = False
        # Pydantic v2 allows attribute assignment on non-frozen models
        event.seq = self._seq
        # TD-5457: when it happened. A replayed or re-sequenced event keeps
        # the time it was first logged.
        if event.ts is None:
            event.ts = time.time()
        share_repeated(event)
        self._events.append(event)
        if self._subscribers:
            self._unsaved.add(event.seq)
        self._wake()

    def _scrub_stream(self, event: DaemonEvent) -> tuple[list[DaemonEvent], DaemonEvent | None]:
        """A streamed chunk, scrubbed after the rest of its stream (TD-5451).

        A key whose BEGIN line came in one chunk and its body in the next
        showed the body: alone, a chunk is just text. Chat text and thinking
        are a stream per model response; a command's output, per stdout and
        stderr. Once a key's BEGIN line has come, a stream holds what follows
        until the key's END line, the stream's end or 16 KB (KeyStreams). Of
        any other text it holds an end that may be the start of a key, a word
        at most, mostly until the next chunk (TD-5568), or until a command has
        printed nothing for a while (``_wait_for_quiet``). What it holds when
        the stream ends goes out, as one more chunk of it (``end_reply``), or
        just before the event that ends it (the turn's end; a command's result
        for its output; the reply's own tool call for its text; its answer for
        its thinking). A response that is withdrawn loses what it holds.

        Returns the held chunks to add first, and *event* as it is added:
        None when all of a chunk is held back.
        """
        streams = self._key_streams
        stream: tuple[str, str | None, str | None] | None = None
        if isinstance(event, AssistantDelta | AssistantReasoning):
            for_app = isinstance(event, AssistantReasoning) and event.for_app
            stream = (event.type, event.response_id, "app" if for_app else None)
        elif isinstance(event, ShellOutput):
            stream = ("shell", event.tool_call_id, event.stream)
        elif isinstance(event, AssistantRetract):
            for kind, side in _REPLY_STREAMS:
                streams.end((kind, event.response_id, side))
                self._stream_events.pop((kind, event.response_id, side), None)
        # A stream lets its held text go just before an event that ends it
        # (the turn's end; a command's result for its output; a tool call for
        # the reply's text before it), read as the end of its text. Another
        # event (stderr between stdout's chunks, a parallel tool's) comes
        # between its chunks: it goes on holding, to be read with what comes
        # next. So does a private key in a reply's thinking when the answer
        # begins; the last word of the thinking goes out before the answer.
        flushed: list[DaemonEvent] = []
        for other in streams.holding():
            if other != stream and (
                _ends(event, other) or (_same_reply(stream, other) and not streams.in_key(other))
            ):
                text = streams.flush(other)
                last = self._stream_events[cast("tuple[str, str | None, str | None]", other)]
                if text:
                    flushed.append(_with_text(last, text))
        if stream is not None:
            self._stream_events[stream] = event
            text = _stream_text(event)
            scrubbed = streams.scrub(stream, text)
            if text and not scrubbed:
                return flushed, None
            if scrubbed != text:
                event = _with_text(event, scrubbed)
        elif isinstance(event, ToolResult):
            for name in ("stdout", "stderr"):
                streams.end(("shell", event.tool_call_id, name))
                self._stream_events.pop(("shell", event.tool_call_id, name), None)
        elif isinstance(event, TurnComplete):
            # Every stream ends with the turn: a command sent to the
            # background writes to its job, not here.
            streams.end_where(lambda _stream: True)
            self._stream_events.clear()
        return flushed, event

    def events_from(self, seq: int) -> list[DaemonEvent]:
        """Return all events with seq >= `seq`, in seq order.

        Every attached window asks for the newest few events on each new
        one, so this is a bisect and a slice of the tail, not a scan and a
        sort of the whole window (TD-5193). The tail is checked as it is
        returned; a log found out of order falls back to the sort.
        """
        if seq < 1:
            seq = 1
        events = self._events
        if self._ordered:
            start = bisect.bisect_left(events, seq, key=_seq_of)
            tail = events[start:]
            if all(a.seq <= b.seq for a, b in pairwise(tail)):
                return tail
            self._ordered = False
        return sorted((e for e in events if e.seq >= seq), key=_seq_of)

    def _holds(self, event: DaemonEvent) -> bool:
        """Whether this very object is stored. A bisect: the log is in order."""
        events = self._events
        i = bisect.bisect_left(events, event.seq, key=_seq_of)
        while i < len(events) and events[i].seq == event.seq:
            if events[i] is event:
                return True
            i += 1
        return False

    async def wait_for_new_event(self, seen_seq: int) -> int:
        """Wait until a window may be told an event beyond `seen_seq`.

        Returns the last such number (``shown_seq``).
        """
        while self.shown_seq <= seen_seq:
            await self._new_event.wait()
        return self.shown_seq

    @property
    def last_seq(self) -> int:
        return self._seq

    @property
    def earliest_seq(self) -> int:
        """Smallest seq still in the window; the next one's when the log is empty."""
        return self._events[0].seq if self._events else self._seq + 1

    @property
    def all_events(self) -> list[DaemonEvent]:
        return list(self._events)

    async def drop_before(self, earliest_seq: int) -> None:
        """Drop events older than the on-disk window. Does not rewind last_seq."""
        async with self._lock:
            self._events = [event for event in self._events if event.seq >= earliest_seq]
            self._ordered = _in_seq_order(self._events)

    def replace(self, events: list[DaemonEvent]) -> None:
        """Install a persisted log. Does not notify subscribers or re-seq.

        Used on revive. Re-adding would mint new seqs and rewrite disk.
        """
        ordered = sorted(events, key=_seq_of)
        for event in ordered:
            share_repeated(event)
        self._events = ordered
        self._ordered = True
        self._seq = max(event.seq for event in ordered) if ordered else 0

    def begins_later(self) -> None:
        """This empty log had events once (TD-5574): what comes now is not its first, so a
        window that opens the chat is told so and sent what the conversation has.

        How many it had is not known. A window that kept the chat open throws away every
        number up to the last it saw, and the search passes over what it has read; so
        the count goes on from the clock's milliseconds, which are past both (TD-5605).
        """
        if not self._events and self._seq == 0:
            self._seq = int(time.time() * 1000)


def _without_place(event: DaemonEvent) -> str:
    """What *event* says, without its number and its time."""
    return f"{event.type} {event.model_dump_json(exclude={'seq', 'ts'})}"


def _seq_of(event: DaemonEvent) -> int:
    return event.seq


def _in_seq_order(events: list[DaemonEvent]) -> bool:
    return all(a.seq <= b.seq for a, b in pairwise(events))


# ── Session ────────────────────────────────────────────────────────────


class Session:
    """A session owns the agent loop and its event log.

    State machine:
        idle → running → awaiting_approval → running → complete / failed / cancelled
        running → paused (cap fault) → running (resume)
    """

    # Valid state transitions: current_state → {allowed_next_states}
    VALID_TRANSITIONS: ClassVar[dict[str, set[str]]] = {
        "idle": {"running"},
        "running": {"awaiting_approval", "paused", "complete", "failed", "cancelled"},
        # A loop can also crash while it waits for a person.
        "awaiting_approval": {"running", "failed", "cancelled"},
        "paused": {"running", "failed", "cancelled"},
        "complete": set(),
        "failed": set(),
        "cancelled": set(),
        # `interrupted` is a tombstone only when nothing durable survived.
        # A session with a persisted log and conversation is revived as
        # idle and started again — not marked interrupted and left dead.
        "interrupted": set(),
    }

    def __init__(self, workspace_path: str) -> None:
        self.id = str(uuid.uuid4())
        self.workspace_path = workspace_path
        # Session persist dir (TD-1710): screenshots land here, not in the workspace.
        self.persist_dir: Path | None = None
        # TD-5471: signed-in sites the person let the model act on in this
        # chat, and each open card that asks about one, by tool call id.
        self.browser_sites: set[str] = set()
        self.browser_site_cards: dict[str, str] = {}
        self._state = "idle"
        self.event_log = SessionEventLog()
        self._cancel_event = asyncio.Event()
        # Stop the in-flight turn without ending the session (TD-5003).
        self._stop_turn_event = asyncio.Event()
        # Whether the loop is at a turn now, and whether the Stop that is set
        # came before it took up a message on its way (TD-5574).
        self._at_turn = False
        self._stop_next_turn = False
        # The Stop that is set takes the first version as it is (TD-5601).
        self.good_enough = False
        # A turn has just ended and the message behind it is not taken up yet.
        self._between_turns = False
        self._user_message_queue: asyncio.Queue[QueuedUserMessage] = asyncio.Queue()
        # TD-5155: what the daemon accepted and no turn has logged yet
        # (``_waiting``, in queue order), and what a restart brought back
        # for the person to send or remove (``held_messages``). Both reach
        # disk through ``_queue_hook`` before a send returns.
        self._waiting: list[QueuedUserMessage] = []
        self.held_messages: list[QueuedUserMessage] = []
        # TD-5587: those of ``_waiting`` that a restart brought back, by id, until the loop
        # takes them. Nobody's window shows them otherwise.
        self._follows: set[str] = set()
        self._queue_hook: Callable[[list[QueuedUserMessage]], Awaitable[None]] | None = None
        # TD-5593: what waits for the person at the end of the turn, and their answer.
        self.asks = HeldAsks(self)
        # TD-5587: where the running turn stands, kept in ``turn.json`` through
        # ``_turn_hook`` so that a restart goes on with it.
        self.turn_place: TurnPlace | None = None
        self._turn_hook: Keep | None = None
        # Why this chat's loop was cancelled, once it was.
        self.cancel_reason: str | None = None
        self._queue_lock = asyncio.Lock()
        # TD-5508: the ids of the messages accepted, so a copy the window
        # sends after a reconnect is not a second turn.
        self.accepted = AcceptedMessages()
        # TD-5112: the running turn a new message can steer. The native
        # loop opens it when a turn starts; ``turn_complete`` closes it.
        self._steer_turn: str | None = None
        # The loop's conversation lives here so a fork can truncate it
        # (TD-1708).  The loop aliases this list; it must not rebind.
        self.conversation: list[ChatMessage] = []
        # TD-5109: how the loop last measured the prompt, so a compaction
        # asked for between turns counts tokens as the next request will.
        self.context_meter: ContextMeter | None = None
        # TD-5456: what a host's "too big" refusals taught this session
        # (an image cap and a smaller window per model), applied before
        # every later request.
        self.size_limits = SizeLimits()
        # TD-5461: a raised output cap that came back with an answer, per
        # model; later calls to that model start there.
        self.reply_limits = ReplyLimits()
        # TD-5476: models whose host asked for their thinking back; their
        # tool-call steps carry it from then on.
        self.reasoning_echo = ReasoningEcho()

        # TD-5460: how far the running turn has folded its older steps.
        # The loop starts a fresh one with each turn.
        self.turn_fold = FoldState()
        # TD-5122: the model's task list (``task_list`` tool). Carried into
        # every compaction summary; rebuilt from the log on revive.
        self.task_list: list[TaskListItem] = []
        # TD-5459: the running turn's todo loop, so each request can pin
        # the list with its review round. None between turns.
        self.todo_loop: TurnTodoLoop | None = None
        # TD-5607: what a reply of the model may hold for the app, once it was
        # asked, and how the reply was sorted that the output cap cut last.
        self.reply_sides: ReplySides | None = None
        self.cut_reply: QuietReply | None = None
        # TD-5466: the running turn's goal steps, so each request can pin
        # an open step question. None between turns.
        self.goal_steps: TurnGoalSteps | None = None
        # TD-5466: the goal the model wrote with its list. Calls that change
        # the work wait for it; each changing step is compared with it.
        self.work_goal: WorkGoal | None = None
        # TD-5597: what the person said once and holds for the whole chat, in their words,
        # and what of it they took back. Every request ends with it (kept_rules.py).
        self.rules: list[str] = []
        self.lifted_rules: list[LiftedRule] = []
        # By rule, the piece of it that the agent sent; not kept on disk.
        self.rule_pieces: dict[str, str] = {}
        # TD-5161: the running turn's backup endpoints, so a tier_state the
        # daemon builds mid-turn (set_plan, set_tier) names the same model
        # as the loop's own report.
        self.turn_backups: TurnBackups | None = None
        # TD-5161: a restore or a worktree close is rewriting the folder;
        # the daemon refuses a new message until it ends (the reason), and
        # the loop starts no turn meanwhile.
        self.folder_busy: str | None = None
        # TD-5137: background shell jobs. The session owns them, so ending
        # it (``cancel``) kills them; each change logs ``shell_jobs``.
        self.shell_jobs = ShellJobs(self._log_shell_jobs)
        # TD-5602: the ``wait_for`` that the turn is in, and the seconds that such waits
        # took and the clock cap has not been given back yet (turn_wait.py).
        self.agent_wait: AgentWait | None = None
        self.waited_secs = 0.0
        # When the model was last asked (Unix seconds): its call knows nothing of later.
        self.model_asked_at = math.inf
        # TD-5585: the points of the project at this chat's messages and calls.
        # None without a data folder to keep them in, as in a bare loop: then its changes are
        # counted by its calls (TD-5594).
        self.undo: ChatUndo | None = None
        # TD-5299: background ``delegate`` workers, which belong to the turn
        # that started them. Cancel and Stop end them; each change logs
        # ``worker_jobs``. ``steer_arrived`` wakes a turn waiting on them.
        self.workers = WorkerJobs(self._log_workers, self._log_worker_result)
        self.steer_arrived = asyncio.Event()
        # The turn's wait for its model server (server_wait.py), those of the
        # helpers it waits for, and what ends one of them early.
        self.helper_waits: set[ServerWait] = set()
        # Asked with a server's host and model before the turn waits for it, helpers
        # included. None: it waits for any. Back to None when the turn ends.
        self.waits_for: Callable[[str, str], bool] | None = None
        # A due job's place in the line of jobs, while its run lasts.
        self.job_turn: JobTurn | None = None
        # The servers this turn found down, by host: one alert for each.
        self.outages: dict[str, Outage] = {}
        self.server_wait = ServerWait(self)
        self._try_now: set[asyncio.Event] = set()
        # TD-5124: the goal ``/goal`` set, checked when the model ends a
        # turn until a check passes; rebuilt from the log on revive. And
        # how many checks have judged it, for ``/goal`` on its own.
        self.goal: str | None = None
        self.goal_checks = 0
        # TD-5123: the plan the person approved to end plan mode. Carried
        # into every compaction summary; rebuilt from the log on revive.
        self.pinned_plan: str = ""
        # True from the approval until a turn the plan belonged to ends with
        # the goal met (goal_end.py): until then it is work to carry out.
        self.plan_open = False
        # Jobs ended without a clear "Goal: met": what their replies said was missing, ""
        # when none did. None once a note named it and the goal is met. Rebuilt from the log.
        self.left_unclear: str | None = None
        # The work from before a message that the agent was last asked about (the mark in
        # that event): it is not asked about the same twice. Rebuilt from the log.
        self.asked_about: str | None = None
        # user_index -> sibling snapshots of conversation
        self._branches: dict[int, list[list[ChatMessage]]] = {}
        self._branch_cursor: dict[int, int] = {}
        # A manual compaction is waiting on the worker (TD-5128).
        self._compacting = False
        self._resume_event = asyncio.Event()
        # Whether the app made that pause because the work did not get on.
        self._stuck = False
        # Workspace boundary (TD-706), resolved by the daemon on open.
        self.boundary_config = BoundaryConfig()
        # Shell calls the gate let run unasked because they run under
        # bubblewrap (TD-5138). The shell tool refuses one it no longer can.
        self.bwrap_promised: set[str] = set()
        # Tier router (TD-1006 / TD-4603), attached by the daemon on
        # open so ``set_tier`` and ``set_plan`` reach the live loop.
        # Plan mode lives on the router. ``None`` on a restored
        # tombstone — its loop is gone for good. Revive does not
        # restore override or plan (neither is persisted).
        self.router: TierRouter | None = None
        # Cost tracker (TD-1201), attached by the loop at startup so the
        # daemon can answer cache-state queries. Same tombstone rule.
        self.cost_tracker: CostTracker | None = None
        # Approval policy (TD-801), resolved by the daemon on open.
        self.policy = PolicyConfig()
        # TD-5118: the ``tst run`` rules of the turn in flight. The loop
        # sets them as it takes the turn's message, and ``turn_complete``
        # clears them, so they never outlive the one turn they came with.
        self.run_permissions: RunPermissions | None = None
        # Workspace config trust (TD-5113). The daemon attaches its store
        # before the first config load; None (library use) gates nothing.
        # ``config_view`` is the read the boundary was last loaded from.
        self.trust_store: TrustStore | None = None
        # TD-5295: the user-level sandbox settings; None off the daemon.
        self.sandbox_defaults: SandboxDefaults | None = None
        # TD-5592: the websites on the person's list for the closed-off space, and the space.
        # A helper that works in its chat's folder works in its chat's space.
        self.space_websites: tuple[str, ...] = ()
        self.space_of: Session | None = None
        self._space: ClosedSpace | None = None
        self._space_changing: asyncio.Task[None] | None = None
        self.config_view: WorkspaceConfigView | None = None
        # TD-5139: the language-server problems this session's model was
        # last told, per (server, file), so a write reports only new ones.
        self.lsp_reported: dict[tuple[str, str], list[dict[str, Any]]] = {}
        # Hooks (TD-5134): user hooks the loop binds, workspace hooks read
        # from ``config_view`` while it applies, and each hook's last run.
        self.hooks = HookRunner(self)
        # Pending approvals (TD-802), owned by the session — NOT by any
        # websocket — so a client disconnect leaves them parked and
        # resumable (prime directive §2.5).  Each record carries the call
        # metadata (TD-803) so "always allow" can generate its rule.
        self._pending_approvals: dict[str, PendingApproval] = {}
        # TD-5421: where each decided approval is recorded (the audit writer
        # sets it when it attaches); None records nothing.
        self.approval_recorder: Callable[[ApprovalDecision], None] | None = None
        #: TD-5599: told of every approval that waits no longer, however it ended.
        self.approval_over: ApprovalOver | None = None
        # TD-5423: a worker's calls whose card was still open when its run
        # was stopped. The relay answers each such call ``approval_stopped``
        # (and takes it out), so Activity can tell a card nobody answered
        # from one approved before the run was stopped mid-call.
        self._cut_worker_cards: set[str] = set()
        self._used_call_ids: set[str] | None = None
        # TD-5529: the project files this turn started without, for its end.
        self.not_loaded: str | None = None
        # TD-5121: ask_user questions parked the same way, by tool call id.
        # Skip-all never answers one; only answer_question, Stop or cancel.
        self.pending_questions: dict[str, PendingQuestion] = {}
        # TD-5123: exit_plan_mode plans waiting for review, the same way.
        self.pending_plans: dict[str, PendingPlan] = {}
        # Files the session has touched via successful path-bearing tool
        # calls (TD-503), as workspace-relative posix strings.  The loop
        # passes this set to the assembler so path-scoped steering rules
        # activate only once a matching file is in play.
        self.touched_paths: set[str] = set()
        self._workspace_root: Path | None = None  # resolved lazily by record_touched
        # Set by the loop (TD-1715): rebinds what it built from the old root
        # (dispatcher, assembler, import approvals) after a live move.
        self.on_workspace_moved: Callable[[], None] | None = None
        # Set by the loop (TD-5113): re-applies a reloaded boundary and
        # policy (path guard, classifier wall, policy gate, import
        # approvals) without touching root-bound pieces, so it is safe
        # while a turn runs.
        self.on_config_reloaded: Callable[[], None] | None = None
        # Turns owed to the user (TD-1715): raised when a message is queued,
        # lowered when the loop reports that turn finished. `session_state`
        # cannot answer "is a turn in flight" — "running" means the loop is
        # alive and spans the session's whole life (TD-1714) — so the count
        # is tracked here, off the one event that proves a turn ended.
        self._open_turns = 0
        # TD-5603: what holds the turns between two steps before a restart, and whether
        # this chat waits for it now.
        self.hold: DrainHold | None = None
        self.held_between_steps = False
        # TD-5603: an unattended run between two of its turns (``at_work``).
        self._run_goes_on = False
        # The engine ends, and all work with it (``put_away``).
        self._takes_no_more = False
        # Set by the daemon: that run waits for the person after all, which
        # no event says.
        self.on_rest: Callable[[], None] | None = None
        # After-write reviews running now (TD-5151). A review starts after
        # ``turn_complete``, when no turn is open, so Stop counts these too.
        self._open_reviews = 0
        self._open_side_work = 0
        #: Told when one of these two begins: no event of the chat says so.
        self.on_side_work: Callable[[], None] | None = None
        #: What the turn does at the same time, its helpers' calls included.
        self.strands: set[Strand] = set()
        self.event_log.subscribe(self._observe_turn_end)  # type: ignore[arg-type]
        # Set by the daemon when a persist backend is attached. The loop
        # calls conversation_changed after it mutates ``conversation``.
        self._conversation_hook: Callable[[], Awaitable[None]] | None = None
        # Last brain-turn memory selection (TD-2604). None until a brain
        # turn has run the loader.
        self.last_memory: MemoryLoad | None = None
        # TD-4502: skill names loaded this session via load_skill or slash.
        self.loaded_skills: list[str] = []
        # TD-5128: writes compaction summaries on the worker tier. Set by
        # the agent loop, which owns the worker client; None until it runs.
        self.compaction_summarizer: CompactionSummarizer | None = None
        # TD-5127: deferred MCP tools loaded this session (tool_search, or
        # called by name), in load order. Offered on every later call.
        self.loaded_mcp_tools: list[str] = []
        # JOURNEY1-10: saves the router's model-call count with the chat.
        self.router_count_hook: Callable[[int], Awaitable[None]] | None = None
        # JOURNEY1-10: the team's "Brain opens every message" switch, live.
        self.brain_every_message: Callable[[], bool] | None = None
        # JOURNEY1-14: what this chat spent before its loop started, read
        # from the audit store. Set by the daemon's runtime wiring.
        self.prior_spend_loader: Callable[[], Awaitable[PriorSpend]] | None = None
        # Fast mode status line for the toggle (TD-5176), e.g. "Switching to fast".
        self.fast_note: str = ""
        # Builtins this step's tier defers behind tool_search (TD-5173).
        self.deferred_builtin_tools: list[str] = []
        # TD-5140: steering edits the agent proposed, by proposal id, until
        # the user decides on the card. In memory only; nothing accepts one
        # but a user message (not skip-all, not an autonomy run).
        self.steering_proposals: dict[str, ParkedSteering] = {}
        # TD-5263: scheduled jobs the agent proposed, until the person saves
        # or dismisses each on its card. In memory only, like the above.
        self.schedule_proposals: dict[str, ParkedSchedule] = {}
        # TD-4602: 0 = user-visible parent; 1 = transient worker child.
        # Children are not registered, persisted, or revived.
        self.delegate_depth: int = 0
        # TD-5604: what kind of helper a child is when delegate_depth >= 1:
        # "changes" (writes/runs commands; goal, list, review rounds),
        # "reads" (read-only research; one comparison, no list),
        # or "check" (workflow reviewer; follows its chat).
        self.helper_kind: Literal["changes", "reads", "check"] = "changes"
        self.parent_id: str | None = None
        # TD-5423: a delegate child's run (its worker_id and the call that
        # started it), so a tool that records model spend on the child
        # (consult, web_fetch's question pass) names the run. None otherwise.
        self.worker_tag: Any = None
        # Bound by agent_loop so ``delegate`` can spawn a worker child.
        self.delegate_runtime: Any = None
        # TD-5119: the tier making the model call whose tools are being
        # run, set by the loop (a delegate child is always the worker), and
        # the turn's ``consult`` calls. ``consult`` reads both.
        self.acting_tier: TierName | None = None
        self.consult_tally = ConsultTally()
        # TD-5130: whether the model that reads this batch's tool results
        # takes images, and how many image parts one prompt keeps
        # (computer_use.max_prompt_images). Set by the loop from the tier
        # it just called, before the batch runs; a delegate child gets the
        # worker tier's. ``fs_read`` reads both. False until set.
        self.tool_vision = False
        self.tool_max_images = -1
        # TD-5591: whether the running turn offers ``browser_check``, so that
        # the notes on how to check a page name it. Set by the loop.
        self.page_checks = False
        # Catalog preset this loop is using (TD-1721). Name on the
        # session record; ``config`` is a snapshot of that catalog
        # entry, not a fork written back to Settings.
        self.preset: str = ""
        self.config: ModelConfig | None = None
        # TD-5235: an entry asked for while a turn was running. The daemon
        # binds it when that turn completes. Not kept across a restart.
        self.pending_preset: str | None = None
        # TD-2603: machine-wide opt-in. The daemon stamps this on open
        # and when the Settings toggle flips.
        self.load_global_memory = False
        # TD-5126: the git worktree this session works in, or None for the
        # folder it was opened on. ``workspace_path`` is then the worktree's
        # copy of that folder; ``project_path`` is still the folder.
        self.worktree: SessionWorktree | None = None
        # Set while ``worktree.setup`` runs; a turn waits for it.
        self.worktree_ready: asyncio.Event | None = None
        # TD-5187: set once the worktree's files are checked out. The
        # ``session_start`` hooks wait for it; a turn waits for the above.
        self.worktree_files: asyncio.Event | None = None
        # Where worktrees go (``worktree.folder``), stamped by the daemon so
        # a delegate child can have one too. None: no worktrees here.
        self.worktree_folder: Path | None = None
        # TD-3903: this session has used a desktop_ / browser_ tool.
        # Live flag; revive also scans the event log (same signal as Screen).
        self.used_cu = False
        # TD-3407: computer-use episode is open this turn. The overlay
        # callback is the sidecar ring; None on a tombstone or mock-only.
        self.cu_session_active = False
        # (active, session id): the sidecar holds the ring while any
        # session's episode is open (TD-5226).
        self._overlay_session: Callable[[bool, str], Awaitable[None]] | None = None
        self._cu_ring = False
        # TD-4101: unattended runs iterate without a user message.
        # Interactive sessions leave this false and wait on the queue.
        self.autonomy = False
        # TD-5506: a helper an unattended run started. It has no loop of its
        # own, so ``autonomy`` stays false; read ``contained`` for where its
        # commands run.
        self.parent_contained = False
        # TD-5602: the containers of those commands; a helper has the run's.
        self.containers = Containers()
        # TD-5137: True while a scheduled job's turn runs in this session
        # (scheduler ``run_turn_on_daemon``). Nobody watches that turn, so
        # it cannot start background shell jobs. Cleared when the run
        # returns, so a person who carries on in the window is not refused.
        self.scheduled_run = False
        # TD-5579: the channel a scheduled job reports to, until its turn has
        # ended: that report says the ending, so the channel gets no alert too.
        self.reports_to: str | None = None
        # TD-5534: the zone of the person's last message. A job they ask for
        # without naming a zone is in this one.
        self.person_zone: str | None = None
        # TD-5263: set for the run of a job the agent proposed. Skip-all
        # does not apply to this session; its asks park for the person.
        self.ignores_skip_all = False
        # TD-5586: whether this chat asks before it acts, as the person chose
        # it. The daemon keeps it in the chat's row and says what it means.
        self.permissions: ChatPermissions = "ask"
        self.charter: Charter | None = None
        # TD-5587: when the run would have begun if it had worked ever since, its model calls
        # and its helpers' up to the last stop of TST Desk, and who keeps it for a restart
        # (``autonomy/kept.py``).
        self.autonomy_started = 0.0
        self.autonomy_calls = (0, 0)
        self.run_hook: Callable[[dict[str, Any] | None], Awaitable[None]] | None = None
        self._run_to_advance = False
        self.autonomy_turns = 0
        # TD-5604: review rounds started so far across the whole unattended run.
        self.autonomy_review_rounds = 0
        self.autonomy_class_b = False
        # TD-5521: the review round that ended the turn changed no file, and
        # its check failed or never ran; or the turn ended because the agent
        # stopped twice with steps open. Both are mailed.
        self.quiet_round_open = False
        self.autonomy_stop_reason: str | None = None
        self.autonomy_notify: Callable[[str], Awaitable[None]] | None = None
        # TD-4303: what an unattended run was refused, for its end (TD-5593).
        self.autonomy_refusals: list[str] = []
        # TD-4103: attached by the loop on an unattended run. Interactive
        # sessions leave this None so a turn complete never polls DoD.
        self.dod_poller: Callable[[], Awaitable[Any]] | None = None
        # Image bytes for the next Grok ACP prompt (name, bytes, media_type).
        self.pending_images: list[tuple[str, bytes, str]] = []
        self.grok_acp: Any = None
        self.grok_session_id: str | None = None
        # Loop this session started with. New sessions take config.engine.kind;
        # a running session keeps this even if Settings later flips.
        self.engine: Literal["native", "grok"] = "native"
        self.last_dod_poll: Any = None
        # TD-4203: circuit-breaker counters. Interactive sessions never
        # trip; the loop only records when autonomy is on.
        self.red_dod_streak: int = 0
        self.no_dod_progress_streak: int = 0
        self.last_dod_green_count: int | None = None
        self.file_write_counts: dict[str, int] = {}
        self.last_tool_fingerprint: tuple[tuple[str, str], ...] | None = None
        self.tool_loop_streak: int = 0
        self._breaker_seen_turn: int | None = None
        # TD-710 (dev): semantic no-progress streak, plus the session's
        # judgment backend — None unless a judgments feature is enabled,
        # which leaves the semantic breaker inert.
        self.semantic_no_progress_streak: int = 0
        self.judgment_backend: JudgmentBackend | None = None
        # The configured confidence threshold, set when the backend is
        # wired so the breaker uses the user's value, not the default.
        self.judgment_threshold: float = 0.6
        # TD-4201 / TD-4202: validator drift check, last good checkpoint,
        # and consecutive-drift streak. Interactive sessions never set these.
        self.autonomy_check_every = 5
        self.autonomy_last_check_sha: str | None = None
        self.autonomy_last_good_sha: str | None = None
        self.autonomy_drift_streak: int = 0
        self.autonomy_ledger_seen = 0
        # TD-5579: when the last check looked at the files, the token counter
        # and budget its text is held to, and what the next step is told.
        self.autonomy_checked_at: float = 0.0
        self.autonomy_check_limit: tuple[TokenCounter, int] | None = None
        self.autonomy_note = ""
        # TD-5593: what a check thought of the work. The agent reads it with its next step,
        # and nobody else does.
        self.autonomy_private = ""
        self.last_drift_check: Any = None
        self.validator_call: Callable[[str], Awaitable[str]] | None = None

    def note_refusal(self, refusal: str) -> None:
        """Keep what an autonomous run was refused for its end, equal ones once (TD-5593).
        The run goes on."""
        if refusal not in self.autonomy_refusals:
            self.autonomy_refusals.append(refusal)

    def tell_agent(self, note: str) -> None:
        """Say *note* to an unattended run's agent with its next step, and to nobody else."""
        self.autonomy_private = " ".join(filter(None, (self.autonomy_private, note)))

    async def open_cu_session(self, tool_name: str, *, ring: bool = True) -> None:
        """Open the computer-use episode on the first CU tool of a turn.

        ``ring=False`` tags the episode for the window only: the copy of
        tst-cu-mcp that acts paints the real-display ring itself (Grok's own
        child does, TD-5226), so the daemon's sidecar must not light a second
        one on a display it is not acting on.
        """
        from .local_worker import is_cu_tool
        from .protocol import CuSession

        if self.cu_session_active or not is_cu_tool(tool_name):
            return
        self.cu_session_active = True
        await self.event_log.add(CuSession(session_id=self.id, active=True, seq=1))
        self._cu_ring = ring and self._overlay_session is not None
        if self._cu_ring and self._overlay_session is not None:
            await self._overlay_session(True, self.id)

    async def close_cu_session(self) -> None:
        """Close the computer-use episode. Idempotent."""
        from .protocol import CuSession

        if not self.cu_session_active:
            return
        self.cu_session_active = False
        await self.event_log.add(CuSession(session_id=self.id, active=False, seq=1))
        if self._cu_ring and self._overlay_session is not None:
            self._cu_ring = False
            await self._overlay_session(False, self.id)

    async def _observe_turn_end(self, event: DaemonEvent, _log: SessionEventLog) -> None:
        """Lower the open-turn count when the loop reports a turn complete."""
        from .protocol import TurnComplete

        if isinstance(event, TurnComplete):
            self._open_turns = max(0, self._open_turns - 1)
            self._at_turn = False
            self._between_turns = self._open_turns > 0
            self._run_goes_on = self.autonomy and self.charter is not None
            self._steer_turn = None
            self.run_permissions = None
            self.server_wait.over()
            self.helper_waits.clear()
            self.outages.clear()
            self.waits_for = None

    @property
    def turn_in_flight(self) -> bool:
        """True while the loop owes the user a turn (TD-1715).

        Terminal sessions always read False: their loop is gone, so an
        unanswered message can never become a turn and must not wedge the
        session against Delete forever.
        """
        if not self.VALID_TRANSITIONS.get(self._state, set()):
            return False
        return self._open_turns > 0

    @property
    def at_work(self) -> bool:
        """A turn is in flight, or an unattended run is between two of its turns (TD-5603).

        After each turn the run checks its goal, which can be a whole test
        suite, and begins the next turn by itself. Nobody may take it for idle
        meanwhile: a window that quits or updates once nothing works would end
        it there. A run that a person stopped waits like any chat. And a chat
        that waits for a background command to end is at work, too: the command
        would end with TST Desk (TD-5602). A server that nobody waits for is not.
        """
        if not self.VALID_TRANSITIONS.get(self._state, set()):
            return False
        return self._open_turns > 0 or self._run_goes_on or self.shell_jobs.chat_waits

    @property
    def in_a_step(self) -> bool:
        """The chat is :attr:`at_work`, and a restart now would cut something off (TD-5603).

        Not when its turn only waits: for the person, for its model server, for a time, or
        between two steps for the restart itself. Each of these goes on afterwards. A helper
        does not, nor does a command that the chat or its turn waits for (TD-5602).
        """
        if not self.at_work:
            return False
        if self.workers.at_work or self.works_beside_question or self.shell_jobs.chat_waits:
            return True
        for_a_time = self.agent_wait is not None and self.agent_wait.job is None
        waits = self.held_between_steps or self.server_wait.waiting or for_a_time
        return not waits and self._state not in ("paused", "awaiting_approval")

    @property
    def is_stopping(self) -> bool:
        """The turn was stopped, or its end is not in the log yet."""
        return self._at_turn or self.stop_turn_requested

    @property
    def stays_between_steps(self) -> bool:
        """The turn must not begin its next step: TST Desk is about to restart, and goes on
        with the turn from here (TD-5603). Never for a turn that a restart would not take up."""
        if self.hold is None or self.turn_place is None or not self.hold.between_steps:
            return False
        return self.turn_place.stands and not (self.cancel_requested or self.stop_turn_requested)

    async def wait_between_steps(self) -> float:
        """Until the turn may go on. What the person writes for it, a Stop and the quit end the
        wait too. Returns the seconds it took."""
        assert self.hold is not None
        began = time.monotonic()
        ends = [
            asyncio.ensure_future(end)
            for end in (
                self.hold.steps_go_on(),
                self.steer_arrived.wait(),
                self.wait_for_turn_abort(),
            )
        ]
        self.held_between_steps = True
        try:
            await asyncio.wait(ends, return_when=asyncio.FIRST_COMPLETED)
        finally:
            self.held_between_steps = False
            for end in ends:
                end.cancel()
            await asyncio.gather(*ends, return_exceptions=True)
        return time.monotonic() - began

    @property
    def project_path(self) -> str:
        """The folder the user opened; the worktree's is ``workspace_path`` (TD-5126)."""
        return self.worktree.project if self.worktree is not None else self.workspace_path

    @property
    def space(self) -> ClosedSpace:
        """The closed-off space for its commands (TD-5592), made when first asked for: only
        Linux has what it needs."""
        if self.space_of is not None:
            return self.space_of.space
        if self._space is None:
            from .closed_space import ClosedSpace

            self._space = ClosedSpace(self)
        return self._space

    async def way_to(self, port: int) -> int | None:
        """The port of this computer that leads to a server at *port* in the chat's space, None
        when there is none (TD-5592)."""
        if self.space_of is not None:
            return await self.space_of.way_to(port)
        return await self._space.way_to(port) if self._space is not None else None

    async def rest_space(self) -> None:
        """The turn is over: a space with nothing alive in it closes until the next one."""
        if self._space is not None:
            await self._space.turn_ended()

    def space_settings_changed(self) -> None:
        """What a space may do changed: one with the old walls or websites doesn't stay."""
        if self._space is not None and self._space.open:
            self._space_changing = asyncio.create_task(self._space.settings_changed())

    async def close_space(self) -> None:
        """End the space, if it has one of its own, with everything that runs in it."""
        if self._space is not None:
            await self._space.close()

    @property
    def scratch_id(self) -> str:
        """Whose scratch folder this is: a delegate worker uses its chat's (TD-5479)."""
        return self.parent_id or self.id

    @property
    def scratch_path(self) -> Path:
        """This chat's folder for throwaway files, in the root it works in (TD-5479)."""
        return scratch_dir(self.workspace_path, self.scratch_id)

    @property
    def contained(self) -> bool:
        """Its commands run in the unattended container, never on this computer.

        True for an unattended run and for every helper under it (TD-5506).
        Anything that starts a process, hands one an environment or judges a
        shell path asks this; ``autonomy`` is only whether the session has
        the unattended loop, its caps and its breakers.
        """
        return self.autonomy or self.parent_contained

    def reassign_workspace(self, workspace_path: str) -> None:
        """Point the session at another workspace (TD-1715 move to project).

        The event log, id, and conversation stay exactly as they are — only
        the working context moves. Touched paths are dropped because they
        are relative to the workspace that no longer applies; keeping them
        would activate path-scoped steering rules against the wrong tree.
        """
        self.workspace_path = workspace_path
        self._workspace_root = None
        self.touched_paths.clear()

    def record_touched(self, paths: Iterable[str]) -> None:
        """Mark tool-call paths as touched (TD-503).

        Relative paths are kept as-is (the tools interpret them against
        the workspace root); absolute paths are relativized against it.
        Paths outside the workspace are dropped — the boundary guard has
        already refused them, and they can never match a scoped rule.
        """
        for raw in paths:
            p = Path(raw)
            if p.is_absolute():
                if self._workspace_root is None:
                    self._workspace_root = Path(self.workspace_path).resolve()
                try:
                    p = p.resolve().relative_to(self._workspace_root)
                except (ValueError, RuntimeError):  # RuntimeError: a link to itself
                    continue
            self.touched_paths.add(p.as_posix())

    async def conversation_changed(self) -> None:
        """Snapshot the model conversation after the loop mutates it."""
        if self._conversation_hook is not None:
            await self._conversation_hook()

    @classmethod
    def restore(
        cls,
        session_id: str,
        workspace_path: str,
        state: str = "interrupted",
    ) -> Session:
        """Re-insert a session after a daemon restart (TD-1002).

        ``state`` is whatever the caller decided is honest: ``interrupted``
        when no transcript survived, ``idle`` when a persist snapshot is
        about to be loaded and the loop will start again.
        """
        session = cls(workspace_path)
        session.id = session_id
        session._state = state
        return session

    @property
    def state(self) -> str:
        return self._state

    async def set_state(self, new_state: str, reason: str | None = None) -> None:
        """Transition to a new state and log the transition event.

        Raises:
            SessionError: If the transition is invalid.
        """
        allowed = self.VALID_TRANSITIONS.get(self._state, set())
        if new_state not in allowed:
            raise SessionError(
                f"Cannot transition from {self._state!r} to {new_state!r}. "
                f"Allowed: {sorted(allowed) or 'none'}"
            )
        self._state = new_state
        # Create event with seq=1 (overridden by the log)
        event = SessionStateEvent(
            session_id=self.id,
            state=cast(Any, new_state),
            seq=1,
            reason=reason,
            engine=self.engine,
            stuck=self._stuck_pause,
        )
        await self.event_log.add(event)

    async def cancel(self, reason: str = "cancelled by user") -> None:
        """Request cancellation of this session.

        *reason* lands on the ``cancelled`` state event. Daemon shutdown
        passes its own so the log does not blame the user (TD-5018).
        """
        self.cancel_reason = self.cancel_reason or reason
        self._cancel_event.set()
        # Nothing will answer the queued turns now.
        self._open_turns = 0
        # Wake any parked approvals so their dispatchers unwind.
        for pending in self._pending_approvals.values():
            pending.future.cancel()
        resolve_all(self, "cancelled")
        resolve_plans(self, "cancelled")
        if self.turn_place is not None and self.cancel_reason != SHUTDOWN_REASON:
            await self.turn_place.over()
        if self._state in ("running", "awaiting_approval", "paused"):
            await self.set_state("cancelled", reason=reason)
        await self.close_cu_session()
        # The session ended, so its background jobs end with it (TD-5137). When TST Desk
        # quits the chat goes on later, and the agent hears that they are lost (TD-5602).
        quits = reason == SHUTDOWN_REASON
        await self.shell_jobs.stop_all("lost" if quits else "stopped")
        await self.workers.stop_all("TST Desk quit" if quits else "the session was cancelled")
        await self.close_space()
        # Wake a loop parked in wait_for_resume so it observes cancellation.
        self._resume_event.set()

    async def _log_shell_jobs(self, jobs: list[ShellJobInfo]) -> None:
        await self.event_log.add(ShellJobsEvent(session_id=self.id, jobs=jobs, seq=1))

    async def _log_workers(self, workers: list[WorkerJobInfo]) -> None:
        await self.event_log.add(WorkerJobsEvent(session_id=self.id, workers=workers, seq=1))

    async def _log_worker_result(self, result: WorkerResult) -> None:
        await self.event_log.add(result.model_copy(update={"session_id": self.id}))

    async def stop_turn(self, by: Approver = TST_DESK, *, good_enough: bool = False) -> None:
        """Abort the in-flight turn. The session and its transcript stay.

        ``cancel`` ends the session. This does not. An idle session ignores
        it, so a click that lands as the turn finishes cannot kill the next
        one. A message sent and not taken up yet is not idle: the Stop is for
        its turn, also in a chat whose loop is only starting (TD-5574); not one
        that waited behind a turn that has just ended: that click, often the
        second of two, was for the turn (TD-5605). A paused turn returns to
        ``running``; the loop then seals the turn instead of continuing it. A
        running after-write review is not
        idle: Stop ends it (TD-5151).
        """
        if self.cancel_requested:
            return
        side = self.side_work_in_flight
        if self._state == "running" and not (self.turn_in_flight or self.review_in_flight or side):
            return
        starting = self._state == "idle" and self.turn_in_flight
        if self._state not in ("running", "awaiting_approval", "paused") and not (side or starting):
            return
        waiting = self.turn_in_flight and not self._at_turn and not self.review_in_flight
        if waiting and not self._between_turns:
            self._stop_next_turn = True
        self.good_enough = good_enough
        self._stop_turn_event.set()
        for pending in self._pending_approvals.values():
            if not pending.future.done():
                pending.decided = ("stopped", by)
                pending.future.set_result((False, "stopped"))
        resolve_all(self, "stopped")
        resolve_plans(self, "stopped")
        if self.turn_place is not None and self.turn_in_flight:
            # TD-5587: a restart takes up no turn that the person stopped, also when it
            # comes before the turn has ended.
            await self.turn_place.over()
        await run_over(self)
        if self._state == "paused":
            await self.set_state("running", reason="turn stopped")
        # After the state change, so a loop parked on the pause wakes
        # into ``running`` and seals the turn.
        self._resume_event.set()

    async def put_away(self, by: Approver = TST_DESK) -> None:
        """Stop what the chat does, before the engine ends (``shutdown`` with ``stop_work``).

        No other turn begins: a message that waits stays in the queue file as held, and after
        the next start it waits for the person's Send (TD-5603).
        """
        self._takes_no_more = True
        await run_over(self)  # also between two turns of an unattended run
        if not self.at_work:
            return
        async with self._queue_lock:
            self._waiting = [replace(m, came_in_hold=False, held=True) for m in self._waiting]
            await self._write_queue()
        await self.shell_jobs.let_go()
        await self.stop_turn(by=by)

    @property
    def takes_no_more(self) -> bool:
        """TST Desk ends all work, and no other turn begins (:meth:`put_away`)."""
        return self._takes_no_more

    def open_turn_place(self, turn_id: str, stood: TurnFile | None = None) -> TurnPlace:
        """The place of the turn that begins, or of the one that *stood* there when TST Desk
        stopped (TD-5587)."""
        from .turn_place import TurnPlace

        keep = self._turn_hook if self.delegate_depth < 1 else None
        self.turn_place = TurnPlace(self, turn_id, keep, stood)
        return self.turn_place

    async def note_card(self, tool_call_id: str) -> None:
        """A card, a question or a plan of this call is about to open: a restart asks again."""
        if self.turn_place is not None:
            await self.turn_place.asks(tool_call_id)

    def asks_again(self, tool_call_id: str) -> bool:
        """The chat shows a card, a question or a plan of this call from before a restart, and
        the turn that goes on has yet to open it again (TD-5587)."""
        if self.turn_place is None or not self.turn_place.will_ask(tool_call_id):
            return False
        open_now = (self._pending_approvals, self.pending_questions, self.pending_plans)
        return not any(tool_call_id in cards for cards in open_now)

    def said_before(self, kind: type[_Said], tool_call_id: str) -> _Said | None:
        """What the person had answered to this call when a restart cut the step it is in, or
        None: they are not asked twice (TD-5587)."""
        if self.turn_place is None or self.turn_place.stood is None:
            return None
        for event in reversed(self.event_log.all_events):
            if isinstance(event, kind) and event.tool_call_id == tool_call_id:
                return event
            if isinstance(event, ToolCall) and event.tool_call_id == tool_call_id:
                return None
        return None

    @property
    def does_again(self) -> bool:
        """The turn does the step again that a restart cut."""
        return self.turn_place is not None and self.turn_place.stood is not None

    @property
    def leaves_turn_open(self) -> bool:
        """TST Desk stops, and the running turn goes on after it: what waits for the person
        stays unanswered."""
        return self.turn_place is not None and self.turn_place.leaves

    def acknowledge_stop_turn(self) -> None:
        """Drop the stop flag once the loop has finished that turn."""
        self._stop_next_turn = self.good_enough = False
        self._stop_turn_event.clear()

    def take_up_turn(self) -> None:
        """The loop took a message off the queue: its turn begins (TD-5574).

        A Stop still set is the last turn's, landed as that ended, and is
        dropped. One that came with no turn running, while this message was
        on its way, was pressed to stop this one and stays.
        """
        self._at_turn = True
        self._between_turns = False
        if self._stop_next_turn:
            self._stop_next_turn = False
        else:
            self._stop_turn_event.clear()

    @property
    def stop_turn_requested(self) -> bool:
        return self._stop_turn_event.is_set()

    async def wait_for_turn_abort(self) -> None:
        """Block until the session is cancelled or this turn is stopped."""
        if self.cancel_requested or self.stop_turn_requested:
            return
        cancel_wait = asyncio.create_task(self._cancel_event.wait())
        stop_wait = asyncio.create_task(self._stop_turn_event.wait())
        try:
            await asyncio.wait(
                {cancel_wait, stop_wait},
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            for task in (cancel_wait, stop_wait):
                if not task.done():
                    task.cancel()
            for task in (cancel_wait, stop_wait):
                with contextlib.suppress(asyncio.CancelledError):
                    await task

    # ── Waiting for the model server ────────────────────────────────

    @property
    def server_down(self) -> ServerWait | None:
        """:attr:`server_awaited` while the turn does nothing else for the person.
        None in a chat that is paused, or where something asks."""
        return self.server_awaited if self._state == "running" else None

    @property
    def server_awaited(self) -> ServerWait | None:
        """The wait for the model server the turn is in: its own, or that of a
        helper it waits for. None once the server answers, or the turn is over."""
        waits = [self.server_wait, *self.helper_waits]
        return next((wait for wait in waits if wait.code is not None), None)

    @property
    def report_sent_on(self) -> bool:
        """True while the turn's report goes to somebody outside the chat: a scheduled
        job's channel, or whoever waits for ``tst run`` (``turn_report.py``)."""
        return self.scheduled_run or self.waits_for is no_server

    def while_it_waits(self) -> AbstractAsyncContextManager[None]:
        """Around a wait for the server: a due job lets the next one work meanwhile."""
        return self.job_turn.waits(self) if self.job_turn else contextlib.nullcontext()

    @contextlib.asynccontextmanager
    async def beside(self) -> AsyncIterator[None]:
        """Around each of the turn's calls that run at the same time (scheduler/line.py)."""
        line = self.job_turn.beside(self) if self.job_turn else contextlib.nullcontext()
        with strand(self.strands):
            async with line:
                yield

    @property
    def works_beside_question(self) -> bool:
        """One of the turn's calls goes on while another one waits for the person."""
        asking = (self._pending_approvals, self.pending_questions, self.pending_plans)
        return one_works(self.strands, {each.strand for cards in asking for each in cards.values()})

    @contextlib.contextmanager
    def server_try(self) -> Iterator[asyncio.Event]:
        """While something waits for the server: an event that ends the wait early."""
        now = asyncio.Event()
        self._try_now.add(now)
        try:
            yield now
        finally:
            self._try_now.discard(now)

    def try_server_now(self) -> None:
        """Try again at once: the person pressed Try now, wrote or switched the model."""
        self.server_wait.due()
        for now in self._try_now:
            now.set()

    # ── Waiting for a command or a time (TD-5602) ───────────────────

    def end_wait(self) -> bool:
        """Go on now: end the ``wait_for`` that the turn is in. False when it is in none."""
        if self.agent_wait is None:
            return False
        self.agent_wait.go_on.set()
        return True

    # ── After-write review (TD-5151) ────────────────────────────────

    @property
    def review_in_flight(self) -> bool:
        """True while an after-write review runs, so Stop reaches it."""
        return self._open_reviews > 0

    @property
    def side_work_in_flight(self) -> bool:
        """True while a model call outside a turn runs, so Stop reaches it.

        The audit of 0.5.10 (ERR2A-05): an autonomous run's drift check and
        semantic breaker between turns, memory distill and a manual /compact
        were not raced against Stop, so a server that never answered held
        them for the call's whole timeout.
        """
        return self._open_side_work > 0

    @contextlib.contextmanager
    def side_work_open(self) -> Iterator[None]:
        """Mark side work as running; a Stop it took is cleared when it ends."""
        self._open_side_work += 1
        if self.on_side_work is not None:
            self.on_side_work()
        try:
            yield
        finally:
            self._open_side_work -= 1
            if not (self._open_side_work or self.turn_in_flight or self.review_in_flight):
                # A Stop meant for this work must not end the next turn.
                self.acknowledge_stop_turn()

    @contextlib.contextmanager
    def review_open(self) -> Iterator[None]:
        """Mark an after-write review as running for the ``with`` block."""
        self._open_reviews += 1
        if self.on_side_work is not None:
            self.on_side_work()
        try:
            yield
        finally:
            self._open_reviews -= 1

    async def wait_for_stop_turn(self) -> None:
        """Block until Stop lands. Cancel does not end this wait."""
        await self._stop_turn_event.wait()

    # ── Approvals (TD-802) ──────────────────────────────────────────

    async def _config_writable(self) -> bool:
        """True when TST Desk may save into the workspace config now (TD-5113)."""
        store = self.trust_store
        if store is None:
            return True
        return await asyncio.to_thread(store.writable, self.workspace_path)

    def unattended_denial(self, reason: str) -> ApprovalOutcome | None:
        """The refusal a ``--on-ask deny-and-continue`` turn gives instead of asking.

        ``None`` when the turn in flight asks as usual (TD-5118). Nothing is
        parked and no card is shown: the model reads the refusal and goes on.
        """
        run = self.run_permissions
        if run is None or run.on_ask != "deny_and_continue":
            return None
        return ApprovalOutcome(False, unattended_denial_message(reason), unattended=True)

    @property
    def asks_at_end(self) -> bool:
        """The person is asked once, when the turn has ended (TD-5593). An unattended run
        asks nobody."""
        return self.permissions == "at_end" and not self.autonomy

    def message_queued(self, message_id: str) -> bool:
        """Whether this message waits, for the loop or for the person to send it again."""
        return any(m.id == message_id for m in (*self._waiting, *self.held_messages))

    async def _answered_at_end(
        self, key: CallKey, tool_call_id: str, files: Mapping[str, str] | None = None
    ) -> ApprovalOutcome | None:
        """The person's answer to a call that had waited for the end, or None (TD-5593)."""
        said = await self.asks.said(key, files)
        if said is None:
            return None
        if said == "no":
            return ApprovalOutcome(False, REFUSED)
        if said == "changed":
            return ApprovalOutcome(False, file_changed(list(files or {})), changed=True)
        if self.approval_recorder is not None and not_now() is None:
            self.approval_recorder(
                decision_for(tool_call_id, ("approved", said), True, None, False, time.time())
            )
        return ApprovalOutcome(True, listed=key)

    async def request_approval(
        self,
        tool_call_id: str,
        tool: Tool,
        arguments: dict[str, Any],
        decision_class: DecisionClass,
        summary: str,
        reason: str,
        *,
        worker: ApprovalWorker | None = None,
    ) -> ApprovalOutcome:
        """Park a tool call awaiting user approval.

        *worker* is the child that is asking (TD-5268); the card names it.

        Logs the ``approval_request`` event (so reattaching clients replay
        it), parks the session in ``awaiting_approval``, and awaits a bare
        future — no spin, no poll.  With ``approval_timeout_seconds`` set,
        expiry is treated as a denial.  The session state is re-entrant:
        concurrent pending approvals share one ``awaiting_approval``
        transition, and ``running`` resumes when the last one resolves.
        """
        denial = self.unattended_denial(reason)
        if denial is not None:
            return denial
        # Review of ERR2A-05: a verdict cut short by Stop fails closed into
        # "ask". A stopped turn must not raise a card and park again; it is
        # answered the way Stop answers the cards already open.
        if self.stop_turn_requested or self.cancel_requested:
            return ApprovalOutcome(False, "Denied by user: stopped")
        in_copy = worker is not None and worker.worktree_branch is not None
        about = asked_about()
        key = call_key(
            tool.name,
            arguments,
            server=about.server,
            place=about.place,
            folder=self.workspace_path,
            in_copy=in_copy,
        )
        answered = await self._answered_at_end(key, tool_call_id, about.files)
        if answered is not None:
            return answered
        if self.asks_at_end:
            from .tools.diff_preview import preview_write_diff
            from .tools.typed_text import mask_typed_text

            place = about.place
            held = HeldAsk(
                id=tool_call_id,
                tool_call_id=tool_call_id,
                place=place,
                kind="call",
                tool_name=tool.name,
                summary=summary,
                reason=reason if not place or place in reason else f"{reason} On {place}.".strip(),
                decision_class=cast(Any, decision_class.value),
                arguments=mask_typed_text(tool.name, arguments),
                diff=preview_write_diff(tool.name, arguments, Path(self.workspace_path)),
                sandbox=self._approval_sandbox(tool.name, arguments),
                worker=worker,
                ahead=(later := not_now()) is not None and later.ahead,
            )
            await self.asks.hold(held, key, about.files)
            where = self.asks.allowed_at(key)
            told = HELD if where is None else f"{HELD} The user allowed it on {where}, only there."
            return ApprovalOutcome(False, told, unattended=True, held=True)
        if not_now() is not None:
            return ApprovalOutcome(False, ASKS_AT_ONCE)
        fut: asyncio.Future[tuple[bool, str | None]] = asyncio.get_running_loop().create_future()
        record = PendingApproval(
            future=fut,
            tool=tool,
            arguments=arguments,
            decision_class=decision_class,
            from_worker=worker is not None,
        )
        self._pending_approvals[tool_call_id] = record
        before_seq = self.event_log.last_seq
        try:
            await self._open_card(
                tool_call_id, tool, arguments, decision_class, summary, reason, worker
            )
            if worker is not None:
                # TD-5299: a background worker shows as waiting on its card.
                await self.workers.asking(worker.id, True)
        except asyncio.CancelledError:
            # Stopped while its card was still being logged (review round
            # 4): the card is registered already, so this is a stop at it.
            await self._drop_opening_card(tool_call_id, fut, record, worker)
            if worker is None:
                await self._close_cancelled_approval(tool_call_id, before_seq)
            raise
        if worker is None:
            try:
                return await self._await_approval_resolution(tool_call_id, fut)
            except asyncio.CancelledError:
                await self._close_cancelled_approval(tool_call_id, before_seq)
                raise
        try:
            return await self._await_approval_resolution(tool_call_id, fut)
        except asyncio.CancelledError:
            # Its run was stopped here. A card decided just before keeps
            # its decision, as the audit does (_record_cut_card).
            if not fut.done() or fut.cancelled():
                self._cut_worker_cards.add(tool_call_id)
            raise
        finally:
            await self.workers.asking(worker.id, False)
            if self.turn_place is not None:
                # TD-5587: before its call runs, so a crash in it counts as one.
                await self.turn_place.card_closed(tool_call_id)

    async def _drop_opening_card(
        self,
        tool_call_id: str,
        fut: asyncio.Future[tuple[bool, str | None]],
        record: PendingApproval,
        worker: ApprovalWorker | None,
    ) -> None:
        """Close a card whose waiter was cancelled before it was fully open (TD-5423).

        Recorded once, as :meth:`_await_approval_resolution` records a card
        cut while open, and the call is answered ``approval_stopped``: the
        card and the parked state go, and the worker is no longer asking.
        """
        self._record_cut_card(tool_call_id, fut, record)
        if worker is not None and (not fut.done() or fut.cancelled()):
            self._cut_worker_cards.add(tool_call_id)
        self._let_go_of_approval(tool_call_id)
        await self.leave_awaiting("approval resolved")
        if worker is not None:
            await self.workers.asking(worker.id, False)

    async def _open_card(
        self,
        tool_call_id: str,
        tool: Tool,
        arguments: dict[str, Any],
        decision_class: DecisionClass,
        summary: str,
        reason: str,
        worker: ApprovalWorker | None,
    ) -> None:
        """Log the card and park the session on it."""
        from .tools.diff_preview import preview_write_diff

        # The rule "always allow" would write (TD-803), surfaced on the
        # card so the user sees it before committing to save it.  None for
        # a class-C call — the boundary can never be always-allowed — and
        # while the workspace config is not in force (TD-5113): the rule
        # could not be saved, so the card offers approve once instead.
        # Nor when a stricter rule is saved for this same call (TD-5149):
        # Always allow would have to replace the user's ask or never rule.
        proposed = propose_always_allow(tool, arguments, decision_class, Path(self.workspace_path))
        if proposed is not None and stricter_rule(self.policy, proposed) is not None:
            proposed = None
        # TD-5586: the wide one beside it, for a tool from outside.
        whole_tool = propose_allow_tool(
            self.policy, tool, arguments, decision_class, Path(self.workspace_path)
        )
        if (proposed is not None or whole_tool is not None) and not await self._config_writable():
            proposed = whole_tool = None
        # Nor on a child's card (TD-5281). The rule is for the whole
        # workspace: saved from one worker's request it would cover the main
        # agent and every other worker. A named worker may also be asking
        # because of its own rule, which a workspace rule cannot lift, and a
        # path in a child's worktree is in a folder that goes when it ends.
        if worker is not None:
            proposed = whole_tool = None
        # TD-5471: a signed-in site's Always allow is the global site list,
        # not a workspace rule; a child's card offers none (TD-5281).
        site = self.browser_site_cards.get(tool_call_id) if worker is None else None
        if site is not None:
            proposed = None
        card = ApprovalRequestEvent(
            session_id=self.id,
            tool_call_id=tool_call_id,
            tool_name=tool.name,
            arguments=arguments,
            decision_class=cast(Any, decision_class.value),
            summary=summary,
            reason=reason,
            proposed_always_allow=rule_summary(proposed) if proposed is not None else None,
            always_allow_label=f"Always allow on {site}" if site is not None else None,
            proposed_allow_tool=rule_summary(whole_tool) if whole_tool is not None else None,
            worker=worker,
            worker_id=worker.id if worker is not None else None,
            parent_call_id=worker.parent_call_id or None if worker is not None else None,
            sandbox=self._approval_sandbox(tool.name, arguments),
            diff=preview_write_diff(tool.name, arguments, Path(self.workspace_path)),
            seq=1,
        )
        before = self.said_before(ApprovalRequestEvent, tool_call_id)
        if before is not None and (record := self._pending_approvals.get(tool_call_id)):
            # The log hides what looks like a key.
            record.shows_anew = _card_shown(card) != _card_shown(before)
        await self.note_card(tool_call_id)
        await self.event_log.add(card)
        if self._state != "awaiting_approval":
            await self.set_state("awaiting_approval", reason=reason)

    @property
    def used_call_ids(self) -> set[str]:
        """The tool call ids this chat's log already holds (TD-5522).

        Read from the log once, so a chat opened again after a restart does
        not take an old id for a new call.
        """
        if self._used_call_ids is None:
            self._used_call_ids = {
                event.tool_call_id
                for event in self.event_log.all_events
                if isinstance(event, ToolCall)
            }
        return self._used_call_ids

    def take_cut_card(self, tool_call_id: str) -> bool:
        """Whether a worker's call was stopped at its open card; asked once (TD-5423)."""
        if tool_call_id not in self._cut_worker_cards:
            return False
        self._cut_worker_cards.discard(tool_call_id)
        return True

    def _approval_sandbox(self, tool_name: str, arguments: dict[str, Any]) -> Any:
        """What a shell call on this card would run in (TD-5294)."""
        from . import shell_sandbox
        from .protocol import ApprovalSandbox
        from .sandbox import cached_status
        from .sandbox.backend import approval_view

        command = arguments.get("command")
        if tool_name != "shell" or self.contained or not isinstance(command, str):
            return None
        section = self.boundary_config.sandbox
        applies = shell_sandbox.applies(
            section, command, autonomy=False
        ) and not shell_sandbox.leaves(section, self.sandbox_defaults, arguments)
        view = approval_view(cached_status(), applies=applies)
        if view is None:
            return None
        level, backend, outside, gaps, line = view
        return ApprovalSandbox(
            level=level,  # type: ignore[arg-type]
            backend=backend,
            outside=outside,
            gaps=gaps,
            line=line,
        )

    async def enter_awaiting(self, reason: str) -> None:
        """Park the session on the person: an approval or a question (TD-5121).

        Only a running session parks. One already parked stays as it is,
        and a cancelled one has nothing left to wait for.
        """
        if self._state == "running":
            await self.set_state("awaiting_approval", reason=reason)

    async def leave_awaiting(self, reason: str) -> None:
        """Back to ``running`` once no approval, question or plan is still parked."""
        if self._pending_approvals or self.pending_questions or self.pending_plans:
            return
        if self._state == "awaiting_approval":
            await self.set_state("running", reason=reason)

    async def _await_approval_resolution(
        self,
        tool_call_id: str,
        fut: asyncio.Future[tuple[bool, str | None]],
    ) -> ApprovalOutcome:
        """Await a parked approval with the configured timeout.

        Cleans up the pending record and restores ``running`` when the
        last approval resolves.  Timeout is treated as a denial (TD-802).
        Shared by tool-call (TD-802) and external-import (TD-505)
        approvals.
        """
        timeout = self.policy.approval_timeout_seconds
        timed_out = False
        record = self._pending_approvals.get(tool_call_id)
        try:
            if timeout is None:
                approved, detail = await fut
            else:
                try:
                    # Shield the future so expiry does not cancel it; a
                    # late approve/deny then resolves nothing (done check
                    # in resolve_approval) instead of raising.
                    approved, detail = await in_time(asyncio.shield(fut), timeout)
                except TimeoutError:
                    timed_out, approved, detail = True, False, None
        except asyncio.CancelledError:
            self._record_cut_card(tool_call_id, fut, record)
            raise
        finally:
            self._let_go_of_approval(tool_call_id, timed_out)
            await self.leave_awaiting("approval resolved")

        decided = record.decided if record is not None else None
        decision = decision_for(tool_call_id, decided, approved, detail, timed_out, time.time())
        if self.approval_recorder is not None:
            self.approval_recorder(decision)
        # Before the call runs: every window takes its card away (TD-5611).
        await self.event_log.add(
            ApprovalAnswered(
                session_id=self.id, tool_call_id=tool_call_id, outcome=decision.outcome, seq=1
            )
        )
        if approved:
            return ApprovalOutcome(True, "")
        if timed_out:
            return ApprovalOutcome(
                False, f"Approval timed out after {timeout}s — treated as denial"
            )
        return ApprovalOutcome(False, f"Denied by user: {detail}" if detail else "Denied by user")

    async def _ask_beside_the_tools(
        self,
        tool_call_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        decision_class: DecisionClass,
        *,
        summary: str,
        reason: str,
    ) -> ApprovalOutcome:
        """:meth:`request_approval` for what no tool of the engine does: an import, Grok's call."""

        fut: asyncio.Future[tuple[bool, str | None]] = asyncio.get_running_loop().create_future()
        record = PendingApproval(
            future=fut, tool=None, arguments=arguments, decision_class=decision_class
        )
        self._pending_approvals[tool_call_id] = record
        before_seq = self.event_log.last_seq
        try:
            card = ApprovalRequestEvent(
                session_id=self.id,
                tool_call_id=tool_call_id,
                tool_name=tool_name,
                arguments=arguments,
                decision_class=cast(Any, decision_class.value),
                summary=summary,
                reason=reason,
                proposed_always_allow=None,
                seq=1,
            )
            before = self.said_before(ApprovalRequestEvent, tool_call_id)
            if before is not None:
                record.shows_anew = _card_shown(card) != _card_shown(before)
            await self.note_card(tool_call_id)
            await self.event_log.add(card)
            if self._state != "awaiting_approval":
                await self.set_state("awaiting_approval", reason=reason)
        except asyncio.CancelledError:
            await self._drop_opening_card(tool_call_id, fut, record, None)
            await self._close_cancelled_approval(tool_call_id, before_seq)
            raise
        try:
            return await self._await_approval_resolution(tool_call_id, fut)
        except asyncio.CancelledError:
            await self._close_cancelled_approval(tool_call_id, before_seq)
            raise

    async def _close_cancelled_approval(self, tool_call_id: str, before_seq: int) -> None:
        """Close an approval card in the event log when cancelled without leaving the turn open."""
        if self.leaves_turn_open:
            return
        opened = any(
            isinstance(event, ApprovalRequestEvent) and event.tool_call_id == tool_call_id
            for event in self.event_log.events_from(before_seq + 1)
        )
        if not opened:
            return
        await self.event_log.add(
            ToolResult(
                session_id=self.id,
                tool_call_id=tool_call_id,
                status="error",
                output="Cancelled before approval.",
                error_code="approval_stopped",
                seq=1,
            )
        )

    def _let_go_of_approval(self, tool_call_id: str, timed_out: bool = False) -> None:
        """An approval is over, however it ended, also cut off while its card was opening."""
        record = self._pending_approvals.pop(tool_call_id, None)
        decided = record.decided if record is not None else None
        if decided is None and not timed_out and self.leaves_turn_open:
            return  # nobody answered: it is asked again when TST Desk is back
        if self.approval_over is not None:
            self.approval_over(self.id, tool_call_id, decided, timed_out)

    def _record_cut_card(
        self,
        tool_call_id: str,
        fut: asyncio.Future[tuple[bool, str | None]],
        record: PendingApproval | None,
    ) -> None:
        """Record a card whose waiter was cancelled while it was open (TD-5423).

        A worker stopped at its card (``delegate_stop``, a turn's end, the
        window's Stop on that worker) cancels the task waiting on it: the
        card is ``stopped``, by who stopped the worker. A card already
        decided as the cancel landed keeps its decision. The session's own
        cancel records nothing, as before. (The task's cancel also cancels
        the future it awaits, so the future cannot tell the two apart.)
        """
        if self.approval_recorder is None or self.cancel_requested:
            return
        decided = record.decided if record is not None else None
        if fut.done() and not fut.cancelled():
            approved, detail = fut.result()
        else:
            decided, approved, detail = ("stopped", stopper()), False, None
        self.approval_recorder(
            decision_for(tool_call_id, decided, approved, detail, False, time.time())
        )

    async def request_import_approval(self, path: Path) -> ApprovalOutcome:
        """Park the session awaiting approval to read an external import (TD-505).

        Reuses the same pending-future machinery as tool-call approvals, so
        ``approve``/``deny`` from any attached client resolves it and a
        disconnect leaves it parked.  The ``approval_request`` event carries
        a synthetic ``tool_call_id`` and ``tool_name="external_import"``; the
        class is always C (an untrusted-file-read), so ``always_allow`` is
        never offered.  On a deny-and-continue turn (TD-5118) it refuses at
        once with an ``unattended`` outcome, which the loop keeps for that
        turn only.
        """
        tool_call_id = f"external-import:{path}"
        reason = "import from outside the workspace"
        # No card names the file on a deny-and-continue turn, so the
        # refusal itself does: it is the timeline's Denied row.
        outcome = self.unattended_denial(f"{reason}: {path}")
        key = call_key("external_import", {"path": str(path)})
        if outcome is None:
            outcome = await self._answered_at_end(key, tool_call_id)
        if outcome is None and self.asks_at_end:
            held = HeldAsk(
                id=tool_call_id,
                tool_call_id=tool_call_id,
                kind="import",
                tool_name="external_import",
                summary=f"Read {path}",
                reason=reason,
                decision_class="C",
                arguments={"path": str(path)},
            )
            await self.asks.hold(held, key)
            outcome = ApprovalOutcome(False, IMPORT_HELD, unattended=True, held=True)
        if outcome is None:
            outcome = await self._ask_beside_the_tools(
                tool_call_id,
                "external_import",
                {"path": str(path)},
                DecisionClass.C,
                summary=f"Read {path}",
                reason=reason,
            )
        # Emit a tool_result for the synthetic id so clients clear the
        # approval card and resolve the timeline entry — the approval store
        # only splices a card on a tool_result matching its tool_call_id,
        # and this id never reaches the dispatcher, so without this the
        # card would stick for the rest of the session.
        await self.event_log.add(
            ToolResult(
                session_id=self.id,
                tool_call_id=tool_call_id,
                status="success" if outcome.approved else "error",
                output=(
                    f"Approved external import: {path}" if outcome.approved else outcome.message
                ),
                error_code=(
                    None if outcome.approved else HELD_CODE if outcome.held else "approval_denied"
                ),
                seq=1,
            )
        )
        return outcome

    async def request_acp_approval(
        self,
        tool_call_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        summary: str,
        reason: str,
    ) -> ApprovalOutcome:
        """Park a Grok ACP permission request on the existing approval card.

        Grok has already classified the call; TST Desk asks the human
        with the same card native tools use. Always-allow is not offered
        here — Grok's own permission mode / skip-all covers that.
        """
        outcome = self.unattended_denial(reason)
        if outcome is None:
            outcome = await self._ask_beside_the_tools(
                tool_call_id, tool_name, arguments, DecisionClass.B, summary=summary, reason=reason
            )
        await self.event_log.add(
            ToolResult(
                session_id=self.id,
                tool_call_id=tool_call_id,
                status="success" if outcome.approved else "error",
                output="Approved" if outcome.approved else outcome.message,
                error_code=None if outcome.approved else "approval_denied",
                seq=1,
            )
        )
        return outcome

    def get_pending_approval(self, tool_call_id: str) -> PendingApproval | None:
        """Return the metadata for a still-parked approval, or ``None``.

        The daemon uses this to generate the always-allow rule (TD-803).
        An already-resolved future still sits in the map until the waiter
        pops it; treat that as gone so a second client cannot always-allow
        after another client already won (TD-3702 / TD-1014).
        """
        pending = self._pending_approvals.get(tool_call_id)
        if pending is None or pending.future.done():
            return None
        return pending

    def card_shows_anew(self, tool_call_id: str) -> bool:
        """The open card shows something else than the one of this call from before a restart."""
        record = self._pending_approvals.get(tool_call_id)
        return record is not None and record.shows_anew

    def resolve_approval(
        self,
        tool_call_id: str,
        approved: bool,
        detail: str | None = None,
        *,
        by: Approver = TST_DESK,
        outcome: ApprovalResult | None = None,
    ) -> bool:
        """Resolve a parked approval (approve/deny from any attached client).

        ``by`` is who decided, from the connection the decision came on, and
        ``outcome`` how when it is not plain approve or deny (TD-5421): the
        audit log records both. Returns ``False`` when no such approval is
        pending (unknown id, already resolved, or timed out) so the daemon
        can answer with a typed error.
        """
        pending = self._pending_approvals.get(tool_call_id)
        if pending is None or pending.future.done():
            return False
        pending.decided = (outcome or ("approved" if approved else "denied"), by)
        pending.future.set_result((approved, detail))
        return True

    def resolve_skippable_approvals(self, by: Approver = TST_DESK) -> int:
        """Approve every parked call (TD-804 / TD-806).

        Skip-all is skip-everything: Class C is released too. A
        ``never`` rule never parks, so it is not in this map. Returns
        how many calls were released.
        """
        released = 0
        for tool_call_id, _pending in list(self._pending_approvals.items()):
            if self.resolve_approval(tool_call_id, True, by=by, outcome="skip_all"):
                released += 1
        return released

    @property
    def cancel_requested(self) -> bool:
        return self._cancel_event.is_set()

    async def wait_for_cancel(self) -> None:
        """Block until cancellation is requested."""
        await self._cancel_event.wait()

    # ── Cap pause (TD-707) ──────────────────────────────────────────

    async def pause_at_cap(self, reason: str, *, stuck: bool = False) -> None:
        """Enter the paused-at-cap state (a fault report, not approval).

        The loop parks in ``wait_for_resume`` until the user raises the
        cap and the daemon signals ``resume``.

        *stuck* marks a pause the app made because the turn cannot go on by
        itself (TST Desk crashed twice in the same step, TD-5587). A message
        answers that one: it resumes the turn and joins it. One that waits
        already goes in instead of the pause.
        """
        if stuck and self.let_waiting_in():
            self._resume_event.set()
            return
        self._resume_event.clear()
        self._stuck = stuck
        await self.set_state("paused", reason=reason)
        # A stop or cancel that landed while the state was changing
        # must not leave the loop parked.
        if self.cancel_requested or self.stop_turn_requested:
            self._resume_event.set()

    async def wait_for_resume(self) -> None:
        """Block until the user resumes the session (or it is cancelled).

        Waits without spinning or polling; the daemon's ``resume``
        handler signals the event. A stop or cancel releases the wait
        too, and the loop decides which one it was.
        """
        if self.cancel_requested or self.stop_turn_requested:
            self._resume_event.set()
        await self._resume_event.wait()

    async def resume(self, reason: str = "resumed after cap adjustment") -> None:
        """Resume from a cap pause; the loop re-checks caps next call."""
        self._resume_event.set()
        if self._state == "paused":
            await self.set_state("running", reason=reason)

    @property
    def _stuck_pause(self) -> bool:
        """Whether the app paused the turn because the work did not get on."""
        return self._stuck and self._state == "paused"

    @property
    def message_waits(self) -> bool:
        """Whether a message for the running turn has not been read by it yet."""
        queue = self._user_message_queue
        queued = [queue.get_nowait() for _ in range(queue.qsize())]
        for message in queued:
            queue.put_nowait(message)
        turn = self._steer_turn
        return turn is not None and any(m.steer_into == turn for m in queued)

    def let_waiting_in(self) -> bool:
        """Every message that waits joins the running turn, in the order they came.

        For a turn that cannot go on without the person: it is stuck, or its
        model server is down. True when one is there for the turn to read.
        """
        queue = self._user_message_queue
        for _ in range(queue.qsize()):
            queue.put_nowait(self._for_the_turn(queue.get_nowait()))
        return self.message_waits

    def _for_the_turn(self, queued: QueuedUserMessage) -> QueuedUserMessage:
        """*queued* as one the running turn reads at its next step.

        Not one with its own run rules (TD-5118, TD-5161): the turn keeps its
        own, so they would not apply. It waits for a turn of its own.
        """
        if self._steer_turn is None or queued.run_permissions is not None:
            return queued
        return replace(queued, steer_into=self._steer_turn)

    async def _answer_pause(self) -> None:
        """A message for the turn came: go on when the app had paused it as stuck."""
        if self._stuck_pause and self.message_waits:
            await self.resume("resumed by a message")

    # ── User message queue ──────────────────────────────────────────

    @property
    def pending_user_messages(self) -> int:
        """Messages enqueued but not yet dequeued by the agent loop.

        Read at dequeue time for the ``turn started`` log (TD-1713) — a
        user who sent three messages while the loop was busy should see
        that backlog named in the logs, not just the head one.
        """
        return self._user_message_queue.qsize()

    async def add_user_message(
        self,
        content: str | QueuedUserMessage,
        *,
        refuse_unsaved: bool = False,
        steer: bool = False,
    ) -> None:
        """Enqueue a user message for the agent loop to process.

        It is written to the session's queue file before the loop can take
        it, so a restart before its turn starts keeps it (TD-5155).

        With *steer* (TD-5112), a message sent while a turn runs joins that
        turn at its next tool-batch boundary. Without it, or between turns,
        it waits for a turn of its own.

        Nothing is left half-done (TD-5158): a write that fails with
        *refuse_unsaved*, or a caller cancelled during the write, takes the
        message back off the queue and the open-turn count, so the session
        is not left owing a turn that will never start.

        Raises:
            OSError: With *refuse_unsaved*, the queue file could not be
                written; the message was not queued. Without it, the failure
                is logged and the message runs from memory.
        """
        queued = QueuedUserMessage.plain(content) if isinstance(content, str) else content
        # A turn that waits for its server, a command or a time may do so for
        # hours: what the person writes meanwhile joins it rather than waiting
        # behind it. A turn the app paused as stuck goes on with it.
        if self.server_down is not None or self.agent_wait is not None or self._stuck_pause:
            steer = True
            self.let_waiting_in()
        if steer:
            queued = self._for_the_turn(queued)
        queued = self._noted_in_hold(queued)
        if queued.steer_into is not None:
            self.steer_arrived.set()
            self.try_server_now()
        self._open_turns += 1
        try:
            async with self._queue_lock:
                self._waiting.append(queued)
                await self._write_queue(strict=refuse_unsaved)
                self._user_message_queue.put_nowait(queued)
            if queued.steer_into is not None:
                self.steer_arrived.set()  # a wait that it ended before may have found nothing yet
        except BaseException:
            self._open_turns -= 1
            if queued in self._waiting:
                self._waiting.remove(queued)
            if not self.turn_in_flight:
                # A Stop that came during the write was for this message (TD-5605).
                self._stop_next_turn = False
            raise
        await self._answer_pause()

    async def user_turn_logged(self, queued: QueuedUserMessage) -> None:
        """*queued*'s user_turn and conversation are saved: it is not waiting (TD-5155).

        Called after both reach disk, so a stop in between finds the
        message in the log (the restore drops it by turn_id) or in the
        queue file, never in neither.
        """
        async with self._queue_lock:
            kept = [m for m in self._waiting if m.id != queued.id]
            if len(kept) == len(self._waiting):
                return
            self._waiting = kept
            await self._write_queue()

    async def restore_queue(
        self, held: Sequence[QueuedUserMessage], follow: Sequence[QueuedUserMessage] = ()
    ) -> None:
        """What a restart brought back: *held* waits for the person's Send (TD-5155), *follow*
        for :meth:`follow_turn`."""
        async with self._queue_lock:
            self.held_messages = list(held)
            self._waiting = [*follow, *self._waiting]
            self._follows = {m.id for m in follow if not m.autonomy_step}
            await self._write_queue()

    def follow_turn(self, follow: Sequence[QueuedUserMessage]) -> None:
        """These begin by themselves, in their order, after the turn that goes on (TD-5587) and
        when none does (TD-5603)."""
        self._open_turns += len(follow)
        for queued in follow:
            self._user_message_queue.put_nowait(queued)

    async def send_held(self, queued_id: str) -> bool:
        """Queue a held message for the loop, as if just sent. False if not held."""
        async with self._queue_lock:
            found = next((m for m in self.held_messages if m.id == queued_id), None)
            if found is None:
                return False
            self.held_messages = [m for m in self.held_messages if m.id != queued_id]
            # Send on a held row is always a click, so mid-turn it steers,
            # as Send now does (TD-5112).
            found = self._noted_in_hold(self._for_the_turn(replace(found, held=False)))
            if found.steer_into is not None:
                self.try_server_now()
            if found.sent is not None:
                found = replace(found, sent=found.sent.again())
            self._waiting.append(found)
            self._open_turns += 1
            await self._write_queue()
        # The list goes out before the loop can log the turn it starts.
        await self.log_held_messages()
        self._user_message_queue.put_nowait(found)
        await self._answer_pause()
        return True

    @property
    def following_messages(self) -> list[QueuedUserMessage]:
        """What a restart brought back and no turn has taken yet, in order: each begins by
        itself (TD-5587). A run's own next step is not among them."""
        return [m for m in self._waiting if m.id in self._follows]

    async def remove_held(self, queued_id: str) -> bool:
        """Drop a message a restart left, held or waiting for its turn. False if it is
        neither: it was sent or removed, or its turn has begun."""
        async with self._queue_lock:
            if queued_id in self._follows:
                self._take_off_queue(lambda queued: queued.id == queued_id)
                self._waiting = [m for m in self._waiting if m.id != queued_id]
            elif any(m.id == queued_id for m in self.held_messages):
                self.held_messages = [m for m in self.held_messages if m.id != queued_id]
            else:
                return False
            await self._write_queue()
        await self.log_held_messages()
        return True

    async def log_held_messages(self) -> None:
        """Log what a restart left whole, so the latest one in a replay is the list."""
        from .protocol import QueuedMessageEntry, QueuedMessages

        def listed(messages: Sequence[QueuedUserMessage]) -> list[QueuedMessageEntry]:
            return [
                QueuedMessageEntry(
                    queued_id=m.id, content=m.display, images_dropped=m.images_dropped
                )
                for m in messages
            ]

        await self.event_log.add(
            QueuedMessages(
                session_id=self.id,
                messages=listed(self.held_messages),
                following=listed(self.following_messages),
                seq=1,
            )
        )

    async def _write_queue(self, *, strict: bool = False) -> None:
        """Save held then waiting messages. Caller holds ``_queue_lock``.

        A failed write is logged, or raised when *strict*.
        """
        if self._queue_hook is None:
            return
        try:
            kept = [message for message in self._waiting if not message.from_app]
            await self._queue_hook([*self.held_messages, *kept])
        except OSError as e:
            if strict:
                raise
            log.warning(
                "failed to save queued messages",
                extra={"extra_fields": {"session_id": self.id, "error": str(e)}},
            )

    # ── Steering a running turn (TD-5112) ───────────────────────────

    def open_steering(self, turn_id: str) -> None:
        """Messages sent to steer from now until ``turn_complete`` join turn *turn_id*."""
        self._steer_turn = turn_id

    @property
    def steering_turn(self) -> str | None:
        """The running turn new messages join, or None between turns."""
        return self._steer_turn

    def take_steers(self, turn_id: str) -> list[QueuedUserMessage]:
        """Take the messages sent to steer turn *turn_id* off the loop's queue.

        They join that turn, so each gives up its own open turn: no
        ``turn_complete`` will ever close it. Anything else waiting stays
        queued, in order, for a turn of its own: a message sent before the
        turn started, one sent without asking to steer, and one sent to
        steer an earlier turn that ended before a batch boundary took it.
        """
        return self._take_off_queue(lambda queued: queued.steer_into == turn_id)

    def _take_off_queue(
        self, which: Callable[[QueuedUserMessage], bool]
    ) -> list[QueuedUserMessage]:
        """Those of the loop's queue that get no turn of their own any more, in order."""
        taken: list[QueuedUserMessage] = []
        kept: list[QueuedUserMessage] = []
        while True:
            try:
                queued = self._user_message_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            (taken if which(queued) else kept).append(queued)
        for queued in kept:
            self._user_message_queue.put_nowait(queued)
        self._open_turns = max(0, self._open_turns - len(taken))
        self._follows -= {queued.id for queued in taken}
        return taken

    async def wait_for_worktree_files(self) -> None:
        """Return once the worktree's files are checked out, or on cancel (TD-5187)."""
        while (files := self.worktree_files) is not None and not files.is_set():
            if self._cancel_event.is_set():
                return
            await asyncio.sleep(0.05)

    def _noted_in_hold(self, queued: QueuedUserMessage) -> QueuedUserMessage:
        """*queued*, marked when a person sends it while TST Desk is about to restart."""
        came = self.hold is not None and self.hold.takes_messages and queued.sent is not None
        return replace(queued, came_in_hold=True) if came else queued

    def _next_waits_for_restart(self) -> bool:
        """The next message came during the hold, and a restart would not go on with its turn:
        it stays in the queue until the hold is over, or the restart brings it back (TD-5603)."""
        if self.hold is None or not self.hold.between_steps or not self._waiting:
            return False
        return self._waiting[0].came_in_hold and not self.turns_go_on

    @property
    def turns_go_on(self) -> bool:
        """A restart goes on with a turn of this chat that it cuts (``turn_place.py``)."""
        return self.engine != "grok"

    async def wait_for_user_message(self) -> QueuedUserMessage | None:
        """Wait for the next user message.

        Returns the queued turn, or ``None`` if the session is cancelled
        while waiting.  Uses a short poll so cancellation is responsive.
        """
        if self._run_goes_on:
            self._run_goes_on = False
            if self.on_rest is not None:
                self.on_rest()
        while True:
            if self._cancel_event.is_set():
                return None
            ready = self.worktree_ready
            if ready is not None and not ready.is_set():
                # TD-5126: the worktree's setup command is still running.
                await asyncio.sleep(0.05)
                continue
            if self.folder_busy is not None:
                # TD-5161: a restore or worktree close is rewriting the
                # folder. The daemon refuses what a person sends meanwhile;
                # this holds anything else (a schedule, an autonomy
                # continue) until it is done.
                await asyncio.sleep(0.05)
                continue
            self.held_between_steps = self._takes_no_more or self._next_waits_for_restart()
            if self.held_between_steps:
                if self._takes_no_more:
                    self.acknowledge_stop_turn()  # no turn is left to stop
                await asyncio.sleep(0.05)
                continue
            if self._run_to_advance and not await self._advance_cut_run():
                return None
            try:
                queued = self._user_message_queue.get_nowait()
            except asyncio.QueueEmpty:
                await asyncio.sleep(0.05)
            else:
                self._follows.discard(queued.id)
                return queued

    def run_goes_on(self) -> None:
        """TST Desk stopped between two turns of an unattended run: what follows a turn of
        it comes now, before any message is taken (TD-5587)."""
        self._run_goes_on = self._run_to_advance = True

    async def _advance_cut_run(self) -> bool:
        """Do what was due between the two turns. False when the run is over."""
        from .autonomy.runner import advance_autonomy

        try:
            return await advance_autonomy(self)
        finally:
            self._run_goes_on = self._run_to_advance = False
            if self.on_rest is not None:
                self.on_rest()

    # ── Conversation fork (TD-1708) ─────────────────────────────────

    def _find_user_turn(self, user_index: int) -> int | str:
        """Where the window's user turn *user_index* is in the conversation.

        The window numbers user turns from the start of the session, and a
        compaction folds some of them into a summary that says how many it
        stands for (TD-5109), so the number is mapped through
        :func:`window_user_turns`.  Returns the message index, or the
        refusal code: ``user_turn_not_found`` or, for a turn inside a
        summary, ``user_turn_compacted`` (TD-5147).
        """
        turns = window_user_turns(self.conversation)
        if user_index < 0 or user_index >= len(turns):
            return "user_turn_not_found"
        position = turns[user_index]
        return "user_turn_compacted" if position is None else position

    def _copy_conversation(self) -> list[ChatMessage]:
        return deepcopy(self.conversation)

    def _save_active_sibling(self, user_index: int) -> None:
        cursor = self._branch_cursor.get(user_index, 0)
        siblings = self._branches.setdefault(user_index, [])
        while len(siblings) <= cursor:
            siblings.append([])
        siblings[cursor] = self._copy_conversation()

    def _emit_reset(
        self, user_index: int, content: str, *, user_turns: int | None = None
    ) -> ConversationReset:
        """The chat is on another branch now, and what its jobs left is that branch's."""
        siblings = self._branches.get(user_index, [[]])
        reset = ConversationReset(
            session_id=self.id,
            user_index=user_index,
            sibling_index=self._branch_cursor.get(user_index, 0),
            sibling_count=max(len(siblings), 1),
            content=content,
            user_turns=user_turns,
            seq=1,
        )
        restore_older_work(self, [*self.event_log.all_events, reset])
        return reset

    async def fork_from(self, user_index: int, content: str) -> ConversationReset | str:
        """Replace the window's user turn *user_index* and drop everything after it.

        Siblings stay keyed by the window's number, which no compaction
        changes; only the cut is mapped onto the conversation (TD-5147).
        Returns the reset event, or an error code.
        """
        text = content.strip()
        if text == "":
            return "empty_content"
        if self.turn_in_flight:
            return "turn_in_progress"
        if self.folder_busy is not None:
            # TD-5161: the branch's turn would write into the folder.
            return "session_busy"
        cut = self._find_user_turn(user_index)
        if isinstance(cut, str):
            return cut
        self._save_active_sibling(user_index)
        siblings = self._branches[user_index]
        siblings.append([])
        self._branch_cursor[user_index] = len(siblings) - 1
        self.conversation[cut:] = []
        self._drain_user_queue()
        reset = self._emit_reset(user_index, text)
        await follow_branch(self, reset)
        await self.asks.follow_branch(reset)
        sent = await asyncio.to_thread(sent_now, self.person_zone)
        reset = self._emit_reset(user_index, text)
        await self.add_user_message(QueuedUserMessage(display=text, provider=text, sent=sent))
        return reset

    def retry_turn(self) -> str | None:
        """Run the failed last turn again on the conversation as it stands (TD-5530).

        Returns a refusal code, or None once the loop has it. Nothing goes in
        the queue file: a restart before the turn starts leaves the chat as
        it was, failed and ready to be tried again. A ``tst run`` turn keeps
        its deny rules only, as one held over a restart does (TD-5161).
        """
        if self.engine == "grok":
            return "retry_unsupported"
        if self.server_down is not None:
            self.try_server_now()
            return None
        if self.turn_in_flight:
            return "turn_in_progress"
        events = self.event_log.all_events
        if not last_turn_failed(events):
            return "nothing_to_retry"
        if ends_in_failure_line(self.conversation):
            del self.conversation[-1]
        self.run_last_turn(resumed=False)
        return None

    def run_last_turn(self, *, resumed: bool) -> None:
        """Hand the loop the last turn again, with its message where it is.

        *resumed*: the turn never ended. TST Desk stopped in the middle of it, and it
        goes on from there (``turn_place``), waiting for its model server if it did.
        """
        turn = last_turn(self.event_log.all_events)
        stood = self.turn_place.stood if resumed and self.turn_place is not None else None
        text = turn.content if turn is not None else ""
        if turn is None and stood is not None:
            # So long a turn that its start fell out of the log: the conversation has it.
            asked = [index for index in window_user_turns(self.conversation) if index is not None]
            text = content_as_text(self.conversation[asked[-1]].content) if asked else ""
        rules = turn.run_permissions if turn is not None else None
        queued = QueuedUserMessage(
            display=text,
            provider=text,
            id=turn.turn_id
            if turn is not None
            else stood.turn_id
            if stood is not None
            else str(uuid.uuid4()),
            run_permissions=RunPermissions(deny=rules.deny) if rules and rules.deny else None,
            retry=True,
            resumed=resumed,
        )
        self._open_turns += 1
        self._user_message_queue.put_nowait(queued)
        if resumed:
            self.open_steering(queued.id)

    def compact_refusal(self, user_index: int | None = None) -> str | None:
        """Why :meth:`compact_now` would refuse before calling the worker, or None.

        Answered at once, so the daemon can refuse on the spot and run the
        rest off the connection that asked (the worker may take a while).
        """
        if self.turn_in_flight:
            return "turn_in_progress"
        if self._compacting:
            return "compaction_in_progress"
        if self.context_meter is None:
            return "nothing_to_compact"
        if user_index is not None:
            found = self._find_user_turn(user_index)
            if isinstance(found, str):
                return found
        return None

    async def compact_now(self, guidance: str = "", user_index: int | None = None) -> str | None:
        """Compact on request (TD-5109).  Returns an error code, or None.

        ``user_index`` (0-based among the session's user turns, as the
        window numbers them) summarizes from that turn on; None summarizes
        everything before the last user turn.  The number is mapped through
        the summaries already in the conversation, each of which says how
        many user turns it stands for, so it holds after any compaction
        and after a restart.
        """
        refused = self.compact_refusal(user_index)
        if refused is not None:
            return refused
        self._compacting = True
        try:
            return await self._compact_now(guidance, user_index)
        finally:
            self._compacting = False

    async def _compact_now(self, guidance: str, user_index: int | None) -> str | None:
        from .compaction_model import compact_manual
        from .protocol import ContextCompacted

        meter = self.context_meter
        assert meter is not None  # compact_refusal said so
        position: int | None = None
        if user_index is not None:
            found = self._find_user_turn(user_index)
            assert not isinstance(found, str)  # compact_refusal said so
            position = found
        # The worker may take a while (TD-5128). Folded from a copy, and
        # dropped if a turn started or the conversation changed meanwhile:
        # the turn owns the conversation then.
        before = list(self.conversation)
        # Only the summary is raced against Stop and Cancel (audit of 0.5.10,
        # ERR2A-05); folding it in and saving are not cut off half way.
        try:
            with self.side_work_open():
                result = await call_until_abort(
                    compact_manual(
                        before,
                        meter.tier_cfg,
                        meter.counter,
                        meter.tools,
                        guidance=guidance,
                        from_position=position,
                        carry=partial(carry_for, self),
                        summarizer=self.compaction_summarizer,
                    ),
                    self,
                )
        except TurnAborted:
            return "compaction_stopped"
        if result is None:
            return "nothing_to_compact"
        if self.turn_in_flight or not _same_messages(before, self.conversation):
            return "turn_in_progress"
        compacted, stats = result
        self.conversation[:] = compacted
        # Saved now, not when the next turn ends (TD-5154): a restart before
        # then would bring back every turn the user just folded. Saved
        # before the event, so a window that hears of it can rely on it.
        await self.conversation_changed()
        await self.event_log.add(
            ContextCompacted(
                session_id=self.id,
                dropped_messages=stats.dropped_messages,
                kept_messages=stats.kept_messages,
                tokens_before=stats.tokens_before,
                tokens_after=stats.tokens_after,
                trigger="manual" if user_index is None else "from_here",
                guidance=guidance.strip() or None,
                fallback=stats.fallback,
                seq=1,
            )
        )
        await self.report_context_usage(stats.tokens_after)
        log.info(
            "context compacted on request",
            extra={
                "extra_fields": {
                    "session_id": self.id,
                    "from_user_index": user_index,
                    "dropped_messages": stats.dropped_messages,
                    "tokens_before": stats.tokens_before,
                    "tokens_after": stats.tokens_after,
                }
            },
        )
        return None

    async def report_context_usage(self, used_tokens: int) -> None:
        """Send the gauge its figure for the next request (TD-5109)."""
        from .compaction import budget_threshold
        from .protocol import ContextUsage

        meter = self.context_meter
        if meter is None:
            return
        await self.event_log.add(
            ContextUsage(
                session_id=self.id,
                tier=meter.tier,
                used_tokens=used_tokens,
                context_window=meter.tier_cfg.context_window,
                compact_at=budget_threshold(meter.tier_cfg),
                model=meter.tier_cfg.slug,
                fallback=meter.fallback,
                seq=1,
            )
        )

    def _drain_user_queue(self) -> None:
        # The queue file follows on the next write: fork_from adds its
        # message next, and set_branch writes the empty queue itself.
        self._waiting = []
        self._between_turns = False
        while True:
            try:
                self._user_message_queue.get_nowait()
            except asyncio.QueueEmpty:
                return
            self._open_turns = max(0, self._open_turns - 1)

    def snapshot_branches(self) -> None:
        """Refresh the active sibling after a turn lands (TD-1708)."""
        for user_index in list(self._branches):
            self._save_active_sibling(user_index)

    async def set_branch(self, user_index: int, sibling_index: int) -> ConversationReset | str:
        """Restore a sibling snapshot at the window's user turn *user_index*.

        The arrows sit on a turn of the live conversation, so a turn that
        has since been folded into a summary is refused like an edit of it
        (TD-5147).  The reset carries that turn's text from the restored
        snapshot, found by the same mapping.
        """
        from .provider import content_as_text

        if self.turn_in_flight:
            return "turn_in_progress"
        siblings = self._branches.get(user_index)
        if siblings is None or sibling_index < 0 or sibling_index >= len(siblings):
            return "branch_not_found"
        found = self._find_user_turn(user_index)
        if isinstance(found, str):
            return found
        self._save_active_sibling(user_index)
        self._branch_cursor[user_index] = sibling_index
        self.conversation[:] = deepcopy(siblings[sibling_index])
        self._drain_user_queue()
        position = self._find_user_turn(user_index)
        text = (
            ""
            if isinstance(position, str)
            else content_as_text(self.conversation[position].content)
        )
        # No user_turn follows a sibling switch, so the reset says how many
        # turns the restored sibling holds.
        reset = self._emit_reset(
            user_index, text, user_turns=len(window_user_turns(self.conversation))
        )
        await follow_branch(self, reset)
        await self.asks.follow_branch(reset)
        async with self._queue_lock:
            await self._write_queue()
        return reset

    @property
    def summary(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "workspace_path": self.workspace_path,
            "state": self._state,
            "event_count": self.event_log.last_seq,
        }


# Terminal states (TD-1711): no outgoing transitions, so nothing will ever
# consume a user message again — the daemon refuses sends to these rather
# than enqueueing into the void. Derived from the transition table so the
# two can never drift.
TERMINAL_STATES: frozenset[str] = frozenset(
    state for state, allowed in Session.VALID_TRANSITIONS.items() if not allowed
)


# ── Placeholder loop ───────────────────────────────────────────────────


async def _placeholder_loop(session: Session) -> None:
    """Placeholder agent loop — waits for cancellation.

    Replaced by the real agent loop in E4 (TD-401).
    """
    await session.wait_for_cancel()


# ── Session runner ─────────────────────────────────────────────────────


class SessionRunner:
    """Owns the session loop as an asyncio task.

    The runner is created by the daemon and runs independently of any
    client connection. The connection is only a viewer — closing it
    does not affect the session (prime directive §2.5).
    """

    def __init__(
        self,
        session: Session,
        loop_factory: Callable[[Session], Awaitable[None]] | None = None,
    ) -> None:
        self.session = session
        self._loop_factory = loop_factory or _placeholder_loop
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        """Start the session loop as a background task.

        Waits until the session has transitioned to 'running' before returning,
        so callers can rely on the state being set.
        """
        if self._task is not None:
            raise SessionError("Session runner already started")
        self._task = asyncio.create_task(self._run())
        # Yield control briefly so the task can start and set_state('running')
        for _ in range(50):
            if self.session.state == "running":
                return
            await asyncio.sleep(0.01)

    async def _run(self) -> None:
        """Run the session loop with lifecycle management."""
        from .cu_agents import CuAgent, current_cu_agent

        # Every tool this loop runs acts as this session's agent (TD-5227).
        current_cu_agent.set(CuAgent(self.session.id))
        try:
            await self.session.set_state("running")
            await self._loop_factory(self.session)
            # An unattended run is over (TD-5602): nobody would read or stop its commands.
            # Whoever cancels the session ends them, and says how.
            if not self.session.cancel_requested:
                await self.session.shell_jobs.stop_running()
            # If the loop exited normally (not cancelled), check if complete
            if not self.session.cancel_requested and self.session.state == "running":
                await self.session.set_state("complete")
        except asyncio.CancelledError:
            if self.session.state not in ("complete", "failed", "cancelled"):
                await self.session.set_state("cancelled", reason=TASK_CANCELLED)
        except Exception as e:
            log.exception(
                "session loop failed",
                extra={
                    "extra_fields": {
                        "session_id": self.session.id,
                        "error": str(e),
                    }
                },
            )
            if self.session.state not in ("complete", "failed", "cancelled"):
                await self._seal_crashed_turn()
                await self.session.set_state("failed", reason=str(e))

    async def _seal_crashed_turn(self) -> None:
        """Stop the turn's helpers and log its failed ``turn_complete`` (TD-5507).

        A loop that raised did neither, and no helper outlives its turn.
        """
        session = self.session
        try:
            from .worker_turn import inject_worker_notes

            # A call without a reply is refused by every model server from then on.
            whole = repair_cut_conversation(session.conversation, CUT_BY_CRASH)
            if len(whole) != len(session.conversation):
                session.conversation[:] = whole
                await session.conversation_changed()
            await session.workers.stop_all("the turn failed")
            await inject_worker_notes(session, session.conversation)
            sealed = crashed_turn(
                session.event_log.all_events,
                session_id=session.id,
                tier=session.router.active_tier if session.router is not None else "brain",
                now=time.time(),
            )
            if sealed is not None:
                await session.event_log.add(sealed)
        except Exception:
            # The log may be what broke the loop. The chat still has to be
            # marked failed.
            log.exception(
                "could not end the failed turn",
                extra={"extra_fields": {"session_id": session.id}},
            )

    async def cancel(self, reason: str = "cancelled by user") -> None:
        """Cancel the session and its loop, which ends by itself when it can."""
        await self.session.cancel(reason)
        if self._task and not self._task.done():
            try:
                await asyncio.wait({self._task}, timeout=LAST_WORDS_SECONDS)
            finally:
                self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()


# ── Session registry ───────────────────────────────────────────────────


class SessionRegistry:
    """Registry of active sessions and their runners.

    Thread-safe via asyncio.Lock. Supports lookup, listing, and cancellation.
    """

    def __init__(self) -> None:
        self._sessions: dict[str, Session] = {}
        self._runners: dict[str, SessionRunner] = {}
        self._lock = asyncio.Lock()

    async def create(self, workspace_path: str) -> Session:
        """Create a new session and register it."""
        session = Session(workspace_path)
        async with self._lock:
            self._sessions[session.id] = session
        log.info(
            "session created",
            extra={
                "extra_fields": {
                    "session_id": session.id,
                    "workspace_path": workspace_path,
                }
            },
        )
        return session

    async def restore(
        self,
        session_id: str,
        workspace_path: str,
        state: str = "interrupted",
    ) -> Session:
        """Re-insert a persisted session after a restart (TD-1002).

        ``state`` is the honest starting point. A tombstone stays
        ``interrupted`` with no runner. A revive restores as ``idle``
        and the daemon attaches a runner afterwards.
        """
        session = Session.restore(session_id, workspace_path, state)
        async with self._lock:
            self._sessions[session.id] = session
        return session

    async def register_runner(self, session_id: str, runner: SessionRunner) -> None:
        """Register a runner for an existing session."""
        async with self._lock:
            self._runners[session_id] = runner

    def get(self, session_id: str) -> Session | None:
        """Look up a session by ID."""
        return self._sessions.get(session_id)

    def get_runner(self, session_id: str) -> SessionRunner | None:
        """Look up a runner by session ID."""
        return self._runners.get(session_id)

    async def cancel(self, session_id: str, reason: str = "cancelled by user") -> None:
        """Cancel a session and its runner. *reason* is the ``cancelled`` state's."""
        runner = self._runners.get(session_id)
        if runner:
            await runner.cancel(reason)

    async def remove(self, session_id: str) -> None:
        """Remove a session and its runner from the registry."""
        async with self._lock:
            session = self._sessions.pop(session_id, None)
            self._runners.pop(session_id, None)
        # A session with no runner was never cancelled; its jobs still end.
        if session is not None:
            await session.shell_jobs.stop_all()
            await session.close_space()

    async def list_sessions(self) -> list[Session]:
        """Return all registered sessions."""
        async with self._lock:
            return list(self._sessions.values())

    @property
    def count(self) -> int:
        return len(self._sessions)

    def all_sessions(self) -> list[Session]:
        """A snapshot without the lock, for synchronous readers (a dict copy is atomic)."""
        return list(self._sessions.values())
