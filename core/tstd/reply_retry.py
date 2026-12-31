"""Withdraw a stalled partial reply and ask again (TD-5159).

TD-5106's watchdog ends a stream that goes quiet. Before any output the
provider retries it under ``provider_retry``. After output began the
provider cannot: the window already shows the partial text, and a second
attempt would add a second reply below it. So the loop withdraws that
response first, with an ``assistant_retract`` naming the ``response_id``
its deltas carried, and then sends the same request once more.

Only the model call that stalled is redone. Tool calls that already ran
in the turn are in the conversation as results and are not run again; a
tool call the stalled response had started to stream was never run. The
partial text never entered the conversation either (TD-5152), so the
retry sees exactly what the first attempt saw.

A reply that spent the whole output cap thinking (TD-5233) is not a
fault of the endpoint, so it has its own allowance: it is withdrawn the
same way and asked once more, straight away, with a larger ``max_tokens``
(output_cap.py sizes it). When the endpoint refuses the larger request
before any output (no credit for it, a bad request), the turn keeps the
first reply and says which setting to raise. A refusal for its size is
returned instead: the loop shrinks the conversation and asks again
(size_recovery.py). A larger request the account cannot pay for goes to the
tier's next backup instead, when one is left. A reply that stopped at the
cap inside a tool call gets the same one retry (TD-5461): the call is the
front of a JSON object and cannot run.

A reply cut there in plain text is not withdrawn (TD-5502): the text is
kept, and the model gets one more call to go on from it, at the larger cap
when the window has room (:func:`goes_on`). A reply cut again right after
that is the turn's reply.

A helper's reply follows the same rule (:func:`asked_again`, TD-5515) in
tools/delegate_reply.py; none of it is on screen, so nothing is withdrawn.

The off-turn calls (the work check, memory distill) never come here and
keep TD-5146's rule: a timeout, a stall included, is returned, not resent.
"""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING, Any, NamedTuple

from .config import ProviderRetryConfig
from .credit import CREDIT_CODES
from .in_time import in_time
from .logging import get_logger
from .output_cap import (
    LENGTH_FINISH,
    OUTPUT_CAP_THINKING,
    OUTPUT_CAP_TOOL_CALL,
    arguments_complete,
)
from .protocol import AssistantDelta, AssistantRetract, DaemonEvent
from .provider import RetryConfig, retry_delay
from .size_recovery import SIZE_REFUSALS

if TYPE_CHECKING:
    from .session import Session

log = get_logger("tstd.reply_retry")

# The codes a turn withdraws and retries once output has begun.
WITHDRAWN_CODES = frozenset({"stream_stalled"})

# A reply the endpoint cut off partway (``stream_interrupted`` with the
# provider's ``resendable`` flag): a dropped connection, a stream that ended
# inside a tool call or without a finish, an in-band 429 or 5xx (TD-5183).
# A local server that restarts mid-reply, say to lend a GPU, lands here; it
# is back in a minute or two, and ``provider_retry`` waits for it before the
# second ask streams. Before TD-5183 this failed a multi-hour turn outright
# (TD-5152 left the resend to the user). An in-band 4xx is never resendable.
CUT_OFF_CODE = "stream_interrupted"
CUT_OFF_RETRIES = 2

# A reply the reply guard cut (TD-5175, reply_guard.py): junk, a loop,
# leaked tool markup or runaway thinking. Withdrawn and asked again up to
# the tier's ``reply_guard.retries``, apart from the stall allowance.
GUARDED_CODE = "reply_guarded"

# At most this many withdraw-and-retry rounds per model call, and never
# more than ``provider_retry.max_retries`` (0 turns it off). Each round can
# wait a whole ``stream_idle_timeout`` before it gives up.
STALL_RETRIES = 1


