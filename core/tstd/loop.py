"""Agent loop — runs inside ``SessionRunner``.

Ports the ``plan → gate → act → verify → reconcile`` structure from
tst-cua (see ``REUSE.md`` §2.1) onto the TST Desk 3-tier router and
async provider client.

The loop is provider-agnostic: it accepts any ``ProviderClient`` and
derives model slugs from the ``ModelConfig``.  No vendor-specific
assumptions appear in the control flow.

**Coverage** (TD-401 + TD-402): wait for user message → determine tier
→ call provider (streaming) → emit events → execute tool calls with
the dispatcher → feed results back to the model → record turn.
Tool calls are validated, dispatched (parallel where safe), and results
truncated.  The ``gate`` and ``verify`` phases of the tst-cua cycle are
added in E7 (autonomy hooks) and E8 (approvals).
"""

from __future__ import annotations

import asyncio
import base64
import functools
import json
import math
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

from . import cu_gate, folder_trust, steers_later
from .abortable import call_until_abort, hang_up, until_abort
from .audit_spend import SpendUnreadable
from .audit_writer import ModelCallSink, forward_classifier_judgment
from .autonomy import (
    AmbiguousClassifier,
    Boundary,
    Checkpointer,
    DecisionClass,
    DecisionClassifier,
    DecisionLedger,
    WorkerChatJudgmentBackend,
)
from .autonomy.breakers import record_autonomy_round
from .autonomy.checkpoint import auto_branch
from .autonomy.connector import classifier_connector, judgment_backend_for
from .autonomy.dod import make_dod_poller
from .autonomy.judgment import (
    CHECK_SYSTEM_PROMPT,
    JudgmentBackend,
    note_judgment_completion_cost,
)
from .autonomy.runner import advance_autonomy
from .autonomy.supervisor import attach_drift_check
from .autonomy.verify import (
    clear_turn_writes,
    maybe_verify_after_turn,
    note_tool_result,
)
from .autonomy.wakeup import deliver_wakeup
from .autonomy.worker import JudgmentAudit
from .before_files import drop_before
from .browser.backend import is_browser_tool
from .call_ids import own_ids
from .clip_text import keep_start
from .compaction import ContextMeter, budget_threshold, estimate_tokens
from .compaction_files import FileAccess
from .compaction_model import compact_auto
from .compaction_wire import attach_summarizer
from .config import (
    ClearToolResultsConfig,
    ConfigError,
    JudgmentsConfig,
    ModelConfig,
    ModelDiscoveryError,
    TierConfig,
    merge_extra_body,
    resolve_base_url,
    resolve_credential_id,
)
from .connectors.github_classify import GITHUB_TOOLS
from .context import AssembledPrompt, PromptAssembler, TurnPrompts
from .context.calibration import (
    CalibratedTokenCounter,
    CalibrationStore,
    calibration_key,
    effective_chars_per_token,
    process_calibration_store,
    tier_chars_per_token,
)
from .context.embeddings import EmbeddingsClient, load_memory_for_turn
from .context.manifest import ManifestConfig, manifest_config_for_window
from .context.skills import apply_slash_skill, list_workspace_skills
from .context.stack import build_instruction_stack
from .context.tokens import TokenCounter, make_token_counter
from .context.workers import load_workers_async, mentioned_workers
from .context_clear import clear_stale_tool_results
from .context_fit import fit_inflight_turn, tool_result_char_cap, transcript_failure_text
from .cost import CallRecord, CostTracker
from .cu_verify import ActuationVerifier
from .discovery import discover_model, resolve_tier_slugs
from .effort import DEFAULT_EFFORT, with_effort
from .failure_wording import why_no_answer
from .fallback import BackupChain, TurnBackups, announce_switch, backup_wanted
from .goal_end import waiting_words
from .goal_steps import GATE_CODE, NO_GOAL, PUNCH_NO_GOAL, TurnGoalSteps, sets_goal
from .hooks import HOOK_BLOCKED_NOTE, with_hook_context
from .image_fit import fit_images
from .keep_warm import KeepWarm, kept_warm
from .keychain import KeychainError
from .last_request import FullReads
from .local_time import with_sent_note
from .local_worker import (
    effective_tier,
    local_worker_tier,
    mark_cu_tool,
    preset_fast,
    session_is_cu_heavy,
    titlebar_hosts,
    titlebar_slugs,
)
from .logging import get_logger, redact_secrets
from .mcp.deferral import McpToolDeferral, flow_tools
from .memory_commit import MemoryCommitter
from .model_vision import ImageSupport, image_support, takes_images
from .output_cap import (
    EMPTY_REPLY_NOTE,
    LENGTH_FINISH,
    arguments_complete,
    cap_setting,
    cut_call_reply,
    cut_text_note,
    empty_reply_failure,
    empty_reply_why,
    log_output_cap,
    raised_output_cap,
    stub_call,
)
from .piece_join import PieceWriter
from .plan_mode import drop_stored_notes
from .plan_review import carry_for
from .policy import read_guards, save_approved_imports, with_run_rules
from .progress_guard import ProgressGuard, ToolNote, polls_running, tool_note
from .prompt_caching import as_asked, caching
from .prompt_images import cap_prompt_images, drop_answered_tool_images
from .protocol import (
    AssistantDelta,
    AssistantModel,
    AssistantReasoning,
    ContextCompacted,
    DaemonEvent,
    DecisionLogged,
    ProviderRetry,
    RuleActivated,
    SteeringReloaded,
    TierState,
    TurnCard,
    TurnComplete,
    TurnFailure,
    TurnRetried,
    UserTurn,
)
from .protocol import CheckpointNotice as CheckpointNoticeEvent
from .protocol import ToolCall as ToolCallEvent
from .protocol import ToolResult as ToolResultEvent
from .provider import (
    ChatCompletionRequest,
    ChatCompletionResponse,
    ChatMessage,
    FunctionCall,
    ProviderError,
    StreamChunk,
    Usage,
    asks_for_reasoning,
    content_as_text,
    flatten_reasoning_details,
    merge_reasoning_details,
)
from .provider import (
    ToolCall as ProviderToolCall,
)
from .provider import (
    ToolDefinition as ProviderToolDefinition,
)
from .provider_refresh import host_label
from .reply_guard import ReplyGuard, user_blocks
from .reply_retry import (
    GUARDED_CODE,
    StreamResult,
    answered,
    cap_retry_reason,
    goes_on,
    refused_before_output,
    stream_reply,
    text_cut,
)
from .reply_sides import SortedReply, sorting_of
from .restored_note import restored_note, with_restored_note
from .router import TierName, TierRouter
from .scratch import ensure_scratch
from .server_wait import no_server, waits, waits_to_start
from .session import QueuedUserMessage, Session, SessionEventLog
from .session_goal import (
    answer_goal_command,
    goal_provider_content,
    parse_goal_command,
    set_goal,
)
from .shell_jobs import ShellJob
from .shell_read_only import probe_git
from .size_recovery import (
    MAX_SIZE_RETRIES,
    SIZE_REFUSALS,
    count_images,
    shrink_after_refusal,
)
from .steer import inject_steers
from .stop_check import TurnStopCheck
from .todo_loop import (
    TodoEnd,
    TurnTodoLoop,
    add_note,
    pinned_tokens,
    request_messages,
    worded_for,
)
from .todo_notes import with_page_check
from .tools import ToolDispatcher, ToolRegistry
from .tools.aliases import rename_calls
from .tools.arguments import parse_arguments
from .tools.ask_user import denies_every_ask
from .tools.boundary import PathGuard
from .tools.consult import offered_tools
from .tools.delegate_named import with_named_workers, with_worker_mentions
from .tools.dispatch import build_decision_request, canonicalize_path_fields
from .tools.pictures import with_compact_pictures
from .tools.results import ToolResult as DispatchResult
from .tools.shell_offer import shell_offered
from .tools.tool_search import TOOL_SEARCH_NAME
from .tools.typed_text import mask_typed_text
from .turn_card import NO_REPLY, goal_answer, make_card
from .turn_fold import FoldState, fold_long_turn
from .turn_images import drop_unsendable_images
from .turn_outcome import TurnEnding, turn_ending, waits_for_answer
from .turn_place import (
    CallsLeft,
    TurnFile,
    calls_left,
    close_cut_calls,
    cut_reply,
    shown_as,
    told_of_stop,
    turn_spend,
)
from .turn_result import Left, changed_later, left_behind
from .turn_wait import GO_ON, inject_job_notes, stop_with_the_turn, wake
from .valid_text import valid_json_text
from .worker_jobs import STOPPED_CODE
from .worker_turn import inject_worker_notes, owes_the_turn, wait_for_workers
from .workspace_trust import trusted_imports
from .worktree_config import config_home, refresh_config


class ProviderLike(Protocol):
    """Structural protocol for the provider the loop talks to.

    Both ``ProviderClient`` (network) and ``MockProvider`` (offline)
    satisfy this protocol, so the loop is provider-agnostic.

    Note: ``chat_completion_stream`` is defined as a regular (non-async)
    method returning ``AsyncIterator`` because the implementations are
    async generators (``async def`` with ``yield``).  When called, they
    return an ``AsyncIterator`` directly, not a coroutine.
    """

    def chat_completion_stream(
        self,
        request: ChatCompletionRequest,
    ) -> AsyncIterator[StreamChunk | ProviderError]: ...

    async def chat_completion(
        self,
        request: ChatCompletionRequest,
    ) -> ChatCompletionResponse | ProviderError:
        """Send a single non-streaming completion request."""

        ...


log = get_logger("tstd.loop")


async def _invoke_factory(
    factory: Callable[..., Awaitable[ProviderLike]],
    tier_cfg: TierConfig,
) -> ProviderLike:
    """Call *factory* with the effective tier; zero-arg factories still work."""
    try:
        return await factory(tier_cfg)
    except TypeError:
        return await factory()


def _to_literal(cls: DecisionClass | None) -> Literal["A", "B", "C"] | None:
    """Convert a decision class enum to the wire-format literal string."""
    if cls is None:
        return None
    return cls.value


_GUARD_REASON_LIMIT = 400

# The worker's one-word verdict calls (classifier, DoD polls, judgment
# calls) cap their own reply; the tier's max_output_tokens is for turns.
# Give reasoning models room to think before emitting the verdict token.
_VERDICT_MAX_TOKENS = 256

#: (base_url, model) already warned about an empty verdict at the cap
#: (TD-5012). Verdicts run on every ambiguous tool call and every DoD
#: poll, so one warning per endpoint per process is enough.
_VERDICT_CAP_WARNED: set[tuple[str, str]] = set()


def _warn_verdict_cap_once(tier_cfg: TierConfig, base_url: str, model: str) -> None:
    """Say once why a verdict came back empty at its cap (TD-5012).

    Empty content with ``finish_reason: "length"`` on an 8-token call
    means the model spent the cap before it answered, almost always
    thinking. The parse then fails closed (Class B, or no DoD verdict),
    which looks like a judgment rather than a config gap.

    *base_url* is the host the call went to (``resolve_base_url``), so a
    bound credential's host wins over the tier URL (TD-1718). With
    ``verdict_extra_body`` already set the advice changes: the server
    seems to ignore the switch, so its spelling is the suspect.
    """
    key = (base_url, model)
    if key in _VERDICT_CAP_WARNED:
        return
    _VERDICT_CAP_WARNED.add(key)
    if tier_cfg.verdict_extra_body is None:
        advice = "Set verdict_extra_body on the worker tier to turn thinking off for verdict calls"
    else:
        advice = (
            "verdict_extra_body is set on the worker tier but the server seems to ignore "
            "it; check its switch is spelled the way the server expects"
        )
    log.warning(
        "worker verdict call hit its token cap with no answer; the model probably "
        "spent the cap thinking. " + advice,
        extra={
            "extra_fields": {
                "tier": "worker",
                "base_url": base_url,
                "model": model,
                "max_tokens": _VERDICT_MAX_TOKENS,
                "verdict_extra_body_set": tier_cfg.verdict_extra_body is not None,
            }
        },
    )


async def _clear_stale_results(
    session: Session,
    messages: list[ChatMessage],
    tier: TierName,
    tier_cfg: TierConfig,
    counter: TokenCounter,
    tool_definitions: list[ProviderToolDefinition] | None,
    policy: ClearToolResultsConfig,
) -> None:
    """Clear earlier turns' tool results in place when over budget (TD-5115).

    Announced like the in-turn trim: ``context_compacted`` with its own
    trigger, so the window shows a quiet row rather than a compaction.
    """
    cleared, stats = clear_stale_tool_results(messages, tier_cfg, counter, policy, tool_definitions)
    if stats is None:
        return
    messages[:] = cleared
    await session.conversation_changed()
    await session.event_log.add(
        ContextCompacted(
            session_id=session.id,
            dropped_messages=stats.cleared_results,
            kept_messages=stats.kept_messages,
            tokens_before=stats.tokens_before,
            tokens_after=stats.tokens_after,
            trigger="clear_stale",
            seq=1,  # overwritten by the event log
        )
    )
    log.info(
        "stale tool results cleared",
        extra={
            "extra_fields": {
                "session_id": session.id,
                "tier": tier,
                "cleared_results": stats.cleared_results,
                "tokens_before": stats.tokens_before,
                "tokens_after": stats.tokens_after,
                "counter_method": stats.counter_method,
            }
        },
    )


async def _show_progress_note(session: Session, messages: list[ChatMessage], text: str) -> None:
    """Put a note the loop wrote on the transcript and in the chat, as the assistant's."""
    messages.append(ChatMessage(role="assistant", content=text))
    await session.conversation_changed()
    await session.event_log.add(AssistantDelta(session_id=session.id, delta=text, seq=1))
    await session.event_log.end_reply()


def _nobody_can_resume(session: Session) -> bool:
    """True for a turn no person can resume: deny-and-continue or a scheduled job (TD-5475)."""
    return session.scheduled_run or denies_every_ask(session)


async def _pause_as_stuck(session: Session, reason: str) -> None:
    """Pause a turn that does not get on, until the person resumes it or writes: then the
    todo loop counts from their message."""
    await session.pause_at_cap(keep_start(reason, _GUARD_REASON_LIMIT, ""), stuck=True)
    await session.wait_for_resume()
    if session.todo_loop is not None:
        session.todo_loop.in_pause = session.message_waits


async def _tell_of_repeats(
    guard: ProgressGuard, session: Session, messages: list[ChatMessage]
) -> None:
    """Give the model a note when it repeats the same tool batch; the turn goes on
    (TD-5475), however often (TD-5593).

    When it goes on after a note, what the person wrote meanwhile takes the next one's
    place: they may know better, and would else wait for the end of the turn. Autonomy
    sessions keep their own breakers. A delegate child skips it too.
    """
    told = guard.warned_at > 0
    if session.autonomy or session.delegate_depth >= 1 or guard.before_model_call() != "warn":
        return
    if told and session.let_waiting_in():
        return
    log.warning(
        "progress guard warning",
        extra={
            "extra_fields": {"session_id": session.id, "repeats": guard.identical_streak},
        },
    )
    await add_note(session, messages, guard.warning)


#: JOURNEY1-14: the chat's earlier spend could not be read, so its budget
#: cannot be checked. A pause, not $0; Resume goes on without it.
SPEND_UNKNOWN = (
    "TST Desk could not read this chat's earlier spend, so its budget cannot be "
    "checked. Resume to go on without it."
)


def note_class_b(session: Session, event: DaemonEvent) -> None:
    """Mark an autonomous run as having made a Class B decision (the drift check reads it).

    A worker's decision relayed onto the parent's log (TD-5423) is skipped,
    as before the relay existed: whether the drift check should count it is
    an open question, not a change that story makes.
    """
    if (
        isinstance(event, DecisionLogged)
        and event.decision_class == "B"
        and event.worker_id is None
    ):
        session.autonomy_class_b = True


def spend_unknown_reason(exc: BaseException) -> str:
    """The pause for a spend read that failed: the files, and the two ways out (review round 5).

    A kept audit.db that cannot be read pauses every chat, so the person
    must be able to act from the chat itself, as the docs say.
    """
    if not isinstance(exc, SpendUnreadable) or not exc.names:
        return SPEND_UNKNOWN
    one = len(exc.names) == 1
    return (
        f"TST Desk could not read the earlier spend in {', '.join(exc.names)} in the data "
        "folder, so this chat's budget cannot be checked. Move "
        f"{'that file' if one else 'those files'} out of the data folder (keep "
        f"{'it' if one else 'them'} somewhere else: {'it is' if one else 'they are'} the "
        "audit log's evidence), or Resume to go on without the earlier spend."
    )


def _cap_violation(
    session: Session,
    tracker: CostTracker,
    session_start: float,
    iterations: int,
    skip_all: bool = False,
) -> str | None:
    """The first declared cap that is exceeded, or ``None``.

    Returns a human-readable fault summary (TD-707) — checked before
    every model call so an over-cap session pauses instead of spending.
    Skip-all (TD-806) is skip-everything: caps do not pause.
    """
    # Skip-all is an interactive escape (TD-806). An unattended run
    # still stops on the signed caps (spec §12.7).
    if skip_all and not session.autonomy:
        return None
    caps = session.boundary_config.caps
    if caps.spend_usd is not None and tracker.session_cost() >= caps.spend_usd:
        return f"spend cap exceeded: ${tracker.session_cost():.4f} >= ${caps.spend_usd:.2f}"
    elapsed_hours = (time.time() - session_start) / 3600.0
    if caps.wall_clock_hours is not None and elapsed_hours >= caps.wall_clock_hours:
        # An unattended run may have been cut since it began (autonomy/kept.py).
        took = f"{elapsed_hours:.2f}h" + (" at work" if session.autonomy else "")
        return f"wall-clock cap exceeded: {took} >= {caps.wall_clock_hours}h"
    if caps.max_iterations is not None and iterations >= caps.max_iterations:
        return f"iteration cap exceeded: {iterations} >= {caps.max_iterations}"
    return None


def with_fast(
    extra_body: dict[str, Any] | None, fast: dict[str, Any] | None
) -> dict[str, Any] | None:
    """*extra_body* with Fast's request fields merged over it (TD-5176)."""
    if not fast:
        return extra_body
    return merge_extra_body(extra_body or {}, fast)


def _stream_turn(
    provider: ProviderLike,
    model: str,
    messages: list[ChatMessage],
    tools: list[ProviderToolDefinition] | None = None,
    *,
    max_tokens: int | None = None,
    extra_body: dict[str, Any] | None = None,
    cache_prompt: bool = False,
    on_retry: Callable[[ProviderError], None] | None = None,
    one_try: bool = False,
) -> AsyncIterator[StreamChunk | ProviderError]:
    """Open a stream from the provider.

    Copies the message list so that the provider never sees the caller's
    post-stream mutations (e.g. appending the assistant response).
    Returns an ``AsyncIterator`` ready for ``async for``.

    If *tools* is provided, it is passed as the ``tools`` parameter to
    the chat completion request. *max_tokens* and *extra_body* come
    from the tier (TD-5008). *cache_prompt* asks for prompt caching
    (TD-5526): the next step starts with this one. *on_retry* hears each error the provider
    retries (TD-5476), and *one_try* has it retry none (server_wait.py).
    """
    request = ChatCompletionRequest(
        model=model,
        messages=list(messages),
        tools=tools,
        stream=True,
        max_tokens=max_tokens,
        extra_body=extra_body,
        cache_prompt=cache_prompt,
        on_retry=on_retry,
        one_try=one_try,
    )
    return provider.chat_completion_stream(request)


# How much of a provider's own reply a failure keeps for the window's Details.
_RAW_FAILURE_CHARS = 2000


def _provider_failure(
    config: ModelConfig, tier_cfg: TierConfig, detail: str, *, raw: str = ""
) -> TurnFailure:
    """A failed model call as the window's card needs it (TD-5530).

    It goes on ``turn_complete`` and nowhere else: as an assistant message it
    read as the agent's own words, and the model was sent it with every
    message after.
    """
    return TurnFailure(
        detail=detail,
        raw=redact_secrets(raw)[:_RAW_FAILURE_CHARS],
        model=tier_cfg.slug or "",
        host=host_label(tier_cfg.base_url),
        credential=resolve_credential_id(tier_cfg, config) or "",
    )


