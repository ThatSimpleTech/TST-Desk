"""Fold a long turn's older steps into one note (TD-5460).

Compaction (TD-405) cuts only between user turns, and the in-turn trim
(TD-5178) starts only at the compaction budget. A request that runs for
hours is one turn, so every call re-sent every step the turn had taken:
one such turn sent a median of 427K tokens a call, and with the reply
length held equal the model answered about three times slower past 600K
than under 200K.

Past the fold point (``compaction.fold_at_tokens``, default 200,000, or
half the compaction budget when that is lower), the turn's older steps
become one system note after the user's message. It keeps what the model
needs to carry on: its goal, its task list where the request does not end
with it (``task_list.fold_summary``), the plan the user approved, what the
model wrote along the way (cut to fit), and the files the folded steps
read or changed, by path. The latest steps stay word for word. A message
the person sent mid-turn (TD-5112) is never folded: it moves up, in order,
between the request and the note, because chat history and "edit a
message" number the person's messages. A fold rewrites the prompt once,
so the host reads it once more in full; every later call is shorter.

On the call that first reaches ``PRE_FOLD_SHARE`` of the fold point, the
newest tool result gets a short note asking the model to put what it must
keep into its task list, so the fold costs nothing it still needs.

The trigger is the app's own estimate of the request (``estimate_tokens``
with the calibrated counter), the same figure the gauge shows. The
calibration learns from text-only calls only (``loop._calibration_observer``),
so the smaller prompt counts some hosts report for a request that carries
an image do not lower it.

The note is a system message: ``wire_messages`` (TD-5142) moves it into
the request's first system message, so a strict chat template still sees
one. A fold that would free little is skipped: it needs ``FOLD_MIN_STEPS``
older steps worth ``FOLD_MIN_SHARE`` of the fold point.

On a small window the text around the turn (the system prompt, the tools,
the summary of a long chat, the todo list) can take more than half of the
budget. The steps then have less room than the fold point, and shares of
the point would keep as much as the room holds: every new result was cut
to a stub as it arrived, and the model fetched it again (TD-5576). So
once the in-turn trim had to cut in a turn, and the steps have less room
than the fold point (``steps_room``), all three measures are taken from
the room. A turn that was never trimmed folds as it always did.
"""

from __future__ import annotations

import asyncio
import json
import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from .compaction import budget_threshold, estimate_tokens
from .compaction_text import FOLD_HEADER, FOLD_NOTES, is_fold
from .config import TierConfig
from .context.calibration import scale_tokens
from .context.tokens import TokenCounter
from .logging import get_logger
from .protocol import ContextCompacted
from .provider import (
    ChatMessage,
    MessageContent,
    ToolDefinition,
    content_as_text,
    turn_start_index,
)

if TYPE_CHECKING:
    from .session import Session

log = get_logger("tstd.turn_fold")

#: The latest steps a fold keeps word for word, at most.
FOLD_KEEP_STEPS = 12
#: ...and at least, whatever their size: the model is acting on them.
FOLD_KEEP_MIN_STEPS = 2
#: Past the minimum, kept steps stop at this share of the fold point, so
#: the turn lands well under it and the next fold is far off.
FOLD_KEEP_SHARE = 0.5
#: A fold needs this many older steps...
FOLD_MIN_STEPS = 4
#: ...worth this share of the fold point: a rebuild that frees less
#: than that is not worth the host reading the prompt again.
FOLD_MIN_SHARE = 0.25
#: ...and in a small room at least this: one result the trim has cut.
FOLD_MIN_TOKENS = 250
#: The share of the fold point at which the model is told a fold is coming.
PRE_FOLD_SHARE = 0.9
#: What the model wrote along the way: each reply cut to this...
_NOTE_CHARS = 400
#: ...and the newest ones kept within this.
_NOTES_MAX_CHARS = 4_000
#: Files named, newest first.
_FILES_MAX = 40
#: The built-in tools whose ``path`` is a file the model read or changed.
_FILE_TOOLS = frozenset({"fs_read", "fs_write", "fs_edit"})

