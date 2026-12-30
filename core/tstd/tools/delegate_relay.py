"""A child's tool calls, relayed onto its parent's event log (TD-5423).

A ``delegate``, ``workflow`` task or checker child runs on a transient
session nobody attaches to, so before TD-5423 its tool calls reached no
window and no audit row: only the capped transcript on the parent's
``tool_result`` said what it did. Now each call is announced on the
parent's log before it runs, classified as the parent loop classifies its
own (the dispatcher's gate decides again when it runs), its result follows
it as soon as the call ends, and a decision the ledger logged for it is
copied across. A call the run never finished (cancelled, crashed) is
answered too, so it has one result and one row. Each event reaches every
subscriber of the parent's log or none: a cancel of the worker waits until
it was delivered (:func:`deliver_whole`). Every one carries
``worker_id`` (this child's run) and ``parent_call_id`` (the ``delegate``
or ``workflow`` call that started it), and its id is ``<worker_id>/<the
child's own id>``, unique to the run. Before any of them, the run itself
is announced once, while the call that starts it is being dispatched
(:func:`announce_run`): that is what links the run to that one call, since
call ids repeat.

The parent's log is the audit record: the writer subscribed to it records
the calls in ``tool_calls`` and ``decisions`` with the two ids, and an
approval the call waited on is written with the call's own row, because
the call is already waiting under its id when the card is decided. A
window attached to the parent nests them under the delegate or workflow
row. They are the same events the parent's own calls make, with two more
fields: nothing else reaches a phone or a notification.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Any, Literal

from ..protocol import CheckpointNotice as CheckpointNoticeEvent
from ..protocol import DaemonEvent, DecisionLogged, WorkerRunStarted
from ..protocol import ToolCall as ToolCallEvent
from ..protocol import ToolResult as ToolResultEvent
from ..session import Session, SessionEventLog
from .dispatch import ToolDispatcher, build_decision_request, canonicalize_path_fields
from .results import ToolResult
from .typed_text import mask_typed_text


@dataclass(frozen=True)
class WorkerTag:
    """Which child's run an event or row is from, and the call that started it."""

    worker_id: str
    parent_call_id: str | None


def worker_tag(call_id: str, parent_call_id: str) -> WorkerTag:
    """A new run's tag. The id is fresh for every run: call ids repeat across turns.

    ``run-``, not a background worker's ``w-1``: that one is a handle for
    ``delegate_output`` and counts again in every session.
    """
    return WorkerTag(
        worker_id=f"run-{uuid.uuid4().hex[:12]}",
        parent_call_id=parent_call_id or call_id or None,
    )


async def announce_run(parent: Session, tag: WorkerTag) -> None:
    """Say on the parent's log which call started this run (TD-5423).

    Called while that call is being dispatched, so the call it names is the
    latest ``tool_call`` with that id: Activity nests the run under it and
    the audit writer records the run on that call's own row. Delivered
    whole, like the run's own events: a run whose link was lost would stand
    alone. A run with no parent call (a test's bare child) is not announced.
    """
    if tag.parent_call_id is None:
        return
    event = WorkerRunStarted(
        session_id=parent.id,
        worker_id=tag.worker_id,
        parent_call_id=tag.parent_call_id,
        seq=1,
    )
    await deliver_whole(parent.event_log, event, _delivered)


async def _decision_class(
    dispatcher: ToolDispatcher, name: str, arguments: dict[str, Any], session: Session
) -> Literal["A", "B", "C"] | None:
    """The class the event carries, worked out as the parent loop does for its own calls."""
    tool = dispatcher.registry.get(name)
    if tool is None or dispatcher.classifier is None:
        return None
    joined = canonicalize_path_fields(tool, arguments, dispatcher.path_guard)
    request = build_decision_request(tool, joined)
    if name == "shell":  # whether it runs in the chat's closed-off space (TD-5592)
        request = await dispatcher.with_browser_site(request, session)
    found = await dispatcher.classifier.classify(request)
    return None if found.decision_class is None else found.decision_class.value


def child_call_id(tag: WorkerTag, model_id: str) -> str:
    """The id a child's call runs, asks and is recorded under: unique to its run.

    The child's model numbers its calls (``call_0``) and the parent's call
    id repeats across replies and turns, so two live runs under one
    parent id would share ``<parent id>/call_0``: the audit writer pairs a
    result with its call, an approval with its row, and a card with its
    waiting call by this id alone (review round 1).
    """
    return f"{tag.worker_id}/{model_id}"


# The result a call gets when its run ends before it does. The call may
# have partly run, as with a turn a restart cut (turn_seal.CUT_BY_RESTART).
NOT_FINISHED_STOPPED = (
    "Not finished: the worker was stopped during this call. It may have partly run; "
    "check before running it again."
)
# One stopped while its approval card was still open never ran.
NOT_RUN_AT_CARD = "Not run: the worker was stopped while this call waited for approval."


def _not_finished_failed(error: BaseException) -> str:
    return (
        f"Not finished: the worker failed during this call ({type(error).__name__}). "
        "It may have partly run; check before running it again."
    )


def _delivered() -> None:
    """A decision or a run's start needs no bookkeeping once it was delivered."""