def _waited_for(session: Session) -> Sequence[ShellJob]:
    """The commands whose end begins the chat's next turn (TD-5602)."""
    goal = goal_answer(session.event_log.all_events)
    return session.shell_jobs.waited_for(waiting_words(goal, session.task_list))


def _card(session: Session, ending: TurnEnding | None) -> TurnCard | None:
    """The card of *ending*, with what the chat knows of it."""
    if ending is None:
        return None
    sides = session.reply_sides
    return make_card(
        ending.outcome,
        ending.needs,
        ending.before,
        goal_answer(session.event_log.all_events),
        session.task_list,
        held=session.asks.waiting,
        wakes=bool(_waited_for(session)),
        answered=sides is None or sides.answered,
    )


async def _emit_turn_complete(
    session: Session,
    tier: TierName,
    turn_start: float,
    tracker: CostTracker,
    failed: bool = False,
    error_code: str | None = None,
    ending: TurnEnding | None = None,
    failure: TurnFailure | None = None,
    not_run: str | None = None,
    good_enough: bool = False,
) -> None:
    """Emit a ``turn_complete`` event with cost and duration.

    TD-5299: no background worker outlives its turn; any still alive here
    (the turn failed or paused out) is stopped first.

    ``failed``/``error_code`` make a failed turn machine-visible so the UI
    can key tailored copy off the provider's typed code (TD-1008).
    ``ending`` is how the job ended, for a turn that was one (TD-5521).
    ``failure`` is what the window's card says about it (TD-5530).
    ``not_run`` names the calls that never ran for want of a goal (TD-5524).
    ``good_enough``: the person took the first version as it is (TD-5601), so a turn that
    was stopped has a card as well, with the result on it and what changed after they saw it.
    """
    if session.turn_place is not None and session.turn_place.resumed:
        await close_cut_calls(session)
    await session.workers.stop_all("the turn failed" if failed else "the turn ended")
    await stop_with_the_turn(session)
    await drop_before(session)
    # What they had goes into the chat now (TD-5574): the next message starts with
    # it, also after a restart, which forgets what no turn was told yet.
    await inject_worker_notes(session, session.conversation)
    # TD-5476: thinking held for the running turn goes with it.
    session.reasoning_echo.end_turn()
    # TD-5593: what waited for the end, in the chat before the turn's end is.
    await session.asks.turn_ended()
    await session.rest_space()
    if not failed and error_code is None:
        ending = waits_for_answer(ending, session.asks.need())
    duration = time.time() - turn_start
    card = _card(session, ending)
    if ending is None and good_enough:
        card = TurnCard(state="unchecked")
    if card is not None and card.wakes:
        await session.shell_jobs.leave(_waited_for(session))
    left = await left_behind(session) if card is not None else Left()
    if good_enough and card is not None:
        card.line = await changed_later(session, left)
    await session.event_log.add(
        TurnComplete(
            session_id=session.id,
            tokens=tracker.turn_tokens(),
            cost=tracker.turn_cost(),
            tier=tier,
            duration=round(duration, 3),
            failed=failed,
            error_code=error_code,
            outcome=ending.outcome if ending is not None else None,
            needs=ending.needs if ending is not None else [],
            before=ending.before if ending is not None else [],
            card=card,
            not_loaded=session.not_loaded,
            not_run=not_run,
            failure=failure,
            asks_waiting=len(session.asks.waiting),
            **left.fields(),
            seq=1,  # overwritten by event log
        )
    )
    await session.close_cu_session()


async def _end_of_turn(
    session: Session,
    messages: list[ChatMessage],
    todo: TurnTodoLoop,
    steps: TurnGoalSteps,
    stop_check: TurnStopCheck,
    todo_end: TodoEnd,
    tier: TierName,
    turn_start: float,
    tracker: CostTracker,
) -> Literal["goes_on", "answered", "sealed", "complete"]:
    """Do what *todo_end* says: end the turn as it stands, or run the done-check first.

    ``answered``: a message that waited goes on with a turn that got stuck. ``sealed``: the
    turn is over, and nothing runs after it. ``complete``: it ended by itself.
    """
    stuck = todo_end == "stuck"
    if stuck and not session.scheduled_run and session.let_waiting_in():
        todo.in_pause = True
        return "answered"
    # TD-5521: a turn that is stuck ends with its open items listed, and waits for nobody:
    # the next message may go on with them. TD-5524: so does a job that nobody says what to do.
    if stuck or steps.gave_up_on_goal:
        await _emit_turn_complete(
            session,
            tier,
            turn_start,
            tracker,
            ending=turn_ending(todo, steps, stop_check),
            not_run=steps.not_run(changed=todo.work.edited),
        )
        session.snapshot_branches()
        return "sealed"
    if todo_end == "retry":
        return "goes_on"
    card = _card(session, turn_ending(todo, steps, stop_check))
    sides = session.reply_sides
    no_reply = (card is not None and card.line == NO_REPLY) or (
        card is None and not session.asks.waiting and sides is not None and not sides.said_any
    )
    if no_reply and await todo.ask_for_answer(messages):
        return "goes_on"
    checked = await stop_check.at_turn_end(messages)
    if checked == "retry":
        return "goes_on"
    if checked == "stopped":
        await _finish_stopped_turn(session, tier, turn_start, tracker)
        return "sealed"
    await _emit_turn_complete(
        session,
        tier,
        turn_start,
        tracker,
        failed=checked == "failed",
        error_code="stop_check_failed" if checked == "failed" else None,
        ending=turn_ending(todo, steps, stop_check),
        not_run=steps.not_run(changed=todo.work.edited),
    )
    return "complete"


async def _refuse_prompt(
    session: Session,
    queued: QueuedUserMessage,
    reason: str,
    tier: TierName,
    tracker: CostTracker,
) -> None:
    """A user_prompt hook blocked *queued* (TD-5134).

    The window shows the message and why; the model never sees either,
    so the conversation is left as it was.
    """
    turn_start = time.time()
    session.not_loaded = None  # no model ran
    await session.event_log.add(
        UserTurn(
            session_id=session.id,
            turn_id=queued.id,
            content=queued.display,
            run_permissions=queued.run_permissions,
            line_comments=queued.line_comments,
            typed=queued.typed,
            attachments=queued.attachments,
            masked=False,
            from_app=queued.from_app,
            seq=1,
        )
    )
    await session.user_turn_logged(queued)
    note = f"{HOOK_BLOCKED_NOTE}{reason}"
    await session.event_log.add(AssistantDelta(session_id=session.id, delta=note, seq=1))
    await session.event_log.end_reply()
    await _emit_turn_complete(session, tier, turn_start, tracker, error_code="hook_blocked")


def brain_opens_this_message(
    session: Session, config: ModelConfig, queued: QueuedUserMessage
) -> bool:
    """Whether the team's "Brain opens every message" applies to this turn.

    An unattended run's continue prompts, and a turn that the app starts since a
    command ended (TD-5602), are not the person's messages: the
    Brain opens the run, and its steps go on with the chat's count (TD-5393
    review), or every step would be a Brain call. The mark is on the queued
    message itself, so the person's own message is never taken for one.
    """
    if queued.autonomy_step or queued.from_app:
        return False
    if session.brain_every_message is not None:
        return session.brain_every_message()
    team = config.presets.get(config.active_preset)
    return bool(team is not None and team.brain_every_message)


async def _finish_stopped_turn(
    session: Session,
    tier: TierName,
    turn_start: float,
    tracker: CostTracker,
) -> None:
    """Seal a turn the user stopped. The session stays open (TD-5003).

    ``failed`` stays false and the code is ``stopped``, which the UI
    treats as silence. The flag is cleared before the emit so a second
    check during the await cannot seal the turn twice.
    """
    if not session.stop_turn_requested:
        return
    if session.state == "paused":
        await session.set_state("running", reason="turn stopped")
    good_enough = session.good_enough
    session.acknowledge_stop_turn()
    await _emit_turn_complete(
        session,
        tier,
        turn_start,
        tracker,
        failed=False,
        error_code="stopped",
        good_enough=good_enough,
    )
    log.info(
        "turn stopped",
        extra={"extra_fields": {"session_id": session.id, "tier": tier}},
    )


def _rule_rel_path(session: Session, path: Path) -> str:
    """Render a rule's source path workspace-relative for the timeline."""
    try:
        return path.relative_to(Path(session.workspace_path)).as_posix()
    except ValueError:
        try:
            return path.resolve().relative_to(Path(session.workspace_path).resolve()).as_posix()
        except (ValueError, RuntimeError):  # RuntimeError: a link to itself
            return path.name


def _parse_tool_call_stream(
    tool_calls: dict[int, dict[str, str | int]],
    chunk: StreamChunk,
) -> None:
    """Accumulate tool call deltas from a stream chunk into *tool_calls*."""
    if not chunk.delta.tool_calls:
        return
    for tc in chunk.delta.tool_calls:
        entry = tool_calls.get(tc.index)
        if entry is None:
            entry = {
                "index": tc.index,
                "id": tc.id or "",
                "name": tc.function_name or "",
                "arguments": "",
            }
            tool_calls[tc.index] = entry
        if tc.function_name:
            entry["name"] = tc.function_name
        if tc.function_arguments:
            args = entry["arguments"]
            assert isinstance(args, str)
            entry["arguments"] = args + tc.function_arguments


async def _stream_and_parse(
    provider: ProviderLike,
    model_slug: str,
    messages: list[ChatMessage],
    session: Session,
    tool_definitions: list[ProviderToolDefinition] | None,
    tracker: CostTracker,
    tier: TierName,
    tier_cfg: TierConfig,
    *,
    emit_events: bool = True,
    on_usage: Callable[[Usage], None] | None = None,
    response_id: str | None = None,
    guard: ReplyGuard | None = None,
    cache_prompt: bool = False,
    on_retry: Callable[[ProviderError], None] | None = None,
    sorting: SortedReply | None = None,
) -> StreamResult:
    """Call the provider, stream deltas, and accumulate tool calls.

    The request caps generation at the tier's ``max_output_tokens`` and
    carries its ``extra_body`` (TD-5008), so the turn and the progress
    check both send them.

    *on_usage* receives the call's reported usage once the stream closes
    (TD-5007: the main turn call feeds token calibration from it).

    *response_id* stamps every delta and reasoning chunk this call
    emits, so a stall can withdraw exactly this response (TD-5159).

    *sorting* keeps what the agent writes for the app out of the text the
    person reads (TD-5607); ``content`` has all of it.

    Returns:
        A :class:`StreamResult` of ``(collected_content, tool_calls, failed,
        error_msg, error_code, raw_detail, finish_reason, reasoning_details,
        began, retryable, response_id, endpoint_failed)``.
        ``error_code`` is the provider's typed code (e.g. ``auth_failed``)
        so clients can key tailored copy off it (TD-1008). ``raw_detail`` is
        the upstream body for the log; it is empty unless the chunk is a
        ``ProviderError``. ``finish_reason`` is the last one the stream
        reported, or ``None``; ``"length"`` means the reply stopped at
        ``max_output_tokens`` (TD-5008). ``reasoning_details`` is the
        OpenRouter array to echo on the next assistant message (TD-1903),
        or ``None`` when the stream carried none. ``began`` says a chunk
        arrived, after which the provider no longer retries (TD-5159).
        ``retryable`` is the provider's flag on the error that ended the
        call, which is what moves a turn to a backup endpoint (TD-5120);
        ``endpoint_failed`` does the same for a reply the endpoint cut off
        partway, which is not retried.
    """
    collected_content = ""
    began = False
    tool_calls: dict[int, dict[str, str | int]] = {}
    collected_details: list[dict[str, Any]] = []
    collected_reasoning = ""
    failed = False
    retryable = False
    endpoint_failed = False
    resendable = False
    cause = ""
    error_msg = ""
    error_code: str | None = None
    status_code = 0
    retry_after: float | None = None
    taken = False
    raw_detail = ""
    finish_reason: str | None = None

    # TD-1804: usage is collected from any chunk that carries it and
    # recorded once, after the stream closes.  Providers disagree about
    # where it rides: Ollama sends it on a chunk *after* the one carrying
    # ``finish_reason``, OpenAI and vLLM on a trailing usage-only chunk, and
    # a co-emitting provider (``MockProvider``) puts both on one chunk.
    # Gating on both fields therefore dropped the row entirely for the first
    # two, and recording per usage-bearing chunk would bill a provider that
    # repeats cumulative usage more than once.  Reconciling at stream end is
    # one row and one cost_update per call for all of them; last-wins keeps
    # the complete cumulative figure rather than a partial first one.
    usage: Usage | None = None

    level = with_fast(
        with_effort(
            tier_cfg.extra_body,
            session.router.effort if session.router is not None else DEFAULT_EFFORT,
            tier_supports=tier_cfg.reasoning_effort,
        ),
        session.router.fast_extra_body if session.router is not None else None,
    )
    asked, clock = time.time(), time.monotonic()
    session.model_asked_at = asked
    stream = _stream_turn(
        provider,
        model_slug,
        messages,
        tool_definitions,
        max_tokens=tier_cfg.max_output_tokens,
        extra_body=level,
        cache_prompt=cache_prompt,
        on_retry=on_retry,
        one_try=session.server_wait.one_try,
    )
    pieces = PieceWriter(session.event_log)
    try:
        # ERR2A-05: Stop and Cancel end the wait for the next chunk too,
        # including a hung request or a retry's sleep inside the provider.
        async for chunk in until_abort(stream, session):
            if session.cancel_requested or session.stop_turn_requested:
                failed = True
                error_msg = "cancelled" if session.cancel_requested else "stopped"
                break

            if isinstance(chunk, ProviderError):
                failed, error_msg, error_code = True, chunk.message, chunk.code
                status_code = chunk.status_code
                raw_detail = chunk.detail
                retryable, endpoint_failed = chunk.retryable, chunk.endpoint_failed
                resendable, cause = chunk.resendable, chunk.cause
                retry_after, taken = chunk.retry_after, chunk.taken
                break
            if not began:
                session.server_wait.answers()
            began = True

            # Stream reasoning delta (TD-1901).  The plaintext is emitted,
            # never folded into `collected_content`: that string is replayed to
            # the provider as assistant speech, and feeding a model its own
            # scratchpad back as something it said is both wrong and paid for.
            # A reasoning model spends minutes here, so this is also the only
            # sign of life the window gets before the answer starts.
            # `reasoning_details` is different: OpenRouter requires the raw
            # array back on the next assistant message, so it is kept apart
            # (TD-1903).
            if chunk.delta.reasoning_details:
                merge_reasoning_details(collected_details, chunk.delta.reasoning_details)
            thinking = chunk.delta.reasoning
            if thinking and not chunk.delta.reasoning_details:
                collected_reasoning += thinking
            if thinking is None and chunk.delta.reasoning_details:
                thinking = flatten_reasoning_details(chunk.delta.reasoning_details)
            if thinking and emit_events:
                await pieces.write(
                    AssistantReasoning(
                        session_id=session.id,
                        delta=thinking,
                        response_id=response_id,
                        seq=1,
                    )
                )

            # Stream content delta. A caller that turns emission off keeps
            # the text out of the chat.
            if chunk.delta.content:
                collected_content += chunk.delta.content
                if sorting is not None:
                    await sorting.feed(pieces, chunk.delta.content)
                elif emit_events:
                    await pieces.write(
                        AssistantDelta(
                            session_id=session.id,
                            delta=chunk.delta.content,
                            response_id=response_id,
                            seq=1,
                        )
                    )

            # TD-5175: a reply that turned to junk ends here; the caller
            # withdraws it and asks again (reply_retry.py).
            if guard is not None:
                tripped = guard.feed(reasoning=thinking or "", content=chunk.delta.content or "")
                if tripped is not None:
                    failed, error_code = True, GUARDED_CODE
                    error_msg = f"reply cut by the reply guard: {tripped}"
                    log.warning(
                        "reply guard tripped",
                        extra={
                            "extra_fields": {
                                "session_id": session.id,
                                "reason": tripped,
                                "tier": tier,
                            }
                        },
                    )
                    break

            # Accumulate tool call deltas
            _parse_tool_call_stream(tool_calls, chunk)

            if chunk.usage is not None:
                usage = chunk.usage
            if chunk.finish_reason:
                finish_reason = chunk.finish_reason
        else:
            # The stream ended because Stop or Cancel cut it short.
            if (session.cancel_requested or session.stop_turn_requested) and not failed:
                failed = True
                error_msg = "cancelled" if session.cancel_requested else "stopped"
    finally:
        # A generator cannot close itself when its consumer stops reading
        # (Stop, a provider error): left to the async-generator finalizer,
        # the connection stayed open until this function returned and a
        # task was scheduled to close it, and the server kept generating
        # meanwhile. Closing here hangs up before the turn moves on (TD-5158).
        try:
            if sorting is not None:
                await sorting.close(
                    pieces, calls=bool(tool_calls), cut=failed or finish_reason == LENGTH_FINISH
                )
            await pieces.close()
        finally:
            await hang_up(stream)

    if not failed:
        await session.event_log.end_reply(response_id)

    # Tokens the provider reported are recorded even when the call ended
    # badly — they were spent either way, and a cancelled or failed call
    # that bills nothing is the one way an audit ledger can understate real
    # consumption.
    server = tier_cfg.base_url
    if usage is not None:
        tracker.record(tier, usage, tier_cfg)
        if tracker.full_reads is not None:
            tracker.full_reads.note(
                server,
                model_slug,
                messages,
                tool_definitions,
                level,
                usage,
                asked=asked,
                ended=time.time(),
                price=tracker.price_of_reading_again(tier, usage, tier_cfg),
            )
        # TD-1006: the cost meter updates as costs accrue — one
        # cost_update per recorded call, not one per turn.
        await session.event_log.add(tracker.emit_cost_update(session.id))
        if on_usage is not None:
            on_usage(usage)
    elif began and tracker.full_reads is not None:
        tracker.full_reads.answering(server, model_slug, time.time())
    if tracker.keep_warm is not None:
        # TD-5596: what a long wait would have the provider forget.
        sent = ChatCompletionRequest(
            model=model_slug,
            messages=list(messages),
            tools=tool_definitions,
            extra_body=level,
            cache_prompt=cache_prompt,
        )
        tracker.keep_warm.answered(
            provider, sent, usage, tier, tier_cfg, took=time.monotonic() - clock
        )

    # TD-5569: arguments can spell half a character too, and every reader of
    # them (a path, a file's text) would fail on it.
    for call in tool_calls.values():
        call["arguments"] = valid_json_text(str(call["arguments"]))

    return StreamResult(
        collected_content,
        tool_calls,
        failed,
        error_msg,
        error_code,
        raw_detail,
        finish_reason,
        collected_details or None,
        began,
        retryable,
        response_id,
        endpoint_failed,
        collected_reasoning,
        resendable,
        tier_cfg.max_output_tokens,
        status_code,
        cause,
        retry_after,
        taken,
        sorting.less_than(collected_content) if sorting is not None else None,
        sorting is not None and sorting.corrects,
    )


