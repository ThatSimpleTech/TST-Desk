"""One-level worker subagent (TD-4602).

``delegate`` runs a transient worker child in-process.  The child is
daemon-owned (same process, same wall, same cards) but is not a second
top-level session and not a Hermes mesh: no grandchildren, no mailbox,
no peer agents, no extra window.

Child tool execution goes through :func:`tstd.loop.dispatch_worker_child_tools`
so the classifier chokepoint inventory stays in ``loop.py``.

Two kinds of child (TD-5117): ``worker`` reads, writes and runs shell;
``research`` only reads files and the web. Either returns a summary
capped in tokens, and its transcript goes to the window on the
``delegate`` result, never into the parent's context. In plan mode
``research`` is the default and ``kind: worker`` is refused (TD-5123).
``agent`` runs a named worker instead (TD-5133): its own prompt, tool
allow list, tier and tightened policy, from ``.tst/agents/*.md`` or
``~/.tstdesk/agents/*.md``.

The ``workflow`` tool (TD-5195) runs several children at once through
:func:`run_child_task`, the same path as one ``delegate`` call. So that
children can run side by side, each child's tool call ids carry its
parent call's id, Stop reaches its model call and its tools, and every
child's model calls count on one iteration counter.

A child whose model server stays away waits for it (server_wait.py) when it
works in the background, or when it is the chat's own model at the same
address. Otherwise it ends with the failure, and the chat decides what to do.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal

from ..autonomy import DecisionClass
from ..browser.backend import is_browser_tool
from ..call_ids import own_ids_of
from ..clip_text import one_line
from ..config import (
    DEFAULT_CHILD_MAX_ITERATIONS,
    ModelConfig,
    TierConfig,
    TierName,
    apply_credential_host,
)
from ..context import PromptAssembler
from ..context.tokens import make_token_counter
from ..effort import with_effort
from ..failure_wording import why_no_answer, worded_failure
from ..keep_warm import KeepWarm
from ..local_worker import effective_tier, session_is_cu_heavy
from ..logging import get_logger
from ..model_vision import takes_images
from ..output_cap import (
    LENGTH_FINISH,
    cut_call_reply,
    cut_text_note,
    empty_reply_why,
    log_output_cap,
    split_cut_calls,
    stub_call,
)
from ..policy import ApprovalOutcome
from ..prompt_caching import caching
from ..prompt_images import cap_prompt_images, drop_answered_tool_images
from ..protocol import ApprovalWorker, TurnNeed, WorkerStep
from ..provider import (
    ChatCompletionRequest,
    ChatMessage,
    FunctionCall,
    ProviderError,
    ToolCall,
    content_as_text,
)
from ..provider_refresh import host_label
from ..reply_retry import goes_on, text_cut
from ..server_wait import ServerWait, server_failed
from ..session import Session
from ..shell_jobs import ShellJobs
from ..small_window import JOB_TOOLS
from ..turn_wait import inject_job_notes
from ..worker_jobs import STOPPED_CODE
from ..worktree import SessionWorktree
from .aliases import real_call
from .arguments import parse_arguments
from .consult import _unless_stopped as unless_stopped
from .delegate_child import (
    CHILD_TOOLS,
    CONSULT_TOOL_NAME,
    DELEGATE_KINDS,
    RESEARCH_CHILD_TOOLS,
    SUMMARY_TOKEN_CAP,
    TRANSCRIPT_CHAR_BUDGET,
    WORKER_CHILD_TOOLS,
    DelegateKind,
    TranscriptRecorder,
    WorkerLimits,
    cap_worker_summary,
    child_preamble,
    resolve_kind,
)
from .delegate_named import (
    AGENT_ARG,
    named_preamble,
    named_system_prompt,
    named_tool_names,
    resolve_named_worker,
    worker_tier,
)
from .delegate_relay import (
    CallRelay,
    WorkerTag,
    announce_run,
    child_call_id,
    relay_decisions,
    worker_tag,
)
from .delegate_reply import helper_reply
from .delegate_worktree import (
    bind_child_root,
    branch_diff,
    close_child_tree,
    open_child_tree,
    worktree_brief,
)
from .dispatch import ToolDispatcher
from .pictures import with_compact_pictures
from .registry import Tool, ToolRegistry
from .results import HandlerFailed, HandlerOutput, HandlerRefusal
from .shell_offer import shell_offered
from .typed_text import mask_typed_json

# The child's kinds, tools and cap live in ``delegate_child``; they are
# re-exported so callers keep one import path.
__all__ = [
    "CHILD_MAX_ITERATIONS",
    "RESEARCH_CHILD_TOOLS",
    "SUMMARY_TOKEN_CAP",
    "WORKER_CHILD_TOOLS",
    "ChildDone",
    "ChildTask",
    "DelegateRuntime",
    "bound_runtime",
    "cap_worker_summary",
    "handle_delegate",
    "register_delegate_handlers",
    "register_delegate_tools",
    "run_child_task",
    "run_worker_child",
    "worker_child_registry",
]

if TYPE_CHECKING:  # TD-5161: context.workers imports tools; no cycle at import
    from ..context.workers import WorkerDefinition
    from ..cost import CostTracker
    from ..turn_outcome import TurnEnding
    from ..turn_rules import TurnRules

log = get_logger("tstd.delegate")

# The default; ``delegate.max_iterations`` in config.yaml is what a child runs with (TD-5265).
CHILD_MAX_ITERATIONS = DEFAULT_CHILD_MAX_ITERATIONS


@dataclass
class DelegateRuntime:
    """Parent-loop host bound so ``delegate`` can spawn a worker child.

    ``web_fetch``'s extract pass reaches the worker tier and the result
    cap through it too (TD-5114).  ``iterations`` is mutated by the parent
    loop after each parent model call; ``child_calls`` counts every model
    call this session's children make (TD-5195). A child checks the two
    together against ``max_iterations`` before each call, so children side
    by side share what is left instead of each spending all of it.
    """

    provider_factory: Callable[..., Awaitable[Any]]
    config: ModelConfig
    dispatcher: ToolDispatcher
    assembler: PromptAssembler
    session_start: float
    iterations: int = 0
    # The session whose meter shows this runtime's spend. A delegate
    # child's ``consult`` (TD-5119) lands on the parent's ``cost_update``;
    # ``None`` is the session the runtime is bound to.
    meter: Session | None = None
    child_calls: int = 0


@dataclass(frozen=True)
class ChildTask:
    """One child to run: a ``delegate`` call's arguments, or one workflow task."""

    task: str
    context: str = ""
    kind: str | None = None
    agent: str | None = None
    worktree: bool | str = False
    # TD-5195: a child that writes gets its own worktree whatever
    # ``worktree`` says, so writers side by side never share files.
    isolate_writer: bool = False
    # Prefix for the child's tool call ids: the parent's call id, and the
    # task's number in a workflow.
    call_id: str = ""
    # A tier other than the worker's (a workflow's checker), and the tag
    # its cost rows carry.
    tier: TierName | None = None
    source: str = "worker"
    transcript_budget: int = TRANSCRIPT_CHAR_BUDGET
    # TD-5268: what an approval card says about this child. A workflow sets
    # all three; a ``delegate`` child is its call, with no number.
    parent_call_id: str = ""
    index: int | None = None
    label: str = ""
    # TD-5299: a background worker's worktree (opened at spawn, so a writer
    # that cannot have one is refused there), its own ceilings, the list
    # its steps go to as it runs, and a callback after each model call
    # with that call's cost.
    opened: SessionWorktree | None = None
    limits: WorkerLimits | None = None
    steps: list[WorkerStep] | None = None
    progress: Callable[[float], Awaitable[None]] | None = None
    on_keep_cost: Callable[[float], Awaitable[None]] | None = None
    # TD-5423: a background worker's run, named and announced at spawn while
    # its delegate call was dispatched. None: named when the child starts,
    # which for a foreground child is during its call.
    tag: WorkerTag | None = None


