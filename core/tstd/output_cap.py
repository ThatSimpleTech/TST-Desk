"""Replies the provider cut off at the tier's output cap (TD-5008).

Every turn request carries ``max_tokens`` from the tier's
``max_output_tokens``, so a reply that runs long stops mid-stream with
``finish_reason: "length"``. Text cut there is kept, the cap is logged, and
the model is told once to go on from where it stopped, with the larger cap
below when the window has room for one (TD-5502): the text may name a next
step the cut kept it from taking. A tool call cut there is not. Its arguments
are the front of a JSON object, so running it would act on half a
command, and replaying it would put invalid JSON into the transcript,
which some chat templates refuse to render. The reply is first asked
once more at a larger cap, as a reply that spent the cap thinking is
(TD-5461). A call cut again stays in the assistant message with empty
arguments, is never dispatched, and is answered with a note that tells the
model to send smaller pieces.

A reasoning model can spend the whole cap thinking: on most providers
thinking tokens count against ``max_tokens``, so the stream ends at
``"length"`` with no answer and no tool call. The turn asks once more with
a larger cap (TD-5233, reply_retry.py), sized here, and when that also ends
with no answer the chat says which setting to raise.

A reply with nothing in it that did not end at the cap is asked for once more
as it is, and when that one is empty too the agent is told so, once
(:data:`EMPTY_REPLY_NOTE`), before the turn fails. An answer to a question of the
app's own that stays empty fails nothing (``TurnTodoLoop.no_answer``).
"""

from __future__ import annotations

import json
from collections.abc import Sequence

from .logging import get_logger
from .provider import ChatMessage, FunctionCall, ToolCall

log = get_logger("tstd.output_cap")

LENGTH_FINISH = "length"
# The assistant_retract reason for the retry after a reply that spent the
# cap thinking, and the turn's error code when it still ends with no answer
# at the cap (TD-5233).
OUTPUT_CAP_THINKING = "output_cap_thinking"
# The assistant_retract reason for the retry after a reply whose tool call
# the cap cut (TD-5461).
OUTPUT_CAP_TOOL_CALL = "output_cap_tool_call"
# A reply with no answer that did not end at the cap.
EMPTY_COMPLETION = "empty_completion"
# The retry's cap: what the window has room for, up to the ceiling (or
# four times the tier's cap when that is larger). The retry starts the
# thinking over, so a half-way raise mostly buys a second failure: a
# reasoning model that thought past 8,192 on a hard build also thought past
# 32,768 when asked again (a local 35B reasoning model, 2026-12-04, no answer
# after two calls). A raise to less than double is not worth a second call.
THINKING_RETRY_FACTOR = 4
THINKING_RETRY_CEILING = 131_072
THINKING_RETRY_MIN_GAIN = 2
# Kept free in the window on top of the prompt estimate, which can be low.
THINKING_RETRY_MARGIN = 1024
THINKING_RETRY_MARGIN_FRACTION = 20
# What a cut call is replayed with: valid JSON, and no claim about what
# the model meant to send.
CUT_CALL_ARGUMENTS = "{}"


def arguments_complete(arguments: str) -> bool:
    """True when *arguments* is a whole JSON object.

    A prefix of a JSON object never parses as one, so this tells a cut
    call from a finished one.
    """
    try:
        return isinstance(json.loads(arguments), dict)
    except json.JSONDecodeError:
        return False


def cut_call_note(max_output_tokens: int) -> str:
    """The tool result a cut call gets in place of running."""
    return (
        f"Your output hit the max_output_tokens limit ({max_output_tokens}) before this "
        "tool call was complete, so it was not run. Split large writes into smaller "
        "pieces (fs_write a skeleton, then fs_edit), and keep shell commands short."
    )


def cut_text_note(max_output_tokens: int, *, files: bool = False) -> str:
    """What a reply cut off in plain text is told (TD-5502).

    *files*: the agent was told :func:`reply_room_words`, so the note says the same.
    """
    longer = (
        "If more is left than one reply holds, save the whole of it as a file in the project "
        "instead and say where it is. "
    )
    return (
        f"[TST Desk] Your reply was cut off at the max_output_tokens limit ({max_output_tokens}). "
        "What you wrote is kept: go on from where it stopped, without repeating it. "
        f"{longer if files else ''}If you were about to call a tool, call it now."
    )


def reply_room_words(max_output_tokens: int) -> str:
    """What the agent that runs the turn is told of its replies, in every request (TD-5557).

    *max_output_tokens* is the tier's own setting, also when the session learned a larger
    limit (reply_limit.py). That one shrinks as the prompt grows: named here, it would change
    the start of request after request, and the prompt cache would be lost. The tier's is the
    room that every call has.
    """
    return (
        f"One reply of yours has room for at least {max_output_tokens:,} tokens, your thinking "
        "and its tool calls included; a reply that runs past its limit is cut off. What fits "
        "belongs in the reply itself: an answer, a command, a snippet, a text to read in the chat, "
        "a whole file the user asked to see there. A question needs no file. Work that is longer "
        "than one reply goes into a file in the project, written in several calls if one would be "
        "too long, and your reply says where it is; if the user asked to be given the file, send "
        "it too when you have a tool for that. Then it counts as handed in, also when the request "
        "says to return the complete file. Never make work smaller only to fit it into a reply."
    )


