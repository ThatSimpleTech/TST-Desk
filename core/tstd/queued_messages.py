"""Queued user messages outlive a restart (TD-5155).

A message the daemon accepted is the daemon's to keep (TD-5019). The
loop's queue lives in memory, so every message waiting for it is also in
``sessions/<id>/queued.json`` before the send returns, and leaves once the
conversation and its ``user_turn`` are saved, in that order. Both have the
message's own id, so a stop in between is settled on restore: a message
whose turn is in the log already ran, and one that only the conversation has
gets its line in the log, when the turn goes on (TD-5587).

When the turn that a restart cut goes on by itself, the messages that waited
behind it follow it, as they would have without the restart (TD-5587). So do
those that waited between two turns, when nothing was cut. After a
Stop, a pause or a second crash, and when a cut turn cannot go on, they come back
*held*: logged as ``queued_messages`` and sent only when the person picks Send
(AGENTS §2.3, TD-5018). A held one stays held until then, whatever comes after.
What came while TST Desk was about to restart begins by itself in any case
(TD-5603).

The pictures of a message are in a file of their own beside the queue, written
once (``SessionPersist.save_queue``). A message whose pictures are not there any
more keeps its text, counts them, and tells the model that they were dropped.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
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
    SessionState,
    SteerPoint,
    TurnAttachment,
    TurnComplete,
    UserTurn,
)
from .provider import ChatMessage
from .session import TERMINAL_STATES, QueuedUserMessage, Session
from .turn_seal import SHUTDOWN_REASON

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
    """The queue file's rows. ``parts`` has a message with its pictures, which the file
    itself does not get: there it is text only, with the pictures counted as dropped."""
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
        if images:
            rows[-1]["parts"] = message.provider
        # TD-5587: which ones wait for Send, which are for the running turn, and which
        # came from a ``tst run`` that has ended with the engine.
        if message.held:
            rows[-1]["held"] = True
        if message.steer_into is not None:
            rows[-1]["joins"] = message.steer_into
        if not message.wait_for_server:
            rows[-1]["command"] = True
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


def _with_pictures(row: dict[str, Any], provider: str, dropped: int) -> tuple[Any, int]:
    """A row's message as the model gets it, and how many of its pictures are lost."""
    parts = row.get("parts")
    if not isinstance(parts, list) or not all(isinstance(part, dict) for part in parts):
        return provider, dropped
    images = _flatten(parts)[1]
    return (parts, dropped - images) if 0 < images <= dropped else (provider, dropped)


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
        content, dropped = _with_pictures(row, provider, dropped)
        joins = row.get("joins")
        messages.append(
            QueuedUserMessage(
                display=display,
                provider=content,
                id=ident,
                images_dropped=dropped,
                line_comments=_line_comments(row),
                run_permissions=permissions,
                typed=row["typed"] if isinstance(row.get("typed"), str) else None,
                attachments=_attachments(row),
                autonomy_step=row.get("autonomy_step") is True,
                came_in_hold=row.get("came_in_hold") is True,
                sent=_sent(row),
                held=row.get("held") is True,
                steer_into=joins if isinstance(joins, str) else None,
                wait_for_server=row.get("command") is not True,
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


def _stood_in(events: Sequence[DaemonEvent]) -> str:
    """The state that the chat was in when TST Desk stopped."""
    # A quit logs its own cancel on top of it.
    states = (
        e.state
        for e in reversed(events)
        if isinstance(e, SessionState) and e.reason != SHUTDOWN_REASON
    )
    return next(states, "")


def nobody_paused(events: Sequence[DaemonEvent]) -> bool:
    """Whether the turn was not paused when TST Desk stopped. *events* are those before."""
    return _stood_in(events) != "paused"


def waited_between_turns(
    rows: Sequence[dict[str, Any]], events: Sequence[DaemonEvent], *, engine: str | None
) -> bool:
    """Whether a message of the queue file begins by itself although no turn was cut (TD-5587).

    TST Desk stopped after a turn's end, or before the first turn, and the message would have
    been next. Not after a Stop, in a paused chat or in one that had ended: there all wait.
    A chat with Grok gets text alone. A message that had pictures waits there, and so does
    what came behind it.
    """
    if engine == "grok" and any(row.get("images_dropped") for row in rows):
        return False
    ended = next((e for e in reversed(events) if isinstance(e, TurnComplete)), None)
    if ended is not None and ended.error_code == "stopped":
        return False
    if _stood_in(events) in {"paused", *TERMINAL_STATES}:
        return False
    shown = _shown_as_held(events)
    return any(_would_begin(message, shown) for message in messages_from_rows(rows))


def _shown_as_held(events: Sequence[DaemonEvent]) -> set[str]:
    """The ids that the log's last list shows as waiting for Send."""
    last = next((e for e in reversed(events) if isinstance(e, QueuedMessages)), None)
    return {m.queued_id for m in last.messages} if last is not None else set()


def _would_begin(message: QueuedUserMessage, shown_as_held: set[str]) -> bool:
    """Whether nobody has to send it. A ``tst run`` has ended with the engine."""
    theirs = message.wait_for_server and message.run_permissions is None
    return theirs and not message.held and message.id not in shown_as_held


async def restore_queue(
    sess: Session,
    rows: Sequence[dict[str, Any]],
    events: Sequence[DaemonEvent],
    *,
    goes_on: bool = False,
) -> list[QueuedUserMessage]:
    """Take over what the last daemon left queued (TD-5155). Returns the messages that
    begin by themselves, for :meth:`Session.follow_turn`; the others are held.

    *goes_on*: the turn that was cut goes on and nobody has to let it, or none was cut and
    nobody had stopped the chat (TD-5587). What was held before stays held, and so does what
    a ``tst run`` sent. What came while that daemon was about to restart is never held
    (TD-5603).

    Runs after the persist hooks are attached. A message whose
    ``user_turn`` is in *events* already started, so it is not held again.
    The list is logged when anything is left, and also when the log's
    last list named messages that are gone, so a replay never shows a row
    the daemon no longer has.
    """
    if sess.engine == "grok":  # it is sent the text, so its pictures are lost
        rows = [{name: value for name, value in row.items() if name != "parts"} for row in rows]
    started = {e.turn_id for e in events if isinstance(e, UserTurn)}
    last = next((e for e in reversed(events) if isinstance(e, QueuedMessages)), None)
    named = _shown_as_held(events)
    followed = last is not None and bool(last.following)
    held: list[QueuedUserMessage] = []
    follow: list[QueuedUserMessage] = []
    for message in messages_from_rows(rows):
        if message.id in started:
            continue
        if (goes_on and _would_begin(message, named)) or message.came_in_hold:
            follow.append(message if goes_on else replace(message, steer_into=None))
        else:
            held.append(replace(message, held=True, steer_into=None, wait_for_server=True))
    if rows:
        await sess.restore_queue(held, follow)
    if held or named or followed or sess.following_messages:
        await sess.log_held_messages()
    if held or follow:
        log.info(
            "queued messages after a restart",
            extra={
                "extra_fields": {
                    "session_id": sess.id,
                    "held": len(held),
                    "follow": len(follow),
                }
            },
        )
    return follow


async def keep_held_visible(sess: Session) -> None:
    """Log what a restart left again when the log window no longer has it.

    The event log keeps the newest events only, so a long session can
    trim the last ``queued_messages`` away while messages still wait.
    A window attaching then would not see them.
    """
    if not (sess.held_messages or sess.following_messages):
        return
    if any(isinstance(e, QueuedMessages) for e in sess.event_log.all_events):
        return
    await sess.log_held_messages()
