"""Follow through on a reply that says it will go on (TD-5428).

An interactive turn ends on a reply with no tool call. When that reply
announces a next step (``follow_through.py``), the model is asked one
tool-free question with the progress guard's labels:

- ``CONTINUE``, or a tool call: the same turn goes on with tools;
- ``DONE``: that text replaces the reply, unless it only says the reply again;
- ``BLOCKED``: what the model needs is added under the reply;
- an empty or step-less answer, a repeated step, a failed call, an answer cut
  off at the token limit, or a text answer with no label: the reply stays.

The turn ends marked as stopped short when the reply stays, or when the
text shown in its place or under it still announces a next step. The reply
is never shown twice: a ``BLOCKED`` answer that repeats it replaces it.

There is no per-turn limit (the owner: "If there is work still to do then
it should not stop and just do it"): every stop that announces a step is
nudged, and neither the nudges nor the progress guard's checks are
counted (TD-5438). A repeated next step ends the turn marked as stopped
short, and so does a cap already reached (approvals on), with no further
model call.
Autonomy runs and delegate children are never checked; skip-all turns are.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping
from typing import TYPE_CHECKING, Literal

from .follow_through import announced_next_step
from .logging import get_logger
from .output_cap import LENGTH_FINISH
from .progress_guard import (
    CONTINUE_INSTRUCTION,
    FOLLOW_THROUGH_INSTRUCTION,
    ProgressGuard,
    interpret_check,
    label_of,
    tool_note,
)
from .protocol import FOLLOW_THROUGH_REPLACED, AssistantDelta, AssistantRetract
from .provider import ChatMessage


def _tried_note(call: Mapping[str, object]) -> tuple[str, str, bool]:
    """A call the nudge's answer made but that was not run, noted like a run one."""
    name = str(call.get("name", ""))
    raw = str(call.get("arguments", "") or "")
    try:
        parsed = json.loads(raw) if raw.strip() else {}
    except ValueError:
        return (name, raw, False)
    arguments = parsed if isinstance(parsed, dict) else {"value": parsed}
    return tool_note(name, arguments, status="not_run")


if TYPE_CHECKING:
    from .reply_retry import StreamResult
    from .session import Session

log = get_logger("tstd.follow_through")

#: ``end``: finish the turn as usual. ``stopped_short``: finish it with the
#: marker. ``retry``: call the model again. ``stopped``: Stop or cancel.
FollowThrough = Literal["end", "stopped_short", "retry", "stopped"]


async def follow_through(
    reply: str,
    *,
    response_id: str | None,
    session: Session,
    guard: ProgressGuard,
    messages: list[ChatMessage],
    ask: Callable[[list[ChatMessage]], Awaitable[StreamResult]],
    cap_reached: Callable[[], bool],
) -> FollowThrough:
    """Check the tool-free *reply* the turn is about to end on.

    *response_id* is the one the reply's text was shown under. *ask* makes
    one model call with no tools and shows nothing. The nudge joins the
    conversation only with an answer added after the reply.
    """
    # Skip-all is checked too (the manager's correction): the nudge asks the
    # model to keep its word, it is not a cap, and the person who asked for it
    # runs with approvals off. Autonomy and children have their own breakers.
    if session.autonomy or session.delegate_depth >= 1:
        return "end"
    phrase = announced_next_step(reply)
    if phrase is None:
        return "end"
    nudge = guard.can_follow_through() and not cap_reached()
    log.info(
        "reply announces a next step",
        extra={"extra_fields": {"session_id": session.id, "phrase": phrase, "nudge": nudge}},
    )
    if not nudge:
        return "stopped_short"
    asked = ChatMessage(role="user", content=FOLLOW_THROUGH_INSTRUCTION, steer=True, check=True)
    answer = await ask([*messages, asked])
    if session.cancel_requested or session.stop_turn_requested:
        return "stopped"
    content = answer.content.strip()
    label = label_of(content)
    kind, detail = interpret_check(content, guard.last_continue)
    log.info(
        "follow-through check answered",
        extra={
            "extra_fields": {
                "session_id": session.id,
                "kind": "failed" if answer.failed else kind,
                "label": label,
                "tool_call": bool(answer.tool_calls),
            }
        },
    )
    if answer.failed:
        return "stopped_short"
    if answer.finish_reason == LENGTH_FINISH:
        # Cut off at the token limit: whatever it says is unfinished, so it
        # never stands in for the reply.
        return "stopped_short"
    if answer.tool_calls and label is None:
        # It went to work. The call was made with no tools offered, so it
        # is not run: the next request offers them and it is made again.
        guard.note_follow_through(content or guard.last_continue, named=False)
        # The call it tried counts as a call: the same one again and again is
        # a model going round (TD-5438 review).
        calls = answer.tool_calls
        tried = calls.values() if isinstance(calls, dict) else calls
        # With its arguments, as a run call is noted, so a call repeated
        # between nudges still adds up to "the same call three times".
        guard.note_tools([_tried_note(call) for call in tried])
        await _carry_on(session, messages)
        return "retry"
    if kind == "pause":
        return "stopped_short"
    if kind == "continue":
        messages.append(asked)
        guard.note_follow_through(detail)
        await _show(session, messages, f"Next: {detail}")
        await _carry_on(session, messages)
        return "retry"
    if label is None:
        # No label: the check was not answered, so nothing it said stands in
        # for the reply or sits under it (review round 2). The reply stays,
        # marked, and Continue is one click away.
        return "stopped_short"
    if label != "BLOCKED" and _repeats(detail, reply):
        return "end"
    if label == "BLOCKED" and not _repeats(detail, reply):
        messages.append(asked)
        await _show(session, messages, detail)
    else:
        await _replace(session, messages, detail, response_id)
    return "end" if announced_next_step(detail) is None else "stopped_short"


def _repeats(text: str, reply: str) -> bool:
    """Whether *text* says the whole of *reply* again."""
    return " ".join(reply.split()).casefold() in " ".join(text.split()).casefold()


async def _replace(
    session: Session, messages: list[ChatMessage], text: str, response_id: str | None
) -> None:
    """*text* in place of the reply, in the conversation and in the chat.

    The window takes the reply's text off its bubble by its response id and
    puts *text* there, so there is one reply on one bubble.
    """
    messages[-1] = ChatMessage(role="assistant", content=text)
    await session.conversation_changed()
    if response_id is not None:
        await session.event_log.add(
            AssistantRetract(
                session_id=session.id,
                response_id=response_id,
                reason=FOLLOW_THROUGH_REPLACED,
                seq=1,
            )
        )
    await session.event_log.add(AssistantDelta(session_id=session.id, delta=text, seq=1))


async def _show(session: Session, messages: list[ChatMessage], text: str) -> None:
    """*text* on the transcript and in the chat, a paragraph of its own.

    The window adds it to the reply that is still open, so the blank lines
    keep it apart from what that reply already says.
    """
    messages.append(ChatMessage(role="assistant", content=text))
    await session.conversation_changed()
    await session.event_log.add(
        AssistantDelta(session_id=session.id, delta=f"\n\n{text}\n\n", seq=1)
    )


async def _carry_on(session: Session, messages: list[ChatMessage]) -> None:
    # The request must end on a user turn (TD-5177).
    messages.append(ChatMessage(role="user", content=CONTINUE_INSTRUCTION, steer=True, check=True))
    await session.conversation_changed()
