"""Interactive verify after writes (TD-4204).

Spec §12.6 first sentence: in interactive mode the validator reviews diffs.
This is not the autonomy supervisor (TD-4201). No charter, no auto-revert.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractContextManager
from typing import Any, Literal, Protocol

from ..config import ModelConfig, TierConfig, apply_credential_host
from ..context import PromptAssembler
from ..context.calibration import CalibrationStore, process_calibration_store
from ..cost import CostTracker
from ..logging import get_logger
from ..protocol import VerifyResult, VerifyStarted
from ..provider import (
    ChatCompletionRequest,
    ChatCompletionResponse,
    ProviderError,
    StreamChunk,
    complete_streamed,
    content_as_text,
)
from ..verdict import names_failing_tests, read_verdict
from .review_fit import (
    fit_review_prompt,
    log_review_fit,
    observe_review_usage,
    review_budget,
    review_counter,
)

log = get_logger(__name__)

WRITE_TOOLS = frozenset({"fs_write", "fs_edit"})
VerifyMode = Literal["off", "after_write", "ask"]
VerifyVerdict = Literal["pass", "fail", "error"]

_ATTR_WROTE = "wrote_this_turn"
_ATTR_DIFFS = "verify_diffs"
_ATTR_TESTS = "verify_test_outputs"
_ATTR_PENDING = "verify_pending"
_ATTR_RESUME = "verify_resume"
_ATTR_DENY = "verify_deny"


class CompletionClient(Protocol):
    def chat_completion_stream(
        self, request: ChatCompletionRequest
    ) -> AsyncIterator[StreamChunk | ProviderError]: ...


ClientFor = Callable[[TierConfig], Awaitable[CompletionClient]]

#: What the timeline says when Stop ended a running review (TD-5151).
STOPPED_SUMMARY = "Verify stopped."


class VerifySession(Protocol):
    """Session surface verify reads. Extra flags are set via setattr."""

    id: str
    autonomy: bool
    workspace_path: str
    event_log: Any

    @property
    def turn_in_flight(self) -> bool: ...

    @property
    def stop_turn_requested(self) -> bool: ...

    def acknowledge_stop_turn(self) -> None: ...

    def review_open(self) -> AbstractContextManager[None]: ...

    async def wait_for_stop_turn(self) -> None: ...


def clear_turn_writes(session: object) -> None:
    """Clear the per-turn write flag. Called at the start of each turn."""
    setattr(session, _ATTR_WROTE, False)
    setattr(session, _ATTR_DIFFS, [])
    setattr(session, _ATTR_TESTS, [])


def note_tool_result(
    session: object,
    name: str,
    status: str,
    *,
    diff: str | None = None,
    output: str = "",
) -> None:
    """Record a successful workspace write or a shell result from this turn.

    Filesystem write tools (``fs_write`` / ``fs_edit``) mark the turn as a
    write. A shell that only echoes is not a write; its output is kept as
    test text if a later write on the same turn triggers verify.
    """
    if status != "success":
        return
    if name in WRITE_TOOLS:
        setattr(session, _ATTR_WROTE, True)
        if diff:
            diffs = list(getattr(session, _ATTR_DIFFS, []))
            diffs.append(diff)
            setattr(session, _ATTR_DIFFS, diffs)
        return
    if name == "shell" and output:
        tests = list(getattr(session, _ATTR_TESTS, []))
        tests.append(output)
        setattr(session, _ATTR_TESTS, tests)


def wrote_this_turn(session: object) -> bool:
    """True when a filesystem write tool succeeded this turn."""
    return bool(getattr(session, _ATTR_WROTE, False))


def turn_diffs(session: object) -> list[str]:
    """Unified diffs collected from successful writes this turn, oldest first."""
    return list(getattr(session, _ATTR_DIFFS, []))


def turn_test_outputs(session: object) -> list[str]:
    """Shell outputs collected this turn, oldest first: the validator's test text."""
    return list(getattr(session, _ATTR_TESTS, []))


#: What the review's words mean; anything else is not reviewed (TD-5520).
_VERDICT_WORDS: dict[str, VerifyVerdict] = {
    "pass": "pass",
    "passes": "pass",
    "passed": "pass",
    "passing": "pass",
    "fail": "fail",
    "fails": "fail",
    "failed": "fail",
    "failing": "fail",
    "failure": "fail",
    "rejected": "fail",
    "error": "error",
}