@dataclass(frozen=True)
class ChildDone:
    """How a child run ended (TD-5195)."""

    summary: str
    steps: tuple[WorkerStep, ...]
    # Why it stopped before it finished (Stop, a cap, a provider error,
    # its own call limit); ``None`` when it answered.
    stopped: str | None = None
    # The branch its changes are committed on, and their diff, when it
    # worked in its own worktree and changed something.
    branch: str | None = None
    diff: str | None = None


@dataclass(frozen=True)
class _ChildEnd:
    summary: str
    stopped: str | None = None


def register_delegate_tools(registry: ToolRegistry) -> None:
    """Register the builtin ``delegate`` tool. Call from ``create_registry``."""
    registry.register(
        Tool(
            name="delegate",
            description=(
                "Run a one-level child on the worker model for a focused "
                "task; it cannot delegate further and returns a capped "
                "summary, so its reading stays out of your context. "
                "kind 'worker' (the default) can read, write files and run "
                "shell. kind 'research' is read-only: fs_read, fs_list, "
                "fs_grep, web_search and web_fetch. Either may also consult "
                "when it is on for the worker tier. Use research to explore "
                "code or the web. In plan mode only research runs. "
                "worktree: true runs the child in its own git worktree from "
                "the last commit (your uncommitted edits are not in it); "
                "its changes come back on a branch for you to merge. "
                "agent runs a named worker the user defined instead of a kind. "
                "background: true starts the child and returns at once so you can keep "
                "working; its result arrives as a note when it finishes, and a child "
                "that writes gets its own worktree. Use it for slow pieces, not to wait on."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "task": {
                        "type": "string",
                        "description": "The task the worker child should complete",
                    },
                    "context": {
                        "type": "string",
                        "description": "Optional extra context for the child",
                    },
                    "kind": {
                        "type": "string",
                        "enum": list(DELEGATE_KINDS),
                        "description": (
                            "worker (read, write, shell) or research (read-only "
                            "files and web). Default worker; only research in plan mode."
                        ),
                    },
                    AGENT_ARG: {
                        "type": "string",
                        "description": (
                            "A named worker to run (TD-5133). It brings its own "
                            "prompt, tools and model; do not also give kind."
                        ),
                    },
                    "worktree": {
                        "type": "boolean",
                        "description": (
                            "Run the child in its own git worktree (TD-5126). "
                            "Default false: it works in your files."
                        ),
                    },
                    "background": {
                        "type": "boolean",
                        "description": (
                            "Start the child and return its id at once (TD-5299). Keep "
                            "working; its result arrives as a note when it finishes."
                        ),
                    },
                    "label": {
                        "type": "string",
                        "maxLength": 60,
                        "description": "A short name for a background child.",
                    },
                },
                "required": ["task"],
            },
            side_effect_class="ask",
            parallel_safe=True,
            path_fields=(),
            host_fields=(),
        )
    )


def register_delegate_handlers(dispatcher: ToolDispatcher) -> None:
    """Register the ``delegate`` handler. Call from ``register_builtin_handlers``."""
    if dispatcher.registry.get("delegate") is None:
        raise KeyError("delegate tool must be registered before its handler")
    dispatcher.register_handler("delegate", handle_delegate)
    # TD-5299: imported here, the background module imports this one.
    from .delegate_background import delegate_output, delegate_stop

    for name, handler in (("delegate_output", delegate_output), ("delegate_stop", delegate_stop)):
        if dispatcher.registry.get(name) is not None:
            dispatcher.register_handler(name, handler)


def worker_child_registry(
    parent: ToolRegistry,
    kind: DelegateKind = "worker",
    *,
    consult: bool = False,
    names: tuple[str, ...] | None = None,
    browser: Collection[str] | None = None,
    writes: bool = False,
) -> ToolRegistry:
    """Copy *kind*'s tools from *parent*. Never includes ``delegate``.

    *consult* adds ``consult`` (TD-5119): config offers it to the worker
    tier, which every child runs on. *names*, a named worker's allow list
    (TD-5133), replaces the kind's tools. *writes* adds ``task_list`` to a
    named worker that can change files (TD-5604). *browser* names the
    browser tools that are there, None for all of them (TD-5591). Whoever
    has ``shell`` has the tools for its background commands.
    """
    child = ToolRegistry()
    if names is None:
        names = (*CHILD_TOOLS[kind], CONSULT_TOOL_NAME) if consult else CHILD_TOOLS[kind]
    elif writes and "task_list" not in names:
        names = (*names, "task_list")
    if "shell" in names:
        names = (*names, *JOB_TOOLS)
    for name in names:
        if name in ("delegate", "workflow"):
            continue
        if browser is not None and is_browser_tool(name) and name not in browser:
            continue
        tool = parent.get(name)
        if tool is not None:
            child.register(tool)
    return child


