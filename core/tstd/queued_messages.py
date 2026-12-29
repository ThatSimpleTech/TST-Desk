"""Queued user messages outlive a restart (TD-5155).

A message the daemon accepted is the daemon's to keep (TD-5019). The
loop's queue lives in memory, so every message waiting for it is also in
``sessions/<id>/queued.json`` before the send returns, and leaves once the
conversation and its ``user_turn`` are saved, in that order. Both have the
message's own id, so a stop in between is settled on restore: a message
whose turn is in the log already ran, and one that only the conversation has
gets its line in the log, when the turn goes on (TD-5587).

What a restart finds is brought back *held*: logged as ``queued_messages``
and sent only when the person picks Send (AGENTS §2.3, TD-5018). What came
while TST Desk was about to restart begins by itself (TD-5603). Image
bytes are never written here. A held message keeps its text, counts the
images it lost, and tells the model they were dropped.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from pydantic import TypeAdapter, ValidationError

from .local_time import SentAt, known_zone
from .logging import get_logger
from .protocol import (
    DaemonEvent,
    LineCommentAnchor,
    QueuedMessages,
    RunPermissions,
    RunRule,
    SteerPoint,
    TurnAttachment,
    UserTurn,
)
from .provider import ChatMessage
from .session import QueuedUserMessage, Session

log = get_logger("tstd.queued_messages")

_ANCHORS: TypeAdapter[list[LineCommentAnchor]] = TypeAdapter(list[LineCommentAnchor])
_CHIPS: TypeAdapter[list[TurnAttachment]] = TypeAdapter(list[TurnAttachment])
_RULES: TypeAdapter[list[RunRule]] = TypeAdapter(list[RunRule])


def dropped_note(count: int) -> str:
    """What the model reads in place of images a restart did not keep."""
    noun = "image" if count == 1 else "images"
    verb = "was" if count == 1 else "were"
    return f"[{count} attached {noun} did not survive a TST Desk restart and {verb} not sent.]"


def _flatten(provider: str | list[dict[str, Any]]) -> tuple[str, int]:
    """Provider content as text, and how many image parts it had."""
    if isinstance(provider, str):
        return provider, 0
    texts = [str(p.get("text", "")) for p in provider if p.get("type") == "text"]
    images = sum(1 for p in provider if p.get("type") != "text")
    text = "\n\n".join(t for t in texts if t)
    if images:
        note = dropped_note(images)
        text = f"{text}\n\n{note}" if text else note
    return text, images


def queue_rows(messages: Sequence[QueuedUserMessage]) -> list[dict[str, Any]]:
    """The queue file's rows: text only, with dropped images counted."""
    rows: list[dict[str, Any]] = []
    for message in messages:
        text, images = _flatten(message.provider)
        rows.append(
            {
                "id": message.id,
                "display": message.display,
                "provider": text,
                "images_dropped": message.images_dropped + images,
            }
        )
        # TD-5132: a held message keeps its diff comments, so the turn it
        # starts after a restart still carries them.
        if message.line_comments:
            rows[-1]["line_comments"] = [c.model_dump() for c in message.line_comments]
        # CHAT-02: the typed text and chips, so a held message's turn still
        # shows them instead of the folded copy.
        if message.typed is not None:
            rows[-1]["typed"] = message.typed
        if message.autonomy_step:
            rows[-1]["autonomy_step"] = True
        if message.came_in_hold:
            rows[-1]["came_in_hold"] = True
        if message.sent is not None:
            rows[-1]["sent"] = {"at": message.sent.at.isoformat(), "zone": message.sent.zone}
        if message.attachments:
            rows[-1]["attachments"] = [a.model_dump() for a in message.attachments]
        # TD-5161: a restart drops a run's allow rules (they would widen the
        # gate for a person's later Send) but keeps its deny rules: dropping
        # those widens it too, so a write the run refused would run unasked.
        perms = message.run_permissions
        if perms is not None and perms.deny:
            rows[-1]["deny"] = [rule.model_dump() for rule in perms.deny]
    return rows


class _Unreadable(Exception):
    """A held row's deny rules could not be read back."""


def _held_permissions(row: dict[str, Any]) -> RunPermissions | None:
    """A row's kept deny rules, or None. Raises :class:`_Unreadable`."""
    raw = row.get("deny")
    if raw is None:
        return None
    try:
        return RunPermissions(deny=_RULES.validate_python(raw))
    except ValidationError:
        raise _Unreadable from None


def _line_comments(row: dict[str, Any]) -> list[LineCommentAnchor] | None:
    """A row's diff comments; a malformed list is dropped, the text stays."""
    raw = row.get("line_comments")
    if raw is None:
        return None
    try:
        return _ANCHORS.validate_python(raw) or None
    except ValidationError:
        log.warning("dropping malformed queued line comments")
        return None


def _attachments(row: dict[str, Any]) -> list[TurnAttachment] | None:
    """A row's chips (CHAT-02); a malformed list is dropped, the text stays."""
    raw = row.get("attachments")
    if raw is None:
        return None
    try:
        return _CHIPS.validate_python(raw) or None
    except ValidationError:
        log.warning("dropping malformed queued attachment chips")
        return None