#: What the agent is told after a second empty reply in a row.
EMPTY_REPLY_NOTE = (
    "[TST Desk] Your last reply was empty: it had no text and no tool call. Carry on with the "
    "work, or write your final reply if it is finished."
)


def stub_call(call_id: str, name: str) -> ToolCall:
    """A cut call as the transcript replays it."""
    return ToolCall(
        id=call_id,
        type="function",
        function=FunctionCall(name=name, arguments=CUT_CALL_ARGUMENTS),
    )


def cut_call_reply(call_id: str, max_output_tokens: int) -> ChatMessage:
    """The tool message that answers a cut call."""
    return ChatMessage(role="tool", content=cut_call_note(max_output_tokens), tool_call_id=call_id)


def split_cut_calls(calls: Sequence[ToolCall]) -> tuple[list[ToolCall], list[ToolCall]]:
    """``(complete, cut)`` for a non-streamed reply that hit the cap."""
    complete: list[ToolCall] = []
    cut: list[ToolCall] = []
    for call in calls:
        arguments = call.function.arguments if call.function is not None else ""
        (complete if arguments_complete(arguments) else cut).append(call)
    return complete, cut


def log_output_cap(
    *,
    session_id: str,
    tier: str,
    model: str,
    max_output_tokens: int,
    cut_calls: int,
) -> None:
    """One warning per reply that stopped at the cap."""
    log.warning(
        "reply hit the output cap",
        extra={
            "extra_fields": {
                "session_id": session_id,
                "tier": tier,
                "model": model,
                "max_output_tokens": max_output_tokens,
                "cut_tool_calls": cut_calls,
            }
        },
    )


def raised_output_cap(cap: int, context_window: int, prompt_tokens: int) -> int | None:
    """The larger ``max_tokens`` to ask again with, or ``None`` (TD-5233).

    *cap* is the tier's ``max_output_tokens``; *prompt_tokens* the
    estimate of the prompt the call sends. ``None`` means the window has
    no room for at least double the cap, or the cap is already at the
    ceiling, so a second call would most likely end the same way.
    """
    room = reply_room(context_window, prompt_tokens)
    raised = min(max(cap * THINKING_RETRY_FACTOR, THINKING_RETRY_CEILING), room)
    return raised if raised >= THINKING_RETRY_MIN_GAIN * cap else None


def reply_room(context_window: int, prompt_tokens: int) -> int:
    """The most ``max_tokens`` the window has room for next to the prompt.

    A margin stays free on top of *prompt_tokens*, which is an estimate and
    can be low.
    """
    margin = max(THINKING_RETRY_MARGIN, context_window // THINKING_RETRY_MARGIN_FRACTION)
    return context_window - prompt_tokens - margin


def cap_setting(tier: str, preset: str, fallback: int = 0) -> str:
    """Which ``max_output_tokens`` the call used, as the chat names it.

    *fallback* is the backup position (0 is the tier's own model, ``n`` is
    ``fallbacks[n - 1]``). The path is the one Settings → Configuration
    and config.yaml use, so a backup or a remapped worker names its own
    entry rather than the tier's, whose value did not apply.
    """
    path = f"presets.{preset}.{tier}"
    if fallback:
        return f"the {tier} tier's backup ({path}.fallbacks[{fallback - 1}])"
    return f"the {tier} tier ({path})"


def empty_reply_why(finish_reason: str | None) -> str:
    """The same in a few words, for a question of the app's that got such a reply."""
    if finish_reason == LENGTH_FINISH:
        return "the model used its whole output limit thinking"
    return "the model sent nothing"


def empty_reply_failure(
    finish_reason: str | None,
    *,
    setting: str,
    cap: int,
    sent: int,
    near_full: bool,
) -> tuple[str, str]:
    """``(error_code, chat text)`` for a turn whose reply had no answer.

    *setting* names the config entry (:func:`cap_setting`), *cap* is its
    ``max_output_tokens`` and *sent* the ``max_tokens``
    the last call carried, which is larger when the retry ran. The text
    is replayed to the model on the next turn, so it stays short and only
    states what happened and what to change. *near_full* adds the one case
    where a new chat helps: the prompt is at the compaction budget.
    """
    if finish_reason == LENGTH_FINISH:
        code = OUTPUT_CAP_THINKING
        if sent > cap:
            text = (
                "No answer: the model used its whole output limit thinking, even at a "
                f"raised limit of {sent:,} tokens. Raise max_output_tokens for {setting}, now "
                f"{cap:,}, in Settings → Configuration. New chats use the new limit."
            )
        else:
            text = (
                f"No answer: the model used its whole output limit ({sent:,} tokens) "
                f"thinking. Raise max_output_tokens for {setting} in Settings → "
                "Configuration. New chats use the new limit."
            )
    else:
        code = EMPTY_COMPLETION
        text = "No answer: the model ended its turn without writing anything. Resend to try again."
    if near_full:
        text += " The conversation is also close to its context limit, so a new chat may help."
    return code, text