async def handle_delegate(
    session: object,
    task: str,
    context: str = "",
    kind: str | None = None,
    worktree: bool | str = False,
    agent: str | None = None,
    background: bool = False,
    label: str = "",
    tool_call_id: str = "",
) -> HandlerOutput:
    """``delegate`` handler — run a one-level worker, research or named child."""
    parent, _runtime = bound_runtime(session, "delegate")
    spec = ChildTask(
        task=task,
        context=context,
        kind=kind,
        agent=agent,
        worktree=worktree,
        call_id=tool_call_id,
        label=label,
    )
    if background:
        from .delegate_background import spawn

        return HandlerOutput(text=await spawn(parent, spec))
    done = await run_child_task(parent, spec)
    if done.stopped is not None:
        raise HandlerRefusal(STOPPED_CODE, _cut_off_text(done.stopped, done.summary), done.steps)
    return HandlerOutput(text=done.summary, transcript=done.steps)


def _stopped_line(why: str) -> str:
    return f"Worker stopped: {why}."


def _cut_off_text(why: str, summary: str) -> str:
    """What the parent model reads for a child that did not finish (TD-5501).

    The reason comes first: half a report read as a whole one passed for
    work that was done.
    """
    head = f"Stopped before finishing: {why.strip().rstrip('.')}."
    had = summary.removeprefix(_stopped_line(why)).strip()
    return f"{head} What it had:\n{had}" if had else head


def bound_runtime(session: object, tool: str) -> tuple[Session, DelegateRuntime]:
    """*session* and its runtime, or *tool*'s refusal: no session, nested, unbound."""
    if not isinstance(session, Session):
        raise HandlerRefusal(f"{tool}_no_session", f"Error: {tool} requires a session")
    if session.delegate_depth >= 1:
        raise HandlerRefusal(
            f"{tool}_nested",
            f"Refused: {tool} cannot nest (no grandchildren).",
        )
    runtime = session.delegate_runtime
    if not isinstance(runtime, DelegateRuntime):
        raise HandlerRefusal(
            f"{tool}_unbound",
            f"Error: {tool} runtime is not bound on this session",
        )
    return session, runtime


async def run_child_task(parent: Session, spec: ChildTask) -> ChildDone:
    """Run one child the way a ``delegate`` call does (TD-5195: ``workflow`` too).

    Resolves the named worker and kind, opens the child's worktree when
    it gets one, runs it and settles the worktree. A refusal or crash is
    raised with what the child did before it, for the window.
    """
    _, runtime = bound_runtime(parent, "delegate")
    router = parent.router
    plan_mode = router is not None and router.plan_mode
    named: WorkerDefinition | None = None
    if spec.agent is not None:
        named = await resolve_named_worker(
            parent.workspace_path, spec.agent, kind=spec.kind, plan_mode=plan_mode
        )
        worker_tier(runtime.config, named)
    resolved = resolve_kind(spec.kind, plan_mode=plan_mode)
    writes = named.writes if named is not None else resolved == "worker"
    steps: list[WorkerStep] = spec.steps if spec.steps is not None else []
    own_tree = spec.opened
    if own_tree is None:
        own_tree = await open_child_tree(
            parent, spec.worktree, forced=spec.isolate_writer and writes
        )
    try:
        async with _helpers_commands() as commands, _own_page(runtime.dispatcher) as chat:
            end = await _child_loop(
                parent=parent,
                task=spec.task,
                context=spec.context,
                kind=resolved,
                transcript=steps,
                worktree=own_tree,
                named=named,
                call_id=spec.call_id,
                tier=spec.tier,
                source=spec.source,
                transcript_budget=spec.transcript_budget,
                parent_call_id=spec.parent_call_id,
                index=spec.index,
                label=spec.label,
                limits=spec.limits,
                progress=spec.progress,
                on_keep_cost=spec.on_keep_cost,
                tag=spec.tag,
                commands=commands,
                chat=chat,
            )
    except HandlerRefusal as e:
        await close_child_tree(own_tree, spec.task, steps)
        raise HandlerRefusal(e.code, e.message, tuple(steps)) from e
    except asyncio.CancelledError:
        # Stop, or an approval card cancelled under it: the worktree is
        # still settled, so no folder or branch is left behind (TD-5195).
        with contextlib.suppress(Exception):
            await asyncio.shield(close_child_tree(own_tree, spec.task, steps))
        raise
    except Exception as e:
        # A child that wrote files or ran commands before it failed still
        # shows them in the window (TD-5160).
        await close_child_tree(own_tree, spec.task, steps)
        raise HandlerFailed(e, tuple(steps)) from e
    note = await close_child_tree(own_tree, spec.task, steps)
    summary = f"{end.summary}\n\n{note}" if note else end.summary
    diff = await branch_diff(own_tree) if own_tree is not None else None
    return ChildDone(
        summary=summary,
        steps=tuple(steps),
        stopped=end.stopped,
        branch=own_tree.branch if own_tree is not None and diff is not None else None,
        diff=diff,
    )


@contextlib.asynccontextmanager
async def _own_page(dispatcher: ToolDispatcher) -> AsyncIterator[str]:
    """An id for a helper's chat, whose page in the agent's browser goes with it (TD-5591)."""
    chat = str(uuid.uuid4())
    try:
        yield chat
    finally:
        if dispatcher.browser_page_over is not None:
            await dispatcher.browser_page_over(chat)


async def run_worker_child(
    *,
    parent: Session,
    task: str,
    context: str = "",
    kind: DelegateKind = "worker",
    transcript: list[WorkerStep] | None = None,
    worktree: SessionWorktree | None = None,
    named: WorkerDefinition | None = None,
    call_id: str = "",
) -> str:
    """Slim worker loop: assemble, complete, dispatch, repeat until text or cap.

    Does not call ``agent_loop`` — no autonomy overlay, no CU episode, no
    second title-bar session.  Cost records land on the parent tracker
    with ``source="worker"``.  *kind* picks the child's tools (TD-5117);
    each step is appended to *transcript* for the window. *named* runs a
    named worker (TD-5133): its tools, tier, prompt and policy rules.
    Returns the capped summary.
    """
    _, runtime = bound_runtime(parent, "delegate")
    async with _helpers_commands() as commands, _own_page(runtime.dispatcher) as chat:
        end = await _child_loop(
            parent=parent,
            task=task,
            context=context,
            kind=kind,
            transcript=transcript,
            worktree=worktree,
            named=named,
            call_id=call_id,
            commands=commands,
            chat=chat,
        )
    return end.summary


@contextlib.asynccontextmanager
async def _helpers_commands() -> AsyncIterator[list[ShellJobs]]:
    """The background commands of a helper, which end with it, however it ends: nobody would
    read or stop them any more (TD-5602)."""
    commands: list[ShellJobs] = []
    try:
        yield commands
    finally:
        for jobs in commands:
            await asyncio.shield(jobs.stop_all())