async def _stream_turn_reply(
    provider: ProviderLike,
    model_slug: str,
    messages: list[ChatMessage],
    session: Session,
    tool_definitions: list[ProviderToolDefinition] | None,
    tracker: CostTracker,
    tier: TierName,
    tier_cfg: TierConfig,
    counter: CalibratedTokenCounter,
    config: ModelConfig,
    *,
    raise_cap: bool = False,
    continues: bool = False,
) -> StreamResult:
    """The turn's own model call. Only it teaches the token ratio (TD-5007).

    A stall after output began is withdrawn from the window and the call
    is made once more under ``provider_retry`` (TD-5159, reply_retry.py).
    A reply that spent the output cap thinking is asked once more with a
    larger cap, when the window has room for one (TD-5233); every later
    attempt of this call keeps the larger cap. *raise_cap* starts there:
    the reply before this one was cut in plain text, and this call goes on
    from it (TD-5502). *continues* says that of a call made again, whatever
    its cap. A host that asks for the model's thinking back teaches the
    session to send it, and the call is made once more (TD-5476,
    reasoning_echo.py).
    """
    continues = continues or raise_cap
    again = functools.partial(
        _stream_turn_reply,
        provider,
        model_slug,
        messages,
        session,
        tool_definitions,
        tracker,
        tier,
        tier_cfg,
        counter,
        config,
        continues=continues,
    )
    guard_cfg = tier_cfg.reply_guard
    allowed = (
        user_blocks(
            content_as_text(m.content)
            for m in messages
            if m.role == "user" and m.content is not None
        )
        if guard_cfg is not None
        else frozenset()
    )
    last_trip: list[str | None] = [None]
    # TD-5459: the todo list rides at the end of the request, never stored.
    request = request_messages(session, messages)
    prompt_tokens, _ = estimate_tokens(request, counter, tool_definitions)
    # A size refusal may have taught a smaller window (TD-5456).
    window = session.size_limits.tier(tier_cfg).context_window
    own = tier_cfg.max_output_tokens
    # TD-5461: a raised cap that worked earlier in the session is the start.
    start = session.reply_limits.start(tier_cfg, prompt_tokens, window)
    raised = raised_output_cap(own, window, prompt_tokens)
    if raised is not None and raised <= start:
        raised = None
    raise_cap = raise_cap and raised is not None
    # max_retries 0 turns this off, as it does the stall retry. A call that
    # starts at the larger cap has none left to ask with.
    cap_retries = (
        min(1, config.provider_retry.max_retries) if raised is not None and not raise_cap else 0
    )
    ate_cap = [raise_cap]
    echoing = session.reasoning_echo.echoes(tier_cfg)

    # TD-5530: the call is waiting to be tried again; the window says which
    # try comes next. The provider tells of it in a plain call, so each
    # notice is a task of its own, done before the reply is read further.
    notices: list[asyncio.Task[DaemonEvent]] = []

    def heard(error: ProviderError) -> None:
        # A refusal a provider retry got past still teaches (TD-5476).
        if asks_for_reasoning(error.status_code, error.message, error.detail):
            _learn_echo(session, tier_cfg, model_slug, messages)
        notice = ProviderRetry(
            session_id=session.id,
            attempt=len(notices) + 2,
            of=config.provider_retry.max_retries + 1,
            code=error.code,
            seq=1,
        )
        notices.append(asyncio.create_task(session.event_log.add(notice)))

    def attempt(response_id: str) -> Awaitable[StreamResult]:
        cfg = tier_cfg
        sent = raised if ate_cap[0] and raised is not None else start
        if sent != own:
            cfg = cfg.model_copy(update={"max_output_tokens": sent})
        guard = None
        if guard_cfg is not None:
            guard = ReplyGuard(guard_cfg, allowed_blocks=allowed, tools=bool(tool_definitions))
            # After runaway thinking, the retry may answer with thinking off.
            if last_trip[0] == "thinking_cap" and guard_cfg.retry_extra_body:
                cfg = cfg.model_copy(
                    update={
                        "extra_body": merge_extra_body(
                            tier_cfg.extra_body or {}, guard_cfg.retry_extra_body
                        )
                    }
                )

        async def run() -> StreamResult:
            notices.clear()  # each call has its own tries
            # JOURNEY1-10: say who writes this response, before its text.
            author = AssistantModel(
                session_id=session.id,
                response_id=response_id,
                tier=tier,
                model=model_slug,
                continues=continues,
                clean=True,
                seq=1,
            )
            await session.event_log.add(author)
            sides = sorting_of(session, author, messages)
            result = await _stream_and_parse(
                provider,
                model_slug,
                request,
                session,
                tool_definitions,
                tracker,
                tier,
                cfg,
                on_usage=_calibration_observer(counter, request, tool_definitions),
                response_id=response_id,
                guard=guard,
                cache_prompt=caching(config, cfg) is True,
                on_retry=heard,
                sorting=sides,
            )
            if not result.failed:
                cut = result.finish_reason == LENGTH_FINISH and not result.tool_calls
                session.cut_reply = sides.quiet if cut else None
            await asyncio.gather(*notices)
            last_trip[0] = (
                result.error_msg.rsplit(": ", 1)[-1] if result.error_code == GUARDED_CODE else None
            )
            if cap_retry_reason(result) is not None:
                ate_cap[0] = True
            elif sent > own and answered(result):
                _learn_reply_limit(session, tier_cfg, model_slug, sent)
            return result

        return run()

    result = await stream_reply(
        attempt,
        session,
        config.provider_retry,
        guard_retries=guard_cfg.retries if guard_cfg is not None else 0,
        cap_retries=cap_retries,
        raised_cap=raised,
        backup_left=session.turn_backups is not None and session.turn_backups.left(tier),
        one_try=session.server_wait.one_try,
    )
    session.server_wait.note(model_slug, result)
    if raise_cap and refused_before_output(result, session):
        # The host will not take the larger cap: go on at the start cap.
        log.warning(
            "the larger output cap was refused; going on at the usual cap",
            extra={
                "extra_fields": {
                    "session_id": session.id,
                    "model": model_slug,
                    "max_tokens": raised,
                    "code": result.error_code,
                }
            },
        )
        return await again()
    if start > own and not ate_cap[0] and refused_before_output(result, session):
        # The host will not take the learned cap now (a smaller credit
        # balance, a lower limit): forget it and ask at the tier's own.
        session.reply_limits.forget(tier_cfg)
        log.warning(
            "the learned output cap was refused; asking again at the tier's cap",
            extra={
                "extra_fields": {
                    "session_id": session.id,
                    "model": model_slug,
                    "max_tokens": start,
                    "code": result.error_code,
                }
            },
        )
        return await again()
    if (
        result.failed
        and not result.began
        and asks_for_reasoning(result.status_code, result.error_msg, result.raw_detail)
        and not (session.cancel_requested or session.stop_turn_requested)
    ):
        _learn_echo(session, tier_cfg, model_slug, messages)
        if not echoing:
            # Once: the session echoes now, so this call does not come back here.
            return await again(raise_cap=raise_cap)
    return result


def _partial_reply(text: str, reply: StreamResult) -> ChatMessage:
    """What a reply that broke off had said, as the conversation keeps it."""
    return ChatMessage(role="assistant", content=text, shown=reply.shown, corrects=reply.corrects)


def _learn_echo(
    session: Session, tier_cfg: TierConfig, model_slug: str, messages: list[ChatMessage]
) -> None:
    """Send this model's thinking back for the rest of the session (TD-5476).

    The running turn's held thinking goes on its steps now, so the resend
    carries all of it.
    """
    if session.reasoning_echo.learn(tier_cfg):
        filled = session.reasoning_echo.fill(messages)
        log.info(
            "the model's host asked for its thinking back; sending it from now on",
            extra={
                "extra_fields": {
                    "session_id": session.id,
                    "model": model_slug,
                    "steps_filled": filled,
                }
            },
        )


def _learn_reply_limit(session: Session, tier_cfg: TierConfig, model_slug: str, cap: int) -> None:
    """Keep a raised cap that came back with an answer (TD-5461)."""
    if session.reply_limits.learn(tier_cfg, cap):
        log.info(
            "output cap raised for this session",
            extra={
                "extra_fields": {
                    "session_id": session.id,
                    "model": model_slug,
                    "max_tokens": cap,
                    "tier_max_tokens": tier_cfg.max_output_tokens,
                }
            },
        )


@dataclass
class _BackupReply:
    """Where a turn's call ended up after its tier's backups (TD-5120)."""

    reply: StreamResult
    tier_cfg: TierConfig
    counter: CalibratedTokenCounter
    provider: ProviderLike


def _keychain_failure(error: KeychainError) -> StreamResult:
    """A backup whose key is not stored fails the turn saying so (TD-1008).

    So does a host the machine policy does not allow (TD-5419), by name.
    """
    return StreamResult(
        content="",
        tool_calls={},
        failed=True,
        error_msg=str(error),
        error_code=error.turn_code,
        raw_detail="",
        finish_reason=None,
        reasoning_details=None,
        began=False,
    )


#: What a step leads to: the next one, the turn's end, or the end of the whole loop.
Follows = Literal["goes_on", "over", "closed"]

_Reoffer = Callable[[TierConfig, CalibratedTokenCounter], list[ProviderToolDefinition] | None]


def _reoffer(
    deferral: McpToolDeferral | None,
    definitions: list[ProviderToolDefinition] | None,
    session: Session,
    tier: TierName,
    messages: list[ChatMessage],
    wanted: Sequence[str] = (),
) -> _Reoffer:
    """The step's tool list as one model's call should send it.

    Called for the tier's own model and again for each backup it moves
    to, so a backup with a smaller window defers MCP tools on its first
    call as on every later one (TD-5161). *wanted* are the tools the
    loop's notes ask for (TD-5483).
    """

    def offer(
        tier_cfg: TierConfig, counter: CalibratedTokenCounter
    ) -> list[ProviderToolDefinition] | None:
        if deferral is None:
            return definitions
        return deferral.offer(
            definitions,
            session=session,
            tier=tier,
            tier_cfg=tier_cfg,
            counter=counter,
            messages=messages,
            wanted=wanted,
        )

    return offer


async def _reply_with_backups(
    reply: StreamResult,
    chain: BackupChain,
    *,
    session: Session,
    provider: ProviderLike,
    counter: CalibratedTokenCounter,
    messages: list[ChatMessage],
    tool_definitions: _Reoffer,
    tracker: CostTracker,
    config: ModelConfig,
    client_for: Callable[[TierConfig], Awaitable[ProviderLike]],
    counter_for: Callable[[TierConfig], CalibratedTokenCounter],
    overflow_retried: bool,
    raise_cap: bool,
    on_switch: Callable[[TierConfig], Awaitable[None]],
    set_system: Callable[[TierConfig], None],
) -> _BackupReply:
    """Send the turn's request down the tier's backups until one answers.

    *reply* is the failed call to ``chain.current``, after its retry
    budget. Each backup gets the same conversation, fitted to its own
    window with its own calibrated counter, through its own client, and
    its own ``provider_retry`` budget (TD-5120). The chain stays where it
    stopped, so the rest of the turn uses that backup. When the last one
    fails too, its failure is the turn's. *raise_cap* goes to each backup's
    call: the request goes on from a reply that was cut (TD-5502).
    *tool_definitions* gives each backup the tool list for its own window
    (MCP deferral, TD-5161), *set_system* the system message with its own
    reply limit (TD-5557).
    """
    tier_cfg = chain.current
    while backup_wanted(reply) and not (session.cancel_requested or session.stop_turn_requested):
        previous = tier_cfg
        backup = chain.advance(reply)
        if backup is None:
            break
        tier_cfg = backup
        await announce_switch(session, chain, previous, reply)
        await on_switch(tier_cfg)
        set_system(tier_cfg)
        counter = counter_for(tier_cfg)
        tools = tool_definitions(tier_cfg, counter)
        session.context_meter = ContextMeter(
            chain.tier, tier_cfg, counter, tools, fallback=chain.position
        )
        try:
            provider = await client_for(tier_cfg)
        except KeychainError as e:
            reply = _keychain_failure(e)
            break
        await _fit_prompt(
            session,
            messages,
            chain.tier,
            tier_cfg,
            counter,
            tools,
            overflow_retried=overflow_retried,
            max_prompt_images=config.computer_use.max_prompt_images,
            clear_policy=config.clear_tool_results,
            fold_at_tokens=config.compaction.fold_at_tokens,
        )
        reply = await _stream_turn_reply(
            provider,
            tier_cfg.require_slug(),
            messages,
            session,
            tools,
            tracker,
            chain.tier,
            tier_cfg,
            counter,
            config,
            raise_cap=raise_cap,
        )
    return _BackupReply(reply, tier_cfg, counter, provider)


def _carries_non_text(messages: list[ChatMessage]) -> bool:
    """True when any message has a part the estimate cannot size.

    That is an image part, or echoed ``reasoning_details`` (TD-1903):
    the estimate counts the array's JSON, but the provider bills the
    thinking it stands for, and an encrypted blob's length says nothing
    about that.
    """
    return any(
        bool(message.reasoning_details)
        or (
            isinstance(message.content, list)
            and any(part.get("type") != "text" for part in message.content)
        )
        for message in messages
    )


def _calibration_observer(
    counter: CalibratedTokenCounter,
    messages: list[ChatMessage],
    tools: list[ProviderToolDefinition] | None,
) -> Callable[[Usage], None] | None:
    """Usage callback that teaches *counter* this call's real size.

    The raw estimate is taken now, from the base counter, over exactly
    what is about to be sent. A calibrated estimate here would compound
    the ratio call after call. A screenshot is billed in tokens the text
    estimate never counts, so an image-bearing call teaches nothing.
    """
    if _carries_non_text(messages):
        return None
    raw_estimate, _ = estimate_tokens(messages, counter.base, tools)

    def _observe(usage: Usage) -> None:
        counter.observe(raw_estimate, usage.prompt_tokens)

    return _observe


def brain_manifest_config(config: ModelConfig, store: CalibrationStore) -> ManifestConfig:
    """The workspace map's limits for *config*'s brain tier (TD-5006, TD-5013).

    The map's share of the window becomes bytes at the brain endpoint's
    learned characters per token, keyed exactly as the turn's token
    counter keys it (``calibration_key``). *config* is the snapshot the
    session calls (its preset's, TD-1721, else the daemon's). The loop
    and the instruction inspector both size the map here. The figure is
    taken when the assembler is built and kept for the loop: a map that
    resized as the ratio moved would change the prompt prefix on every
    call.

    A brain tier on a loopback server with no slug in the config is
    resolved by discovery on the first turn (TD-1805), after a loop has
    built its assembler. Until then there is no key, so that loop's map
    is sized at the flat 4 characters per token.
    """
    brain = effective_tier(config, "brain", cu_heavy=False)
    return manifest_config_for_window(
        brain.context_window, chars_per_token=tier_chars_per_token(store, brain)
    )


async def _build_assistant_tool_call(
    session: Session,
    tool_calls: dict[int, dict[str, str | int]],
    dispatcher: ToolDispatcher | None = None,
) -> list[ProviderToolCall]:
    """Build provider-format tool calls from the accumulated deltas.

    Emits a ``ToolCall`` event for each tool call, classifying each via
    the dispatcher's classifier so the event carries the decision class
    (TD-702).  The classification is attached to the session's append-only
    event log — the audit record — *before* the tool executes.

    Returns:
        A list of ``ProviderToolCall`` objects ready to append to the
        conversation.
    """
    provider_tool_calls: list[ProviderToolCall] = []
    for idx in sorted(tool_calls, key=lambda k: k):
        tc_sorted = tool_calls[idx]
        tc_id = str(tc_sorted["id"])
        tc_name = str(tc_sorted["name"])
        tc_args = str(tc_sorted["arguments"])

        provider_tool_calls.append(
            ProviderToolCall(
                id=tc_id,
                type="function",
                function=FunctionCall(
                    name=tc_name,
                    arguments=tc_args,
                ),
            )
        )

        # Emit a ToolCall event for the client
        parsed_args: dict[str, object] = {}
        if tc_args:
            try:
                parsed_args = json.loads(tc_args)
            except json.JSONDecodeError:
                parsed_args = {"_raw": tc_args}

        # Classify now (before execution) so the event carries the class.
        # Paths are joined to the workspace exactly as dispatch joins them,
        # or a relative path resolves against the daemon's cwd and the
        # event says C for a call dispatch runs as A (TD-5148).  The event
        # keeps the arguments the model sent.
        decision_class: Literal["A", "B", "C"] | None = None
        if dispatcher is not None:
            tool = dispatcher.registry.get(tc_name)
            if tool is not None and dispatcher.classifier is not None:
                joined = canonicalize_path_fields(tool, parsed_args, dispatcher.path_guard)
                # TD-5471: a signed-in site asks, so the event says so too.
                request = await dispatcher.with_browser_site(
                    build_decision_request(tool, joined), session
                )
                cls = (await dispatcher.classifier.classify(request)).decision_class
                decision_class = _to_literal(cls)

        await session.event_log.add(
            ToolCallEvent(
                session_id=session.id,
                tool_call_id=tc_id,
                name=tc_name,
                # CU-08: the log and the screen get the length of typed text.
                arguments=mask_typed_text(tc_name, parsed_args),
                decision_class=decision_class,
                seq=1,
            )
        )
        mark_cu_tool(session, tc_name)
        await session.open_cu_session(tc_name)

    return provider_tool_calls


def _cu_offered(
    definitions: list[ProviderToolDefinition] | None,
    *,
    browser: Collection[str] | None = None,
    github: bool = True,
) -> list[ProviderToolDefinition] | None:
    """CU-01: desktop tools are not offered while computer use is off or stopped.

    TD-5471: nor a browser tool that *browser* doesn't name, that is while its
    browser is not there (no TST Desk app, no Chrome, or the stand-in mock); None
    is all of them. TD-5579:
    nor the GitHub tools while *github* is false: nobody is signed in there.
    """
    closed = cu_gate.closed_reason() is not None
    if definitions is None or (not closed and browser is None and github):
        return definitions

    def hidden(name: str) -> bool:
        return (
            (closed and cu_gate.is_gated_tool(name))
            or (browser is not None and is_browser_tool(name) and name not in browser)
            or (not github and name in GITHUB_TOOLS)
        )

    return [d for d in definitions if d.function is None or not hidden(d.function.name)]


async def browser_offered(dispatcher: ToolDispatcher | None) -> frozenset[str] | None:
    """The browser tools this turn offers (TD-5471), or None for all of them.

    The dispatcher's browser answers; one with no browser handlers bound,
    as in most tests, offers them all.
    """
    check = dispatcher.browser_tools_there if dispatcher is not None else None
    return None if check is None else await check()


async def github_offered(dispatcher: ToolDispatcher | None, session: Session) -> bool:
    """Whether the GitHub tools are offered (TD-5579); without their handlers, they are."""
    check = dispatcher.github_available if dispatcher is not None else None
    return check is None or await check(session)


def _image_part(mime: str, data: bytes) -> dict[str, Any]:
    """One ``image_url`` part carrying *data* as a data URL (TD-4705)."""
    url = f"data:{mime};base64," + base64.b64encode(data).decode("ascii")
    return {"type": "image_url", "image_url": {"url": url}}


def _tool_message_content(result: Any) -> Any:
    """Tool output for the provider. Images are vision parts, not text.

    A screenshot (TD-1729) and a file ``fs_read`` opened (TD-5130) both
    follow the text, in that order.
    """
    text = result.output
    parts: list[dict[str, Any]] = []
    png = getattr(result, "image_png", None)
    if png:
        parts.append(_image_part("image/png", png))
    for image in getattr(result, "images", ()):
        parts.append(_image_part(image.mime, image.data))
    if not parts:
        return text
    return [{"type": "text", "text": text}, *parts]


def _call_arguments(call: Mapping[str, str | int]) -> dict[str, Any]:
    """A call's arguments parsed, or empty when they are not a JSON object."""
    try:
        arguments = json.loads(str(call["arguments"]) or "{}")
    except json.JSONDecodeError:
        return {}
    return arguments if isinstance(arguments, dict) else {}


def _batch_calls(
    tool_calls: dict[int, dict[str, str | int]],
) -> list[tuple[str, dict[str, Any]]]:
    """The batch's calls as (name, parsed arguments), in order (TD-5459)."""
    return [
        (str(tool_calls[idx]["name"]), _call_arguments(tool_calls[idx]))
        for idx in sorted(tool_calls)
    ]


#: The goal gate's texts for a call made before there is a goal. Its other
#: texts (answer first, check first) share ``GATE_CODE``.
_NO_GOAL_YET = frozenset(
    with_page_check(text, there) for text in (NO_GOAL, PUNCH_NO_GOAL) for there in (False, True)
)