def _sent(row: dict[str, Any]) -> SentAt | None:
    """When a row's message was sent (TD-5534); a malformed one is dropped."""
    raw = row.get("sent")
    if raw is None:
        return None
    try:
        return SentAt(datetime.fromisoformat(raw["at"]).astimezone(UTC), known_zone(raw["zone"]))
    except (TypeError, KeyError, ValueError, AttributeError):
        log.warning("dropping malformed queued message time")
        return None


def messages_from_rows(rows: Sequence[dict[str, Any]]) -> list[QueuedUserMessage]:
    """Rows back as messages. A row missing a field is skipped and logged."""
    messages: list[QueuedUserMessage] = []
    for row in rows:
        ident, display, provider = row.get("id"), row.get("display"), row.get("provider")
        dropped = row.get("images_dropped", 0)
        if not (
            isinstance(ident, str)
            and ident
            and isinstance(display, str)
            and isinstance(provider, str)
            and isinstance(dropped, int)
            and dropped >= 0
        ):
            log.warning("dropping malformed queued message")
            continue
        try:
            permissions = _held_permissions(row)
        except _Unreadable:
            # Fail closed: without its deny rules the message would run
            # under a wider gate than the person sent it with.
            log.warning("dropping queued message whose deny rules are unreadable")
            continue
        messages.append(
            QueuedUserMessage(
                display=display,
                provider=provider,
                id=ident,
                images_dropped=dropped,
                line_comments=_line_comments(row),
                run_permissions=permissions,
                typed=row["typed"] if isinstance(row.get("typed"), str) else None,
                attachments=_attachments(row),
                autonomy_step=row.get("autonomy_step") is True,
                came_in_hold=row.get("came_in_hold") is True,
                sent=_sent(row),
            )
        )
    return messages


def not_in_the_log(
    rows: Sequence[dict[str, Any]],
    events: Sequence[DaemonEvent],
    conversation: Sequence[ChatMessage],
) -> list[QueuedUserMessage]:
    """The queue file's messages that the agent has and the chat does not show yet: TST Desk
    stopped between the two (TD-5587)."""
    logged = {e.turn_id for e in events if isinstance(e, UserTurn)}
    given = {m.turn_id for m in conversation if m.turn_id is not None} - logged
    return [m for m in messages_from_rows(rows) if m.id in given]


def missing_lines(
    session_id: str,
    unlogged: Sequence[QueuedUserMessage],
    conversation: Sequence[ChatMessage],
    *,
    turn_id: str,
    step: int,
) -> list[UserTurn]:
    """The ``user_turn`` that each of *unlogged* would have got. *turn_id* is the turn that
    goes on, *step* the model calls it had made: a message joined it, or began it."""
    lines: list[UserTurn] = []
    for queued in unlogged:
        at = next(i for i, m in enumerate(conversation) if m.turn_id == queued.id)
        point: SteerPoint | None = None
        if conversation[at].steer:
            before = at - 1
            while before > 0 and conversation[before].steer:
                before -= 1
            read: list[str] = []
            while before > 0 and conversation[before].role == "tool":
                read.insert(0, conversation[before].tool_call_id or "")
                before -= 1
            point = SteerPoint(turn_id=turn_id, step=step, after_tool_call_ids=read)
        lines.append(
            UserTurn(
                session_id=session_id,
                turn_id=queued.id,
                content=queued.display,
                steer=point,
                run_permissions=queued.run_permissions if point is None else None,
                line_comments=queued.line_comments,
                typed=queued.typed,
                attachments=queued.attachments,
                seq=1,
            )
        )
    return lines


async def restore_queue(
    sess: Session, rows: Sequence[dict[str, Any]], events: Sequence[DaemonEvent]
) -> list[QueuedUserMessage]:
    """Hold what the last daemon left queued, and log the list (TD-5155).

    What came while that daemon was about to restart is not held: it is returned, for
    :meth:`Session.follow_turn` (TD-5603).

    Runs after the persist hooks are attached. A message whose
    ``user_turn`` is in *events* already started, so it is not held again.
    The list is logged when anything is held, and also when the log's
    last list named messages that are gone, so a replay never shows a row
    the daemon no longer has.
    """
    started = {e.turn_id for e in events if isinstance(e, UserTurn)}
    left = [m for m in messages_from_rows(rows) if m.id not in started]
    held = [m for m in left if not m.came_in_hold]
    follow = [m for m in left if m.came_in_hold]
    if rows:
        await sess.restore_queue(held, follow)
    last = next((e for e in reversed(events) if isinstance(e, QueuedMessages)), None)
    if held or (last is not None and last.messages):
        await sess.log_held_messages()
    if held:
        log.info(
            "held queued messages after restart",
            extra={"extra_fields": {"session_id": sess.id, "held": len(held)}},
        )
    return follow


async def keep_held_visible(sess: Session) -> None:
    """Log the held list again when the log window no longer has it.

    The event log keeps the newest events only, so a long session can
    trim the last ``queued_messages`` away while messages are still held.
    A window attaching then would not see them.
    """
    if not sess.held_messages:
        return
    if any(isinstance(e, QueuedMessages) for e in sess.event_log.all_events):
        return
    await sess.log_held_messages()