async def _child_loop(
    *,
    parent: Session,
    task: str,
    context: str = "",
    kind: DelegateKind = "worker",
    transcript: list[WorkerStep] | None = None,
    worktree: SessionWorktree | None = None,
    named: WorkerDefinition | None = None,
    call_id: str = "",
    tier: TierName | None = None,
    source: str = "worker",
    transcript_budget: int = TRANSCRIPT_CHAR_BUDGET,
    parent_call_id: str = "",
    index: int | None = None,
    label: str = "",
    limits: WorkerLimits | None = None,
    progress: Callable[[float], Awaitable[None]] | None = None,
    on_keep_cost: Callable[[float], Awaitable[None]] | None = None,
    tag: WorkerTag | None = None,
    commands: list[ShellJobs],
    chat: str,
) -> _ChildEnd:
    """:func:`run_worker_child`'s loop, also saying why it stopped early.

    The child's background commands join *commands*.

    *tag* is the run a background worker was given at spawn; without one the
    run is named and announced here, while its call is being dispatched.
    *chat* is the id of the child's session.
    """
    parent, runtime = bound_runtime(parent, "delegate")
    # TD-5423: the run is named first, so its cards, calls and rows all carry
    # it, and announced before any of them, so they are linked to its call.
    if tag is None:
        tag = worker_tag(call_id, parent_call_id)
        await announce_run(parent, tag)

    from ..before_files import drop_before
    from ..cost import CostTracker
    from ..loop import _tool_message_content, browser_offered, dispatch_worker_child_tools
    from ..todo_loop import request_messages, with_rules, worded_for
    from ..turn_rules import rules_of_helper, unrun

    tracker = parent.cost_tracker
    if tracker is None:
        tracker = CostTracker(runtime.config)
        parent.cost_tracker = tracker

    parent_dispatcher = runtime.dispatcher
    acting: TierName = tier or "worker"
    worker_cfg = runtime.config.tier(acting)
    allow_list: tuple[str, ...] | None = None
    if named is not None:
        acting, worker_cfg = worker_tier(runtime.config, named)
        allow_list = named_tool_names(named, consult=runtime.config.consult.allows(acting))
    writes = named.writes if named is not None else kind == "worker"
    browser_here = await browser_offered(parent_dispatcher)
    child_registry = worker_child_registry(
        parent_dispatcher.registry,
        kind,
        consult=runtime.config.consult.allows(acting),
        names=allow_list,
        browser=browser_here,
        writes=writes and source != "check",
    )
    child_dispatcher = _child_dispatcher(parent, parent_dispatcher, child_registry, named)
    _name_the_child(
        parent,
        parent_dispatcher,
        child_dispatcher,
        ApprovalWorker(
            # The run, not the call: call ids repeat (TD-5423).
            id=tag.worker_id,
            parent_call_id=tag.parent_call_id or "",
            via="workflow" if index is not None or source == "check" else "delegate",
            kind="check" if source == "check" else kind,
            agent=named.name if named is not None else None,
            index=index,
            label=_one_line(label or task, 60),
            task=_one_line(task, 300),
            tier=tier or (named.tier if named is not None else "worker"),
            worktree_branch=worktree.branch if worktree is not None else None,
        ),
    )

    # TD-5126: a child in its own worktree is told that root, not the parent's.
    assembler = runtime.assembler
    if worktree is not None:
        assembler = runtime.assembler.for_workspace(worktree.root)
    child = Session(parent.workspace_path if worktree is None else str(worktree.root))
    child.id = chat
    child.delegate_depth = 1
    child.helper_kind = "check" if source == "check" else ("changes" if writes else "reads")
    child.parent_id = parent.id
    child.page_checks = (
        "browser_check" in (browser_here or ()) and child_registry.get("browser_check") is not None
    )
    child.strands = parent.strands
    child.worker_tag = tag
    child.shell_jobs.keep = parent.shell_jobs.keep_for(tag.worker_id)
    commands.append(child.shell_jobs)
    child.boundary_config = parent.boundary_config
    # The session's own config, not the library cache (TD-4843): web_search
    # and web_fetch read their endpoints from it, the registry's host
    # resolver already closes over the same search block, and the shell's
    # read-only list (TD-5103) comes from it too.
    child.config = parent.config
    child.policy = parent.policy
    child.permissions = parent.permissions
    # TD-5471: a site the person allowed in this chat is allowed for its workers.
    child.browser_sites = parent.browser_sites
    child.trust_store = parent.trust_store
    child.sandbox_defaults = parent.sandbox_defaults
    child.space_websites = parent.space_websites
    child.space_of = parent if worktree is None else None
    child.config_view = parent.config_view
    # TD-5134: the parent's hooks, whose runs land on the parent's audited log.
    child.hooks = parent.hooks
    # TD-5585: a helper's changes are the chat's. In a worktree of its own it
    # doesn't work in the chat's folder.
    child.undo = parent.undo if worktree is None else None
    child.cost_tracker = tracker
    child.touched_paths = parent.touched_paths
    # TD-5506: an unattended run's helper works in the same container, with
    # the charter's network. Set before the child's own wall is built below.
    child.parent_contained = parent.contained
    child.charter = parent.charter
    child.containers = parent.containers
    # TD-5195: Stop reaches the child's own tools. Its shell and web_search
    # watch the child session, which shares the parent's abort events. A
    # child is never registered, so nothing stops or cancels it by itself.
    child._cancel_event = parent._cancel_event
    child._stop_turn_event = parent._stop_turn_event
    if worktree is not None:
        # Root-bound pieces follow the child into its worktree (TD-5126).
        child.worktree = worktree
        bind_child_root(parent, child, child_dispatcher)
        # TD-5161: the shared hooks run in the child's worktree, not the parent's.
        child.hooks = parent.hooks.in_folder(child.workspace_path)
    child.autonomy = False
    # TD-5119: the child acts as its tier, and its consults count against
    # the parent's turn.
    child.acting_tier = acting
    child.consult_tally = parent.consult_tally
    # web_fetch's extract pass (TD-5114) reaches the worker tier and this
    # child's result cap through the runtime; without one a research
    # child's question was refused and it read the raw page instead.
    # delegate_depth still refuses a nested delegate.
    child_runtime = DelegateRuntime(
        provider_factory=runtime.provider_factory,
        config=runtime.config,
        dispatcher=child_dispatcher,
        assembler=assembler,
        session_start=runtime.session_start,
        # The parent's count, so a consult in the child checks the
        # iteration cap the parent is under.
        iterations=runtime.iterations + runtime.child_calls,
        meter=runtime.meter or parent,
    )
    child.delegate_runtime = child_runtime
    # TD-5423: the child's calls and decisions go on the parent's log, tagged,
    # so the parent's audit writer records them and its window nests them.
    relay_decisions(child, parent, tag)

    last_text = ""
    has_report = False
    edits_at_reply = 0
    calls_at_reply = 0
    # The report so far, when its last reply was cut at the output cap.
    cut_raw = ""
    cut_shown = ""
    # The child's results go back to its tier: an image fs_read opens is
    # sent only if that tier takes images (TD-5130).
    max_images = runtime.config.computer_use.max_prompt_images
    resolved_cfg = apply_credential_host(runtime.config, worker_cfg)
    # TD-5435: judged at the host the child's calls go to, credential host
    # applied, as the parent judges its own tiers.
    child.tool_vision = takes_images(runtime.config, resolved_cfg)
    child.tool_max_images = max_images
    counter = make_token_counter(worker_cfg.slug)
    record = TranscriptRecorder(transcript, transcript_budget)

    server_wait = ServerWait(parent, helper=True)
    server = resolved_cfg.base_url
    rules: TurnRules | None = None

    def summary_text() -> str:
        if last_text.strip():
            return last_text.strip()
        return "Worker finished with no summary."

    def finish(text: str, stopped: str | None = None) -> _ChildEnd:
        server_wait.over()  # the turn waits for no worker that has ended
        note = "" if stopped is not None or rules is None else _ending_note(rules.ending())
        body = text.strip()
        if not note:
            return _ChildEnd(cap_worker_summary(body, counter=counter), stopped)
        if not body:
            return _ChildEnd(cap_worker_summary(note, counter=counter), stopped)
        sep = "\n\n"
        # Keep the outcome note inside SUMMARY_TOKEN_CAP so the parent always reads it.
        room = SUMMARY_TOKEN_CAP - counter.count(sep + note).count
        if room >= 32:
            capped = cap_worker_summary(body, limit=room, counter=counter)
            return _ChildEnd(f"{capped}{sep}{note}", stopped)
        return _ChildEnd(cap_worker_summary(f"{body}{sep}{note}", counter=counter), stopped)

    def stop(why: str) -> _ChildEnd:
        line = _stopped_line(why)
        record.add("note", line)
        return finish(last_text or line, why)

    task_text = task.strip()
    if context.strip():
        task_text = f"{task_text}\n\nContext:\n{context.strip()}"
    record.add("task", task_text)
    tool_names = [t.name for t in child_registry.list_tools()]
    preamble = (
        child_preamble(kind, tool_names) if named is None else named_preamble(named, tool_names)
    )
    user_blob = f"{preamble}\n\nTask:\n{task_text}"
    if worktree is not None:
        user_blob = f"{user_blob}\n\n{worktree_brief(parent.workspace_path, worktree)}"

    assembled = await assembler.assemble(
        "worker",
        task=user_blob,
        matched_paths=set(parent.touched_paths),
    )
    system = assembled.text if named is None else named_system_prompt(assembled.text, named)
    messages: list[ChatMessage] = [
        ChatMessage(role="system", content=system),
        ChatMessage(role="user", content=user_blob),
    ]

    provider = await _provider_for(runtime.provider_factory, worker_cfg)
    loop_cfg = runtime.config.loop
    tool_defs = (
        worded_for(
            shell_offered(child_registry.to_provider_definitions(), child),
            loop_cfg.enforcement,
            loop_cfg.review,
        )
        or []
    )
    # TD-5195: children run at the session's effort when their tier takes it.
    router = parent.router
    extra_body = worker_cfg.extra_body
    if router is not None:
        extra_body = with_effort(
            extra_body, router.effort, tier_supports=worker_cfg.reasoning_effort
        )
    child_max = runtime.config.delegate.max_iterations if limits is None else limits.max_calls
    spent = 0.0

    def _keep_stop(next_cost: float) -> str:
        if limits is None:
            return ""
        if time.monotonic() >= limits.deadline:
            return "the worker time limit is reached"
        if spent + keeper.spent + next_cost >= limits.max_usd:
            return "the worker spend ceiling is reached"
        return ""

    # TD-5596: keep the helper's prompt warm while its own tool calls wait.
    keeper = KeepWarm(
        runtime.meter or parent,
        tracker,
        runtime.config,
        worker_id=tag.worker_id,
        parent_call_id=tag.parent_call_id,
        stop_reason=_keep_stop if limits is not None else None,
        on_cost=on_keep_cost,
    )
    # TD-5604: what holds the helper to a request of its own. None for workflow checkers.
    rules = await rules_of_helper(child, loop_cfg, tag.worker_id, task_text)

    async def try_no_answer(
        why: str, *, allow_retry: bool = False
    ) -> _ChildEnd | Literal["retry"] | None:
        if rules is None:
            return None
        todo_end = await rules.todo.no_answer(messages, why=why)
        if todo_end == "retry" and not allow_retry:
            todo_end = await rules.todo.no_answer(messages, why=why)
        if todo_end == "retry":
            return "retry"
        if todo_end is not None:
            return finish(summary_text())
        return None

    async def wait_out(error: ProviderError) -> bool:
        """Wait as the turn does, keeping what this worker found.

        False when it ends with the error after all: a background worker at
        its own limit, or a foreground one when the person has written or the
        chat works with another model or server. That one can go on without it.
        And when the turn itself waits for no server (``Session.waits_for``).
        """
        left = None if limits is None else limits.deadline - time.monotonic()
        if left is not None and left <= 0:
            return False
        if limits is None and (
            parent.steer_arrived.is_set() or not _chat_uses(worker_cfg, parent, runtime.config)
        ):
            return False
        if not server_wait.may(server, worker_cfg.require_slug()):
            return False
        began = runtime.session_start
        waited = await server_wait.pause(
            error.message,
            code=error.code,
            host=host_label(server),
            model=worker_cfg.slug or "",
            asked=error.retry_after,
            announce=limits is None,
            at_most=left,
        )
        if limits is None and not parent.autonomy:
            # As for the turn's own wait, and once for workers that wait together.
            runtime.session_start = max(runtime.session_start, began + waited)
        return True

    calls, used_ids = 0, set[str]()
    try:
        while calls < child_max:
            calls += 1
            if parent.cancel_requested or parent.stop_turn_requested:
                return stop(
                    "parent cancelled" if parent.cancel_requested else "parent stopped the turn"
                )
            if limits is not None:
                # TD-5299: a background worker's own ceilings.
                if time.monotonic() >= limits.deadline:
                    why = "worker time limit (delegate.background.max_minutes)"
                    if isinstance(
                        done := await try_no_answer(f"a limit was reached: {why}"), _ChildEnd
                    ):
                        return done
                    return stop(why)
                if spent + keeper.spent >= limits.max_usd:
                    why = f"worker spend ceiling (${limits.max_usd:.2f})"
                    if isinstance(
                        done := await try_no_answer(f"a limit was reached: {why}"), _ChildEnd
                    ):
                        return done
                    return stop(why)
            # The count is every child's calls, not this child's alone (TD-5195).
            used = runtime.iterations + runtime.child_calls
            skip_all = _skip_all(parent_dispatcher)
            violation = _child_cap_violation(parent, tracker, runtime.session_start, used, skip_all)
            if violation is not None:
                if isinstance(
                    done := await try_no_answer(f"a limit was reached: {violation}"), _ChildEnd
                ):
                    return done
                return stop(violation)
            # TD-5602: a background command of its own that ended meanwhile.
            await inject_job_notes(child, messages)
            runtime.child_calls += 1
            child_runtime.iterations = used + 1

            # As in the main loop: a tool image is shown once, so the prefix holds.
            if max_images >= 0:
                drop_answered_tool_images(messages)
            cap_prompt_images(messages, max_images)
            request = ChatCompletionRequest(
                model=worker_cfg.require_slug(),
                # What the user said for the whole chat holds for its helpers too (TD-5597).
                messages=request_messages(child, with_rules(parent, list(messages), helper=True)),
                tools=(tool_defs if rules is None else rules.steps.offered(tool_defs)) or None,
                max_tokens=worker_cfg.max_output_tokens,
                extra_body=extra_body,
                cache_prompt=caching(runtime.config, worker_cfg) is True,
                one_try=server_wait.one_try,
            )
            called_at = time.monotonic()
            resp = await unless_stopped(
                helper_reply(
                    provider, request, runtime.config.provider_retry, session_id=parent.id
                ),
                [parent],
            )
            if resp is None:
                return stop(
                    "parent cancelled" if parent.cancel_requested else "parent stopped the turn"
                )
            if isinstance(resp, ProviderError):
                if rules is not None and rules.steps.refused_for_the_list(resp.status_code):
                    await rules.steps.on_refused(messages)
                    if not rules.steps.gave_up_on_goal:
                        continue
                    return finish(summary_text())
                server_wait.note(request.model, resp)
                if server_failed(resp, runtime.config.provider_retry) and await wait_out(resp):
                    if not server_wait.counts():
                        calls -= 1
                        runtime.child_calls = max(0, runtime.child_calls - 1)
                    continue
                failure_msg = (
                    worded_failure(resp.code, resp.message, resp.status_code) or resp.message
                )
                if isinstance(
                    done := await try_no_answer(why_no_answer(resp.code, failure_msg)), _ChildEnd
                ):
                    return done
                return stop(resp.message)
            server_wait.answered(server)
            keeper.answered(
                provider,
                request,
                resp.usage,
                acting,
                resolved_cfg,
                took=time.monotonic() - called_at,
            )
            cost = 0.0
            if resp.usage is not None:
                cost = tracker.record(
                    acting,
                    resp.usage,
                    worker_cfg,
                    source=source,
                    worker_id=tag.worker_id,
                    parent_call_id=tag.parent_call_id,
                )
                await parent.event_log.add(tracker.emit_cost_update(parent.id))
            spent += cost
            if progress is not None:
                await progress(cost)

            tool_calls = resp.message.tool_calls or []
            own_ids_of(tool_calls, used_ids)
            content = content_as_text(resp.message.content)

            # Stopped at max_output_tokens (TD-5008): a cut call is not run,
            # and goes back to the worker with empty arguments and a note.
            cut: list[ToolCall] = []
            if resp.finish_reason == LENGTH_FINISH:
                tool_calls, cut = split_cut_calls(tool_calls)
                log_output_cap(
                    session_id=parent.id,
                    tier=acting,
                    model=worker_cfg.require_slug(),
                    max_output_tokens=worker_cfg.max_output_tokens,
                    cut_calls=len(cut),
                )

            has_calls = bool(tool_calls or cut)
            is_cut = not has_calls and resp.finish_reason == LENGTH_FINISH
            full_raw = f"{cut_raw}\n{content}" if cut_raw and content.strip() else content
            if content.strip():
                shown, replaces = (
                    (full_raw, False)
                    if rules is None
                    else _shown_reply(
                        full_raw,
                        rules,
                        messages,
                        last_text=last_text,
                        has_report=has_report,
                        calls=has_calls,
                        cut=is_cut,
                        edits_at_reply=edits_at_reply,
                    )
                )
                in_check = rules is not None and (
                    rules.todo.compared or rules.todo.review_round > 0
                )
                unchanged = (
                    has_report
                    and in_check
                    and not replaces
                    and rules is not None
                    and rules.todo.tool_calls == calls_at_reply
                )
                if shown.strip() and not unchanged:
                    last_text = shown
                    if not has_calls:
                        has_report = True
                        if rules is not None:
                            edits_at_reply = rules.todo.change_replies
                            calls_at_reply = rules.todo.tool_calls
                    added = shown.removeprefix(cut_shown).lstrip("\n") if cut_shown else shown
                    if added.strip():
                        record.add("reply", added)
            else:
                shown = ""
            went_on, prev_cut_shown = bool(cut_raw), cut_shown
            cut_raw = cut_shown = ""

            if not has_calls:
                messages.append(resp.message)
                if rules is not None:
                    await rules.on_words(content, messages)
                if text_cut(content, resp.finish_reason) and goes_on(
                    runtime.config.provider_retry, went_on=went_on
                ):
                    # TD-5502: as in the main loop, cut text is kept and gone on from.
                    cut_raw, cut_shown = full_raw, shown or prev_cut_shown
                    record.add("note", "The reply was cut at the output cap; asked to go on.")
                    if rules is not None:
                        await rules.steps.at_cut(messages)
                    note = cut_text_note(worker_cfg.max_output_tokens)
                    messages.append(ChatMessage(role="user", content=note))
                    continue
                if not content.strip() and rules is not None:
                    ended_empty = await try_no_answer(
                        empty_reply_why(resp.finish_reason), allow_retry=True
                    )
                    if ended_empty == "retry":
                        continue
                    if isinstance(ended_empty, _ChildEnd):
                        return ended_empty
                if resp.finish_reason == LENGTH_FINISH:
                    cap = worker_cfg.max_output_tokens
                    why = f"its reply was cut off at max_output_tokens ({cap})"
                    if isinstance(done := await try_no_answer(why), _ChildEnd):
                        return done
                    return stop(why)
                if rules is not None:
                    todo_end = await rules.at_turn_end(messages)
                    if todo_end in (None, "retry"):
                        continue
                    if (
                        todo_end == "end"
                        and not has_report
                        and (ending := rules.ending()) is not None
                        and ending.outcome in ("checked", "unchecked")
                        and await rules.todo.ask_for_answer(messages)
                    ):
                        continue
                return finish(summary_text())

            # TD-5498: as in the main loop, before anything looks at the names.
            for tc in tool_calls:
                if tc.function is not None:
                    real = real_call(
                        child_dispatcher.registry, tc.id, tc.function.name, tc.function.arguments
                    )
                    tc.function = FunctionCall(*real)

            if cut:
                record.add("note", f"{len(cut)} tool call(s) cut at the output cap and not run.")
                stubs = [stub_call(tc.id, tc.function.name if tc.function else "") for tc in cut]
                messages.append(replace(resp.message, tool_calls=[*tool_calls, *stubs]))
                messages.extend(cut_call_reply(tc.id, worker_cfg.max_output_tokens) for tc in cut)
            else:
                messages.append(resp.message)
            items: list[tuple[str, str, dict[str, Any]]] = []
            raw_by_id: dict[str, str] = {}
            for tc in tool_calls:
                name = tc.function.name if tc.function is not None else ""
                raw = tc.function.arguments if tc.function is not None else "{}"
                # TD-5195: two children on one model both say ``call_0``; the
                # run's id in front keeps their cards, results and rows apart,
                # even under one parent id (TD-5423).
                cid = child_call_id(tag, tc.id)
                items.append((cid, name, parse_arguments(raw)))
                raw_by_id[cid] = raw or "{}"

            batch = [(name, arguments) for _, name, arguments in items]
            refused: dict[str, str] = {}
            if rules is not None:
                refused = await rules.before_calls(
                    content, messages, [i for i, _, _ in items], batch
                )

            # TD-5604: internal task_list calls and goal_required refusals stay
            # inside the helper rather than leaking onto the parent log or steps.
            internal_ids = {i for i, name, _ in items if name == "task_list" or i in refused}
            for cid, name, _ in items:
                if cid not in internal_ids:
                    record.add("tool_call", mask_typed_json(name, raw_by_id[cid]), tool=name)

            relay = CallRelay(parent, child_dispatcher, tag)
            try:
                await relay.announce([item for item in items if item[0] not in internal_ids])
                ended = {i: unrun(i, name, refused[i]) for i, name, _ in items if i in refused}
                for held in ended.values():
                    if held.tool_call_id not in internal_ids:
                        await relay.report(held)
                async with keeper.while_waiting():
                    results = await dispatch_worker_child_tools(
                        child_dispatcher,
                        child,
                        [item for item in items if item[0] not in ended],
                        on_result=relay.report,
                    )
            except BaseException as e:
                # Cancelled or crashed mid-batch: the calls that never ended are
                # answered on the parent's log before the run unwinds (TD-5423).
                await asyncio.shield(relay.settle(e))
                raise
            if ended:
                ran = iter(results)
                results = [ended[i] if i in ended else next(ran) for i, _, _ in items]
            # Results come back in call order; the child's model is answered
            # under its own ids.
            for (cid, _, _), tc, r in zip(items, tool_calls, results, strict=True):
                if cid not in internal_ids:
                    record.add("tool_result", r.output, tool=r.name, status=r.status)
                # TD-5595: a large picture gets its final form now, as in the main loop.
                msg_content = (
                    _tool_message_content(await with_compact_pictures(r)) if r.images else r.output
                )
                messages.append(ChatMessage(role="tool", content=msg_content, tool_call_id=tc.id))
            if rules is not None:
                await rules.after_calls(messages, batch, results)
                if rules.steps.gave_up_on_goal:
                    return finish(summary_text())

        key = "delegate.max_iterations" if limits is None else "delegate.background.max_iterations"
        why = f"the child used all {child_max} of its model calls ({key})"
        if isinstance(done := await try_no_answer(f"a limit was reached: {why}"), _ChildEnd):
            return done
        return stop(why)
    finally:
        await asyncio.shield(drop_before(child))