async def _dispatch_and_append_results(
    dispatcher: ToolDispatcher,
    session: Session,
    messages: list[ChatMessage],
    tool_calls: dict[int, dict[str, str | int]],
    *,
    refused: Mapping[str, str] | None = None,
    collected: list[DispatchResult] | None = None,
    left: CallsLeft | None = None,
) -> list[ToolNote]:
    """Execute tool calls and append their results to the conversation.

    Emits ``ToolResult`` events for each dispatch result. Returns one
    progress-guard note per result (:class:`ToolNote`).
    A call in *refused* comes back unrun with its text (TD-5466).
    *collected* receives the results in call order.

    The result of a call that ran is in the chat's log as soon as the call has
    ended, and in the conversation once those before it have too: a restart in
    the middle finds every call that ran, also one that others were still
    running beside (TD-5587). *left* is what such a restart left of these calls.
    """
    # Build (tool_call_id, name, arguments) list for batch dispatch
    dispatch_items: list[tuple[str, str, dict[str, Any]]] = []
    for idx in sorted(tool_calls, key=lambda k: k):
        tc_sorted = tool_calls[idx]
        tc_id = str(tc_sorted["id"])
        tc_name = str(tc_sorted["name"])
        dispatch_items.append((tc_id, tc_name, parse_arguments(str(tc_sorted["arguments"]))))

    # Skip dispatch if the session was cancelled during streaming
    if session.cancel_requested:
        return []

    # Dispatch (parallel-safe tools run concurrently). A refused call never
    # reaches the dispatcher; its result says why (TD-5466).
    refused = refused or {}
    left = left or CallsLeft()
    place = session.turn_place
    # A helper's files are told in the chat of whoever sent it (TD-5579).
    top = session.delegate_depth == 0
    steering = await asyncio.to_thread(steers_later.look, session.workspace_path) if top else {}
    results: list[DispatchResult] = []
    notes: list[ToolNote] = []
    ended: dict[str, DispatchResult] = dict(left.results)
    for call_id, call_name, _ in dispatch_items:
        if call_id in refused and call_id not in ended:
            ended[call_id] = DispatchResult(
                tool_call_id=call_id,
                name=call_name,
                status="error",
                output=refused[call_id],
                error_code=GATE_CODE,
            )
    to_run = [item for item in dispatch_items if item[0] not in ended]
    known = frozenset(ended)  # nothing runs for these: the log has them in call order
    in_order = iter(dispatch_items)
    upcoming = next(in_order, None)
    one_by_one = asyncio.Lock()

    async def append_ended() -> bool:
        """Append the results that are next in call order. Whether there were any."""
        nonlocal upcoming
        found = False
        while upcoming is not None and upcoming[0] in ended:
            call_id, _, arguments = upcoming
            upcoming = next(in_order, None)
            await append(ended.pop(call_id), arguments)
            found = True
        return found

    async def say(r: DispatchResult) -> None:
        """Log what came back for a call, unless the log has it."""
        if r.tool_call_id not in left.logged:
            await session.event_log.add(
                ToolResultEvent(
                    session_id=session.id,
                    tool_call_id=r.tool_call_id,
                    status=r.status,
                    output=r.output,
                    truncated=r.truncated,
                    error_code=r.error_code,
                    diff=r.diff,
                    allowed_by=list(r.allowed_by),
                    transcript=list(r.transcript),
                    hooks=list(r.hooks),
                    waits_for="goal" if refused.get(r.tool_call_id) in _NO_GOAL_YET else None,
                    check_code=r.check_code,
                    seq=1,
                )
            )
        # One-time checkpoint degradation notices (TD-705), e.g. a
        # non-git workspace or pre-existing uncommitted changes.
        if r.checkpoint_notice is not None:
            await session.event_log.add(
                CheckpointNoticeEvent(
                    session_id=session.id,
                    code=r.checkpoint_notice.code,
                    message=r.checkpoint_notice.message,
                    seq=1,
                )
            )
        # Same one-time notice rail as checkpoints (TD-2104). The
        # message names memory; the event type is the existing rail.
        if r.memory_notice is not None:
            await session.event_log.add(
                CheckpointNoticeEvent(
                    session_id=session.id,
                    code=r.memory_notice.code,
                    message=r.memory_notice.message,
                    seq=1,
                )
            )
        if place is not None:
            place.has_result(r.tool_call_id, r.error_code)

    async def append(r: DispatchResult, args: Mapping[str, Any]) -> None:
        """Append one result as a tool role message."""
        if r.tool_call_id in known:
            await say(r)
        results.append(r)
        if r.tool_call_id not in left.told:
            messages.append(
                ChatMessage(
                    role="tool",
                    content=_tool_message_content(r),
                    tool_call_id=r.tool_call_id,
                )
            )
        note_tool_result(session, r.name, r.status, diff=r.diff, output=r.output)
        notes.append(
            tool_note(
                r.name,
                args,
                status=r.status,
                output=r.output,
                waiting=r.status == "success" and polls_running(session, r.name, args),
            )
        )

    async def on_result(r: DispatchResult) -> None:
        async with one_by_one:
            must_stay = place is not None and place.began(r.tool_call_id) is not None
            if place is not None and place.leaves:
                # TST Desk stops and the turn goes on after it: a call that did nothing
                # yet runs then, and a card that nobody answered is asked again.
                told = told_of_stop(r) if must_stay else None
                if told is None:
                    await place.did_nothing(r.tool_call_id)
                    return
                if told is not r or told.error_code == STOPPED_CODE:
                    await place.was_cut()
                r = told
            await say(r)
            # TD-5595: the model gets a large picture in its final form from the start. The
            # log, which has no pictures, doesn't wait for that.
            ended[r.tool_call_id] = await with_compact_pictures(r)
            # After the last one the conversation is saved in any case, below.
            if await append_ended() and must_stay and upcoming is not None:
                await session.conversation_changed()

    await append_ended()
    if to_run:
        async with kept_warm(session):
            await dispatcher.dispatch_many(to_run, session, on_result=on_result)
        # A call that no other one waits for any more, when one before it was left out.
        for call_id, _, arguments in dispatch_items:
            if call_id in ended:
                await append(ended.pop(call_id), arguments)
    if collected is not None:
        collected.extend(results)
    if top:
        root = session.workspace_path
        told = await asyncio.to_thread(steers_later.written, session.id, root, steering)
        if told is not None:
            await session.event_log.add(told)
    record_autonomy_round(session, dispatch_items, results)
    await session.conversation_changed()
    return notes


async def dispatch_worker_child_tools(
    dispatcher: ToolDispatcher,
    session: Session,
    items: list[tuple[str, str, dict[str, Any]]],
    on_result: Callable[[Any], Awaitable[None]] | None = None,
) -> list[Any]:
    """Run child-worker tools through the same classifier gate (TD-4602).

    Lives here so the chokepoint inventory keeps seeing ``dispatch_many``
    only in ``loop.py`` / ``dispatch.py`` / ``dod.py``.  Results stay on
    *session* (the transient child); *on_result* gets each one as its call
    ends, which is how the relay reports it on the parent's log (TD-5423).
    """
    return await dispatcher.dispatch_many(items, session, on_result=on_result)


def _assembler_for(
    session: Session, config: ModelConfig, calibration: CalibrationStore
) -> PromptAssembler:
    """The prompt assembler for the session's current root (TD-305)."""
    return PromptAssembler(
        session.workspace_path,
        claude_global_fallback=config.steering.claude_global_fallback,
        manifest_config=brain_manifest_config(
            session.config if session.config is not None else config, calibration
        ),
        scratch_id=session.scratch_id,
    )


def _load_import_approvals(session: Session) -> set[Path]:
    """Durable external-import approvals for the session's workspace (TD-505).

    A malformed config falls back to an empty allowlist (same
    tolerate-with-warning pattern as the daemon's config loaders) rather
    than crashing the session. An untrusted config approves nothing
    (TD-5113).
    """
    try:
        return set(trusted_imports(session.workspace_path, session.trust_store))
    except ConfigError as e:
        log.warning(
            "approved-imports config invalid; using empty allowlist",
            extra={
                "extra_fields": {"workspace_path": str(session.workspace_path), "error": str(e)}
            },
        )
        return set()


def _persist_import_approvals(session: Session, approved: set[Path]) -> None:
    """Save import approvals into the workspace config, keeping its trust (TD-5113).

    Raises:
        ConfigError: The write failed, or the config is untrusted
            (``UntrustedConfigError``): the approval then stays session-only.
    """
    store = session.trust_store
    # TD-5126: a worktree's untracked config is the project's file; its
    # copy follows once the project's is saved.
    home = config_home(session)
    if store is None:
        save_approved_imports(home, approved)
    else:
        # The key is rewritten whole and nothing else moves, so the write can
        # only add what it owns; it never exposes another section.
        store.write_through(
            home,
            lambda: save_approved_imports(home, approved),
            owns=("approved_external_imports",),
        )
    if session.worktree is not None and not session.worktree.config_tracked:
        refresh_config(session.worktree, store)


def session_boundary(session: Session) -> Boundary:
    """The wall the session's tools run inside: its root and its boundary config."""
    allowed = session.boundary_config.allowed_hosts
    interactive_web = False
    if not session.contained:
        # Brings httpx in while a chat opens, as a turn needs it: loaded by the
        # first turn itself it held up the first answer by 70 ms (TD-5572).
        from .tools.web_search import search_hosts

        if session.config is not None:
            allowed = allowed | frozenset(search_hosts(session.config.search))
        # In interactive mode with the default ``network: deny`` (no explicit
        # workspace allowlist), web_search/web_fetch should classify as Class B
        # (ask once, Always allow works, skip-all works) instead of Class C.
        interactive_web = session.boundary_config.boundary.network == "deny"
    return Boundary(
        workspace_root=Path(session.workspace_path),
        writable_patterns=tuple(session.boundary_config.boundary.writable_paths),
        allowed_hosts=allowed,
        shell_read_only=(
            session.config.shell.read_only.entries() if session.config is not None else frozenset()
        ),
        # Read per call: Always allow and Revoke change the policy in place,
        # and a ``tst run --deny`` over a read guards the turn it came with
        # (TD-5118).
        read_guards=lambda: read_guards(with_run_rules(session.policy, session.run_permissions)),
        # TD-5123: read per call, so plan mode turned on or off mid-turn counts.
        plan_mode=lambda: session.router is not None and session.router.plan_mode,
        interactive_web=interactive_web,
        # TD-5471: read when the wall is built; a preset switch rebuilds it.
        browser_asks=(
            session.config.computer_use.browser_asks if session.config is not None else False
        ),
        container=session.contained,
    )


def _checkpointer_for(session: Session) -> Checkpointer:
    """Checkpoints on ``tst/session/<id>``, or the charter's auto branch (TD-4102)."""
    branch = None
    if session.autonomy and session.charter is not None:
        branch = auto_branch(session.charter.slug)
    # Log-Seq on every commit places it against the user turns (TD-5125).
    return Checkpointer(
        Path(session.workspace_path),
        session.id,
        branch=branch,
        log_seq=lambda: session.event_log.last_seq,
    )


def rebind_config(session: Session, dispatcher: ToolDispatcher) -> None:
    """Point *dispatcher* at the session's reloaded boundary and policy (TD-5113).

    The root is unchanged, so the checkpointer, ledger and memory committer
    stay: only the path guard, the classifier's wall and the policy gate
    read the config.
    """
    boundary = session_boundary(session)
    dispatcher.path_guard = PathGuard(boundary)
    if dispatcher.classifier is not None:
        dispatcher.classifier.rebind(boundary)
    dispatcher.policy = session.policy


def rebind_workspace(session: Session, dispatcher: ToolDispatcher) -> None:
    """Point every root-bound piece of *dispatcher* at the session's root (TD-1715).

    The loop wires these once, from the root the session opened in. After a
    live move the next tool call must canonicalize and judge its paths,
    checkpoint, commit memory, log its decision and resolve its approval in
    the new project, not quietly in the old one (review finding 17). The
    session's boundary config and policy are already reloaded by the time
    this runs. Pieces a caller left unset stay unset.
    """
    workspace = Path(session.workspace_path)
    rebind_config(session, dispatcher)
    if dispatcher.checkpointer is not None:
        dispatcher.checkpointer = _checkpointer_for(session)
    if dispatcher.memory_committer is not None:
        dispatcher.memory_committer = MemoryCommitter(workspace)
    if dispatcher.ledger is not None:
        dispatcher.ledger = DecisionLedger(session.workspace_path)
    dispatcher.workspace = workspace


async def _shrink_after_refusal(
    session: Session,
    messages: list[ChatMessage],
    tier: TierName,
    tier_cfg: TierConfig,
    counter: TokenCounter,
    tool_definitions: list[ProviderToolDefinition] | None,
    *,
    attempt: int,
    reply_room: int,
) -> None:
    """Shrink the conversation after a "too big" refusal, and say so (TD-5456).

    The images go first, made smaller to the budget the refusal taught
    (TD-5480), then the window it taught; the ``_fit_prompt`` before the
    resend compacts and trims to it. The trimmed conversation is saved
    now, so a turn that still fails leaves the next message a request
    that fits.
    """
    step = await shrink_after_refusal(
        messages,
        tier_cfg,
        counter,
        tool_definitions,
        session.size_limits,
        attempt,
        reply_room,
        stopping=lambda: session.cancel_requested or session.stop_turn_requested,
    )
    stopped = session.cancel_requested or session.stop_turn_requested
    if stopped and not (step.images_shrunk or step.images_removed):
        return  # Nothing was made smaller, and nothing is sent again.
    tokens_after, _ = estimate_tokens(messages, counter, tool_definitions)
    await session.conversation_changed()
    await session.event_log.add(
        ContextCompacted(
            session_id=session.id,
            dropped_messages=step.images_removed,
            kept_messages=len(messages),
            tokens_before=step.tokens_before,
            tokens_after=tokens_after,
            trigger="size_refusal",
            images_shrunk=step.images_shrunk,
            seq=1,  # overwritten by the event log
        )
    )
    log.info(
        "request shrunk after a size refusal",
        extra={
            "extra_fields": {
                "session_id": session.id,
                "tier": tier,
                "attempt": attempt,
                "images_shrunk": step.images_shrunk,
                "images_removed": step.images_removed,
                "images_left": count_images(messages),
                "image_budget": step.image_budget,
                "learned_window": step.learned_window,
                "tokens_before": step.tokens_before,
            }
        },
    )


