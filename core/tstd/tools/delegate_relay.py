"""A child's tool calls, relayed onto its parent's event log (TD-5423).

A ``delegate``, ``workflow`` task or checker child runs on a transient
session nobody attaches to, so before TD-5423 its tool calls reached no
window and no audit row: only the capped transcript on the parent's
``tool_result`` said what it did. Now each call is announced on the
parent's log before it runs, classified as the parent loop classifies its
own (the dispatcher's gate decides again when it runs), its result follows
it, and a decision the ledger logged for it is copied across. Every one
carries ``worker_id`` (this child's run) and ``parent_call_id`` (the
``delegate`` or ``workflow`` call that started it).

The parent's log is the audit record: the writer subscribed to it records
the calls in ``tool_calls`` and ``decisions`` with the two ids, and an
approval the call waited on is written with the call's own row, because
the call is already waiting under its id when the card is decided. A
window attached to the parent nests them under the delegate or workflow
row. They are the same events the parent's own calls make, with two more
fields: nothing else reaches a phone or a notification.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from ..protocol import DaemonEvent, DecisionLogged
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


async def _decision_class(
    dispatcher: ToolDispatcher, name: str, arguments: dict[str, Any]
) -> Literal["A", "B", "C"] | None:
    """The class the event carries, worked out as the parent loop does for its own calls."""
    tool = dispatcher.registry.get(name)
    if tool is None or dispatcher.classifier is None:
        return None
    joined = canonicalize_path_fields(tool, arguments, dispatcher.path_guard)
    found = await dispatcher.classifier.classify(build_decision_request(tool, joined))
    return None if found.decision_class is None else found.decision_class.value


async def announce_calls(
    parent: Session,
    dispatcher: ToolDispatcher,
    tag: WorkerTag,
    items: Sequence[tuple[str, str, dict[str, Any]]],
) -> None:
    """One ``tool_call`` on the parent's log per child call, before any runs."""
    for call_id, name, arguments in items:
        await parent.event_log.add(
            ToolCallEvent(
                session_id=parent.id,
                tool_call_id=call_id,
                name=name,
                # CU-08: the log and the screen get the length of typed text.
                arguments=mask_typed_text(name, arguments),
                decision_class=await _decision_class(dispatcher, name, arguments),
                worker_id=tag.worker_id,
                parent_call_id=tag.parent_call_id,
                seq=1,
            )
        )


async def report_results(parent: Session, tag: WorkerTag, results: Sequence[ToolResult]) -> None:
    """Each child call's ``tool_result`` on the parent's log, as the loop writes its own."""
    for r in results:
        await parent.event_log.add(
            ToolResultEvent(
                session_id=parent.id,
                tool_call_id=r.tool_call_id,
                status=r.status,
                output=r.output,
                truncated=r.truncated,
                error_code=r.error_code,
                diff=r.diff,
                allowed_by=list(r.allowed_by),
                hooks=list(r.hooks),
                worker_id=tag.worker_id,
                parent_call_id=tag.parent_call_id,
                seq=1,
            )
        )


def relay_decisions(child: Session, parent: Session, tag: WorkerTag) -> None:
    """Copy each ledger decision the child's calls log onto the parent's log, tagged."""

    async def relay(event: DaemonEvent, log: SessionEventLog) -> None:
        if not isinstance(event, DecisionLogged):
            return
        await parent.event_log.add(
            event.model_copy(
                update={
                    "session_id": parent.id,
                    "worker_id": tag.worker_id,
                    "parent_call_id": tag.parent_call_id,
                }
            )
        )

    child.event_log.subscribe(relay)