def _shown_reply(
    reply: str,
    rules: TurnRules,
    messages: Sequence[ChatMessage],
    *,
    last_text: str,
    has_report: bool,
    calls: bool,
    cut: bool,
    edits_at_reply: int,
) -> tuple[str, bool]:
    """What of a helper's *reply* belongs in its report and transcript (TD-5604, TD-5607)."""
    from ..goal_end import without_goal_line
    from ..quiet_reply import Asked, said, sort_reply

    todo, steps = rules.todo, rules.steps
    step = steps.waits_for_answer()
    goal = todo.line_asked
    if not (step or goal):
        return without_goal_line(reply), False
    asked = Asked(
        step=step,
        goal=goal,
        last_check=(todo.compared or todo.review_round > 0) and has_report,
        changed=todo.change_replies > edits_at_reply,
        made=bool(todo.work.edited),
        news=False,
        stands=len(last_text) if has_report else 0,
        at_end=goal,
    )
    repeat = asked.last_check and todo.says_again(messages, reply)
    pieces = sort_reply(reply, asked, calls=calls, cut=cut, repeat=repeat)
    return said(pieces), any(kind == "new" for kind, _ in pieces)


def _ending_note(ending: TurnEnding | None) -> str:
    """What a helper's report ends with for its parent: checked, or what is missing (TD-5604)."""
    if ending is None:
        return ""
    if ending.outcome == "checked":
        dropped = [n for n in ending.needs if n.kind == "dropped"]
        if dropped:
            lines = "\n".join(_format_need(n) for n in dropped)
            return f"Outcome: checked. Left out:\n{lines}"
        return "Outcome: checked."
    if ending.outcome == "needs_you":
        lines = "\n".join(_format_need(n) for n in ending.needs)
        return f"Outcome: not finished. Missing:\n{lines}" if lines else "Outcome: not finished."
    if ending.outcome == "unchecked":
        lines = "\n".join(_format_need(n) for n in ending.needs)
        if lines:
            return f"Outcome: not checked. Missing:\n{lines}"
        return "Outcome: not checked. No check ran after the changes."
    if ending.needs:
        lines = "\n".join(_format_need(n) for n in ending.needs)
        return f"Outcome: not checked. Missing:\n{lines}"
    return ""