PRE_FOLD_NOTE = (
    "[TST Desk: this turn is nearing {point:,} tokens. Soon its older steps will be "
    "folded into a short note to keep it fast, and only the latest steps will stay "
    "word for word. Before your next step, put anything from them you still need "
    "(measurements, decisions, what did not work) into your task list with task_list.]"
)


@dataclass
class FoldState:
    """One turn's folding. The loop starts a fresh one with each turn."""

    #: The model was told a fold is coming and the fold has not happened.
    noted: bool = False
    folds: int = 0
    #: The in-turn trim had to cut: nothing else made the turn fit (TD-5576).
    trimmed: bool = False
    #: Steps folded so far, across every fold of the turn.
    steps: int = 0
    notes: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class FoldPlan:
    """Where a fold cuts: ``messages[body:cut]`` goes, ``cut`` onward stays."""

    #: The turn's user message.
    start: int
    #: The first message after it, the person's mid-turn messages a fold
    #: moved up, and the turn's earlier fold note.
    body: int
    #: The first kept message, an assistant step.
    cut: int
    steps: int
    span_tokens: int


def fold_point(fold_at_tokens: int, tier: TierConfig) -> int | None:
    """The prompt estimate at which a turn folds, or None when folding is off."""
    if fold_at_tokens <= 0:
        return None
    return max(1, min(fold_at_tokens, budget_threshold(tier) // 2))


def _tokens(messages: Sequence[ChatMessage], counter: TokenCounter) -> int:
    return estimate_tokens(list(messages), counter)[0]


def _steps_start(messages: Sequence[ChatMessage]) -> int | None:
    """Where the running turn's own steps begin, or None without a turn.

    After its user message, the person's mid-turn messages a fold moved
    up, and the turn's earlier fold note.
    """
    start = turn_start_index(messages)
    if start >= len(messages) or messages[start].role != "user":
        return None
    body = start + 1
    while body < len(messages) and (messages[body].role == "user" or is_fold(messages[body])):
        body += 1
    return body


def steps_room(
    messages: Sequence[ChatMessage], request_tokens: int, tier: TierConfig, counter: TokenCounter
) -> int | None:
    """The tokens of the budget that the running turn's steps can take.

    *request_tokens* is the estimate of the request as it is sent: the
    tools and the pinned todo list count, though neither is in *messages*.
    None when the rest of the request is too large for the window without
    any step: no fold helps there.
    """
    body = _steps_start(messages)
    steps = 0 if body is None else _tokens(messages[body:], counter)
    rest = request_tokens - steps
    if rest >= tier.context_window - tier.max_output_tokens:
        return None
    return max(1, budget_threshold(tier) - rest)


def plan_fold(
    messages: Sequence[ChatMessage],
    point: int,
    counter: TokenCounter,
    room: int | None = None,
) -> FoldPlan | None:
    """The fold this turn could take now, or None when it would not pay.

    A step opens at an assistant message and runs to the next one, so a
    call is never parted from its results. With less *room* for the steps
    than *point* (TD-5576), what a fold keeps and what it must free shrink
    with it, down to ``FOLD_MIN_TOKENS``.
    """
    min_steps = FOLD_MIN_STEPS
    min_tokens = point * FOLD_MIN_SHARE
    if room is not None and room < point:
        min_steps = max(1, math.ceil(FOLD_MIN_STEPS * room / point))
        point = room
        min_tokens = max(point * FOLD_MIN_SHARE, scale_tokens(counter, FOLD_MIN_TOKENS))
    start = turn_start_index(messages)
    body = _steps_start(messages)
    if body is None:
        return None
    opens = [i for i in range(body, len(messages)) if messages[i].role == "assistant"]
    cut = len(messages)
    kept_tokens = 0
    for kept, index in enumerate(reversed(opens)):
        if kept >= FOLD_KEEP_STEPS:
            break
        step_tokens = _tokens(messages[index:cut], counter)
        if kept >= FOLD_KEEP_MIN_STEPS and kept_tokens + step_tokens > point * FOLD_KEEP_SHARE:
            break
        kept_tokens += step_tokens
        cut = index
    steps = sum(1 for index in opens if index < cut)
    if steps < min_steps:
        return None
    span_tokens = _tokens(messages[body:cut], counter)
    if span_tokens < min_tokens:
        return None
    return FoldPlan(start=start, body=body, cut=cut, steps=steps, span_tokens=span_tokens)


def _with_note(content: MessageContent | None, note: str) -> MessageContent:
    if content is None or isinstance(content, str):
        return f"{content or ''}\n\n{note}"
    return [*content, {"type": "text", "text": note}]


def announce_fold(messages: list[ChatMessage], point: int) -> bool:
    """Put the coming-fold note on the newest tool result; False if there is none.

    That result has not been sent yet, so the note costs the host's cache
    nothing.
    """
    if not messages or messages[-1].role != "tool":
        return False
    last = messages[-1]
    note = PRE_FOLD_NOTE.format(point=point)
    messages[-1] = ChatMessage(
        role="tool", content=_with_note(last.content, note), tool_call_id=last.tool_call_id
    )
    return True


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + "…"


def _paths(messages: Sequence[ChatMessage]) -> list[str]:
    """Files the file tools named in *messages*, newest first, once each."""
    found: list[str] = []
    for message in reversed(messages):
        for call in reversed(message.tool_calls or []):
            function = call.function
            if function is None or function.name not in _FILE_TOOLS:
                continue
            try:
                args = json.loads(function.arguments or "{}")
            except json.JSONDecodeError:
                continue
            path = args.get("path") if isinstance(args, dict) else None
            if isinstance(path, str) and path.strip() and path not in found:
                found.append(path)
    return found


def gather(span: Sequence[ChatMessage], state: FoldState, steps: int) -> None:
    """Add what *span* holds that the note keeps to *state*."""
    for message in span:
        if message.role == "assistant":
            said = " ".join(content_as_text(message.content).split())
            if said:
                state.notes.append(_cut(said, _NOTE_CHARS))
    newest = _paths(span)
    state.files = [*newest, *(f for f in state.files if f not in newest)][:_FILES_MAX]
    state.steps += steps


def _kept_notes(notes: Sequence[str]) -> list[str]:
    """The newest notes within ``_NOTES_MAX_CHARS``, oldest first."""
    kept: list[str] = []
    total = 0
    for note in reversed(notes):
        if kept and total + len(note) > _NOTES_MAX_CHARS:
            break
        kept.append(note)
        total += len(note)
    kept.reverse()
    left_out = len(notes) - len(kept)
    return ([f"({left_out} earlier replies left out)"] if left_out else []) + kept


def fold_text(state: FoldState, summary: str, plan: str = "", failed: str = "") -> str:
    """The note that stands for every step folded so far. *failed*: the commands that still
    fail (TD-5597)."""
    parts = [
        f"{FOLD_HEADER} ({state.steps} step{'' if state.steps == 1 else 's'})\n"
        "To keep this turn fast, the older steps of the current request were folded into "
        "this note. The request and every message the user sent during it are unchanged, "
        "and the latest steps follow word for word."
    ]
    if summary:
        parts.append(summary)
    if plan:
        parts.append(plan)
    if failed:
        parts.append(failed)
    if state.notes:
        parts.append(
            f"{FOLD_NOTES}\n" + "\n".join(f"- {note}" for note in _kept_notes(state.notes))
        )
    if state.files:
        parts.append(
            "Files the folded steps read or changed, newest first. They are on disk: "
            "read one again with fs_read when you need it.\n"
            + "\n".join(f"- {path}" for path in state.files)
        )
    return "\n\n".join(parts)


def apply_fold(
    messages: list[ChatMessage],
    plan: FoldPlan,
    state: FoldState,
    summary: str,
    pinned: str = "",
    failed: str = "",
) -> int:
    """Fold ``messages[plan.body:plan.cut]`` into the note; return messages removed.

    The person's mid-turn messages, those an earlier fold moved up and
    those in the span, stay whole and in order between the request and
    the note. A done-check's feedback is the app's, so it folds.
    """
    head = messages[plan.start + 1 : plan.body]
    span = messages[plan.body : plan.cut]
    earlier = [m for m in head if is_fold(m)]
    if earlier and state.folds == 0:
        # A note this turn's state never wrote (a turn's folds all run in
        # one loop, so this is defensive): keep its text, not lose it.
        said = " ".join(content_as_text(earlier[-1].content).split())
        state.notes.append(_cut(said, _NOTES_MAX_CHARS // 2))
    moved = [m for m in span if m.role == "user" and not m.check]
    words = [m for m in head if not is_fold(m)] + moved
    gather(span, state, plan.steps)
    note = ChatMessage(role="system", content=fold_text(state, summary, pinned, failed))
    messages[plan.start + 1 : plan.cut] = [*words, note]
    state.folds += 1
    state.noted = False
    return len(span) - len(moved)


async def fold_long_turn(
    session: Session,
    messages: list[ChatMessage],
    tier: str,
    tier_cfg: TierConfig,
    counter: TokenCounter,
    tools: Sequence[ToolDefinition] | None,
    *,
    fold_at_tokens: int,
    pinned_tokens: int = 0,
) -> None:
    """Fold the running turn's older steps once the prompt passes the fold point.

    Run by ``_fit_prompt`` after compaction and before the in-turn trim.
    *pinned_tokens* is what the request adds afterwards: the todo list.
    """
    point = fold_point(fold_at_tokens, tier_cfg)
    if point is None:
        return
    tokens_before, method = estimate_tokens(messages, counter, tools)
    if tokens_before < point * PRE_FOLD_SHARE:
        return
    state = session.turn_fold
    room = None
    if state.trimmed and tokens_before >= budget_threshold(tier_cfg) * PRE_FOLD_SHARE:
        room = steps_room(messages, tokens_before + pinned_tokens, tier_cfg, counter)
    plan = plan_fold(messages, point, counter, room)
    if plan is None:
        return
    if not state.noted and announce_fold(messages, point):
        state.noted = True
        log.info(
            "turn fold announced",
            extra={
                "extra_fields": {
                    "session_id": session.id,
                    "tier": tier,
                    "fold_point": point,
                    "tokens": tokens_before,
                }
            },
        )
        return
    if tokens_before < point:
        return
    # Imported here: the plan module reaches the session's.
    from .failed_commands import failed_commands_text
    from .plan_review import plan_carry_text
    from .task_list import fold_summary

    # A plan another job left open is no order for this turn.
    loop = session.todo_loop
    approved = plan_carry_text(session) if loop is None or loop.owns_plan else ""
    failed = await asyncio.to_thread(failed_commands_text, session)
    removed = apply_fold(messages, plan, state, fold_summary(session), approved, failed)
    tokens_after, _ = estimate_tokens(messages, counter, tools)
    await session.conversation_changed()
    await session.event_log.add(
        ContextCompacted(
            session_id=session.id,
            dropped_messages=removed,
            kept_messages=len(messages),
            tokens_before=tokens_before,
            tokens_after=tokens_after,
            trigger="fold",
            seq=1,  # overwritten by the event log
        )
    )
    log.info(
        "long turn folded",
        extra={
            "extra_fields": {
                "session_id": session.id,
                "tier": tier,
                "fold_point": point,
                "steps_folded": plan.steps,
                "messages_removed": removed,
                "folds_this_turn": state.folds,
                "tokens_before": tokens_before,
                "tokens_after": tokens_after,
                "counter_method": method,
            }
        },
    )
