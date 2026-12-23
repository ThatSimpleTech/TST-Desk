"""Audit writer (TD-902) — feeds the append-only store from live sessions.

Two feeds, one queue:

1. **Event subscription** — the writer subscribes to each session's
   append-only event log and records tool calls, results, turns, and
   decisions from the event stream. The loop does not know the store
   exists, so recording can never change its behavior.
2. **Cost-tracker listener** — ``CostTracker.add_listener`` (TD-304 seam)
   hands every model call to :meth:`AuditWriter.record_model_call`, so
   per-call token and cost detail reaches the store even though no
   protocol event carries it.

Non-blocking by construction (criterion 2): producers only mutate dicts
and ``put_nowait`` onto an unbounded queue; a single drain task performs
all SQLite I/O via ``asyncio.to_thread``. A write failure never stalls a
producer either — it is reported loudly instead (criterion 3).
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol, TypeVar, cast

from .approval_record import ApprovalDecision
from .audit import AuditStore, DecisionClass, ModelCallRow, ToolCallStatus
from .autonomy.worker import JudgmentAudit
from .cost import CostTracker, billable_cached_tokens
from .logging import get_logger
from .protocol import (
    DaemonEvent,
    DecisionLogged,
    Error,
    HookRun,
    QuestionAnswered,
    QuestionRequest,
    SessionState,
    ToolResult,
    TurnComplete,
    UserTurn,
    WorkerRunStarted,
)
from .protocol import ToolCall as ToolCallEvent
from .sandbox.proxy import EgressDecision
from .session import EventSubscriber, Session, SessionEventLog

if TYPE_CHECKING:
    from .audit_chain import ChainReport
    from .cost import CallRecord, PriorSpend

_R = TypeVar("_R")

log = get_logger("tstd.audit")

# One unit of store work, tagged with the session it belongs to so a
# failure can be reported on the right timeline. ``None`` is session-
# independent (should not occur — every flow here is session-scoped).
# The callable's return value (a row id) is discarded by the drain.
_Op = tuple[str | None, Callable[[], object]]


class ModelCallSink(Protocol):
    """What the agent loop needs from the audit writer (TD-902, TD-708)."""

    def record_model_call(
        self, session_id: str, record: CallRecord, is_classifier: bool
    ) -> None: ...

    def record_judgment(self, session_id: str, record: JudgmentAudit) -> None: ...


def forward_classifier_judgment(
    record: JudgmentAudit,
    *,
    session_id: str,
    writer: ModelCallSink | None,
    tracker: CostTracker,
) -> None:
    """Audit one classifier judgment and bill a hosted connector.

    The worker connector bills itself inside the completion (tier
    prices).  Recording that cost again would double it.  A hosted
    connector has no tier price, so its reported dollars are recorded
    here and stay on the classifier line.
    """
    if writer is not None:
        writer.record_judgment(session_id, record)
    if record.invoked and record.connector != "worker":
        tracker.record_classifier_amount(record.connector, record.model, record.cost)


#: Error codes only a tool that ran can give: it was allowed, and it failed.
_RAN_AND_FAILED = frozenset(
    {
        "concurrent_error",
        "delegate_stopped",
        "handler_error",
        "list_failed",
        "lsp_failed",
        "lsp_unreadable",
        "read_failed",
        "search_failed",
        "web_fetch_failed",
        "web_search_failed",
    }
)


@dataclass
class _PendingCall:
    """A ToolCall event awaiting its ToolResult, and the approvals it waited on."""

    name: str
    arguments: dict[str, Any]
    decision_class: str | None
    #: Written with the call's own row, naming it (TD-5421, review round 2).
    approvals: list[ApprovalDecision] = field(default_factory=list)
    #: Its id was already waiting when it came (two calls with one id in a
    #: reply): which one a decision was for cannot be told, so its approvals
    #: name no call rather than a guess (review round 3).
    ambiguous: bool = False
    #: Its turn ended without its result: kept so a late result still gets its
    #: name, but a later call reusing the id is not ambiguous (review round 4).
    abandoned: bool = False
    #: A delegate, workflow task or checker child's call (TD-5423): its run,
    #: and the call that started it, from the relayed ``tool_call`` event.
    worker_id: str | None = None
    parent_call_id: str | None = None
    #: The runs this call started (TD-5423), as announced while it ran:
    #: written on its own row, which is what joins each run to it.
    spawned_runs: list[str] = field(default_factory=list)


class AuditWriter:
    """Serializes audit writes from all sessions onto one store.

    Create per daemon, ``start()`` when the event loop runs, and
    ``attach_session()`` for each session. ``close()`` drains the queue
    before closing the store so shutdown loses nothing already queued.
    """

    def __init__(self, store: AuditStore) -> None:
        self._store = store
        self._queue: asyncio.Queue[_Op] = asyncio.Queue()
        self._drain_task: asyncio.Task[None] | None = None
        self._sessions: dict[str, Session] = {}
        self._pending_calls: dict[str, dict[str, _PendingCall]] = {}
        # TD-5121: ask_user questions waiting for their answer, by session
        # then tool call id, as JSON-able dicts.
        self._pending_questions: dict[str, dict[str, list[dict[str, Any]]]] = {}
        self._pending_model_calls: dict[str, list[CallRecord]] = {}
        self._turn_counters: dict[str, int] = {}
        # Edge-triggered "audit incomplete" reporting: the user is told
        # on the first failure after a run of successes, not per write.
        self._degraded = False
        # What the session was told since the last success: a kept write
        # (retried) or a lost one; None when nothing is wrong (review round 10).
        self._told: Literal["kept", "lost"] | None = None

    @property
    def degraded(self) -> bool:
        """True when store writes are failing — read by the doctor view later."""
        return self._degraded

    @property
    def backlog(self) -> int:
        """Queued-but-unwritten operations (observability, tests)."""
        return self._queue.qsize()

    # ── Lifecycle ──────────────────────────────────────────────────────

    def start(self) -> None:
        """Start the drain task. Call from a running event loop."""
        if self._drain_task is None:
            self._drain_task = asyncio.create_task(self._drain())

    async def close(self) -> None:
        """Flush pending work, drain the queue, stop the drain task, and close
        the store."""
        # From here a lock is waited on briefly, so draining the queue and
        # closing stay inside the shutdown budget (TD-5420, review round 8).
        self._store.begin_closing()
        # Model calls buffered for turns that never completed (cancelled
        # mid-stream, daemon shutdown) must not be lost — daemon shutdown
        # flushes state (TD-201). Linked turn_id is unknown; record unlinked.
        for sid in list(self._pending_model_calls):
            self._flush_pending_model_calls(sid)
        for sid in list(self._pending_calls):
            self._flush_held_approvals(sid)
        if self._drain_task is not None:
            await self._queue.join()
            self._drain_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._drain_task
            self._drain_task = None
        await asyncio.to_thread(self._store.close)

    async def read_cut_turn_spend(
        self, session_id: str, folder: Path | None = None, since: float = 0.0
    ) -> tuple[float, int]:
        """What the turn a restart cut off had spent: (dollars, tokens) (TD-5458).

        *since* is when it began. Read like :meth:`read_spend`, after the chat's buffered calls.
        """
        from .audit_spend import cut_turn_spend

        self._flush_pending_model_calls(session_id)
        return await self._read(
            session_id, lambda store: cut_turn_spend(store, session_id, folder, since)
        )

    async def read_spend(self, session_id: str, folder: Path | None = None) -> PriorSpend:
        """What *session_id* has spent, read from this writer's own store and the folder.

        JOURNEY1-14: the read goes through the write queue, after the chat's
        buffered calls, so it sees every call this run made, and it reads
        the store this writer keeps, so a memory-only audit counts too. Every
        audit.db of the folder set aside is read with it, and audit.db itself
        when the store is in memory (TD-5420, round 4); ``folder`` names the
        data folder for a store opened in memory. Raises when a read fails:
        the caller must not take that as $0.
        """
        from .audit_queries import session_spend

        self._flush_pending_model_calls(session_id)
        return await self._read(session_id, lambda store: session_spend(store, session_id, folder))

    async def read_store(self, read: Callable[[AuditStore], _R]) -> _R:
        """Run *read* on this writer's store after the queued writes; raises what it raises."""
        return await self._read(None, read)

    async def verify_chain(self) -> ChainReport:
        """Check this writer's store's hash chain (TD-5420), after queued writes.

        The writer's own store knows the key it signs with, so Doctor
        reports the key this run really uses.
        """
        return await self._read(None, lambda store: store.verify_chain())

    async def _read(self, session_id: str | None, read: Callable[[AuditStore], _R]) -> _R:
        """Run *read* on the store in the drain's turn; raises what it raises."""
        loop = asyncio.get_running_loop()
        done: asyncio.Future[_R] = loop.create_future()

        def _settle(outcome: Callable[[], None]) -> None:
            if not done.done():
                outcome()

        def _op() -> None:
            try:
                found = read(self._store)
            except Exception as e:
                # partial binds e now; the name is gone once the block ends.
                loop.call_soon_threadsafe(_settle, partial(done.set_exception, e))
                return
            loop.call_soon_threadsafe(_settle, partial(done.set_result, found))

        drain = self._drain_task
        if drain is None or drain.done():
            await asyncio.to_thread(_op)
        else:
            # A writer that stops before reaching the read fails it, never hangs.
            drain.add_done_callback(
                lambda _t: (
                    None
                    if done.done()
                    else done.set_exception(RuntimeError("the audit writer stopped"))
                )
            )
            self._enqueue(session_id, _op)
        return await done

    # ── Producers (event loop thread, never block) ─────────────────────

    def attach_session(self, session: Session) -> None:
        """Record the session and subscribe to its event log.

        Open and revive both attach. The start row is inserted once;
        a later attach for the same workspace must not submit a new
        ``started_at`` or the primary key rejects a fact the log
        cannot rewrite.
        """
        self._sessions[session.id] = session
        workspace = session.workspace_path
        sid = session.id
        self._enqueue(
            sid,
            lambda: self._store.record_session_attach(sid, workspace, time.time()),
        )
        session.event_log.subscribe(self._make_subscriber(session))
        session.approval_recorder = lambda decision: self.record_approval(sid, decision)

    def record_judgment(self, session_id: str, record: JudgmentAudit) -> None:
        """Enqueue one classifier-judgment row (TD-708). Never blocks."""
        # The drain runs after this returns, so the lambda keeps this call's row.
        rec = record
        self._enqueue(
            session_id,
            lambda: self._store.append_judgment(
                session_id=session_id,
                connector=rec.connector,
                payload_digest=rec.payload_digest,
                label=rec.label,
                confidence=rec.confidence,
                latency_ms=rec.latency_ms,
                cost=rec.cost,
                cache_hit=rec.cache_hit,
                decision_class=rec.decision_class.value,
            ),
        )

    def record_approval(self, session_id: str, decision: ApprovalDecision) -> None:
        """Record who decided a pending approval, and how (TD-5421). Never blocks.

        The decision for a tool call still waiting on its result is held and
        written with that call's row, in one transaction, naming its row id
        (review round 2): call ids repeat across turns (``call_0``), so only
        the row itself says which call was asked. A worker's call is relayed
        onto its parent's log before it runs (TD-5423), so its decision is
        held and written with the worker's own row the same way. Any other
        (an external import, a Grok permission whose call is not already
        waiting under its id, or an id two waiting calls share) is written
        now, naming none (review round 3). The same chained insert as every
        write, kept on a lock like every write.
        """
        pending = self._pending_calls.get(session_id, {}).get(decision.tool_call_id)
        if pending is not None and not pending.ambiguous:
            pending.approvals.append(decision)
            return
        self._write_approval(session_id, decision)

    def _flush_held_approvals(self, sid: str) -> None:
        """Write the approvals of calls whose result never came, naming no call.

        A turn that ends without the result (cancelled, failed) and a
        shutdown still leave who decided on record.
        """
        for pending in self._pending_calls.get(sid, {}).values():
            for decision in pending.approvals:
                self._write_approval(sid, decision)
            pending.approvals.clear()
            pending.abandoned = True

    def _write_approval(self, session_id: str, decision: ApprovalDecision) -> None:
        d = decision
        self._enqueue(
            session_id,
            lambda: self._store.append_approval(
                session_id=session_id,
                tool_call_id=d.tool_call_id,
                outcome=d.outcome,
                approver_kind=d.approver.kind,
                approver=d.approver.name,
                reason=d.reason,
                ts=d.ts,
            ),
        )

    def record_network_egress(self, decision: EgressDecision) -> None:
        """Enqueue one egress proxy allow or deny (TD-5305). Never blocks."""
        d = decision
        self._enqueue(
            d.session_id,
            lambda: self._store.append_network_egress(
                session_id=d.session_id,
                tool_call_id=d.tool_call_id,
                host=d.host,
                port=d.port,
                address=d.address,
                verdict=d.verdict,
                reason=d.reason,
                ts=d.ts,
            ),
        )

    def record_model_call(self, session_id: str, record: CallRecord, is_classifier: bool) -> None:
        """Sink for ``CostTracker`` listeners (TD-902 feed 2).

        Classifier calls are not part of any turn, so they are written
        immediately with ``turn_id=None``. Turn calls are buffered and
        flushed together with the turn row so their ``turn_id`` foreign
        key can be set at insert time — the store is append-only, so a
        backfill pass is not an option. A compaction summary written while
        the chat is idle (TD-5512) belongs to no turn either, and the next
        one may never come.
        """
        session = self._sessions.get(session_id)
        between_turns = (
            record.source == "compaction" and session is not None and not session.turn_in_flight
        )
        if is_classifier or between_turns:
            self._enqueue(
                session_id,
                lambda: _write_model_call(self._store, session_id, None, record, is_classifier),
            )
        else:
            self._pending_model_calls.setdefault(session_id, []).append(record)

    def _flush_pending_model_calls(self, sid: str) -> None:
        """Write buffered model calls for a turn that ended without
        ``TurnComplete`` (cancel mid-stream, loop failure, shutdown)."""
        buffered = self._pending_model_calls.pop(sid, [])
        if not buffered:
            return

        def _op() -> None:
            # Every call is tried (review round 10): one kept on a lock must not
            # leave the rest unwritten, unkept and uncounted. The store keeps or
            # counts each; a lost one is reported before a kept one (round 11).
            lost: Exception | None = None
            kept: Exception | None = None
            for rec in buffered:
                try:
                    _write_model_call(self._store, sid, None, rec, is_classifier=False)
                except Exception as e:
                    if self._was_kept(e):
                        kept = e
                    elif lost is None:
                        lost = e
            if lost is not None:
                raise lost
            if kept is not None:
                raise kept

        self._enqueue(sid, _op)

    # ── Event subscription ─────────────────────────────────────────────

    def _make_subscriber(self, session: Session) -> EventSubscriber:
        sid = session.id

        async def _on_event(event: DaemonEvent, log: SessionEventLog) -> None:
            if isinstance(event, ToolCallEvent):
                self._on_tool_call(sid, event)
            elif isinstance(event, ToolResult):
                self._on_tool_result(sid, event)
            elif isinstance(event, TurnComplete):
                self._on_turn_complete(sid, event)
            elif isinstance(event, DecisionLogged):
                self._on_decision(sid, event)
            elif isinstance(event, WorkerRunStarted):
                self._on_run_started(sid, event)
            elif isinstance(event, UserTurn) and event.steer is not None:
                self._on_steer(sid, event)
            elif isinstance(event, QuestionRequest):
                self._pending_questions.setdefault(sid, {})[event.tool_call_id] = [
                    q.model_dump() for q in event.questions
                ]
            elif isinstance(event, QuestionAnswered):
                self._on_question_answered(sid, event)
            elif isinstance(event, HookRun):
                self._on_hook_run(sid, event)
            elif isinstance(event, SessionState) and event.state in (
                "complete",
                "failed",
                "cancelled",
            ):
                # A turn that ends without TurnComplete (cancel mid-stream,
                # loop failure) still spent money — flush its buffered model
                # calls unlinked rather than lose them from the record.
                self._flush_pending_model_calls(sid)
                self._flush_held_approvals(sid)
            # Other event types carry no audit obligation.

        return _on_event

    def _on_tool_call(self, sid: str, event: ToolCallEvent) -> None:
        calls = self._pending_calls.setdefault(sid, {})
        earlier = calls.get(event.tool_call_id)
        if earlier is not None:
            # The same id again before its result: who decided the earlier
            # one stays on record, naming no call.
            for decision in earlier.approvals:
                self._write_approval(sid, decision)
        calls[event.tool_call_id] = _PendingCall(
            name=event.name,
            arguments=dict(event.arguments),
            decision_class=event.decision_class,
            # A call left by a turn that ended is not waiting: reusing its id
            # (``call_0`` next turn) is no ambiguity (review round 4).
            ambiguous=earlier is not None and not earlier.abandoned,
            worker_id=event.worker_id,
            parent_call_id=event.parent_call_id,
        )

    def _on_run_started(self, sid: str, event: WorkerRunStarted) -> None:
        """Note a run on the call that started it, for that call's own row (TD-5423).

        It is announced while that call is being dispatched, so the call is
        the one waiting under the id. None waiting, or two sharing the id (or
        one left by a turn that ended): no row names the run, and the view
        shows it on its own rather than under a guess.
        """
        pending = self._pending_calls.get(sid, {}).get(event.parent_call_id)
        if pending is None or pending.ambiguous or pending.abandoned:
            log.warning(
                "a worker run whose call is not waiting",
                extra={"extra_fields": {"session_id": sid, "worker_id": event.worker_id}},
            )
            return
        pending.spawned_runs.append(event.worker_id)

    def _on_tool_result(self, sid: str, event: ToolResult) -> None:
        pending = self._pending_calls.get(sid, {}).pop(event.tool_call_id, None)
        if pending is None:
            # A result whose call the writer never saw (attached after the
            # call, or the call was dropped). Recorded, not skipped —
            # losing an action from the audit is worse than a blank name.
            log.warning(
                "tool result without a pending call",
                extra={"extra_fields": {"session_id": sid, "tool_call_id": event.tool_call_id}},
            )
            pending = _PendingCall(name="<unknown>", arguments={}, decision_class=None)
        # A boundary refusal reaches the result with class C and status
        # error (TD-602 forces the class); store it distinctly so Class C
        # refusals are queryable on their own. A call that was allowed, ran
        # and failed is an error like any other (TD-5501).
        status: ToolCallStatus = event.status
        if (
            event.status == "error"
            and pending.decision_class == "C"
            and event.error_code not in _RAN_AND_FAILED
        ):
            status = "refused"
        output = event.output
        self._enqueue(
            sid,
            lambda: self._store.append_tool_call(
                session_id=sid,
                tool_call_id=event.tool_call_id,
                name=pending.name,
                arguments=pending.arguments,
                decision_class=cast_decision_class(pending.decision_class),
                status=status,
                result_output=output,
                ts=time.time(),
                allowed_by=tuple(event.allowed_by),
                approvals=tuple(pending.approvals),
                worker_id=pending.worker_id or event.worker_id,
                parent_call_id=pending.parent_call_id or event.parent_call_id,
                spawned_runs=tuple(pending.spawned_runs),
            ),
        )

    def _on_turn_complete(self, sid: str, event: TurnComplete) -> None:
        index = self._turn_counters.get(sid, 0) + 1
        self._turn_counters[sid] = index
        buffered = self._pending_model_calls.pop(sid, [])

        def _op() -> None:
            # One write (TD-5420, round 4): a set-aside between the turn row
            # and a call replays both into the new database.
            self._store.append_turn(
                session_id=sid,
                turn_index=index,
                tier=event.tier,
                tokens=event.tokens,
                cost=event.cost,
                duration=event.duration,
                ts=time.time(),
                model_calls=[_model_call_row(rec, is_classifier=False) for rec in buffered],
            )

        self._enqueue(sid, _op)

    def _on_question_answered(self, sid: str, event: QuestionAnswered) -> None:
        """Record an ``ask_user`` call with its questions and answer (TD-5121).

        A writer attached after the request (a revive) still records the
        answer, with no questions, rather than lose it.
        """
        questions = self._pending_questions.get(sid, {}).pop(event.tool_call_id, [])
        answers = [a.model_dump() for a in event.answers]
        call_id, outcome = event.tool_call_id, event.outcome
        self._enqueue(
            sid,
            lambda: self._store.append_question(
                session_id=sid,
                tool_call_id=call_id,
                questions=questions,
                outcome=outcome,
                answers=answers,
                ts=time.time(),
            ),
        )

    def _on_steer(self, sid: str, event: UserTurn) -> None:
        """Record the injection point of a message sent mid-turn (TD-5112).

        The running turn has not completed, so its ``turns`` row is the
        next index this writer will hand out.
        """
        point = event.steer
        if point is None:
            return
        index = self._turn_counters.get(sid, 0) + 1
        self._enqueue(
            sid,
            lambda: self._store.append_steer(
                session_id=sid,
                message_id=event.turn_id,
                into_turn_id=point.turn_id,
                turn_index=index,
                step=point.step,
                after_tool_call_ids=point.after_tool_call_ids,
                ts=time.time(),
            ),
        )

    def _on_hook_run(self, sid: str, event: HookRun) -> None:
        """Record a hook run (TD-5134)."""
        self._enqueue(
            sid,
            lambda: self._store.append_hook_run(
                session_id=sid,
                hook_id=event.hook_id,
                source=event.source,
                event=event.event,
                command=event.command,
                tool_call_id=event.tool_call_id,
                result=event.result,
                exit_code=event.exit_code,
                reason=event.reason,
                context=event.context,
                duration_ms=event.duration_ms,
                ts=time.time(),
            ),
        )

    def _on_decision(self, sid: str, event: DecisionLogged) -> None:
        self._enqueue(
            sid,
            lambda: self._store.append_decision(
                session_id=sid,
                decision_class=event.decision_class,
                what=event.what,
                why=event.why,
                commit_sha=event.commit,
                ts=time.time(),
                worker_id=event.worker_id,
                parent_call_id=event.parent_call_id,
            ),
        )

    # ── Drain ──────────────────────────────────────────────────────────

    def _enqueue(self, session_id: str | None, op: Callable[[], object]) -> None:
        self._queue.put_nowait((session_id, op))

    async def _drain(self) -> None:
        while True:
            sid, op = await self._queue.get()
            try:
                await asyncio.to_thread(op)
                self._degraded = False
                self._told = None
            except Exception as e:
                await self._report_failure(sid, e)
            finally:
                self._queue.task_done()

    def _was_kept(self, error: Exception) -> bool:
        # A store without was_kept (a test double) keeps nothing.
        was_kept = getattr(self._store, "was_kept", None)
        return bool(was_kept(error)) if callable(was_kept) else False

    async def _report_failure(self, sid: str | None, error: Exception) -> None:
        """Tell the user the audit trail is incomplete — loudly, once.

        A write the store kept on a lock (TD-5420, review round 10) is not
        lost: the session is told it waits and is retried, not that nothing
        is being recorded. A write really lost is told even after a kept one.
        """
        kept = self._was_kept(error)
        fields = {"session_id": sid, "error": str(error)}
        if kept:
            log.warning(
                "audit write kept; it is retried while TST Desk runs",
                extra={"extra_fields": fields},
            )
        else:
            log.exception("audit write failed", extra={"extra_fields": fields})
        told = self._told
        if told == "lost" or (told == "kept" and kept):
            return  # already told; failing again adds no information
        self._degraded = True
        self._told = "kept" if kept else "lost"
        if kept:
            message = (
                f"The audit database cannot be written just now ({error}: it is locked "
                "or busy, or its folder cannot be written). The write is kept and "
                "retried while TST Desk runs, and is lost only if TST Desk quits before "
                "it can be written (Doctor's audit row says how many are waiting)."
            )
        else:
            message = (
                "Audit trail incomplete: writes to the audit database are "
                f"failing ({error}). The session continues, but activity "
                "is not being recorded."
            )
        targets = [self._sessions[sid]] if sid in self._sessions else list(self._sessions.values())
        for session in targets:
            try:
                await session.event_log.add(
                    Error(
                        session_id=session.id,
                        code="audit_write_failed",
                        message=message,
                        seq=1,  # overwritten by the event log
                    )
                )
            except Exception:
                # A dead session log must not kill the drain task too.
                log.exception(
                    "failed to report audit degradation",
                    extra={"extra_fields": {"session_id": session.id}},
                )