def _format_need(need: TurnNeed) -> str:
    labels = {
        "check": "check failed: ",
        "blocked": "blocked: ",
        "open": "open: ",
        "short": "fell short: ",
        "changed": "changed since last passing check: ",
        "unsettled": "check gave no result: ",
        "dropped": "dropped: ",
    }
    prefix = labels.get(need.kind, "")
    reason = f" ({need.reason})" if need.reason else ""
    return f"- {prefix}{need.text}{reason}"


def _chat_uses(model: TierConfig, parent: Session, config: ModelConfig) -> bool:
    """Whether the chat works with *model* now, at the same address.

    One address may serve many models, each up or down by itself.
    """
    acting = parent.acting_tier
    if acting is None:
        return False
    now = effective_tier(config, acting, cu_heavy=session_is_cu_heavy(parent))
    if parent.turn_backups is not None:
        now = parent.turn_backups.peek(acting, now)
    server = apply_credential_host(config, model).base_url
    return now.slug == model.slug and host_label(now.base_url) == host_label(server)


def _skip_all(dispatcher: ToolDispatcher) -> bool:
    """Whether the person turned approvals off, as the parent loop reads it."""
    return bool(dispatcher.skip_all_fn is not None and dispatcher.skip_all_fn())


def _child_cap_violation(
    parent: Session,
    tracker: CostTracker,
    session_start: float,
    used: int,
    skip_all: bool,
) -> str | None:
    """The cap a child's next call would break, or ``None``.

    Spend is always checked: a worker must not keep billing past the
    parent's spend cap, skip-all or not. The iteration and wall-clock caps
    follow the parent loop: skip-all lifts them for an interactive session
    (TD-806). Before TD-5195 a child checked them even then, so on a long
    skip-all session every worker stopped once the session had made
    ``max_iterations`` calls since the daemon started.
    """
    from ..loop import _cap_violation

    if skip_all and not parent.autonomy:
        spend_cap = parent.boundary_config.caps.spend_usd
        if spend_cap is not None and tracker.session_cost() >= spend_cap:
            return f"spend cap exceeded: ${tracker.session_cost():.4f} >= ${spend_cap:.2f}"
        return None
    return _cap_violation(parent, tracker, session_start, used, skip_all=False)