class StreamResult(NamedTuple):
    """One streamed model call, as the loop consumes it."""

    content: str
    tool_calls: dict[int, dict[str, str | int]]
    failed: bool
    error_msg: str
    error_code: str | None
    raw_detail: str
    finish_reason: str | None
    reasoning_details: list[dict[str, Any]] | None
    # A chunk arrived before the call ended. Past that point the provider
    # no longer retries, and the window may be showing text or thinking.
    began: bool
    # The provider's own retry flag on the error that ended the call: a
    # failure of the endpoint, not of the request (TD-5120). False on
    # success, Stop and cancel.
    retryable: bool = False
    # The id this call's deltas carried, so a backup can withdraw them.
    response_id: str | None = None
    # The provider's flag on a reply cut off partway by the endpoint (a
    # dropped connection, an in-band 429 or 5xx), which moves a turn to a
    # backup although it is not retried (TD-5120).
    endpoint_failed: bool = False
    # The reply's plaintext thinking from a ``reasoning`` / ``reasoning_content``
    # stream (TD-5174), kept so a tier with ``echo_reasoning`` can send it back
    # on the tool-call step it led to. Empty when the stream carried none.
    reasoning: str = ""
    # The provider's flag on a cut-off reply the same endpoint may answer if
    # asked again (TD-5183). Withdrawn and asked again like a stall.
    resendable: bool = False
    # The max_tokens this call sent: the tier's cap, or the larger one the
    # retry after a reply that spent it thinking asked with (TD-5233).
    max_tokens: int | None = None
    # The HTTP status of the error that ended the call, 0 when there was
    # none: the chat words a down server and a refusal apart (TD-5462).
    status_code: int = 0
    # What an error inside the stream was, when it cut the reply off partway
    # and ``error_code`` says only that.
    cause: str = ""
    # Seconds the provider asked to be left alone for (``Retry-After``).
    retry_after: float | None = None
    # The provider's mark on a request the server took and then failed.
    taken: bool = False
    # What of ``content`` the chat shows when that is less (TD-5607), and whether
    # it takes the place of the report above it.
    shown: str | None = None
    corrects: bool = False


def new_response_id() -> str:
    """A fresh id for one model call's deltas."""
    return f"resp-{uuid.uuid4().hex[:16]}"


def stall_retries(retry: ProviderRetryConfig) -> int:
    """How many times a turn redoes a call that stalled mid-reply."""
    return min(STALL_RETRIES, retry.max_retries)


def cut_off_retries(stall_allowed: int) -> int:
    """How many times a turn redoes a call the endpoint cut off (TD-5183).

    ``provider_retry.max_retries`` 0 turns it off, as it does the stall
    retry; *stall_allowed* is 0 exactly then.
    """
    return CUT_OFF_RETRIES if stall_allowed > 0 else 0


def thinking_ate_cap(result: StreamResult) -> bool:
    """True when *result* ended at the output cap with no answer (TD-5233).

    No text and no tool call, yet the stream stopped at ``max_tokens``:
    the model spent the cap thinking, which most providers count against
    it.
    """
    return (
        not result.failed
        and result.finish_reason == LENGTH_FINISH
        and not result.content.strip()
        and not result.tool_calls
    )


def tool_call_cut(result: StreamResult) -> bool:
    """True when *result* stopped at the output cap inside a tool call (TD-5461).

    The call's arguments are the front of a JSON object, so it cannot run.
    """
    return (
        not result.failed
        and result.finish_reason == LENGTH_FINISH
        and any(
            not arguments_complete(str(call.get("arguments", "")))
            for call in result.tool_calls.values()
        )
    )


def answered(result: StreamResult) -> bool:
    """True when *result* came back with text or a tool call that can run."""
    return (
        not result.failed
        and cap_retry_reason(result) is None
        and (bool(result.content.strip()) or bool(result.tool_calls))
    )


def text_cut(content: str, finish_reason: str | None) -> bool:
    """True for a reply that stopped at the output cap with text (TD-5502).

    Only for a reply with no tool call: one with a call goes on by itself.
    """
    return finish_reason == LENGTH_FINISH and bool(content.strip())