def cast_decision_class(value: str | None) -> DecisionClass | None:
    """Narrow an event's decision-class string to the store's literal type."""
    if value in ("A", "B", "C"):
        return cast(DecisionClass, value)
    return None


def _model_call_row(rec: CallRecord, is_classifier: bool) -> ModelCallRow:
    """The one shape every model-call row is written in.

    A call whose provider reported no cached figure stores ``0`` (TD-1811).
    The column is a ledger of *reported* reuse, and a silent provider
    contributes none, so every ``SUM`` over it stays a sum of reuse someone
    actually claimed.  Prompt tokens are recorded in full either way — a
    zero-price tier is still a tracked one (TD-1802).
    """
    return ModelCallRow(
        tier=rec.tier,
        model=rec.model,
        prompt_tokens=rec.prompt_tokens,
        cached_prompt_tokens=billable_cached_tokens(rec.cached_prompt_tokens),
        completion_tokens=rec.completion_tokens,
        cost=rec.cost,
        is_classifier=is_classifier,
        ts=rec.timestamp.timestamp(),
        worker_id=rec.worker_id,
        parent_call_id=rec.parent_call_id,
    )


def _write_model_call(
    store: AuditStore,
    sid: str,
    turn_id: int | None,
    rec: CallRecord,
    is_classifier: bool,
) -> None:
    """Single insert path for a model call recorded on its own."""
    row = _model_call_row(rec, is_classifier)
    store.append_model_call(
        session_id=sid,
        turn_id=turn_id,
        tier=row.tier,
        model=row.model,
        prompt_tokens=row.prompt_tokens,
        cached_prompt_tokens=row.cached_prompt_tokens,
        completion_tokens=row.completion_tokens,
        cost=row.cost,
        is_classifier=row.is_classifier,
        ts=row.ts,
        worker_id=row.worker_id,
        parent_call_id=row.parent_call_id,
    )