def _one_line(text: str, limit: int) -> str:
    return one_line(text, limit)


def worker_summary(worker: ApprovalWorker, summary: str) -> str:
    """*summary* with who is asking in front (TD-5268).

    The card's title, the OS banner, the timeline row and every notify
    channel show ``summary``, so a viewer that does not know the ``worker``
    field (an older phone build) still reads which child it is.
    """
    if worker.kind == "check":
        who = f"Check {worker.index}" if worker.index is not None else "Check"
    elif worker.agent is not None:
        who = f'Worker "{worker.agent}"'
    elif worker.index is not None:
        who = f"Worker {worker.index}"
    else:
        who = "Worker"
    if worker.kind == "research" and worker.agent is None:
        who += " (research)"
    where = " in its worktree" if worker.worktree_branch is not None else ""
    return f"{who}: {summary}{where}"


def _name_the_child(
    parent: Session,
    parent_dispatcher: ToolDispatcher,
    child_dispatcher: ToolDispatcher,
    worker: ApprovalWorker,
) -> None:
    """Make the child's approval cards say which child is asking (TD-5268).

    Only when the handler is the parent session's own: a handler a test or
    another host supplied keeps the six arguments it was written for.
    """
    if parent_dispatcher.approval_handler != parent.request_approval:
        return

    async def ask(
        tool_call_id: str,
        tool: Tool,
        arguments: dict[str, Any],
        decision_class: DecisionClass,
        summary: str,
        reason: str,
    ) -> ApprovalOutcome:
        return await parent.request_approval(
            tool_call_id,
            tool,
            arguments,
            decision_class,
            worker_summary(worker, summary),
            reason,
            worker=worker,
        )

    child_dispatcher.approval_handler = ask