def goes_on(retry: ProviderRetryConfig, *, went_on: bool) -> bool:
    """Whether a reply cut in plain text gets its go-on call (TD-5502).

    One per cut-off reply, as for one that spent the cap thinking; *went_on*
    says this reply was that call. ``provider_retry.max_retries`` 0 turns
    it off, as it does that retry.
    """
    return retry.max_retries > 0 and not went_on


def cap_retry_reason(result: StreamResult) -> str | None:
    """Why *result* is asked again with a larger cap, or ``None``.

    The reason is the ``assistant_retract`` that withdraws it.
    """
    if thinking_ate_cap(result):
        return OUTPUT_CAP_THINKING
    if tool_call_cut(result):
        return OUTPUT_CAP_TOOL_CALL
    return None


def _stopping(session: Session) -> bool:
    return session.cancel_requested or session.stop_turn_requested


def _stopped(result: StreamResult, session: Session) -> StreamResult:
    """*result* as a call Stop or cancel ended, with nothing kept."""
    return result._replace(
        failed=True,
        content="",
        tool_calls={},
        error_msg="cancelled" if session.cancel_requested else "stopped",
        error_code=None,
        raw_detail="",
        reasoning_details=None,
    )


def refused_before_output(result: StreamResult, session: Session) -> bool:
    """A larger-cap request failed before any output, for good.

    A request error (no credit for the larger reservation, a bad request,
    an overflow) would fail the turn with an error that hides the real
    cause. A failure of the endpoint is not one: the loop's backups take
    it. Stop and cancel end the turn as they always do.
    """
    return result.failed and not result.began and not result.retryable and not _stopping(session)


def credit_code(result: StreamResult) -> str | None:
    """The code that says the account is spent, if that is why *result* failed.

    Before the reply began or partway through it: a balance can run out
    while the model writes.
    """
    code = result.cause or result.error_code
    return code if result.failed and code in CREDIT_CODES else None


def asked_again(
    code: str | None, *, began: bool, resendable: bool, retried: int, allowed: int
) -> bool:
    """Whether a reply that broke partway is asked for again (a turn's or a helper's).

    *retried* counts this call's repeats so far, whatever the cause;
    *allowed* is :func:`stall_retries`. A call that failed before any output
    is the provider's to retry, and it has.
    """
    if not began:
        return False
    if code == CUT_OFF_CODE:
        return resendable and retried < cut_off_retries(allowed)
    return code in WITHDRAWN_CODES and retried < allowed


def resend_delay(retried: int, retry: ProviderRetryConfig) -> float:
    """Seconds to wait before the *retried*-th repeat of a broken reply."""
    return retry_delay(
        retried,
        RetryConfig(
            max_retries=retry.max_retries,
            initial_delay=retry.initial_delay,
            max_delay=retry.max_delay,
        ),
    )


def _withdrawable(
    result: StreamResult, session: Session, retried: int, allowed: int, guard_retries: int = 0
) -> bool:
    if session.cancel_requested or session.stop_turn_requested:
        return False
    if result.failed and result.error_code == GUARDED_CODE:
        return retried < guard_retries
    return result.failed and asked_again(
        result.error_code,
        began=result.began,
        resendable=result.resendable,
        retried=retried,
        allowed=allowed,
    )