async def deliver_whole(log: SessionEventLog, event: DaemonEvent, then: Callable[[], None]) -> None:
    """Add *event* to *log* so every subscriber sees it, then run *then*; a cancel waits.

    The log tells its subscribers in order, and the daemon's persistence is
    subscribed before the audit writer, so a cancel of the worker while
    persistence saved (or waited on its lock) stopped the add before the
    writer saw the event: a call that ran had no row (review round 2). The
    add runs as its own task, shielded from the caller's cancel; a cancel
    arriving meanwhile takes effect once the event reached every
    subscriber and *then* (the relay's bookkeeping) has run. Not delivered
    (the add itself failed): *then* is not run and the error propagates.
    """
    adding = asyncio.ensure_future(log.add(event))
    cancelled = False
    while not adding.done():
        try:
            await asyncio.shield(adding)
        except asyncio.CancelledError:
            cancelled = True
    if not adding.cancelled() and adding.exception() is None:
        then()
    if cancelled or adding.cancelled():
        raise asyncio.CancelledError
    adding.result()


class CallRelay:
    """One batch of a child's calls on the parent's log: each announced, each answered once.

    A result is relayed the moment its call ends, not when the batch does, so
    a run cancelled (``delegate_stop``, the turn's end stopping a background
    worker, a session cancel) or crashing mid-batch has still reported every
    call that ran. :meth:`settle` answers each call announced but never
    finished, so every announced call has exactly one ``tool_result``, and
    with it one audit row.
    """

    def __init__(self, parent: Session, dispatcher: ToolDispatcher, tag: WorkerTag) -> None:
        self._parent = parent
        self._dispatcher = dispatcher
        self._tag = tag
        #: Announced calls still owed a result, in call order.
        self._open: list[str] = []

    async def announce(self, items: Sequence[tuple[str, str, dict[str, Any]]]) -> None:
        """One ``tool_call`` on the parent's log per child call, before any runs."""
        for call_id, name, arguments in items:
            event = ToolCallEvent(
                session_id=self._parent.id,
                tool_call_id=call_id,
                name=name,
                # CU-08: the log and the screen get the length of typed text.
                arguments=mask_typed_text(name, arguments),
                decision_class=await _decision_class(
                    self._dispatcher, name, arguments, self._parent
                ),
                worker_id=self._tag.worker_id,
                parent_call_id=self._tag.parent_call_id,
                seq=1,
            )
            # Owed a result once every subscriber has it: before, a cancel
            # could leave it owed with no row to answer.
            await deliver_whole(self._parent.event_log, event, partial(self._open.append, call_id))

    async def report(self, r: ToolResult) -> None:
        """A child call's ``tool_result`` on the parent's log, as the loop writes its own."""
        if r.tool_call_id in self._open:  # else answered already: one result per call
            await self._emit(
                r.tool_call_id,
                status=r.status,
                output=r.output,
                truncated=r.truncated,
                error_code=r.error_code,
                diff=r.diff,
                allowed_by=list(r.allowed_by),
                hooks=list(r.hooks),
                check_code=r.check_code,
            )
        # A worker writes with the chat's own checkpointer, which says such a
        # thing once: untold here, the chat never hears it (TD-5573).
        for notice in (r.checkpoint_notice, r.memory_notice):
            if notice is not None:
                event = CheckpointNoticeEvent(
                    session_id=self._parent.id, code=notice.code, message=notice.message, seq=1
                )
                await deliver_whole(self._parent.event_log, event, lambda: None)

    async def settle(self, error: BaseException) -> None:
        """Answer each call the batch left open when *error* ended it.

        A stopped call whose approval card was still open is answered
        ``approval_stopped``: nobody approved it and it never ran. One that
        was running (approved, or needing no approval) is ``cancelled``, so
        Activity keeps an approval the person gave (review round 3).
        """
        stopped = isinstance(error, asyncio.CancelledError)
        while self._open:
            call_id = self._open[0]
            if stopped and self._parent.take_cut_card(call_id):
                output, code = NOT_RUN_AT_CARD, "approval_stopped"
            elif stopped:
                output, code = NOT_FINISHED_STOPPED, "cancelled"
            else:
                output, code = _not_finished_failed(error), "worker_failed"
            await self._emit(call_id, status="error", output=output, error_code=code)

    async def _emit(self, call_id: str, **fields: Any) -> None:
        """One result, delivered whole; the call is answered only once it was."""
        event = ToolResultEvent(
            session_id=self._parent.id,
            tool_call_id=call_id,
            worker_id=self._tag.worker_id,
            parent_call_id=self._tag.parent_call_id,
            seq=1,
            **fields,
        )
        await deliver_whole(self._parent.event_log, event, partial(self._open.remove, call_id))


def relay_decisions(child: Session, parent: Session, tag: WorkerTag) -> None:
    """Copy each ledger decision the child's calls log onto the parent's log, tagged."""

    async def relay(event: DaemonEvent, log: SessionEventLog) -> None:
        if not isinstance(event, DecisionLogged):
            return
        tagged = event.model_copy(
            update={
                "session_id": parent.id,
                "worker_id": tag.worker_id,
                "parent_call_id": tag.parent_call_id,
            }
        )
        await deliver_whole(parent.event_log, tagged, _delivered)

    child.event_log.subscribe(relay)