def parse_verdict(text: str) -> tuple[VerifyVerdict, str]:
    """Read pass, fail or error from a validator reply.

    ``error`` is "not reviewed": no answer, or one that states no verdict.
    Only a stated pass is a pass (TD-5520), and one that names failing tests is none.
    """
    summary = text.strip()
    if not summary:
        return "error", "The reviewer gave no answer, so this change was not reviewed."
    stated = read_verdict(summary, _VERDICT_WORDS, worst_first=("fail", "error", "pass"))
    if stated is None:
        return "error", (
            "The reviewer gave no clear pass or fail, so this counts as not reviewed. "
            f"It said:\n{summary}"
        )
    if stated.verdict == "pass" and names_failing_tests(summary):
        return "error", (
            "The reviewer said pass and named tests that fail, so this counts as not reviewed. "
            f"It said:\n{summary}"
        )
    return stated.verdict, summary


def bind_ask_handlers(
    session: object,
    resume: Callable[[], Awaitable[None]],
    deny: Callable[[], Awaitable[None]],
) -> None:
    """Stash confirm/deny callbacks for ask mode (tests and later daemon)."""
    setattr(session, _ATTR_RESUME, resume)
    setattr(session, _ATTR_DENY, deny)


async def confirm_pending_verify(session: object) -> None:
    """Run a parked ask-mode verify. No-op when nothing is pending."""
    resume = getattr(session, _ATTR_RESUME, None)
    if resume is None:
        return
    await resume()


async def deny_pending_verify(session: object) -> None:
    """Skip a parked ask-mode verify. No-op when nothing is pending."""
    deny = getattr(session, _ATTR_DENY, None)
    if deny is None:
        return
    await deny()


async def maybe_verify_after_turn(
    session: VerifySession,
    config: ModelConfig,
    tracker: CostTracker,
    client_for: ClientFor,
    assembler: PromptAssembler,
    calibration: CalibrationStore | None = None,
) -> None:
    """After ``turn_complete`` on an interactive turn that wrote.

    ``off`` never verifies. ``after_write`` runs one validator call.
    ``ask`` emits ``verify_result`` with ``pending=true`` and waits for
    :func:`confirm_pending_verify`. Autonomy sessions are skipped.
    *calibration* holds the learned token ratios the review is measured
    with and teaches (TD-5153); the daemon-wide store when omitted.
    """
    store = calibration if calibration is not None else process_calibration_store()
    if session.autonomy:
        clear_turn_writes(session)
        return
    if not wrote_this_turn(session):
        return
    mode: VerifyMode = config.autonomy.verify
    if mode == "off":
        clear_turn_writes(session)
        return
    if mode == "ask":
        await _park_ask(session, config, tracker, client_for, assembler, store)
        return
    await _run_validator(session, config, tracker, client_for, assembler, store)
    clear_turn_writes(session)


async def _park_ask(
    session: VerifySession,
    config: ModelConfig,
    tracker: CostTracker,
    client_for: ClientFor,
    assembler: PromptAssembler,
    store: CalibrationStore,
) -> None:
    setattr(session, _ATTR_PENDING, True)
    await session.event_log.add(
        VerifyResult(
            session_id=session.id,
            verdict="error",
            summary="Confirm to review this write.",
            cost=0.0,
            pending=True,
            seq=1,
        )
    )

    ran = False

    async def resume() -> None:
        nonlocal ran
        if ran or not getattr(session, _ATTR_PENDING, False):
            return
        ran = True
        setattr(session, _ATTR_PENDING, False)
        setattr(session, _ATTR_RESUME, None)
        setattr(session, _ATTR_DENY, None)
        # Stop is ignored while the review waits (nothing runs), so a flag
        # still set with no turn open is a turn's, landed as it ended. It
        # must not turn the user's Run into "Verify stopped." (TD-5158).
        if not session.turn_in_flight:
            session.acknowledge_stop_turn()
        await _run_validator(session, config, tracker, client_for, assembler, store)
        clear_turn_writes(session)

    async def deny() -> None:
        nonlocal ran
        if ran or not getattr(session, _ATTR_PENDING, False):
            return
        ran = True
        setattr(session, _ATTR_PENDING, False)
        setattr(session, _ATTR_RESUME, None)
        setattr(session, _ATTR_DENY, None)
        await _report(session, "error", "Verify skipped.")
        clear_turn_writes(session)

    bind_ask_handlers(session, resume, deny)


async def _report(
    session: VerifySession, verdict: VerifyVerdict, summary: str, cost: float = 0.0
) -> None:
    await session.event_log.add(
        VerifyResult(
            session_id=session.id,
            verdict=verdict,
            summary=summary,
            cost=cost,
            pending=False,
            seq=1,
        )
    )