def _child_dispatcher(
    parent: Session,
    parent_dispatcher: ToolDispatcher,
    child_registry: ToolRegistry,
    named: WorkerDefinition | None,
) -> ToolDispatcher:
    """The child's dispatcher: the parent's gate, path guard and approvals."""
    child_dispatcher = ToolDispatcher(
        child_registry,
        max_result_chars=parent_dispatcher.max_result_chars,
        classifier=parent_dispatcher.classifier,
        path_guard=parent_dispatcher.path_guard,
        checkpointer=parent_dispatcher.checkpointer,
        memory_committer=parent_dispatcher.memory_committer,
        ledger=parent_dispatcher.ledger,
        policy=parent_dispatcher.policy if parent_dispatcher.policy is not None else parent.policy,
        approval_handler=parent_dispatcher.approval_handler,
        workspace=parent_dispatcher.workspace,
    )
    child_dispatcher.skip_all_fn = parent_dispatcher.skip_all_fn
    child_dispatcher.works_freely_fn = parent_dispatcher.works_freely_fn
    child_dispatcher.ask_everything_fn = parent_dispatcher.ask_everything_fn
    child_dispatcher.autonomy_fn = parent_dispatcher.autonomy_fn
    child_dispatcher.run_permissions_fn = parent_dispatcher.run_permissions_fn
    child_dispatcher.asks_at_end_fn = parent_dispatcher.asks_at_end_fn
    child_dispatcher.held_asks_fn = parent_dispatcher.held_asks_fn
    child_dispatcher.on_refused = parent_dispatcher.on_refused
    child_dispatcher.browser_page = parent_dispatcher.browser_page
    child_dispatcher.lands_on = parent_dispatcher.lands_on
    child_dispatcher.answers = parent_dispatcher.answers
    # A named worker's rules sit beside the parent's (TD-5133); they can
    # only tighten, and a generic child has none.
    child_dispatcher.worker_rules = (
        (*parent_dispatcher.worker_rules, *named.policy)
        if named is not None
        else parent_dispatcher.worker_rules
    )
    for tool in child_registry.list_tools():
        handler = parent_dispatcher._handlers.get(tool.name)
        if handler is not None:
            child_dispatcher.register_handler(tool.name, handler)
    return child_dispatcher


async def _provider_for(
    factory: Callable[..., Awaitable[Any]],
    tier_cfg: TierConfig,
) -> Any:
    """Call *factory* with the worker tier; zero-arg factories still work."""
    try:
        return await factory(tier_cfg)
    except TypeError:
        return await factory()