async def _fit_prompt(
    session: Session,
    messages: list[ChatMessage],
    tier: TierName,
    tier_cfg: TierConfig,
    counter: TokenCounter,
    tool_definitions: list[ProviderToolDefinition] | None,
    *,
    overflow_retried: bool,
    max_prompt_images: int,
    clear_policy: ClearToolResultsConfig,
    fold_at_tokens: int,
) -> None:
    """Bring the prompt *messages* make within the tier's budget, in place.

    Stale tool results first (TD-5115), then compaction (TD-405), then
    the fold of a long turn's older steps (TD-5460), then in-turn elision
    (TD-4839), each announced on the timeline, then the gauge, the
    image cap, and the image budget a size refusal taught (TD-5480).
    Run before every model call, and again when a message sent mid-turn
    has just joined the prompt (TD-5112), so its tokens are counted too.
    """
    # TD-5456: after a host refused a request as too big, every budget
    # below works to the window it taught.
    tier_cfg = session.size_limits.tier(tier_cfg)
    # Old tool results go before whole turns do (TD-5115): over the
    # same budget, earlier turns' results become one-line placeholders
    # in one batch that must land at 70% of it or under, so the turns
    # stay verbatim and the prefix holds until the next batch.
    # Compaction still runs if over.
    await _clear_stale_results(
        session, messages, tier, tier_cfg, counter, tool_definitions, clear_policy
    )
    # The task list (TD-5122) and the pinned plan (TD-5123) ride into the
    # summary: the calls that made them may be among the turns this drops.
    # TD-5128: the worker writes the summary when it can, and the files
    # the folded turns read or changed ride under it.
    summarizer = session.compaction_summarizer
    compacted, compaction = await compact_auto(
        messages,
        tier_cfg,
        counter,
        tool_definitions,
        carry=functools.partial(carry_for, session),
        summarizer=summarizer,
        abort=session,
    )
    if compaction is not None:
        messages[:] = compacted
        await session.event_log.add(
            ContextCompacted(
                session_id=session.id,
                dropped_messages=compaction.dropped_messages,
                kept_messages=compaction.kept_messages,
                tokens_before=compaction.tokens_before,
                tokens_after=compaction.tokens_after,
                fallback=compaction.fallback,
                seq=1,  # overwritten by the event log
            )
        )
        log.info(
            "context compacted",
            extra={
                "extra_fields": {
                    "session_id": session.id,
                    "tier": tier,
                    "dropped_messages": compaction.dropped_messages,
                    "tokens_before": compaction.tokens_before,
                    "tokens_after": compaction.tokens_after,
                    "counter_method": compaction.counter_method,
                }
            },
        )

    # Near the budget, the next compaction's summary is written while
    # this turn runs, so the turn that reaches it does not wait (TD-5128).
    if summarizer is not None:
        summarizer.prefetch(
            messages, tier_cfg, counter, tool_definitions, stopping=session.stop_turn_requested
        )

    # A long turn folds its older steps into one note with its task list
    # (TD-5460), long before the in-turn trim below would start.
    # The todo list joins the request after this, so its size is told apart.
    pinned = pinned_tokens(session, messages, counter)
    await fold_long_turn(
        session,
        messages,
        tier,
        tier_cfg,
        counter,
        tool_definitions,
        fold_at_tokens=fold_at_tokens,
        pinned_tokens=pinned,
    )

    # In-flight tool results sit past the compaction cut (TD-4839).
    # Once the prompt is over the same budget, or half of it
    # after a provider context overflow, elide their middles to
    # 70% of that budget (TD-5010), so the next results fit
    # without rewriting these. Messages stay, so a tool_calls
    # group is never split.
    elide_budget = max(1, budget_threshold(tier_cfg) // 2) if overflow_retried else None
    fitted, fit = fit_inflight_turn(
        messages,
        tier_cfg,
        counter,
        budget=elide_budget,
        tools=tool_definitions,
        pinned_tokens=pinned,
    )
    if fit is not None:
        messages[:] = fitted
        session.turn_fold.trimmed = True
        await session.event_log.add(
            ContextCompacted(
                session_id=session.id,
                dropped_messages=fit.elided_results + fit.trimmed_steps,
                kept_messages=fit.kept_messages,
                tokens_before=fit.tokens_before,
                tokens_after=fit.tokens_after,
                # A trim, not a compaction: the window labels it
                # apart, so a tool-heavy turn does not look like
                # it is compacting over and over (TD-5150).
                trigger="inflight_trim",
                seq=1,  # overwritten by the event log
            )
        )
        log.info(
            "in-turn context elided",
            extra={
                "extra_fields": {
                    "session_id": session.id,
                    "tier": tier,
                    "dropped_messages": fit.elided_results,
                    "trimmed_steps": fit.trimmed_steps,
                    "tokens_before": fit.tokens_before,
                    "tokens_after": fit.tokens_after,
                    "counter_method": fit.counter_method,
                }
            },
        )
    # The title-bar gauge (TD-5109): what this request sends.
    await session.report_context_usage(estimate_tokens(messages, counter, tool_definitions)[0])

    # A tool result's image is shown once, in the request right after it,
    # so the prompt's prefix holds for the host's cache. A cap below zero
    # means no limit: images then stay until compaction, and nothing changes.
    answered_images = drop_answered_tool_images(messages) if max_prompt_images >= 0 else 0
    if answered_images:
        log.info(
            "answered tool images replaced",
            extra={"extra_fields": {"session_id": session.id, "replaced": answered_images}},
        )
    dropped_images = cap_prompt_images(messages, max_prompt_images)
    if dropped_images:
        log.info(
            "capped prompt images",
            extra={
                "extra_fields": {
                    "session_id": session.id,
                    "dropped": dropped_images,
                    "max_prompt_images": max_prompt_images,
                }
            },
        )
    # TD-5480: the images also fit the size the host's refusal taught, so a
    # new screenshot does not push the request over again. The older ones are
    # made smaller in one step (TD-5556): the requests until the next step
    # leave what was sent as it was. Images the model has not answered yet are
    # not among the older ones, and the newest two always stay.
    image_budget = session.size_limits.image_budget(tier_cfg)
    if image_budget is not None:
        shrunk = await fit_images(
            messages,
            image_budget,
            lambda: session.cancel_requested or session.stop_turn_requested,
        )
        if shrunk.changed:
            log.info(
                "prompt images fitted to the learned size",
                extra={
                    "extra_fields": {
                        "session_id": session.id,
                        "shrunk": shrunk.shrunk,
                        "dropped": shrunk.dropped,
                        "bytes_before": shrunk.bytes_before,
                        "bytes_after": shrunk.bytes_after,
                        "image_budget": image_budget,
                    }
                },
            )


async def agent_loop(
    session: Session,
    router: TierRouter,
    provider_factory: Callable[..., Awaitable[ProviderLike]],
    config: ModelConfig,
    tool_registry: ToolRegistry | None = None,
    tool_dispatcher: ToolDispatcher | None = None,
    prompt_assembler: PromptAssembler | None = None,
    audit_sink: ModelCallSink | None = None,
    calibration_store: CalibrationStore | None = None,
) -> None:
    """Agent loop — runs inside ``SessionRunner``.

    Maintains conversation state, routes provider calls through the
    tier router, and streams events to the session event log.

    When a tool registry and dispatcher are provided, tool calls are
    executed automatically and their results are fed back to the model
    in a round-trip loop.  Without a dispatcher, tool calls are still
    parsed and emitted as events but not executed (TD-401 mode).

    Args:
        session: The session this loop belongs to.
        router: Tier routing policy (brain → worker → validator).
        provider_factory: Async callable that returns a ``ProviderLike``
            (network or mock).  Receives the effective ``TierConfig`` for
            the call so a CU-heavy worker can use a different URL than
            the brain (TD-3903).  Zero-argument factories still work.
        config: Model configuration with tier pricing and slugs.
        tool_registry: Optional tool registry.  If provided, tool
            definitions are sent to the model.
        tool_dispatcher: Optional tool dispatcher.  If provided, tool
            calls are executed.  Requires *tool_registry*.
        prompt_assembler: Optional :class:`PromptAssembler` (TD-305).
            If ``None``, one is constructed from
            ``session.workspace_path``.  Injects the per-tier system
            prompt in stable-prefix order and logs the cache prefix
            hash for observability.
        audit_sink: Optional :class:`ModelCallSink` (TD-902).  When
            provided, every recorded model call is forwarded for audit
            persistence.  The sink only enqueues — it never blocks.
        calibration_store: Where learned token ratios live (TD-5007).
            ``None`` is the daemon-wide store, shared with every other
            session talking to the same endpoint.
    """
    # The daemon attaches the router before the loop runs (TD-1006); a
    # caller that only passed it here gets the same wiring, so the
    # classifier's plan-mode rule and ``exit_plan_mode`` (TD-5123) read
    # the router this loop routes by.
    if session.router is None:
        session.router = router
    # TD-5134: session_start hooks, once per loop (a revive starts a new one).
    # TD-5187: in a new worktree, once its files are checked out.
    await session.wait_for_worktree_files()
    session.hooks.user = config.hooks
    started = await session.hooks.run(
        "session_start", {"source": "resume" if session.conversation else "start"}
    )
    if started.context:
        session.hooks.pending_context.append(started.context)
    # ── Conversation state ──────────────────────────────────────────
    # Learned token ratios (TD-5007). Taken before the assembler, which
    # sizes the workspace map from the brain endpoint's ratio (TD-5013).
    calibration = (
        calibration_store if calibration_store is not None else (process_calibration_store())
    )
    # The map is sized for the brain this session's calls go to: its own
    # preset snapshot when it has one (TD-1721), as at turn start and in
    # the instruction inspector, not the daemon's active preset.
    assembler = prompt_assembler or _assembler_for(session, config, calibration)
    embeddings_client = EmbeddingsClient.from_config(config)

    # External-import approvals (TD-505): approved paths are durable per
    # workspace; paths a person denied are session-scoped and not
    # re-prompted.  A deny-and-continue run's refusal is per turn (TD-5118).
    approved_imports = _load_import_approvals(session)
    denied_imports: set[Path] = set()

    # Conversation messages only; the system message is assembled per
    # turn below (TD-305).  Lives on the session so a fork can truncate
    # it (TD-1708).  This name is an alias — never rebind the list.
    messages = session.conversation
    tracker = CostTracker(config)
    tracker.full_reads = FullReads()
    tracker.full_reads.go_on_from(session.event_log.all_events)
    tracker.keep_warm = KeepWarm(session, tracker, config)
    # JOURNEY1-14: carry what this chat spent before this loop started, so
    # the meter and the spend cap go on across a restart. Before the tracker
    # is published, so nothing recorded meanwhile is counted twice. A read
    # that fails must not start the chat at $0: it pauses, and says why.
    spend_unknown: str | None = None
    if session.prior_spend_loader is not None:
        try:
            tracker.carry(await session.prior_spend_loader())
        except Exception as exc:
            spend_unknown = spend_unknown_reason(exc)
            log.exception(
                "could not read this chat's earlier spend",
                extra={"extra_fields": {"session_id": session.id}},
            )
    # TD-1201: reachable from the daemon so get_instruction_stack can
    # report provider-observed cache state.
    session.cost_tracker = tracker
    if tracker.session_cost() > 0 or tracker.session_tokens() > 0 or tracker.classifier_cost() > 0:
        # TD-5404, found in the packaged check of 0.5.12: the window learned
        # the carried spend only from the next model call, so a chat paused
        # for being over budget showed $0.00 against its cap.
        await session.event_log.add(tracker.emit_cost_update(session.id))
    # TD-902: feed every recorded model call to the audit writer. The
    # sink only enqueues — it can never block or fail the loop.
    if audit_sink is not None:

        def _forward(rec: CallRecord, is_classifier: bool) -> None:
            audit_sink.record_model_call(session.id, rec, is_classifier)

        tracker.add_listener(_forward)
    # Clients keyed by base_url so a remapped local worker (TD-3903) does
    # not reuse the remote brain client.  Resolved lazily on first use.
    # The key and timeouts are part of the key too, as in the daemon's own
    # cache: a backup on the same host with a second key, or other
    # timeouts, gets a client of its own (TD-5120).
    providers: dict[tuple[str, str, tuple[float | str | None, ...]], ProviderLike] = {}

    async def client_for(tier_cfg: TierConfig) -> ProviderLike:
        tier_cfg = as_asked(config, tier_cfg)
        key = (
            tier_cfg.base_url,
            resolve_credential_id(tier_cfg) or "",
            tier_cfg.timeout_key(),
        )
        existing = providers.get(key)
        if existing is not None:
            return existing
        created = await _invoke_factory(provider_factory, tier_cfg)
        providers[key] = created
        return created

    async def _worker_completion(prompt: str) -> str:
        # Classifier and DoD polls stay on the active preset's worker,
        # not the CU remapped client — they are not a pixel loop (TD-3903).
        worker_cfg = config.tier("worker")
        worker_client = await client_for(worker_cfg)
        # The 8-token cap is the classifier's own (a one-letter verdict),
        # not the tier's; DoD polls and judgment calls share it. extra_body
        # still applies (TD-5008), with verdict_extra_body merged over it
        # (TD-5012): an 8-token answer ends inside a reasoning model's
        # thinking, so this is where that thinking is turned off. Both
        # only fill in, so temperature stays 0.
        request = ChatCompletionRequest(
            model=worker_cfg.require_slug(),
            messages=[
                ChatMessage(role="system", content=CHECK_SYSTEM_PROMPT),
                ChatMessage(role="user", content=prompt),
            ],
            max_tokens=_VERDICT_MAX_TOKENS,
            temperature=0.0,
            extra_body=worker_cfg.verdict_extras(),
        )
        # ERR2A-05: a verdict still waiting when Stop lands ends with it.
        resp = await call_until_abort(worker_client.chat_completion(request), session)
        if isinstance(resp, ProviderError):
            raise RuntimeError(f"worker call failed: {resp.message}")
        cost = 0.0
        if resp.usage is not None:
            cost = tracker.record_classifier("worker", resp.usage, worker_cfg)
            # Classifier / DoD cost shows up in the meter too (TD-1006).
            await session.event_log.add(tracker.emit_cost_update(session.id))
        # The judgment seam reads this after the await.  DoD polls share
        # the callable and ignore the note.
        note_judgment_completion_cost(cost)
        text = content_as_text(resp.message.content)
        if not text.strip() and resp.finish_reason == "length":
            _warn_verdict_cap_once(worker_cfg, resolve_base_url(config, worker_cfg), request.model)
        return text

    async def _judgment_backend_for(cfg: JudgmentsConfig) -> JudgmentBackend:
        return await judgment_backend_for(cfg, _worker_completion)

    # Decision classifier chokepoint (TD-702/703, prime §2.6).  Every tool
    # call routes through it: the static rule table first; ambiguous cases
    # go to a worker-tier call (TD-703) that defaults to B, never A.  The
    # boundary is the session's workspace.  The worker call is a single-shot
    # completion on the worker tier's model, tracked as separate
    # classifier cost (it never touches the main turn accounting).
    if tool_dispatcher is not None:
        # Git entries on the read-only shell list wait for this (TD-5103).
        await probe_git()
        boundary = session_boundary(session)
        judgments_cfg = config.judgments
        if tool_dispatcher.classifier is None:

            def _on_judgment(record: JudgmentAudit) -> None:
                forward_classifier_judgment(
                    record,
                    session_id=session.id,
                    writer=audit_sink,
                    tracker=tracker,
                )

            tool_dispatcher.classifier = AmbiguousClassifier(
                static=DecisionClassifier(boundary),
                backend=await classifier_connector(judgments_cfg, _worker_completion),
                min_confidence=judgments_cfg.confidence_threshold,
                on_audit=_on_judgment,
            )

        # Judgment features gate individually and default off, so an
        # unconfigured run does not build a second connector.  A hosted
        # connector without its keychain key falls back to the worker
        # tier — fail toward working, never a block.
        needs_backend = (
            judgments_cfg.semantic_breaker
            or judgments_cfg.candidate_selection
            or judgments_cfg.verification
        )
        if needs_backend and session.judgment_backend is None:
            session.judgment_backend = await _judgment_backend_for(judgments_cfg)
            session.judgment_threshold = judgments_cfg.confidence_threshold
        if judgments_cfg.verification and tool_dispatcher.verifier is None:
            tool_dispatcher.verifier = ActuationVerifier(
                session.judgment_backend
                if session.judgment_backend is not None
                else WorkerChatJudgmentBackend(_worker_completion),
                threshold=judgments_cfg.confidence_threshold,
                max_state_chars=judgments_cfg.max_state_chars,
            )

        # Path boundary enforcement (TD-602): the same workspace boundary
        # backs the guard that refuses out-of-bounds path access.
        if tool_dispatcher.path_guard is None:
            tool_dispatcher.path_guard = PathGuard(boundary)

        # Checkpoint commits (TD-705 / TD-4102): successful path-bearing
        # mutations commit to ``tst/session/<id>`` interactively, or
        # ``tst/auto/<charter-slug>`` on an unattended run.  Interactive
        # non-git workspaces degrade inside the checkpointer; autonomy
        # refuses at start instead.
        if tool_dispatcher.checkpointer is None:
            tool_dispatcher.checkpointer = _checkpointer_for(session)

        # Memory HEAD commits (TD-2104): accepted memory writes land on
        # the workspace repo as ``tst: memory update``. Not the
        # checkpointer — that never touches HEAD.
        if tool_dispatcher.memory_committer is None:
            tool_dispatcher.memory_committer = MemoryCommitter(Path(session.workspace_path))

        # Decisions ledger (TD-704): Class A/B decisions that execute
        # append to .tst/autonomy/DECISIONS.md and emit decision_logged.
        if tool_dispatcher.ledger is None:
            tool_dispatcher.ledger = DecisionLedger(session.workspace_path)

        # Approval policy gate (TD-801/802): the workspace policy feeds
        # the dispatch gate; calls resolving to ``ask`` park on the
        # session, which owns the pending-approval futures — a client
        # disconnect leaves them parked and resumable (§2.5).
        if tool_dispatcher.policy is None:
            tool_dispatcher.policy = session.policy
        if tool_dispatcher.workspace is None:
            tool_dispatcher.workspace = Path(session.workspace_path)
        if tool_dispatcher.approval_handler is None:
            tool_dispatcher.approval_handler = session.request_approval
        if tool_dispatcher.answers is None:
            tool_dispatcher.answers = session.asks
        if tool_dispatcher.asks_at_end_fn is None:
            tool_dispatcher.asks_at_end_fn = lambda: session.asks_at_end
        if tool_dispatcher.held_asks_fn is None:
            tool_dispatcher.held_asks_fn = lambda: session.asks
        # TD-5118: the turn's ``tst run`` rules join the policy gate.
        if tool_dispatcher.run_permissions_fn is None:
            tool_dispatcher.run_permissions_fn = lambda: session.run_permissions

    # TD-1715: a live move (between turns) rebinds everything above, the
    # prompt assembler and the import approvals to the new root, so the
    # next turn neither reads, judges, commits nor is steered in the old one.
    def _on_workspace_moved() -> None:
        nonlocal assembler
        if tool_dispatcher is not None:
            rebind_workspace(session, tool_dispatcher)
        if prompt_assembler is None:
            assembler = _assembler_for(session, config, calibration)
        # A delegate child shares the (rebound) dispatcher and reads the
        # session's root and boundary at spawn; the assembler is the only
        # root-bound piece the runtime holds a copy of.
        runtime = session.delegate_runtime
        if runtime is not None:
            runtime.assembler = assembler
        approved_imports.clear()
        approved_imports.update(_load_import_approvals(session))

    session.on_workspace_moved = _on_workspace_moved

    # TD-5113: a trust decision re-reads the config for the same root.
    # Only what the config feeds is rebound, so this is safe mid-turn.
    def _on_config_reloaded() -> None:
        if tool_dispatcher is not None:
            rebind_config(session, tool_dispatcher)
        approved_imports.clear()
        approved_imports.update(_load_import_approvals(session))

    session.on_config_reloaded = _on_config_reloaded

    # TD-4103: unattended runs poll definition-of-done after each turn.
    # Interactive sessions never attach a poller.
    if session.autonomy and session.charter is not None and session.dod_poller is None:
        session.dod_poller = make_dod_poller(
            session,
            dispatcher=tool_dispatcher,
            ask_worker=_worker_completion,
        )

    if session.autonomy:

        async def _note_class_b(event: DaemonEvent, _log: SessionEventLog) -> None:
            note_class_b(session, event)

        session.event_log.subscribe(_note_class_b)  # type: ignore[arg-type]
        attach_drift_check(session, config=config, client_for=client_for, tracker=tracker)

    # Pre-compute tool definitions if we have a registry. Each model call
    # offers these less ``consult`` when its tier is not given it (TD-5119).
    all_tool_definitions: list[ProviderToolDefinition] | None = None
    # TD-5127: MCP schemas over the threshold stay out of the request
    # until ``tool_search`` loads them; it is offered only then.
    mcp_deferral: McpToolDeferral | None = None
    # TD-5136: an MCP server's tools/list_changed swaps its tools in this
    # session's registry mid-session; a new version is re-read below.
    tools_version = -1

    def _read_tool_definitions() -> None:
        nonlocal all_tool_definitions, mcp_deferral, tools_version
        if tool_registry is None or tool_registry.version == tools_version:
            return
        tools_version = tool_registry.version
        # A child cannot delegate or run a workflow (TD-5195): one level only.
        unusable = (
            {"delegate", "workflow", "delegate_output", "delegate_stop"}
            if session.delegate_depth >= 1
            else set()
        )
        if tool_dispatcher is None or not tool_dispatcher.has_handler(TOOL_SEARCH_NAME):
            unusable.add(TOOL_SEARCH_NAME)
        all_tool_definitions = [
            d
            for d in tool_registry.to_provider_definitions()
            if d.function is None or d.function.name not in unusable
        ]
        mcp_deferral = McpToolDeferral(
            tool_registry, config.mcp.tool_search, core_set=config.tools.core_set
        )

    _read_tool_definitions()

    def writes_files() -> bool:
        """The agent has the tool that the words about longer work send it to (TD-5557).

        Asked of the whole registry: a request that offers only ``task_list`` must
        have the same system message as the one before it.
        """
        return any(
            d.function is not None and d.function.name == "fs_write"
            for d in all_tool_definitions or ()
        )

    def set_system(prompt: AssembledPrompt, tier_cfg: TierConfig) -> None:
        """Put *prompt* first in the conversation, as *tier_cfg*'s model is sent it."""
        text = prompt.text
        if writes_files():
            text = prompt.for_replies_of(tier_cfg.max_output_tokens)
        system = ChatMessage(role="system", content=text)
        if messages and messages[0].role == "system":
            messages[0] = system
        else:
            messages.insert(0, system)

    # Tracks the last steering prefix hash for change detection (TD-509).
    _last_prefix_hash: str | None = None

    # TD-503: path-scoped rules active at the last assembly, so a rule
    # newly matched by a touched file is announced in the timeline.
    _last_active_rules: set[str] | None = None

    # One token counter per endpoint and model (TD-405); encoders load
    # once. Each is scaled by what that endpoint reports (TD-5007), from
    # the ``calibration`` store taken above.
    _token_counters: dict[tuple[str, str], CalibratedTokenCounter] = {}

    # Cap enforcement (TD-707): the session start clock and per-call
    # iteration counter the caps are measured against.
    # An unattended run's go on after a restart (autonomy/kept.py).
    _session_start = session.autonomy_started or time.time()
    turn_start = time.time()

    async def untake_step() -> None:
        """The model call that failed is made again: it stays the same lead step."""
        router.restore_turn_count(router.turn_count - 1)
        if router.turn_count < router.lead_turns and session.router_count_hook is not None:
            await session.router_count_hook(router.turn_count)

    async def sit_out(wait: Awaitable[float], *, step: int = 0, held: bool = False) -> None:
        """Let *wait* for the turn's model server end (server_wait.py), then go
        on with what the chat is set to now and what the person wrote. *held*: it waits for
        an update of TST Desk instead (TD-5603)."""
        nonlocal config, _session_start, turn_start
        waited = await wait
        session.steer_arrived.clear()
        runtime = session.delegate_runtime
        if held:
            # TD-5603: an update hold between steps does not count toward scheduled max_run
            # (spent["lasted"]) after a restart either (W3B-4).
            turn_start += waited
        if held or not session.autonomy:
            # The clock cap is for work. An autonomous run's charter still
            # counts the hours without a server, and ends the run with its wake-up.
            _session_start += waited
            if session.autonomy:
                session.autonomy_started = _session_start
            if runtime is not None:
                runtime.session_start = _session_start
        # The person may have switched the model or mended a setting.
        if session.config is not None and session.config is not config:
            config = session.config
            tracker.bind_config(config)
            if runtime is not None:
                runtime.config = config
        if not (session.cancel_requested or session.stop_turn_requested):
            await inject_steers(
                session,
                messages,
                step=step,
                after_tool_call_ids=[],
                claude_global_fallback=config.steering.claude_global_fallback,
            )

    _iterations, helpers_before = session.autonomy_calls
    # What the running turn counts; each turn sets them anew.
    # Model calls this turn has made, and the last tool batch: where a
    # message sent mid-turn joins it (TD-5112).
    turn_step = 0
    last_batch: list[str] = []
    # A message that waited goes on with a turn that ended on words.
    answered = False
    # TD-5502: the last reply was cut in plain text, and the next call
    # goes on from it.
    went_on = False
    # LIVE2-13: the agent was told that its replies came empty.
    empty_told = False
    # Where the turn ends, once its last reply is in or the app's own
    # question gets no answer (TurnTodoLoop.no_answer).
    todo_end: TodoEnd | None = None
    # TD-5587: the loop's calls, the lead count and the step, as they were before the
    # call or after the reply that ``turn.json`` is about.
    counted = (0, 0, 0)

    # ── What follows a reply ────────────────────────────────────────
    # Each of these runs right after the model's reply, and once more for a
    # reply whose calls or end a restart cut (TD-5587).

    async def run_calls(
        content: str,
        calls: dict[int, dict[str, str | int]],
        call_ids: list[str],
        *,
        before: int,
        cut: TurnFile | None = None,
    ) -> Follows:
        """2g. Execute a reply's tool calls. *call_ids* are all that it has, *before* is how
        many messages stand before it, and *cut* the step a restart cut in these calls."""
        nonlocal last_batch, _session_start
        assert tool_dispatcher is not None
        batch = _batch_calls(calls)
        ids = [str(calls[index]["id"]) for index in sorted(calls)]
        refused: dict[str, str] = {}
        left = CallsLeft()
        if cut is None:
            # TD-5466: the reply's first line answers the last step's
            # question; then the gate decides which calls run.
            await steps.on_reply(content, messages, batch)
            goal_in_batch = sets_goal(batch, session)
            for ident, (name, arguments) in zip(ids, batch, strict=True):
                why = steps.refusal(name, arguments, goal_in_batch=goal_in_batch)
                if why is not None:
                    refused[ident] = why
            await todo.see_files(batch)
            steps.before_batch()
            await stands.at("batch", n=before, ids=ids, refused=refused)
        else:
            refused = {str(k): str(v) for k, v in cut.step.get("refused", {}).items()}
            reply = cut_reply(messages, cut)
            if reply is not None:
                left = calls_left(cut, reply, session.event_log.all_events, messages)
            await todo.see_files(batch)
            todo.ran_already(
                [call for ident, call in zip(ids, batch, strict=True) if ident in left.results],
                any(r.name == "task_list" and r.status == "success" for r in left.results.values()),
            )
        collected: list[DispatchResult] = []
        notes = await _dispatch_and_append_results(
            tool_dispatcher,
            session,
            messages,
            calls,
            refused=refused,
            collected=collected,
            left=left,
        )
        if not session.autonomy:
            # TD-5602: the clock cap is for work, as in sit_out.
            _session_start += session.waited_secs
            if session.delegate_runtime is not None:
                session.delegate_runtime.session_start = _session_start
        session.waited_secs = 0.0
        # Cancel ends the session. Stop seals the turn after the
        # tool results are on the transcript, so the next
        # message is not a dangling tool call.
        if session.cancel_requested:
            return "over"
        if session.stop_turn_requested:
            await _finish_stopped_turn(session, tier, turn_start, tracker)
            return "over"
        if not session.autonomy and session.delegate_depth < 1:
            guard.note_tools(notes)
        ran = [
            (call, result)
            for call, result in zip(batch, collected, strict=False)
            if result.error_code != GATE_CODE
        ]
        await todo.after_batch(messages, [call for call, _ in ran], [result for _, result in ran])
        await steps.after_batch(messages, batch, collected)
        # TD-5524: no goal, and no message says what to do: more
        # of the same helps nobody, so the person is told.
        if steps.gave_up_on_goal:
            await _emit_turn_complete(
                session,
                tier,
                turn_start,
                tracker,
                ending=turn_ending(todo, steps, stop_check),
            )
            session.snapshot_branches()
            return "over"
        # The batch is answered; a message sent while it ran
        # joins before the next model call (2c.6, TD-5112).
        last_batch = call_ids
        return "goes_on"

    async def after_text(
        content: str, finish_reason: str | None, reply_cap: int, *, was_go_on: bool
    ) -> bool:
        """Read a reply in words. Whether the turn goes on at once: it was cut (TD-5502)."""
        nonlocal went_on
        await steps.on_reply(content, messages)
        # TD-5502: text cut at the cap is not the end of the turn.
        if not (
            text_cut(content, finish_reason) and goes_on(config.provider_retry, went_on=was_go_on)
        ):
            return False
        went_on = True
        await steps.at_cut(messages)
        # Plan mode refuses a write, so its note would send the model in vain.
        files = writes_files() and not router.plan_mode
        await add_note(session, messages, cut_text_note(reply_cap, files=files))
        return True

    async def turn_ends(response_id: str | None) -> Follows:
        """2h. The model ended the turn with the reply of *response_id*. The done-check may
        send it back to work (TD-5124).

        TD-5299: not while a background worker is alive or its
        note is owed. Wait for it with no model call, then go on.
        """
        nonlocal todo_end
        if owes_the_turn(session):
            async with kept_warm(session):
                await wait_for_workers(session)
            if session.cancel_requested:
                return "over"
            if session.stop_turn_requested:
                await _finish_stopped_turn(session, tier, turn_start, tracker)
                return "over"
            session.steer_arrived.clear()
            joined = await inject_steers(
                session,
                messages,
                step=turn_step,
                after_tool_call_ids=[],
                claude_global_fallback=config.steering.claude_global_fallback,
            )
            joined += await inject_worker_notes(session, messages)
            if joined:
                return "goes_on"
        # TD-5602: a command that ended while it worked is news to it.
        if await inject_job_notes(session, messages):
            return "goes_on"
        # TD-5466: an unanswered step question is asked again; an
        # answer the loop acted on (an undo, a reopened item) goes on.
        if await steps.at_turn_end(messages, response_id) == "retry":
            return "goes_on"
        # TD-5459: open items send the model back; a finished list
        # starts a review round; a round that changed nothing, or the last
        # one loop.review_rounds allows, ends it, once the reply says how
        # the work compares with the goal.
        no_goal = steps.gave_up_on_goal
        todo_end = (
            await todo.at_held_end(messages, response_id)
            if no_goal
            else await todo.at_turn_end(messages, response_id)
        )
        return "goes_on"

    def spending() -> dict[str, Any]:
        """What the turn has used so far, for ``turn.json``."""
        now = time.time()
        calls, turns, step = counted
        prompt, words, cached = tracker.turn_words()
        runtime = session.delegate_runtime
        asked = {"asked": session.model_asked_at} if math.isfinite(session.model_asked_at) else {}
        return {
            **{"calls": calls, "turns": turns, "step": step},
            **{"helpers": runtime.child_calls if runtime is not None else 0},
            **{"lasted": round(now - turn_start, 3), "worked": round(now - _session_start, 3)},
            **{"prompt": prompt, "words": words, "cached": cached, "cost": tracker.turn_cost()},
            **{"went_on": went_on, "empty_told": empty_told, "attempts": stop_check.attempts},
            **{"consults": session.consult_tally.used},
            **asked,
        }

    async def go_on_from(cut: TurnFile) -> Follows:
        """Do the step that a restart cut, from where it had come to (turn_place.py)."""
        nonlocal turn_step, answered, went_on, empty_told, counted, _iterations
        spent = cut.spent
        turn_step = int(spent.get("step", 0))
        went_on, empty_told = bool(spent.get("went_on")), bool(spent.get("empty_told"))
        stop_check.attempts = int(spent.get("attempts", 0))
        asked = spent.get("asked")
        if isinstance(asked, int | float) and math.isfinite(asked):
            session.model_asked_at = float(asked)
        else:
            for event in reversed(session.event_log.all_events):
                if isinstance(event, AssistantModel) and event.ts:
                    session.model_asked_at = event.ts
                    break
        # The next call is a boundary where a message may join.
        answered = True
        if cut.waiting is not None:
            await _pause_as_stuck(session, str(cut.waiting.get("why") or "paused"))
            if session.cancel_requested or session.stop_turn_requested:
                return "goes_on"
            await stands.goes_on()
            await stands.say_resumed()
        reply = cut_reply(messages, cut)
        # The counts are from before the call when it was at the call, else from after it.
        came = reply is not None
        if came == (cut.step["at"] == "call") and cut.step["at"] != "start":
            more = 1 if came else -1
            turn_step += more
            _iterations += more
            router.restore_turn_count(router.turn_count + more)
        counted = (_iterations, router.turn_count, turn_step)
        if reply is None:
            return "goes_on"
        was_go_on, went_on = went_on, False
        if reply.tool_calls and tool_dispatcher is not None:
            answered = False
            in_calls = cut if cut.step["at"] == "batch" else None
            return await run_calls(
                reply.content, reply.tool_calls, reply.ids, before=reply.before, cut=in_calls
            )
        if any(not message.check for message in messages[reply.before + 1 :]):
            await steps.on_reply(reply.content, messages)
            return "goes_on"  # a message came in after it, or calls that never were whole
        # What the app noted after the reply is said again from here.
        del messages[reply.before + 1 :]
        cap = int(cut.step.get("cap") or config.tier(tier).max_output_tokens)
        finish = cut.step.get("finish")
        if await after_text(reply.content, finish, cap, was_go_on=was_go_on):
            return "goes_on"
        follows = await turn_ends(shown_as(session.event_log.all_events))
        answered = todo_end is None
        return follows

    # TD-4602: bind the parent host so ``delegate`` can run a worker child
    # against this loop's provider, dispatcher, and remaining caps.
    if tool_dispatcher is not None:
        from .tools.delegate import DelegateRuntime

        session.delegate_runtime = DelegateRuntime(
            provider_factory=client_for,
            config=config,
            dispatcher=tool_dispatcher,
            assembler=assembler,
            session_start=_session_start,
            iterations=_iterations,
            child_calls=helpers_before,
        )

    # Tier visibility (TD-1006): slugs for the wire, and the last tier the
    # UI was told about so tier_state only fires on change.  Filled once
    # slug resolution has run (TD-1805), so the title bar is never told a
    # model the daemon has not settled on.
    _model_slugs: dict[str, str] = {}
    _last_reported_tier: TierName | None = None
    _last_reported_slugs: dict[str, str] | None = None
    _last_reported_hosts: dict[str, str] | None = None
    _last_reported_backups: dict[str, int] | None = None
    _last_reported_vision: ImageSupport | None = None

    async def report_tier_state(
        tier: TierName, tier_cfg: TierConfig, cu_heavy: bool, backups: TurnBackups
    ) -> None:
        """Send ``tier_state`` when the tier, a slug, a host or a backup moved.

        TD-1006 / TD-1720: the title bar is told which tier, slug and host
        are live. Host changes (credential remap, CU worker) also emit so
        the pill stays honest, and so does a move to a backup endpoint,
        which names the backup for its tier (TD-5120).
        """
        nonlocal _model_slugs, _last_reported_tier, _last_reported_slugs
        nonlocal _last_reported_hosts, _last_reported_backups, _last_reported_vision
        _model_slugs, hosts = backups.overlay(
            titlebar_slugs(config, cu_heavy=cu_heavy), titlebar_hosts(config, cu_heavy=cu_heavy)
        )
        positions = backups.positions()
        # TD-5435: with no vision line the answer follows the model, and a
        # host's list may have changed it since the last report.
        vision = image_support(config, tier_cfg)
        if (
            tier == _last_reported_tier
            and _model_slugs == _last_reported_slugs
            and hosts == _last_reported_hosts
            and positions == _last_reported_backups
            and vision == _last_reported_vision
        ):
            return
        _last_reported_tier = tier
        _last_reported_slugs = _model_slugs
        _last_reported_hosts = hosts
        _last_reported_backups = positions
        _last_reported_vision = vision
        await session.event_log.add(
            TierState(
                session_id=session.id,
                tier=tier,
                override=router.override,
                model_slugs=_model_slugs,
                preset=config.active_preset,
                hosts=hosts,
                plan=router.plan_mode,
                vision=vision.on,
                vision_source=vision.source,
                fallbacks=positions,
                # The turn's own report carries the picker's state too, or the
                # chip would drop to the defaults after every turn (TD-5176).
                effort=router.effort,
                fast=router.fast,
                fast_available=preset_fast(config) is not None,
                fast_note=session.fast_note,
                ultracode=router.ultracode,
                ultracode_available=True,
                seq=1,
            )
        )

    def counter_for(tier_cfg: TierConfig) -> CalibratedTokenCounter:
        """The calibrated counter for the model *tier_cfg* calls (TD-5007).

        Keyed by endpoint and slug, so a backup endpoint learns its own
        ratio and never borrows the tier's (TD-5120).
        """
        key = calibration_key(tier_cfg)
        counter = _token_counters.get(key)
        if counter is None:
            counter = CalibratedTokenCounter(
                make_token_counter(tier_cfg.require_slug()), calibration, key
            )
            _token_counters[key] = counter
        return counter

    # TD-5128: compaction summaries on the worker, here and for /compact.
    attach_summarizer(
        session,
        config,
        client_for,
        tracker,
        lambda: FileAccess(
            PathGuard(session_boundary(session)),
            read_guards(with_run_rules(session.policy, session.run_permissions)),
        ),
    )

    # ── Turn loop ───────────────────────────────────────────────────
    while not session.cancel_requested:
        # TD-5512: the chat is idle now, so a summary held back while the
        # turn ran slows no answer.
        if session.compaction_summarizer is not None:
            session.compaction_summarizer.turn_over(
                session.conversation, more_waiting=session.pending_user_messages > 0
            )
        # TD-5602: a command that ended as the last turn did starts one of its own.
        await wake(session)
        # 1. Wait for user input
        queued = await session.wait_for_user_message()
        if queued is None:
            break  # session was cancelled
        # A stop that landed as the previous turn sealed must not abort
        # this one. One that came while this message was on its way does.
        session.take_up_turn()
        # TD-5460: a turn folds its own older steps; nothing carries over.
        session.turn_fold = FoldState()
        # TD-5118: this turn's ``tst run`` rules, None for any other turn.
        session.run_permissions = queued.run_permissions
        if not queued.wait_for_server:
            session.waits_for = no_server
        # TD-5587: where the turn stands, for a restart to go on from.
        found = session.turn_place if queued.resumed else None
        stands = found or session.open_turn_place(queued.id)
        cut_step = stands.stood
        # TD-5112: a message sent from here to turn_complete joins this
        # turn at its next tool-batch boundary.
        session.open_steering(queued.id)
        # TD-5299: a fresh count of background workers for this turn.
        session.workers.begin_turn()
        await session.shell_jobs.begin_turn()
        session.steer_arrived.clear()
        # TD-5134: user_prompt hooks see the message before anything acts
        # on it; a block keeps it out of the conversation.
        if session.config is not None:
            session.hooks.user = session.config.hooks
        session.hooks.stop_blocks = 0
        # TD-5530: a turn tried again already passed them, with the context
        # they added in its message.
        prompt_hooks = (
            None
            if queued.retry
            else await session.hooks.run("user_prompt", {"prompt": queued.display})
        )
        if prompt_hooks is not None and prompt_hooks.block is not None:
            await _refuse_prompt(session, queued, prompt_hooks.block, router.active_tier, tracker)
            continue
        # TD-5124: ``/goal`` is TST Desk's own command, never a skill's.
        goal_command = None if session.autonomy else parse_goal_command(queued.display)
        if goal_command is None:
            apply_slash_skill(
                session,
                queued.display,
                claude_global_fallback=config.steering.claude_global_fallback,
            )

        # TD-1721: a preset switch while idle is applied on this turn.
        if session.config is not None:
            config = session.config
            tracker.bind_config(config)
            runtime = session.delegate_runtime
            if runtime is not None:
                runtime.config = config
            if session.compaction_summarizer is not None:
                session.compaction_summarizer.rebind(config.compaction, config.tier("worker"))

        # Turn observability (TD-1713): mark the dequeue itself. The
        # existing "turn start" log lands after prompt assembly, so a
        # stall between dequeue and assembly was invisible in the logs
        # (2026-08-14). Queue depth is post-dequeue — messages the loop
        # still owes the user. Content stays out of the logs; its length
        # is enough to correlate with a report.
        log.info(
            "turn started",
            extra={
                "extra_fields": {
                    "session_id": session.id,
                    "queued_messages": session.pending_user_messages,
                    "content_length": len(queued.display),
                }
            },
        )

        provider_content = queued.provider
        # TD-5133: the named workers delegate offers this turn, read fresh
        # so a definition the user just saved is listed; ``@name`` in the
        # message points the turn at that worker.
        workers = await load_workers_async(session.workspace_path)
        # TD-5471: asked once per turn; the answer holds for its model calls.
        browser_here = await browser_offered(tool_dispatcher)
        # Named in the notes only where it is really there; None says nothing of it (TD-5591).
        session.page_checks = "browser_check" in (browser_here or ())
        github_here = await github_offered(tool_dispatcher, session)
        turn_tool_definitions = worded_for(
            with_named_workers(
                _cu_offered(all_tool_definitions, browser=browser_here, github=github_here),
                workers,
            ),
            config.loop.enforcement,
            config.loop.review,
        )
        # TD-5483: workers the message names; delegate is loaded for them.
        named_workers: tuple[str, ...] = ()
        if turn_tool_definitions is not None and any(
            d.function is not None and d.function.name == "delegate" for d in turn_tool_definitions
        ):
            named_workers = mentioned_workers(queued.display, workers)
            provider_content = with_worker_mentions(provider_content, named_workers)
        if goal_command is not None and goal_command.kind == "set":
            # The goal is the task: the model gets it as a directive.
            provider_content = goal_provider_content(goal_command.text, queued.provider)
        # TD-5534: when and where it was sent, once, so the turn never changes.
        if queued.sent is not None:
            session.person_zone = queued.sent.zone
            provider_content = with_sent_note(provider_content, queued.sent)
        # While planning, each request ends with the plan-mode note
        # (request_messages); a chat an older version saved still holds it.
        drop_stored_notes(messages)
        # TD-5195: with Ultracode on, the message carries the workflow note.
        # Read once here, so a switch flipped mid-turn applies from the next
        # turn; the system prompt stays the same either way, and the tool
        # list at most gains workflow and delegate at its end (TD-5483).
        if router.ultracode and session.delegate_depth < 1:
            from .tools.workflow import with_ultracode_note

            provider_content = with_ultracode_note(provider_content)
        if prompt_hooks is None:
            # TD-5530: the message is in the conversation from the first try,
            # its files and notes with it, and a goal it set is set. Not when a
            # restart cut the turn before that (TD-5587).
            if cut_step is None or not cut_step.began_with_message:
                goal_command = None
            if not queued.resumed:
                await stands.at("start", n=len(messages), again=True)
                await session.event_log.add(
                    TurnRetried(session_id=session.id, turn_id=queued.id, seq=1)
                )
            await session.conversation_changed()
        else:
            # TD-5134: session_start's context rides on the first turn after it.
            hook_context = "\n\n".join([*session.hooks.pending_context, prompt_hooks.context])
            session.hooks.pending_context = []
            provider_content = with_hook_context(provider_content, hook_context.strip())
            put_back = await asyncio.to_thread(
                restored_note, session.event_log.all_events, session.workspace_path
            )
            provider_content = with_restored_note(provider_content, put_back)
            # TD-5602: the commands that ended since the last turn, before the message.
            await inject_job_notes(session, messages)
            await stands.at("start", n=len(messages))
            messages.append(ChatMessage(role="user", content=provider_content, turn_id=queued.id))
            # TD-5587: before the chat shows it, so that whatever it shows the agent has,
            # pictures too. A restart in between adds the line (``not_in_the_log``).
            await session.conversation_changed()
            await session.event_log.add(
                UserTurn(
                    session_id=session.id,
                    turn_id=queued.id,
                    content=queued.display,
                    run_permissions=queued.run_permissions,
                    line_comments=queued.line_comments,
                    typed=queued.typed,
                    attachments=queued.attachments,
                    from_app=queued.from_app,
                    seq=1,
                )
            )
        if goal_command is not None and goal_command.kind == "set":
            await set_goal(session, goal_command.text, "set")
        # TD-5155: the turn is on disk, so the queue file lets it go.
        await session.user_turn_logged(queued)

        # 1a. Open the turn's accumulators (TD-1806).  Both live out here,
        #     at the turn boundary, because a turn is what they measure: a
        #     turn that makes a tool call spends several provider calls, and
        #     resetting per call reported the last leg's tokens and the last
        #     leg's duration as if they were the whole turn.  Per-call
        #     accounting is untouched — the ledger row and the cost_update
        #     ride on ``record()``, once per call (TD-1804).
        tracker.begin_turn()
        # JOURNEY1-10: a team with "Brain opens every message" starts its
        # lead count again here; otherwise the chat's count goes on.
        # Read live, so a switch flipped in Settings applies from the next
        # message, not only to chats opened after it.
        router.set_per_message(brain_opens_this_message(session, config, queued))
        if not queued.resumed:  # its count is the one the chat was restored with
            router.begin_user_turn()
        # consult's per-turn cap (TD-5119) counts from here.
        session.consult_tally.used = 0
        session.todo_loop = None  # the last turn's, until this one has its own
        clear_turn_writes(session)
        session.reasoning_echo.end_turn()
        turn_start = time.time()
        # TD-5529: a turn that starts without the project's files says so.
        session.not_loaded = await asyncio.to_thread(
            folder_trust.not_loaded, session.workspace_path
        )
        # PERF2-07: a chat's call and clock caps count per turn. Counted from
        # the loop's start they were a lifetime limit, and the clock was the
        # app's uptime: every chat refused its next message after 200 calls
        # or 8 hours. An autonomy run keeps its own whole-run count.
        if not session.autonomy:
            _session_start = turn_start
            _iterations = 0
            if session.delegate_runtime is not None:
                session.delegate_runtime.session_start = turn_start
                session.delegate_runtime.iterations = 0
                session.delegate_runtime.child_calls = 0
        if cut_step is not None and (spent := cut_step.spent):
            # TD-5587: what the turn had used before the restart counts on. The time
            # that nothing ran does not.
            turn_start -= float(spent.get("lasted", 0))
            if not session.autonomy:
                _session_start -= float(spent.get("worked", 0))
            _iterations = int(spent.get("calls", 0))
            if session.delegate_runtime is not None:
                session.delegate_runtime.session_start = _session_start
                session.delegate_runtime.child_calls = int(spent.get("helpers", 0))
            router.restore_turn_count(int(spent.get("turns", router.turn_count)))
            session.consult_tally.used = int(spent.get("consults", 0))
            tracker.go_on_from(turn_spend(spent, session.event_log.all_events))

        # LIVE2-13: an empty completion is asked again before the turn
        # fails; on the real install it ended long unattended turns. When that
        # one is empty too, the agent is told, once. TD-5465: re-armed after
        # each call that goes through, so it is one of each per hiccup, not
        # per turn; three in a row still fail.
        empty_retries_left = 1
        empty_told = False
        # TD-5118: imports a deny-and-continue run refused.  No person
        # answered, so they stay out for this turn only; the next turn,
        # whoever sends it, asks again.
        run_refused_imports: set[Path] = set()
        # TD-5194: each tier's system prompt, assembled at its first call
        # of the turn and resent byte for byte after that. The workspace
        # map is read afresh for it, so the files the last turn wrote are
        # in it even if that turn ended inside the map's debounce.
        turn_prompts = TurnPrompts()
        assembler.invalidate_manifest()
        # TD-5479: the scratch folder the prompt names is there to write in,
        # even if a command removed it last turn.
        await asyncio.to_thread(ensure_scratch, session.scratch_path)

        # TD-5124: ``/goal`` alone, ``/goal clear`` or a goal over the
        # limit is answered here, with no model call.
        if goal_command is not None and goal_command.kind != "set":
            note = await answer_goal_command(session, goal_command)
            await _show_progress_note(session, messages, note)
            await _emit_turn_complete(session, router.active_tier, turn_start, tracker)
            session.snapshot_branches()
            continue

        # 1b. Resolve any tier that leaves its slug unset (TD-1805).  This
        #     is the "first use" the story means: not import time, and not
        #     session open — an absent local model server must fail the
        #     *turn*, the way a missing key does (TD-1008), so the
        #     conversation survives, the user starts their server, and the
        #     next message goes through.  Once every slug is set the call
        #     is a dict scan, so no turn pays a second round-trip.
        unresolved: ModelDiscoveryError | None = None
        if queued.resumed and session.server_wait.code is not None:
            await sit_out(session.server_wait.go_on())
        while not (session.cancel_requested or session.stop_turn_requested):
            try:
                await resolve_tier_slugs(config)
            except ModelDiscoveryError as e:
                if waits_to_start(e, config.provider_retry) and session.server_wait.may(e.endpoint):
                    # Not started yet, or still loading its model.
                    host = host_label(e.endpoint)
                    await sit_out(
                        session.server_wait.pause(str(e), code="model_unresolved", host=host)
                    )
                    continue
                unresolved = e
            break
        if session.cancel_requested:
            break
        if session.stop_turn_requested:
            await _finish_stopped_turn(session, router.active_tier, turn_start, tracker)
            continue
        if unresolved is not None:
            await _emit_turn_complete(
                session,
                router.active_tier,
                turn_start,
                tracker,
                failed=True,
                error_code="model_unresolved",
                failure=TurnFailure(detail=str(unresolved), host=host_label(unresolved.endpoint)),
            )
            log.warning(
                "turn failed: no model resolved for the endpoint",
                extra={
                    "extra_fields": {
                        "session_id": session.id,
                        "endpoint": unresolved.endpoint,
                    }
                },
            )
            if session.autonomy:
                return
            continue
        _model_slugs = titlebar_slugs(config, cu_heavy=session_is_cu_heavy(session))
        # TD-5435: an image let in for a tier with no slug was judged by the
        # model its server listed last; discovery has just named the one it
        # serves now. One that takes no images never gets it.
        unsent = drop_unsendable_images(
            messages,
            config,
            effective_tier(config, router.active_tier, cu_heavy=session_is_cu_heavy(session)),
        )
        if unsent is not None:
            # The app's own words, on the turn's card: said in the agent's
            # voice they read, to the model too, as its reply (TD-5581).
            await _emit_turn_complete(
                session,
                router.active_tier,
                turn_start,
                tracker,
                failed=True,
                error_code="attachment_no_vision",
                failure=TurnFailure(detail=f"{unsent} Then attach it again."),
            )
            if session.autonomy:
                return
            continue

        # 2. Tool-call round-trip loop
        #    Each iteration: call provider → execute tool calls → loop
        #    until the model returns a text response.
        #    The tighter budget an overflow switched to (overflow_retried)
        #    stays for the rest of the turn.
        overflow_retried = False
        # TD-5456: shrink-and-resend attempts after a "too big" refusal.
        # TD-5465: re-armed after each call that goes through, so a long
        # turn's later refusal gets its own tries; refusals in a row still
        # fail after MAX_SIZE_RETRIES.
        size_retries = 0
        # Tiers this turn moved to a backup endpoint (TD-5120). Fresh per
        # user turn, so the next one starts on each tier's own model.
        backups = TurnBackups()
        session.turn_backups = backups
        guard = ProgressGuard()
        # TD-5124: the done-check when the model ends this turn.
        stop_check = TurnStopCheck(session, tool_dispatcher, _worker_completion)
        # TD-5459: the todo list drives the turn: asked for, pinned to each
        # request, sent back to when the model stops early, then reviewed.
        place = session.server_wait.place if queued.resumed else None
        at_work: list[str] = []
        if cut_step is not None:
            place = cut_step.place or None
            reply_cut = cut_reply(messages, cut_step)
            at_work = reply_cut.ids if reply_cut is not None else []
        todo = TurnTodoLoop(
            session,
            config.loop.enforcement,
            config.loop.review,
            config.loop.review_rounds,
            message=GO_ON if queued.from_app else queued.typed or queued.display,
            retry=queued.retry,
            place=place,
            at_work=at_work,
        )
        session.todo_loop = todo
        # TD-5466: the goal comes first, and the work is compared with it,
        # once per item or after every change (TD-5481).
        steps = TurnGoalSteps(
            session,
            queued.id,
            config.loop.enforcement,
            config.loop.goal_check,
            review=config.loop.review,
            asked=queued.display,
            retry=queued.retry,
            place=place,
            unattended=_nobody_can_resume(session),
        )
        if place is None:
            await todo.follow_goal()
            await todo.take_over_conflicts()
        turn_step, last_batch, todo_end = 0, [], None
        answered = went_on = False
        tier = router.active_tier
        counted = (_iterations, router.turn_count, turn_step)
        stands.spending = spending
        while True:
            if todo_end is not None:
                ended, todo_end = todo_end, None
                ends = await _end_of_turn(
                    session, messages, todo, steps, stop_check, ended, tier, turn_start, tracker
                )
                if ends == "sealed":
                    break
                if ends != "complete":
                    answered = ends == "answered"  # the message takes the note's place
                    continue
                await maybe_verify_after_turn(
                    session, config, tracker, client_for, assembler, calibration
                )
                session.snapshot_branches()
                if session.autonomy and not await advance_autonomy(session):
                    return
                log.info(
                    "turn complete",
                    extra={
                        "extra_fields": {
                            "session_id": session.id,
                            "tier": tier,
                            "turn": router.turn_count,
                            "tokens": tracker.turn_tokens(),
                            "cost": tracker.turn_cost(),
                            "cache_prefix_hash": _last_prefix_hash,
                            "cache_ratio": round(tracker.turn_cache_ratio(), 4),
                            # Without this, a 0.0 ratio reads the same whether
                            # the provider reported a miss or reported nothing
                            # — and only the first is a fact about the cache
                            # (TD-1811).  Turn-scoped like the ratio (TD-1814):
                            # last_cached_prompt_tokens is the last session
                            # call and would carry a previous turn's answer.
                            "cache_reported": tracker.turn_cache_reported(),
                        }
                    },
                )
                break
            if session.cancel_requested:
                break
            if session.stop_turn_requested:
                await _finish_stopped_turn(session, router.active_tier, turn_start, tracker)
                break
            if cut_step is not None:
                follows = await go_on_from(cut_step)
                cut_step = None
                if follows == "closed":
                    return
                if follows == "over":
                    break
                continue
            # TD-5587: nothing of the next call is there yet. The counts are those before it.
            counted = (_iterations, router.turn_count, turn_step)
            await stands.at("call", n=len(messages))
            if session.stays_between_steps:  # TD-5603: TST Desk is about to restart
                await sit_out(session.wait_between_steps(), step=turn_step, held=True)
                continue
            # 2a. Determine active tier via router
            tier = router.record_turn_start()
            cu_heavy = session_is_cu_heavy(session)
            # On single-model presets where brain and worker resolve to the
            # same endpoint, model, and credential, keep using brain so the
            # prompt prefix, memory, workspace map, and skills stay intact
            # instead of dropping them after lead_turns calls.
            if tier == "worker" and not router.has_override:
                brain_cfg = effective_tier(config, "brain", cu_heavy=cu_heavy)
                worker_cfg = effective_tier(config, "worker", cu_heavy=cu_heavy)
                if (
                    brain_cfg.base_url == worker_cfg.base_url
                    and brain_cfg.slug == worker_cfg.slug
                    and brain_cfg.credential == worker_cfg.credential
                ):
                    tier = "brain"
            session.acting_tier = tier
            # JOURNEY1-10: keep the chat's count while it still decides the
            # tier, so a restart does not hand the chat back to brain.
            if router.turn_count <= router.lead_turns and session.router_count_hook is not None:
                await session.router_count_hook(router.turn_count)
            # TD-5136: pick up a tools/list_changed swap; TD-5133: keep
            # this turn's named workers on ``delegate``.
            _read_tool_definitions()
            # TD-5579: a sign-in counts from the next call on.
            github_here = github_here or await github_offered(tool_dispatcher, session)
            turn_tool_definitions = worded_for(
                with_named_workers(
                    _cu_offered(all_tool_definitions, browser=browser_here, github=github_here),
                    workers,
                ),
                config.loop.enforcement,
                config.loop.review,
            )
            tool_definitions = steps.offered(
                offered_tools(shell_offered(turn_tool_definitions, session), tier, config.consult)
            )
            tier_cfg = effective_tier(config, tier, cu_heavy=cu_heavy)
            if (
                tier == "worker"
                and cu_heavy
                and tier_cfg.slug is None
                and config.managed.host_allowed(tier_cfg.base_url)
            ):
                # First use of the remapped worker: discover or fail the
                # turn the same way an unresolved active-preset slug does.
                # A host the policy refuses is never asked (TD-5419); the
                # client builder refuses the call by name.
                try:
                    tier_cfg.slug = await discover_model(tier_cfg.base_url, tier="worker")
                except ModelDiscoveryError as e:
                    if waits_to_start(e, config.provider_retry) and session.server_wait.may(
                        e.endpoint
                    ):
                        await untake_step()
                        host = host_label(e.endpoint)
                        await sit_out(
                            session.server_wait.pause(str(e), code="model_unresolved", host=host),
                            step=turn_step,
                        )
                        continue
                    await _emit_turn_complete(
                        session,
                        tier,
                        turn_start,
                        tracker,
                        failed=True,
                        error_code="model_unresolved",
                        failure=TurnFailure(detail=str(e), host=host_label(e.endpoint)),
                    )
                    log.warning(
                        "turn failed: no model resolved for the local worker",
                        extra={
                            "extra_fields": {
                                "session_id": session.id,
                                "endpoint": e.endpoint,
                            }
                        },
                    )
                    break
            # A tier that moved to a backup earlier in this turn stays on
            # it: a dead endpoint costs its retry budget once (TD-5120).
            backup_chain = backups.chain_for(config, tier, tier_cfg)
            tier_cfg = backup_chain.current
            await report_tier_state(tier, tier_cfg, cu_heavy, backups)

            # 2b. Assemble the per-tier system prompt in stable-prefix
            #     order (TD-305), gating external imports (TD-505): an
            #     import resolving outside the workspace parks the session
            #     for approval before the turn proceeds.  The gate loops
            #     because approving one file can reveal nested external
            #     imports (bounded by TD-504's max depth 4).
            #
            #     Once per turn for each tier (TD-5194): a later call of
            #     the turn resends the same system message, so a local
            #     server's prompt cache keeps the conversation behind it.
            #     A file the turn writes reaches the workspace map, and an
            #     edited steering or memory file the prompt, next turn.
            kept = turn_prompts.reuse(
                tier, touched_paths=session.touched_paths, loaded_skills=session.loaded_skills
            )
            memory_block: str | None = None
            project_context: str | None = None
            if kept is not None:
                assembled = kept.assembled
                memory_block = kept.memory
                project_context = kept.project_context
            while kept is None:
                if tier == "brain":
                    loaded = await load_memory_for_turn(
                        session.workspace_path,
                        queued.display,
                        embeddings_client,
                        load_global=session.load_global_memory,
                    )
                    session.last_memory = loaded
                    memory_block = loaded.block
                    from .context_pins import load_project_context

                    ctx = await asyncio.to_thread(
                        load_project_context,
                        Path(session.workspace_path),
                        config.project_context.token_budget,
                    )
                    project_context = ctx.block
                assembled = await assembler.assemble(
                    tier,
                    task=None,
                    matched_paths=set(session.touched_paths),
                    memory=memory_block,
                    project_context=project_context if tier == "brain" else None,
                    approved_imports=frozenset(approved_imports),
                    denied_imports=frozenset(denied_imports | run_refused_imports),
                    loaded_skills=list(session.loaded_skills),
                )
                pending = [
                    p
                    for p in assembled.steering.pending_imports
                    if p not in denied_imports and p not in run_refused_imports
                ]
                if not pending:
                    break
                approved_any = False
                for path in pending:
                    outcome = await session.request_import_approval(path)
                    if outcome.approved:
                        approved_imports.add(path)
                        approved_any = True
                    else:
                        if outcome.unattended:
                            run_refused_imports.add(path)
                        else:
                            denied_imports.add(path)
                        log.warning(
                            "external import denied",
                            extra={
                                "extra_fields": {
                                    "session_id": session.id,
                                    "path": str(path),
                                    "unattended": outcome.unattended,
                                }
                            },
                        )
                if approved_any:
                    try:
                        _persist_import_approvals(session, approved_imports)
                    except ConfigError as e:
                        # The in-memory set still gates this session; only
                        # the durable write fails (e.g. the config file is
                        # malformed and cannot be round-tripped, or is not
                        # trusted yet: TD-5113).
                        log.warning(
                            "approved imports not persisted; approval is session-only",
                            extra={
                                "extra_fields": {
                                    "workspace_path": str(session.workspace_path),
                                    "error": str(e),
                                }
                            },
                        )

            if kept is None:
                turn_prompts.keep(
                    tier,
                    assembled,
                    memory=memory_block,
                    project_context=project_context,
                    loaded_skills=session.loaded_skills,
                )

            # 2b.2 Path-scoped rule activation (TD-503).  The assembler
            #     marks a scoped rule active once its globs match a file
            #     the session has touched; a rule that newly activates
            #     mid-session is announced in the timeline so context
            #     changes are never silent.  The first assembly of the
            #     session is the baseline, not an activation.
            active_rules = {
                _rule_rel_path(session, s.path)
                for s in assembled.steering.sources
                if s.applies_to is not None and s.active
            }
            if _last_active_rules is not None:
                for rule_path in sorted(active_rules - _last_active_rules):
                    await session.event_log.add(
                        RuleActivated(
                            session_id=session.id,
                            rule_path=rule_path,
                            seq=1,  # overwritten by the event log
                        )
                    )
            _last_active_rules = active_rules

            set_system(assembled, tier_cfg)

            # 2b.1 Steering hot reload (TD-509): when the steering
            #     prefix hash differs from the last turn's, steering
            #     files changed.  Announce the reload in the timeline
            #     and push an updated instruction stack to the
            #     inspector.  Turn-boundary comparison debounces rapid
            #     successive saves — one event per changed state.
            if _last_prefix_hash is not None and assembled.prefix_hash != _last_prefix_hash:
                await session.event_log.add(
                    SteeringReloaded(
                        session_id=session.id,
                        prefix_hash=assembled.prefix_hash,
                        prefix_tokens=assembled.prefix_tokens,
                        steering_tokens=assembled.steering_tokens,
                        source_count=len(assembled.steering.sources),
                        seq=1,  # overwritten by the event log
                    )
                )
                await session.event_log.add(
                    build_instruction_stack(
                        session.id,
                        assembled.steering,
                        seq=1,
                        last_cached_tokens=tracker.last_cached_prompt_tokens,
                        last_prompt_tokens=tracker.last_prompt_tokens,
                        cache_observed=tracker.cache_observed,
                        memory=session.last_memory,
                        skills=list_workspace_skills(
                            session.workspace_path,
                            claude_global_fallback=config.steering.claude_global_fallback,
                        ),
                        loaded_skill_names=session.loaded_skills,
                    )
                )
                log.info(
                    "steering reloaded",
                    extra={
                        "extra_fields": {
                            "session_id": session.id,
                            "prefix_hash": assembled.prefix_hash,
                            "prefix_tokens": assembled.prefix_tokens,
                            "steering_tokens": assembled.steering_tokens,
                        }
                    },
                )
            _last_prefix_hash = assembled.prefix_hash

            # 2b.2 Context window guard (TD-405): when the estimated
            #     prompt approaches the tier's context window, compact
            #     older turns into a summary.  Cuts land where a turn
            #     started, so in-flight tool-call pairs are never split
            #     (TD-5112: a steer starts no turn).  Announced on the
            #     timeline, never silent.  The
            #     system message set at 2b stays at index 0, so
            #     instructions survive compaction.
            model_slug = tier_cfg.require_slug()
            counter = counter_for(tier_cfg)
            # TD-5161: a backup decides for itself too, from the same list.
            # TD-5483: what plan mode, Ultracode or an @worker asks for loads.
            wanted = flow_tools(
                plan_mode=router.plan_mode,
                ultracode=router.ultracode,
                workers_named=bool(named_workers),
                skills=assembled.has_skills,
                jobs=bool(session.shell_jobs.list()),
            )
            reoffer = _reoffer(mcp_deferral, tool_definitions, session, tier, messages, wanted)
            tool_definitions = reoffer(tier_cfg, counter)
            session.context_meter = ContextMeter(
                tier, tier_cfg, counter, tool_definitions, fallback=backup_chain.position
            )
            await _fit_prompt(
                session,
                messages,
                tier,
                tier_cfg,
                counter,
                tool_definitions,
                overflow_retried=overflow_retried,
                max_prompt_images=config.computer_use.max_prompt_images,
                clear_policy=config.clear_tool_results,
                fold_at_tokens=config.compaction.fold_at_tokens,
            )

            log.info(
                "turn start",
                extra={
                    "extra_fields": {
                        "session_id": session.id,
                        "tier": tier,
                        "model": model_slug,
                        "turn": router.turn_count,
                        "cache_prefix_hash": assembled.prefix_hash,
                        "cache_prefix_tokens": assembled.prefix_tokens,
                        # None until this endpoint has reported usage.
                        "token_ratio": counter.ratio,
                    }
                },
            )

            # 2c. Resolve provider lazily per endpoint. A missing keychain
            #     entry fails the *turn*, not the session (TD-1008): the
            #     conversation survives, the user stores a key, and the next
            #     message retries — client_for only caches on success.
            try:
                provider = await client_for(tier_cfg)
            except KeychainError as e:
                await _emit_turn_complete(
                    session,
                    tier,
                    turn_start,
                    tracker,
                    failed=True,
                    error_code=e.turn_code,
                    failure=_provider_failure(config, tier_cfg, str(e)),
                )
                log.warning(
                    "turn failed: no key to call the model with",
                    extra={"extra_fields": {"session_id": session.id, "code": e.turn_code}},
                )
                if session.autonomy:
                    return
                break

            # 2c.5 Cap enforcement (TD-707).  Before every model call,
            #     a declared cap that is exceeded parks the session in a
            #     distinct fault state — a summary, not an approval
            #     request.  On resume the caps are re-checked; if the
            #     user raised them, the call proceeds.
            skip_all = bool(
                tool_dispatcher is not None
                and tool_dispatcher.skip_all_fn is not None
                and tool_dispatcher.skip_all_fn()
            )
            if session.delegate_runtime is not None:
                # A worker the turn waited for may have waited for its server.
                _session_start = max(_session_start, session.delegate_runtime.session_start)
            while True:
                if session.cancel_requested or session.stop_turn_requested:
                    break
                # Workers' calls count too (TD-5195): they share the cap, and
                # the parent pausing here is how the person gets to raise it.
                children = (
                    session.delegate_runtime.child_calls
                    if session.delegate_runtime is not None
                    else 0
                )
                violation = _cap_violation(
                    session, tracker, _session_start, _iterations + children, skip_all=skip_all
                )
                # As _cap_violation: skip-all is interactive; an unattended
                # run still stops (spec §12.7).
                if (
                    violation is None
                    and spend_unknown is not None
                    and not (skip_all and not session.autonomy)
                ):
                    violation = spend_unknown
                if violation is None:
                    break
                if session.autonomy:
                    session.autonomy_stop_reason = violation
                    await deliver_wakeup(session)
                    return
                # The app asks nothing that the person's cap leaves no room for.
                todo_end = await todo.no_answer(
                    messages, why=f"a limit you set was reached: {violation}"
                )
                if todo_end is not None:
                    break
                log.warning(
                    "cap pause",
                    extra={
                        "extra_fields": {
                            "session_id": session.id,
                            "summary": violation,
                        }
                    },
                )
                await session.pause_at_cap(session.server_wait.named(violation))
                await session.wait_for_resume()
                if session.cancel_requested or session.stop_turn_requested:
                    break
                # The person chose to go on without the earlier spend.
                if violation == spend_unknown:
                    spend_unknown = None
                # PERF2-07: Resume past a call or clock cap is the person
                # granting another stretch, as the banner says. The spend
                # cap is money, so it still waits for the cap to be raised.
                if not violation.startswith("spend cap"):
                    _session_start = time.time()
                    _iterations = 0
                    if session.delegate_runtime is not None:
                        session.delegate_runtime.session_start = _session_start
                        session.delegate_runtime.iterations = 0
                        session.delegate_runtime.child_calls = 0
            if session.cancel_requested:
                break
            if session.stop_turn_requested:
                await _finish_stopped_turn(session, tier, turn_start, tracker)
                break
            if todo_end is not None:
                continue
            _iterations += 1
            if session.delegate_runtime is not None:
                session.delegate_runtime.iterations = _iterations

            # The same tool batch repeated gets a note, and the turn goes
            # on (TD-5475). Autonomy keeps the charter breakers.
            await _tell_of_repeats(guard, session, messages)

            # 2c.6 A message sent while the last batch ran (or while the
            #     turn sat paused after it) goes in now, before the next
            #     model call (TD-5112). Stop and cancel were checked above.
            #     Only at a batch boundary: a retried call is not one.
            #     The prompt was fitted before the pause; fit it again
            #     with the steer in, so its tokens are counted and the
            #     results the turn got before it can still be elided.
            if last_batch or answered:
                answered = False
                skills_before = list(session.loaded_skills)
                steered = await inject_steers(
                    session,
                    messages,
                    step=turn_step,
                    after_tool_call_ids=last_batch,
                    claude_global_fallback=config.steering.claude_global_fallback,
                )
                last_batch = []
                session.steer_arrived.clear()
                # TD-5299: a background worker that settled meanwhile.
                steered += await inject_worker_notes(session, messages)
                # TD-5602: a background command that ended meanwhile.
                steered += await inject_job_notes(session, messages)
                if session.loaded_skills != skills_before:
                    # A /skill in the steer: the prompt was assembled at
                    # 2b, before it loaded, so the call that reads the
                    # steer must get the skill too (TD-5160).
                    assembled = await assembler.assemble(
                        tier,
                        task=None,
                        matched_paths=set(session.touched_paths),
                        memory=memory_block,
                        project_context=project_context if tier == "brain" else None,
                        approved_imports=frozenset(approved_imports),
                        denied_imports=frozenset(denied_imports | run_refused_imports),
                        loaded_skills=list(session.loaded_skills),
                    )
                    turn_prompts.keep(
                        tier,
                        assembled,
                        memory=memory_block,
                        project_context=project_context,
                        loaded_skills=session.loaded_skills,
                    )
                    set_system(assembled, tier_cfg)
                if steered:
                    await _fit_prompt(
                        session,
                        messages,
                        tier,
                        tier_cfg,
                        counter,
                        tool_definitions,
                        overflow_retried=overflow_retried,
                        max_prompt_images=config.computer_use.max_prompt_images,
                        clear_policy=config.clear_tool_results,
                        fold_at_tokens=config.compaction.fold_at_tokens,
                    )
                    # That can take seconds, and a Stop ends it before the images are
                    # within the budget (TD-5556): then nothing more is sent.
                    if session.cancel_requested:
                        break
                    if session.stop_turn_requested:
                        await _finish_stopped_turn(session, tier, turn_start, tracker)
                        break

            # 2d. Call provider (streaming). Only this call teaches the
            #     token ratio (TD-5007). A
            #     stall after output began is withdrawn from the window
            #     and the call is made once more (TD-5159).
            session.model_asked_at = time.time()
            await stands.at("call", n=len(messages))  # with the messages that joined
            turn_step += 1
            reply = await _stream_turn_reply(
                provider,
                model_slug,
                messages,
                session,
                tool_definitions,
                tracker,
                tier,
                tier_cfg,
                counter,
                config,
                raise_cap=went_on,
            )

            # 2d.1 The tier's endpoint is down: once its retry budget is
            #     spent, the same request goes to the next backup in its
            #     `fallbacks`, and the turn stays there (TD-5120). It goes
            #     there at once when the tier's account is out of credit.
            if backup_wanted(reply) and len(backup_chain.models) > 1:
                moved = await _reply_with_backups(
                    reply,
                    backup_chain,
                    session=session,
                    provider=provider,
                    counter=counter,
                    messages=messages,
                    tool_definitions=reoffer,
                    tracker=tracker,
                    config=config,
                    client_for=client_for,
                    counter_for=counter_for,
                    overflow_retried=overflow_retried,
                    raise_cap=went_on,
                    on_switch=functools.partial(
                        report_tier_state, tier, cu_heavy=cu_heavy, backups=backups
                    ),
                    set_system=functools.partial(set_system, assembled),
                )
                reply, tier_cfg, counter, provider = (
                    moved.reply,
                    moved.tier_cfg,
                    moved.counter,
                    moved.provider,
                )
                model_slug = tier_cfg.require_slug()
            collected_content = reply.content
            tool_calls = reply.tool_calls
            failed = reply.failed
            error_msg = reply.error_msg
            error_code = reply.error_code
            raw_detail = reply.raw_detail
            finish_reason = reply.finish_reason
            reasoning_details = reply.reasoning_details

            if not failed:
                session.server_wait.answered(tier_cfg.base_url)

            # 2e. Handle failure
            if failed:
                # Cancel ends the session: no turn_complete, no failure row.
                # Stop seals this turn and leaves the session open.
                if session.cancel_requested:
                    break
                if session.stop_turn_requested or error_msg == "stopped":
                    partial = (collected_content or "").strip()
                    if partial:
                        messages.append(_partial_reply(partial, reply))
                        await session.conversation_changed()
                    await _finish_stopped_turn(session, tier, turn_start, tracker)
                    break

                if error_code in SIZE_REFUSALS:
                    # The raw body is for the log. The card's sentence is
                    # built below from the configured window, once shrinking
                    # the request and sending it again has not got it in
                    # (TD-5456).
                    raw = redact_secrets(raw_detail or error_msg)[:2000]
                    log.warning(
                        "provider context overflow",
                        extra={
                            "extra_fields": {
                                "session_id": session.id,
                                "model": model_slug,
                                "code": error_code,
                                "context_window": tier_cfg.context_window,
                                "error": raw,
                            }
                        },
                    )
                    if size_retries < MAX_SIZE_RETRIES:
                        size_retries += 1
                        overflow_retried = True
                        await _shrink_after_refusal(
                            session,
                            messages,
                            tier,
                            tier_cfg,
                            counter,
                            tool_definitions,
                            attempt=size_retries,
                            reply_room=reply.max_tokens or 0,
                        )
                        continue
                elif steps.refused_for_the_list(reply.status_code):
                    # TD-5524: the request for the goal alone was refused, not
                    # the work: it brought no goal, and the turn goes on.
                    if partial := (collected_content or "").strip():
                        messages.append(_partial_reply(partial, reply))
                        await session.conversation_changed()
                    await steps.on_refused(messages)
                    if not steps.gave_up_on_goal:
                        continue
                    await _emit_turn_complete(
                        session,
                        tier,
                        turn_start,
                        tracker,
                        ending=turn_ending(todo, steps, stop_check),
                    )
                    session.snapshot_branches()
                    break

                router.record_failure()
                # With one account empty and another model's server down, the
                # server is what may come back (fallback.py).
                asked, broke = backup_chain.worth_waiting_for(reply)
                stays = waits(broke, config.provider_retry) and session.server_wait.may(
                    asked.base_url, asked.require_slug()
                )
                if not stays:
                    asked, broke = tier_cfg, reply
                failure_msg = transcript_failure_text(
                    broke.error_code,
                    broke.error_msg,
                    model=asked.require_slug(),
                    context_window=asked.context_window,
                    shrunk=size_retries > 0,
                    status=broke.status_code,
                )
                failure = _provider_failure(
                    config,
                    asked,
                    failure_msg,
                    raw=broke.raw_detail
                    or ("" if broke.error_msg == failure_msg else broke.error_msg),
                )
                if stays:
                    # The server's failure, not the request's: the turn stays
                    # open and sends this same call again, first to the tier's
                    # own model. It is a call of the turn only if the server
                    # took it.
                    await untake_step()
                    if not session.server_wait.counts():
                        _iterations -= 1
                    await sit_out(
                        session.server_wait.pause(
                            failure_msg,
                            code=broke.error_code or "provider_error",
                            host=failure.host,
                            model=failure.model,
                            asked=broke.retry_after,
                            withdrawn=reply.response_id if reply.began else None,
                        ),
                        step=turn_step,
                    )
                    backups.chains.clear()
                    continue
                todo_end = await todo.no_answer(
                    messages,
                    reply.response_id if reply.began else None,
                    why=why_no_answer(broke.error_code, failure_msg),
                )
                if todo_end is not None:
                    log.warning(
                        "no answer to the app's question",
                        extra={"extra_fields": {"session_id": session.id, "error": failure_msg}},
                    )
                    continue
                # The sentence has to reach the event log: without it the chat
                # pane shows nothing at all on a failed turn, live or on
                # replay, and a turn that answers with silence reads as a hung
                # app.
                await _emit_turn_complete(
                    session,
                    tier,
                    turn_start,
                    tracker,
                    failed=True,
                    error_code=error_code,
                    failure=failure,
                )
                log.warning(
                    "turn failed",
                    extra={
                        "extra_fields": {
                            "session_id": session.id,
                            "tier": tier,
                            "turn": router.turn_count,
                            "error": redact_secrets(error_msg)[:200],
                        }
                    },
                )
                if session.autonomy:
                    return
                break  # exit tool-call loop, wait for next user message

            if not tool_calls and not (collected_content or "").strip():
                # Stop or cancel that lands as the reply ends is not a
                # failed turn (TD-5233), as in the failure branch above.
                if session.cancel_requested:
                    break
                if session.stop_turn_requested:
                    await _finish_stopped_turn(session, tier, turn_start, tracker)
                    break
                # LIVE2-13: a reply with nothing in it, and not cut at the
                # output limit (TD-5233 has that one), is the endpoint's
                # hiccup more often than the model's answer. Ask the same
                # request once more; the work done so far stays as it is.
                if finish_reason != LENGTH_FINISH and empty_retries_left > 0:
                    empty_retries_left -= 1
                    log.warning(
                        "empty completion; asking once more",
                        extra={
                            "extra_fields": {
                                "session_id": session.id,
                                "tier": tier,
                                "model": model_slug,
                                "finish_reason": finish_reason,
                            }
                        },
                    )
                    continue
                todo_end = await todo.no_answer(messages, why=empty_reply_why(finish_reason))
                if todo_end is not None:
                    continue
                if finish_reason != LENGTH_FINISH and not empty_told:
                    # The same request again did not help, so it changes: a
                    # model that thinks it said its last word can say it now.
                    empty_told = True
                    await add_note(session, messages, EMPTY_REPLY_NOTE)
                    continue
                router.record_failure()
                # The context is the cause only near the compaction budget;
                # otherwise a new chat would not help (TD-5233).
                prompt_tokens, _ = estimate_tokens(messages, counter, tool_definitions)
                sent_cap = reply.max_tokens or tier_cfg.max_output_tokens
                # A backup or a remapped worker has its own entry, and that
                # is the value that applied.
                cap_preset = config.active_preset
                if tier == "worker" and cu_heavy and local_worker_tier(config) is not None:
                    cap_preset = config.computer_use.local_worker_preset.strip()
                empty_code, empty_msg = empty_reply_failure(
                    finish_reason,
                    setting=cap_setting(tier, cap_preset, backup_chain.position),
                    cap=tier_cfg.max_output_tokens,
                    sent=sent_cap,
                    near_full=prompt_tokens >= budget_threshold(tier_cfg),
                )
                await _emit_turn_complete(
                    session,
                    tier,
                    turn_start,
                    tracker,
                    failed=True,
                    error_code=empty_code,
                    failure=_provider_failure(config, tier_cfg, empty_msg),
                )
                log.warning(
                    "turn failed: empty completion",
                    extra={
                        "extra_fields": {
                            "session_id": session.id,
                            "tier": tier,
                            "turn": router.turn_count,
                            "model": model_slug,
                            "max_tokens": sent_cap,
                            "finish_reason": finish_reason,
                            "prompt_tokens": prompt_tokens,
                            "error_code": empty_code,
                        }
                    },
                )
                if session.autonomy:
                    return
                break

            # 2e. Record success
            router.record_success()
            # TD-5465: this call went through, so the next hiccup gets its
            # own retries.
            empty_retries_left, empty_told = 1, False
            size_retries = 0
            was_go_on, went_on = went_on, False

            # TD-5522: a server that reuses its call ids gets fresh ones here,
            # before the log, the conversation or a refusal reads them.
            own_ids([tool_calls], session.used_call_ids)

            # A reply stopped at max_output_tokens (TD-5008): cut text is
            # kept; a cut tool call is never run or replayed as sent.
            cut_calls: dict[int, dict[str, str | int]] = {}
            # A retry after a reply that spent the cap thinking sent a
            # larger one (TD-5233); a cut there names that figure.
            reply_cap = reply.max_tokens or tier_cfg.max_output_tokens
            if finish_reason == LENGTH_FINISH:
                cut_calls = {
                    index: call
                    for index, call in tool_calls.items()
                    if not arguments_complete(str(call["arguments"]))
                }
                tool_calls = {i: c for i, c in tool_calls.items() if i not in cut_calls}
                log_output_cap(
                    session_id=session.id,
                    tier=tier,
                    model=model_slug,
                    max_output_tokens=reply_cap,
                    cut_calls=len(cut_calls),
                )

            # TD-5498: a call under another tool's name gets its real one here,
            # so the log, the conversation, the goal gate and the rules agree.
            if tool_dispatcher is not None:
                rename_calls(tool_dispatcher.registry, tool_calls)

            # 2f. Append assistant response to conversation
            before_reply = len(messages)
            counted = (_iterations, router.turn_count, turn_step)
            if finish_reason == LENGTH_FINISH or stands.file.step.get("n") != before_reply:
                await stands.at("reply", n=before_reply, finish=finish_reason, cap=reply_cap)
            if tool_calls or cut_calls:
                provider_tool_calls = await _build_assistant_tool_call(
                    session, tool_calls, tool_dispatcher
                )
                provider_tool_calls += [
                    stub_call(str(call["id"]), str(call["name"])) for call in cut_calls.values()
                ]
                messages.append(
                    ChatMessage(
                        role="assistant",
                        content=collected_content or None,
                        tool_calls=provider_tool_calls,
                        shown=reply.shown,
                        corrects=reply.corrects,
                        reasoning_details=reasoning_details,
                        reasoning_content=(
                            None
                            if reasoning_details
                            else session.reasoning_echo.step(
                                tier_cfg, reply.reasoning, provider_tool_calls
                            )
                        ),
                    )
                )
                # Answered now, so the model sees why and retries smaller.
                messages.extend(
                    cut_call_reply(str(call["id"]), reply_cap) for call in cut_calls.values()
                )
                await session.conversation_changed()

                # 2g. Execute tool calls via dispatcher (if available)
                if tool_dispatcher is not None:
                    # The historical 50_000 ceiling is the large-window cap.
                    # A smaller tier cannot absorb several results at that
                    # size, so the cap scales with the tokens still free
                    # in this prompt (TD-4839). Set on the dispatcher: the
                    # delegate child copies the attribute when it is built.
                    prefix_tokens, _ = estimate_tokens(messages, counter, tool_definitions)
                    tool_dispatcher.max_result_chars = tool_result_char_cap(
                        tier_cfg.context_window,
                        tier_cfg.max_output_tokens,
                        prefix_tokens,
                        effective_chars_per_token(counter),
                    )
                    # The results go to the next request, and the router
                    # may send that to another tier: the lead turns run
                    # out mid-turn, an escalation ends. That tier (on its
                    # backup, if it moved to one) says whether fs_read may
                    # return an image (TD-5130); a model without vision
                    # sent one fails the request.
                    next_tier = router.active_tier
                    next_cfg = (
                        tier_cfg
                        if next_tier == tier
                        else backups.peek(
                            next_tier,
                            effective_tier(
                                config, next_tier, cu_heavy=session_is_cu_heavy(session)
                            ),
                        )
                    )
                    session.tool_vision = takes_images(config, next_cfg)
                    session.tool_max_images = config.computer_use.max_prompt_images
                    # What came in meanwhile gets its turn first, a Stop too:
                    # the dispatcher asks for it before each call (TD-5574).
                    await asyncio.sleep(0)
                    follows = await run_calls(
                        collected_content or "",
                        tool_calls,
                        [call.id for call in provider_tool_calls],
                        before=before_reply,
                    )
                    if follows == "closed":
                        return
                    if follows == "over":
                        break
                    # Loop back to call the provider again with tool results
                    continue
                # Without a dispatcher, fall through to emit turn_complete
            else:
                messages.append(
                    ChatMessage(
                        role="assistant",
                        content=collected_content or "",
                        shown=reply.shown,
                        corrects=reply.corrects,
                        reasoning_details=reasoning_details,
                    )
                )
                await session.conversation_changed()
                if await after_text(
                    collected_content or "", finish_reason, reply_cap, was_go_on=was_go_on
                ):
                    continue

            # 2h. No tool calls (or no dispatcher): the model ended the turn.
            if await turn_ends(reply.response_id) == "over":
                break
            continue