async def stream_reply(
    attempt: Callable[[str], Awaitable[StreamResult]],
    session: Session,
    retry: ProviderRetryConfig,
    *,
    guard_retries: int = 0,
    cap_retries: int = 0,
    raised_cap: int | None = None,
    backup_left: bool = False,
    one_try: bool = False,
) -> StreamResult:
    """Run *attempt* under a fresh response id; withdraw and redo a stall.

    *attempt* streams one model call, stamping its deltas with the id it is
    given. A call that stalls after output began is withdrawn
    (``assistant_retract``) and, after ``provider_retry``'s first backoff,
    run again under a new id. Stop or cancel during the wait ends it with
    nothing kept: the withdrawn text is not the reply.

    A call that spent the output cap thinking, or stopped there inside a
    tool call (TD-5461), is withdrawn and run again at once, up to
    *cap_retries* times; *attempt* sends the larger cap (*raised_cap*,
    named in the log) from then on. If the larger request is refused before
    any output, the first call's result is returned instead, unless the
    refusal is for its size (``SIZE_REFUSALS``): the caller can shrink the
    conversation, so it has to see that one. The same goes for an account
    out of credit when *backup_left* says another model can answer. A
    refusal of a later stall or guard retry is returned as itself.

    *one_try* returns a reply the endpoint broke off instead of asking again:
    the turn waits for its server and spaces its tries itself (server_wait.py).
    """
    allowed = 0 if one_try else stall_retries(retry)
    retried = 0
    cap_retried = 0
    at_cap: StreamResult | None = None
    # Only the call right after the cap retry is the larger request; a
    # refusal of a later stall or guard retry is that call's own error.
    raise_pending = False
    while True:
        response_id = new_response_id()
        result = await attempt(response_id)
        if raise_pending and at_cap is not None and refused_before_output(result, session):
            if backup_left and credit_code(result) is not None:
                return result
            too_big = result.error_code in SIZE_REFUSALS
            _log_raise_refused(session, result, at_cap, too_big=too_big)
            return result if too_big else at_cap
        raise_pending = False
        reason = cap_retry_reason(result)
        if reason is not None and cap_retried < cap_retries and not _stopping(session):
            await _retract(session, response_id, reason)
            cap_retried += 1
            raise_pending = True
            if at_cap is None:
                at_cap = result
            log.warning(
                "reply stopped at its output cap; asking again with a larger cap",
                extra={
                    "extra_fields": {
                        "session_id": session.id,
                        "reason": reason,
                        "max_tokens": result.max_tokens,
                        "raised_max_tokens": raised_cap,
                        "attempt": cap_retried,
                    }
                },
            )
            if _stopping(session):
                return _stopped(result, session)
            continue
        if not _withdrawable(result, session, retried, allowed, guard_retries):
            return result
        await _retract(session, response_id, result.error_code or "stream_stalled")
        retried += 1
        delay = resend_delay(retried, retry)
        log.warning(
            "reply withdrawn after a stall or cut-off, asking again",
            extra={
                "extra_fields": {
                    "session_id": session.id,
                    "code": result.error_code,
                    "attempt": retried,
                    "max_retries": allowed,
                    "delay": f"{delay:.2f}s",
                }
            },
        )
        with contextlib.suppress(TimeoutError):
            await in_time(session.wait_for_turn_abort(), delay)
        if _stopping(session):
            return _stopped(result, session)


async def _retract(session: Session, response_id: str, reason: str) -> None:
    await session.event_log.add(
        AssistantRetract(session_id=session.id, response_id=response_id, reason=reason, seq=1)
    )


def _log_raise_refused(
    session: Session, refused: StreamResult, at_cap: StreamResult, *, too_big: bool
) -> None:
    log.warning(
        "the larger output cap did not fit; the conversation has to be shrunk"
        if too_big
        else "the larger output cap was refused; keeping the reply that spent the cap thinking",
        extra={
            "extra_fields": {
                "session_id": session.id,
                "code": refused.error_code,
                "max_tokens": at_cap.max_tokens,
                "raised_max_tokens": refused.max_tokens,
            }
        },
    )


def withdrawn_responses(events: Sequence[DaemonEvent]) -> set[str]:
    """The response ids an ``assistant_retract`` in *events* withdrew."""
    return {e.response_id for e in events if isinstance(e, AssistantRetract)}


def shown_deltas(events: Sequence[DaemonEvent], start: int = 0) -> list[str]:
    """Assistant text from ``events[start:]`` that is still the reply.

    A delta whose response was withdrawn later in *events* is left out;
    text with no response id (a failure line, a progress note, an older
    daemon) always stays.
    """
    withdrawn = withdrawn_responses(events)
    return [
        e.delta
        for e in events[start:]
        if isinstance(e, AssistantDelta)
        and (e.response_id is None or e.response_id not in withdrawn)
    ]