async def _run_validator(
    session: VerifySession,
    config: ModelConfig,
    tracker: CostTracker,
    client_for: ClientFor,
    assembler: PromptAssembler,
    store: CalibrationStore,
) -> None:
    """One validator-tier completion. Never streams into the chat transcript.

    The call streams on the wire and is collected (TD-5146): when the
    task is cancelled (session cancel, quit) the hang-up ends the server's
    work too, and the tier's ``extra_body`` (low thinking on a local model)
    keeps a long diff review from running for minutes. A timed-out attempt
    is reported, not resent.

    The review is open on the session for its whole span, so Stop reaches
    it although it runs after ``turn_complete`` (TD-5151). Stop cancels
    the call, which hangs up the stream, and the review is reported as
    stopped with no verdict from the partial text.
    """
    with session.review_open():
        # The window offers Stop until the result (TD-5158).
        await session.event_log.add(VerifyStarted(session_id=session.id, seq=1))
        finished = await _review(session, config, tracker, client_for, assembler, store)
    if not finished:
        await _report(session, "error", STOPPED_SUMMARY)
    # Acknowledged even when the review finished: a Stop that came after
    # the call returned (while the result was being written) still reached
    # the open review, and left set it would stop the next Run (TD-5158).
    # A stop that also belongs to a turn (one running beside an ask-mode
    # review, or queued behind this one) is the loop's to acknowledge.
    if not session.turn_in_flight:
        session.acknowledge_stop_turn()


async def _call_unless_stopped(
    session: VerifySession,
    provider: CompletionClient,
    request: ChatCompletionRequest,
) -> ChatCompletionResponse | ProviderError | None:
    """The validator call, or ``None`` when Stop ended it (TD-5151).

    The call runs in a task of its own, so cancelling it closes the stream
    in the task that opened it and the hang-up reaches the server. A stop
    that landed as the turn ended skips the call.
    """
    if session.stop_turn_requested:
        return None
    call = asyncio.create_task(complete_streamed(provider, request))
    stop = asyncio.create_task(session.wait_for_stop_turn())
    try:
        await asyncio.wait({call, stop}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        # Also on a session cancel or quit, which cancels this task.
        pending = {task for task in (call, stop) if not task.done()}
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.wait(pending)
    if call.cancelled():
        return None
    return call.result()


async def _review(
    session: VerifySession,
    config: ModelConfig,
    tracker: CostTracker,
    client_for: ClientFor,
    assembler: PromptAssembler,
    store: CalibrationStore,
) -> bool:
    """Assemble, call and report the review. False when Stop ended it.

    The prompt is cut to the validator's budget first (TD-5153); one that
    cannot be cut to fit is reported, not sent.
    """
    validator_cfg = config.tier("validator")
    counter = review_counter(store, apply_credential_host(config, validator_cfg))
    budget = review_budget(validator_cfg, config.autonomy.verify_max_prompt_tokens)

    async def assemble(diff: str, test_output: str) -> str:
        assembled = await assembler.assemble("validator", diff=diff, test_output=test_output)
        return assembled.text

    try:
        prompt = await fit_review_prompt(
            assemble, turn_diffs(session), turn_test_outputs(session), counter, budget
        )
    except Exception:
        log.exception(
            "verify assemble failed",
            extra={"extra_fields": {"session_id": session.id}},
        )
        if session.stop_turn_requested:
            return False
        await _report(session, "error", "Could not assemble the validator prompt.")
        return True
    # Fitting takes up to a few assembler round-trips; a Stop in that span
    # is a stop, not a "Not reviewed" for a prompt nobody asked to send
    # any more (TD-5158).
    if session.stop_turn_requested:
        return False
    material = prompt.material
    log_review_fit(session.id, prompt)
    if not prompt.sendable:
        await _report(session, "error", prompt.refusal())
        return True

    try:
        provider = await client_for(validator_cfg)
    except Exception as e:
        log.warning(
            "verify client failed",
            extra={"extra_fields": {"session_id": session.id, "error": str(e)}},
        )
        await _report(session, "error", f"Validator client failed: {e}")
        return True

    request = ChatCompletionRequest(
        model=validator_cfg.require_slug(),
        messages=prompt.messages,
        tools=None,
        max_tokens=validator_cfg.max_output_tokens,
        temperature=0.0,
        extra_body=validator_cfg.extra_body,
        retry_on_timeout=False,
    )
    try:
        response = await _call_unless_stopped(session, provider, request)
    except Exception as e:
        log.warning(
            "verify call raised",
            extra={"extra_fields": {"session_id": session.id, "error": str(e)}},
        )
        await _report(session, "error", f"Validator call failed: {e}")
        return True
    if response is None:
        return False

    cost = 0.0
    if isinstance(response, ProviderError):
        verdict: VerifyVerdict = "error"
        summary = f"Validator error: {response.message}"
    else:
        verdict, summary = parse_verdict(content_as_text(response.message.content))
        if material.trimmed:
            summary = f"{summary}\n\n{material.note()}"
        observe_review_usage(counter, prompt.messages, response.usage)
        if response.usage is not None:
            cost = tracker.record_off_turn("validator", response.usage, validator_cfg)
            await session.event_log.add(tracker.emit_cost_update(session.id))

    await _report(session, verdict, summary, cost=cost)
    return True
