"""Tool dispatch — parse, validate, and execute tool calls.

The dispatcher resolves tool names against the registry, validates
arguments against each tool's JSON Schema, executes handlers, and
returns structured results.  A batch runs in order; neighbouring calls to
parallel-safe tools run at the same time.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from dataclasses import replace
from functools import cache
from itertools import groupby
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast
from urllib.parse import urlsplit

from .. import cu_gate, shell_sandbox
from ..after_write import WRITE_TOOLS, run_after_write
from ..ask_ahead import (
    ALLOWED_ALREADY,
    ASK_AHEAD,
    ASKS_AT_ONCE,
    NO_YES_NEEDED,
    ONE_BY_ONE,
    allowed_alone,
    asked_ahead,
    asking_not_now,
    refused_part,
)
from ..asked_about import (
    About,
    LandsOn,
    asking_about,
    file_changed,
    marks_of,
    name_below,
    place_changed,
)
from ..autonomy import (
    AmbiguousClassifier,
    Checkpointer,
    DecisionClass,
    DecisionLedger,
    DecisionRequest,
    LedgerEntry,
)
from ..autonomy.classifier import NETWORK_OFF, PAGE_WITH_NET_OFF
from ..browser.sites import chat_sites, site_cards, site_reason
from ..cu_verify import ActuationVerifier, StateProbe, Verification
from ..desktop.protocol import DesktopError
from ..held_asks import HELD_CODE, REFUSED, HeldAsks, call_key, held
from ..held_under import ScriptTarget, matches_held, started_in
from ..hooks import after_tool, before_tool, hook_runner
from ..late import jsonschema
from ..logging import get_logger, redact_secrets
from ..memory_commit import MemoryCommitter
from ..plan_mode import PLAN_MODE_REFUSED, planning_refusal
from ..policy import (
    EACH_PART_RUNS,
    FREE_REASON,
    SKIP_ALL_REASON,
    ApprovalOutcome,
    LineJudged,
    PartJudged,
    PolicyConfig,
    PolicyDecision,
    PolicyRule,
    format_summary,
    judge_line,
    judge_rest,
    resolve_explained,
    with_run_rules,
    with_worker_rules,
)
from ..policy_shell_parts import cut_line, past_start
from ..protocol import AfterWriteRun, RunPermissions, WorkerStep
from ..protocol import DecisionLogged as DecisionLoggedEvent
from ..sandbox import current_status
from ..scratch import refusal_hint
from ..session import Session
from ..turn_seal import NOT_BEGUN_CODE
from .aliases import resolve_call, unknown_arguments, unknown_tool
from .arguments import RAW, raw_problem
from .boundary import PathGuard, RefusalError, windows_unsafe_reason
from .covered import CoveredCall
from .desktop import peel_screenshot_png
from .diff import render_diff, snapshot_text
from .registry import Tool, ToolRegistry, path_values, runs_again
from .results import (
    DEFAULT_MAX_RESULT_CHARS,
    TURN_STOPPED,
    HandlerFailed,
    HandlerOutput,
    HandlerRefusal,
    ToolImage,
    ToolResult,
    ValidationError,
    result_cap,
    truncate_output,
)
from .typed_text import mask_typed_text
from .wait_for import waited_before

if TYPE_CHECKING:
    from referencing import Registry

    from ..browser.served import ServedPage
    from ..held_asks import CallKey

__all__ = [
    "ToolDispatcher",
    "ToolResult",
    "UnclassifiedToolCall",
    "ValidationError",
    "build_decision_request",
    "canonicalize_path_fields",
    "host_of",
    "truncate_output",
]

log = get_logger("tstd.dispatch")

#: The ``error_code`` of a write that was allowed for another state of the file.
FILE_CHANGED = "file_changed"


class UnclassifiedToolCall(Exception):
    """A tool reached execution without a decision classifier attached.

    Raising here is the chokepoint guarantee (prime directive §2.6): no
    tool executes unless the decision classifier has been run over the
    call.  Reaching the handler unclassified is a bypass, not a state the
    engine falls into by default.  Also raised when a call resolves to
    ``ask`` with no approval handler attached (TD-802) — the approval
    gate is part of the chokepoint, not an optional add-on.
    """


# Injected approval callback (TD-802).  Receives the tool call, its
# classification, and the human-readable summary/reason for the card;
# returns the outcome.  ``Session.request_approval`` is the production
# implementation; tests may inject an auto-approver.
ApprovalHandler = Callable[
    [str, Tool, dict[str, Any], DecisionClass, str, str],
    Awaitable[ApprovalOutcome],
]


def host_of(value: str) -> str | None:
    """Reduce a ``host_fields`` argument value to a bare lowercase host.

    The value may be a URL (``web_fetch``'s ``url``) or a bare host.
    http(s) URLs yield their hostname; non-network schemes (``about:``,
    ``file:``, ``data:``) reach no host and yield ``None``.  A scheme-less
    value is treated conservatively as a host verbatim — better a
    allowlist miss (Class C) than a silent pass (TD-4808).
    """
    parts = urlsplit(value.strip())
    if parts.scheme in ("http", "https"):
        return parts.hostname.lower() if parts.hostname else None
    if parts.scheme:
        return None
    return value.strip().lower() or None


def build_decision_request(tool: Tool, arguments: dict[str, Any]) -> DecisionRequest:
    """Reduce a tool call to the signals the decision classifier needs.

    Uses the tool's declared ``path_fields`` / ``host_fields`` /
    ``mutates`` / ``actuates`` metadata (TD-702, TD-3301) — never
    heuristics over raw argument text.  Read tools expose their
    ``path_fields`` as reads; mutating tools expose them as write
    targets.  Desktop CU tools keep those fields empty so PathGuard
    does not run; ``actuates`` is what the table classifies.

    Hosts come from two places (TD-4808): ``host_fields`` argument
    values, reduced by :func:`host_of`, and the tool's optional
    ``host_resolver`` for config-carried hosts (``web_search`` →
    ``search.base_url``).  ``side_effect_class`` rides along so the
    table can enforce it as a floor.  ``provenance`` and whether the
    tool declared path/host metadata (TD-4402) do too — never inferred
    from JSON schema property names.
    """
    # Every element of a list path field is a read or write (TD-5143). A
    # malformed value contributes nothing here; the guard refuses the call.
    paths = tuple(Path(v) for f in tool.path_fields for v in (path_values(arguments, f) or ()))
    hosts: set[str] = set()
    for f in tool.host_fields:
        raw = arguments.get(f)
        if isinstance(raw, str):
            host = host_of(raw)
            if host is not None:
                hosts.add(host)
    if tool.host_resolver is not None:
        hosts.update(tool.host_resolver())
    if tool.mutates:
        writes = paths
        reads: tuple[Path, ...] = ()
    else:
        writes = ()
        reads = paths
    # TD-5471: a local page the browser opens is a read of that file.
    local = tool.read_path(arguments) if tool.read_path is not None else None
    if local is not None:
        reads = (*reads, Path(local))
    return DecisionRequest(
        tool_name=tool.name,
        arguments=dict(arguments),
        writes=writes,
        reads=reads,
        hosts=frozenset(hosts),
        is_mutation=tool.mutates,
        actuates=tool.actuates,
        side_effect_class=tool.side_effect_class,
        provenance=tool.provenance,
        has_path_host_metadata=bool(tool.path_fields or tool.host_fields or tool.host_resolver),
        read_only=tool.read_only,
    )


def canonicalize_path_fields(
    tool: Tool, arguments: Mapping[str, Any], guard: PathGuard | None
) -> dict[str, Any]:
    """A copy of *arguments* with every path field joined to the workspace.

    Classification has to see the target the guard will judge, not a
    cwd-relative path that only works when the process happens to sit in
    the workspace (TD-608; the packaged sidecar's cwd is ``/``).  Dispatch
    and the loop's ``tool_call`` event both classify through this, so the
    timeline and the audit show the class the call ran with (TD-5148).

    Absent and malformed values are left alone: ``build_decision_request``
    skips them and the guard refuses the call.  Without a guard nothing is
    joined (dispatch then refuses a path-bearing tool outright).  So is a
    Windows-unsafe form (TD-5158): off Windows ``C:/x`` and ``\\\\srv\\x``
    are relative, and joining them hid the drive or UNC prefix the guard and
    the classifier refuse, so they ran as A inside the workspace.
    """
    out = dict(arguments)
    if guard is None:
        return out
    for field in tool.path_fields:
        raw = out.get(field)
        values = path_values(out, field)
        if isinstance(raw, str):
            out[field] = _joined_unless_unsafe(guard, raw)
        elif isinstance(raw, list) and values is not None:
            out[field] = [_joined_unless_unsafe(guard, v) for v in values]
    root = guard.boundary.workspace_root
    return tool.paths_in(out, root) if tool.paths_in is not None and root is not None else out


def _joined_unless_unsafe(guard: PathGuard, raw: str) -> str:
    """*raw* joined to the workspace, or as written when its form is unsafe."""
    canonical = guard.canonicalize(raw)
    if windows_unsafe_reason(raw, canonical) is not None:
        return raw
    return str(canonical)


#: Behind each refusal of an unattended run (TD-5593): it goes on, and round nothing.
REFUSED_GOES_ON = (
    "Try another way that does not need it, not the same step under another name, and go on with "
    "the rest. The user reads at the end what was refused."
)

_OUTSIDE_READABLE_TOOLS = frozenset({"fs_read", "fs_list", "fs_grep"})

_FS_READ = Tool(name="fs_read", path_fields=("path",))


def _as_read(tool: Tool, arguments: dict[str, Any]) -> tuple[Tool, dict[str, Any]]:
    """The call that the user's rules, a card and a refusal go by: a wait for a file is a
    look at it, so it is taken for the ``fs_read`` of that file (TD-5602)."""
    if tool.name != "wait_for" or tool.read_path is None:
        return tool, arguments
    file = tool.read_path(arguments)
    return (tool, arguments) if file is None else (_FS_READ, {"path": file})


#: The stricter of two decisions has the smaller number.
_STRICT = {"never": 0, "ask": 1, "auto": 2}


def _check_path_field(
    guard: PathGuard,
    tool: Tool,
    field: str,
    arguments: dict[str, Any],
    canonical_writes: dict[str, Path],
    *,
    allow_outside_read: bool = False,
) -> None:
    """Run the wall over every path one field carries (TD-602, TD-5143).

    Absent is fine. A value that is neither a path nor a list of paths is
    refused, and so is a list on a mutating tool: write targets are
    checkpointed and diffed one per field. One escaping element refuses
    the whole call, except for non-mutating built-in reads when interactive
    approval (or skip-all) is active: those pass through to the Class C
    policy/approval gate instead of failing unconditionally before approval.
    """
    values = path_values(arguments, field)
    if values is None:
        raise RefusalError(
            "malformed_path_field", Path(field), f"{field} must be a path or a list of paths"
        )
    if tool.mutates and isinstance(arguments.get(field), list):
        raise RefusalError("list_write_path", Path(field), "write tools take one path per field")
    for value in values:
        if tool.mutates:
            canonical_writes[field] = guard.check_write(value)
        else:
            try:
                guard.check_read(value)
            except RefusalError as exc:
                if exc.code == "outside_workspace" and allow_outside_read:
                    continue
                raise


def _check_local_read(guard: PathGuard, raw: str, *, allow_outside: bool) -> None:
    """The wall over a local file a browser page opens, as over a file tool's read.

    Outside the workspace passes on to the Class C approval when someone can
    approve it (TD-5471), as ``fs_read`` does; otherwise it is refused.
    """
    try:
        guard.check_read(raw)
    except RefusalError as exc:
        if exc.code == "outside_workspace" and allow_outside:
            return
        raise


# ── Tool dispatcher ─────────────────────────────────────────────────────


class ToolDispatcher:
    """Dispatches tool calls from the model to registered handlers.

    Usage::

        dispatcher = ToolDispatcher(registry)
        dispatcher.register_handler("fs_read", my_read_handler)
        result = await dispatcher.dispatch("call_1", tool_call_args, session)
    """

    def __init__(
        self,
        registry: ToolRegistry,
        max_result_chars: int = DEFAULT_MAX_RESULT_CHARS,
        classifier: AmbiguousClassifier | None = None,
        path_guard: PathGuard | None = None,
        checkpointer: Checkpointer | None = None,
        memory_committer: MemoryCommitter | None = None,
        ledger: DecisionLedger | None = None,
        policy: PolicyConfig | None = None,
        approval_handler: ApprovalHandler | None = None,
        workspace: Path | None = None,
    ) -> None:
        self.registry = registry
        self.max_result_chars = max_result_chars
        # The decision classifier (TD-702).  A tool call reaching the
        # handler without a classifier attached raises ``UnclassifiedToolCall``
        # — the chokepoint refuses to execute unclassified actions.
        self.classifier = classifier
        # The path boundary guard (TD-602).  Path-bearing tools are
        # refused before execution when the guard is missing or the
        # target crosses the boundary.
        self.path_guard = path_guard
        # The checkpoint committer (TD-705).  Successful mutating tools
        # with path fields are checkpointed to the session branch; a
        # missing checkpointer silently skips checkpointing (tests wire
        # one explicitly, agent_loop wires one by default).
        self.checkpointer = checkpointer
        # Memory HEAD commits (TD-2104). Not the checkpointer: that
        # module never touches HEAD. Missing means tests that do not
        # care about memory commits skip this step.
        self.memory_committer = memory_committer
        # The decisions ledger (TD-704).  Class A/B decisions that
        # execute append to .tst/autonomy/DECISIONS.md.
        self.ledger = ledger
        # The approval policy gate (TD-801/802).  ``policy`` defaults to
        # rule-free class defaults; ``workspace`` grounds path summaries
        # for rule matching.  A call resolving to ``ask`` without an
        # ``approval_handler`` raises ``UnclassifiedToolCall`` — the gate
        # is part of the chokepoint, not optional.
        self.policy = policy
        self.approval_handler = approval_handler
        self.workspace = workspace
        # TD-804: live read of the machine-wide skip-all bit.  A callable
        # so toggling the setting mid-session does not require rewiring
        # every dispatcher.  Tests leave it None (off).
        self.skip_all_fn: Callable[[], bool] | None = None
        # TD-5586: the same for this chat alone. Apart from the switch above,
        # which also lifts the limits the person typed: this one does not.
        self.works_freely_fn: Callable[[], bool] | None = None
        # TD-5399: a newer version's unknown setting closes policy (every
        # tool asks) or shell (every shell command asks) while it stands.
        self.ask_everything_fn: Callable[[str], bool] | None = None
        # TD-4101: live read of the session's autonomy bit. What such a run
        # is refused for want of a person is kept for its end (TD-5593).
        self.autonomy_fn: Callable[[], bool] | None = None
        # TD-5593: whether what asks waits for the end of the turn.
        self.asks_at_end_fn: Callable[[], bool] | None = None
        self.held_asks_fn: Callable[[], HeldAsks | None] | None = None
        self.on_refused: Callable[[str], None] | None = None
        # TD-5118: live read of the ``tst run`` rules of the turn in
        # flight, judged beside the workspace policy. A delegate child
        # reads its parent's, since its calls are that turn's.
        self.run_permissions_fn: Callable[[], RunPermissions | None] | None = None
        # TD-5133: a named worker's own rules, judged beside the workspace
        # policy. Only ask or never, so they can only tighten it.
        self.worker_rules: tuple[PolicyRule, ...] = ()
        # TD-709 (dev): actuation verification.  Both None in tests and
        # whenever judgments.verification is off — the dispatch path is
        # then byte-identical to today.
        self.verifier: ActuationVerifier | None = None
        self.state_probe: StateProbe | None = None
        # TD-5471: the browser tools that may be offered this turn, set with
        # the browser handlers. None offers them all.
        self.browser_tools_there: Callable[[], Awaitable[frozenset[str]]] | None = None
        # TD-5579: the same for the GitHub tools, which need a sign-in.
        self.github_available: Callable[[object], Awaitable[bool]] | None = None
        # TD-5471: the signed-in site a browser action would act on, when it
        # must ask; None when it may run as it would. Set with the handlers.
        self.browser_site_check: (
            Callable[[str, dict[str, Any], object], Awaitable[str | None]] | None
        ) = None
        # TD-5591: the page from the disk a browser tool would open, with the
        # folder it could read then. Set with the handlers.
        self.browser_page: (
            Callable[[str, dict[str, Any], object], Awaitable[ServedPage | None]] | None
        ) = None
        # TD-5593: by tool, what such a call lands on right now: the site of the page, the
        # window in front, the server. A yes holds there. Set with the handlers.
        self.lands_on: dict[str, LandsOn] = {}
        # TD-5593: what the person answered at the end of a turn. A no holds here
        # also where nobody would have been asked.
        self.answers: HeldAsks | None = None
        # TD-5591: closes the page of a helper that has ended. Set with the handlers.
        self.browser_page_over: Callable[[str], Awaitable[None]] | None = None
        self._handlers: dict[str, Callable[..., Awaitable[str | HandlerOutput]]] = {}

    def _named_at_the_end(self, tool: Tool, arguments: dict[str, Any], reason: str) -> str:
        """Keep a refused call of an unattended run for its end, and what the agent reads
        behind the refusal: the run goes on (TD-5593). Empty in a chat."""
        if self.autonomy_fn is None or not self.autonomy_fn():
            return ""
        if self.on_refused is not None:
            self.on_refused(f"{format_summary(tool, arguments, self.workspace)}: {reason}")
        return f" {REFUSED_GOES_ON}"

    # ── Handler registration ──────────────────────────────────────────

    def register_handler(
        self, name: str, handler: Callable[..., Awaitable[str | HandlerOutput]]
    ) -> None:
        """Register a handler for a tool.

        The handler is an async callable that receives ``session`` and
        ``tool_call_id`` plus the parsed arguments (all as keyword
        arguments) and returns a string result.

        Raises:
            KeyError: If the tool name is not registered in the registry.
        """
        if self.registry.get(name) is None:
            raise KeyError(
                f"Cannot register handler for unknown tool '{name}'. "
                f"Register the tool in the registry first."
            )
        self._handlers[name] = handler

    def unregister_handler(self, name: str) -> None:
        """Drop *name*'s handler; a later call is an unknown tool (TD-5136)."""
        self._handlers.pop(name, None)

    async def with_browser_site(self, request: DecisionRequest, session: object) -> DecisionRequest:
        """*request* with what only the browser knows.

        That is the signed-in site it acts on, when that must ask (TD-5471), and of
        a page from the disk the folder it is served from (TD-5591). Of a shell command,
        whether it runs unasked in the chat's closed-off space (TD-5592).
        """
        if request.provenance is not None:
            return request
        if request.tool_name == "shell" and isinstance(session, Session):
            section, given = session.boundary_config.sandbox, request.arguments
            inside = shell_sandbox.runs_unasked(section, given, autonomy=session.contained)
            if inside and not shell_sandbox.leaves(section, session.sandbox_defaults, given):
                return replace(request, in_space=True)
        if self.browser_page is not None:
            page = await self.browser_page(request.tool_name, request.arguments, session)
            if page is not None:
                request = replace(request, page=page, reads=(*request.reads, *page.reads))
        if self.browser_site_check is None:
            return request
        site = await self.browser_site_check(request.tool_name, request.arguments, session)
        return replace(request, signed_in_site=site) if site else request

    async def _about(
        self, name: str, arguments: dict[str, Any], session: object, writes: Mapping[str, Path]
    ) -> About:
        """What the call would do something to as things are now (TD-5593)."""
        lands_on, about = self.lands_on.get(name), About()
        if lands_on is not None:
            try:
                about = await lands_on(arguments, session)
            except Exception as e:  # there is no page or no window, and the call says why
                said = {"tool_name": name, "error": type(e).__name__}
                log.info("a call's place can't be read", extra={"extra_fields": said})
        paths = {name_below(path, self.workspace): path for path in writes.values()}
        return replace(about, files=await marks_of(paths))

    def has_handler(self, name: str) -> bool:
        """Whether a call to *name* would reach a handler."""
        return name in self._handlers

    # ── Single dispatch ───────────────────────────────────────────────

    async def dispatch(
        self,
        tool_call_id: str,
        name: str,
        arguments: dict[str, Any],
        session: Any = None,
    ) -> ToolResult:
        """Validate and execute a single tool call.

        Args:
            tool_call_id: The tool call ID from the model.
            name: The tool name.
            arguments: Parsed JSON arguments (dict).
            session: Optional session object, passed to the handler.

        Returns:
            A ``ToolResult`` with the execution output or error.
        """
        covered = CoveredCall(session, tool_call_id)
        try:
            return await self._dispatch(covered, tool_call_id, name, arguments, session)
        finally:
            covered.over()

    async def _dispatch(
        self,
        covered: CoveredCall,
        tool_call_id: str,
        name: str,
        arguments: dict[str, Any],
        session: Any,
    ) -> ToolResult:
        """:meth:`dispatch`, with the call's points of the undo at hand (TD-5585)."""
        # 1. Resolve tool in registry. TD-5498: under its real name, before
        # anything judges the call. The loop has renamed its calls already;
        # this covers a caller that comes here directly.
        name, arguments = resolve_call(self.registry, name, arguments)
        tool = self.registry.get(name)
        if tool is None:
            return ToolResult(
                tool_call_id=tool_call_id,
                name=name,
                status="error",
                output=unknown_tool(self.registry, name, self.has_handler),
                error_code="unknown_tool",
            )

        # 2. Validate arguments against schema
        validation_error = self._unreadable_args(tool, arguments) or self._validate_args(
            tool, arguments
        )
        if validation_error is not None:
            return ToolResult(
                tool_call_id=tool_call_id,
                name=name,
                status="error",
                output=validation_error,
                error_code="invalid_arguments",
            )

        # TD-5593: such a call is judged as one without it, and then doesn't run.
        ahead = False
        if name == "shell" and tool.provenance is None and ASK_AHEAD in arguments:
            ahead = bool(arguments[ASK_AHEAD])
            arguments = {k: v for k, v in arguments.items() if k != ASK_AHEAD}

        # CU-01 / CU-07: computer use switched off, or stopped, runs nothing,
        # capture included, whatever the model still asks for.
        if cu_gate.is_gated_tool(name) and (why := cu_gate.closed_reason()) is not None:
            return ToolResult(
                tool_call_id=tool_call_id,
                name=name,
                status="error",
                output=(
                    f"Refused: {why}. Do not try other desktop or browser tools; tell the person."
                ),
                error_code="computer_use_closed",
            )

        # 3. Execute handler
        handler = self._handlers.get(name)
        if handler is None:
            return ToolResult(
                tool_call_id=tool_call_id,
                name=name,
                status="error",
                output=f"Tool '{name}' is registered but has no handler. "
                f"This is a server configuration issue.",
                error_code="no_handler",
            )

        # 3.1 Decision classifier chokepoint (TD-702, prime §2.6).
        # Classification precedes execution.  A call that reaches this
        # point without a classifier attached is a bypass and raises.
        if self.classifier is None:
            raise UnclassifiedToolCall(name)
        # The classifier and the handler see the target the guard will
        # judge (TD-608); the loop classifies its tool_call event the same
        # way (TD-5148).
        arguments = canonicalize_path_fields(tool, arguments, self.path_guard)
        request = await self.with_browser_site(build_decision_request(tool, arguments), session)
        classification = await self.classifier.classify(request)
        decision_class = classification.decision_class

        # 3.15 Plan mode (TD-5123): a call that could change something is
        # refused here, before the policy gate, so no rule, approval or
        # skip-all runs it, and the model is told it is planning.
        rule = classification.rule
        if rule is not None and rule.id == "network-off":
            return ToolResult(
                tool_call_id=tool_call_id,
                name=name,
                status="error",
                output=NETWORK_OFF.format(name=name)
                + (PAGE_WITH_NET_OFF if name.startswith("browser_") else ""),
                error_code="policy_denied",
                decision_class=decision_class,
            )
        if classification.refused:
            log.info(
                "plan mode refusal",
                extra={"extra_fields": {"tool_call_id": tool_call_id, "tool": name}},
            )
            return ToolResult(
                tool_call_id=tool_call_id,
                name=name,
                status="error",
                output=planning_refusal(request),
                error_code=PLAN_MODE_REFUSED,
                decision_class=decision_class,
            )

        # 3.18 ERRORS-02: the workspace folder is gone (moved or deleted).
        # A write would recreate the old path and land in an empty ghost
        # folder while the person's real folder sits elsewhere, so every
        # call that works in the workspace is refused instead.
        root = self.path_guard.boundary.workspace_root if self.path_guard is not None else None
        seen_as, seen_with = _as_read(tool, arguments)
        if (
            (seen_as.path_fields or name == "shell")
            and root is not None
            and not await asyncio.to_thread(root.is_dir)
        ):
            return ToolResult(
                tool_call_id=tool_call_id,
                name=name,
                status="error",
                output=(
                    f"Refused: this chat's folder {root} is gone (moved or deleted). "
                    "Nothing was written. Tell the person; they can point the chat "
                    "at the folder's new place."
                ),
                error_code="workspace_missing",
                decision_class=decision_class,
            )

        # 3.2 Path boundary enforcement (TD-602, security-critical).
        # Path-bearing tools are refused before the handler runs: no
        # guard attached is a bypass; a target crossing the boundary is a
        # refusal with a clear error. Non-mutating built-in reads outside the
        # workspace pass through to the Class C policy/approval gate in
        # interactive sessions (autonomy still refuses them unconditionally).
        # Canonical write targets are kept for checkpointing (TD-705).
        all_chats = self.skip_all_fn is not None and self.skip_all_fn()
        works_freely = self.works_freely_fn is not None and self.works_freely_fn()
        skip_all = all_chats or works_freely
        autonomy = self.autonomy_fn() if self.autonomy_fn is not None else False
        allow_outside_read = (
            not tool.mutates
            and tool.provenance is None
            and tool.name in _OUTSIDE_READABLE_TOOLS
            and not autonomy
            and (self.approval_handler is not None or skip_all)
        )
        canonical_writes: dict[str, Path] = {}
        local_read = tool.read_path(arguments) if tool.read_path is not None else None
        if tool.path_fields or local_read is not None:
            if self.path_guard is None:
                raise UnclassifiedToolCall(
                    f"path-bearing tool '{name}' reached execution without a path guard"
                )
            try:
                for field in tool.path_fields:
                    _check_path_field(
                        self.path_guard,
                        tool,
                        field,
                        arguments,
                        canonical_writes,
                        allow_outside_read=allow_outside_read,
                    )
                if local_read is not None:
                    served = request.page.reads if request.page is not None else ()
                    for read in (local_read, *map(str, served)):
                        _check_local_read(
                            self.path_guard,
                            read,
                            allow_outside=not autonomy
                            and (self.approval_handler is not None or skip_all),
                        )
            except RefusalError as e:
                log.warning(
                    "boundary refusal",
                    extra={
                        "extra_fields": {
                            "tool_call_id": tool_call_id,
                            "tool": name,
                            "code": e.code,
                            "path": str(e.path),
                        }
                    },
                )
                # Boundary refusals are definitionally Class C (§12.2:
                # "anything the charter forbids"), even when the static
                # table classified the call differently.
                decision_class = DecisionClass.C
                go_on = self._named_at_the_end(seen_as, seen_with, e.reason)
                output = f"Refused: {e.reason}"
                # TD-5479: a throwaway file aimed at /tmp has a place to go.
                if e.code == "outside_workspace" and tool.mutates:
                    hint = refusal_hint(e.path, getattr(session, "scratch_path", None))
                    if hint is not None:
                        output = f"{output}. {hint}"
                if go_on:
                    output = f"{output.rstrip('.')}.{go_on}"
                return ToolResult(
                    tool_call_id=tool_call_id,
                    name=name,
                    status="error",
                    output=output,
                    error_code="boundary_refusal",
                    decision_class=decision_class,
                )

        # ── Policy gate (TD-801/802).  Boundary refusals returned above;
        # policy resolves auto/ask/never from the decision class and the
        # workspace rules.  auto runs; never refuses with a structured
        # result; ask parks on the injected approval handler.  Reaching
        # ask without a handler is a chokepoint bypass and raises.
        # The classifier contract (TD-703) already defaults failure to B;
        # a missing class here fails toward asking, never acting.
        gate_class = decision_class if decision_class is not None else DecisionClass.B
        run_permissions = self.run_permissions_fn() if self.run_permissions_fn is not None else None
        effective_skip_all = skip_all or bool(
            run_permissions is not None and run_permissions.skip_all and not autonomy
        )
        policy = self._rules(run_permissions)

        def judged(tool: Tool, arguments: dict[str, Any]) -> PolicyDecision:
            return resolve_explained(
                policy,
                tool,
                arguments,
                gate_class,
                self.workspace,
                skip_all=effective_skip_all,
                autonomy=autonomy,
                skip_reason=FREE_REASON if works_freely and not all_chats else SKIP_ALL_REASON,
            )

        decision = judged(seen_as, seen_with)
        if seen_as is not tool:
            decision = min(decision, judged(tool, arguments), key=lambda d: _STRICT[d.effect])
        go_on = ""
        if autonomy and gate_class is DecisionClass.C:
            go_on = self._named_at_the_end(seen_as, seen_with, decision.reason)
        decision = self._sandbox_promotion(
            tool_call_id, name, arguments, gate_class, decision, session
        )
        line: LineJudged | None = None
        reads = classification.allowed_by
        if decision.effect == "ask":
            line = await self._judged_by_part(
                tool_call_id, tool, arguments, gate_class, decision, session
            )
            if line is not None and line.free == "together":
                # Two calls would do the same without a question.
                reads, decision = line.reads, PolicyDecision("auto", EACH_PART_RUNS, None)
        if (
            decision.effect == "auto"
            and self.ask_everything_fn is not None
            and self.ask_everything_fn(name)
        ):
            decision = replace(
                decision,
                effect="ask",
                reason="asks: this data was written by a newer TST Desk",
            )
        if decision.effect == "never":
            log.warning(
                "policy refusal",
                extra={
                    "extra_fields": {
                        "tool_call_id": tool_call_id,
                        "tool": name,
                        "reason": decision.reason,
                    }
                },
            )
            return ToolResult(
                tool_call_id=tool_call_id,
                name=name,
                status="error",
                output=f"Refused by policy: {decision.reason}{'.' if go_on else ''}{go_on}",
                error_code="policy_denied",
                decision_class=decision_class,
            )
        # TD-5591: nobody is asked about a page that can't be opened anyway.
        if request.page is not None and (why_not := request.page.refused) is not None:
            return ToolResult(
                tool_call_id=tool_call_id,
                name=name,
                status="error",
                output=why_not.message,
                error_code=why_not.code,
                decision_class=decision_class,
            )
        # 3.3 Before-tool hooks (TD-5134). They run after the classifier
        # and the policy, only for a call those would let run, and can
        # only tighten: block refuses, ask turns ``auto`` into approval.
        effect, effect_reason = decision.effect, decision.reason
        hooks = hook_runner(session)
        hook_context = ""
        if hooks is not None:
            gate = await before_tool(hooks, tool_call_id, name, arguments, gate_class, effect)
            hook_context = gate.context
            refusal = gate.block
            if refusal is None and gate.ask is not None and effect == "auto":
                if autonomy:
                    # Nobody can approve an unattended call: asking is refusing.
                    refusal = f"{gate.ask} (no one can approve it in an unattended run)"
                    go_on = self._named_at_the_end(tool, arguments, gate.ask)
                else:
                    effect, effect_reason = "ask", f"A hook asked for approval: {gate.ask}"
            elif (
                refusal is None
                and gate.ask is None
                and gate.allow is not None
                and effect == "ask"
                and not autonomy
                and gate_class is not DecisionClass.C
            ):
                effect, effect_reason = "auto", f"Allowed by a hook: {gate.allow}"
            if refusal is not None:
                return ToolResult(
                    tool_call_id=tool_call_id,
                    name=name,
                    status="error",
                    output=f"Blocked by a hook: {refusal}{'.' if go_on else ''}{go_on}",
                    error_code="hook_blocked",
                    decision_class=decision_class,
                )
        if effect == "ask" and waited_before(session, tool_call_id, arguments):
            effect = "auto"  # TD-5602: allowed before a restart, and it goes on waiting
        if effect == "auto" and self.answers is not None and self.answers.has_refused:
            here = await self._about(name, arguments, session, {})
            folder = (
                str(self.workspace)
                if self.workspace is not None
                else (session.workspace_path if isinstance(session, Session) else "")
            )
            parent_folder = self.answers._session.workspace_path or folder
            in_copy = bool(folder and parent_folder and folder != parent_folder)
            if self.answers.refuses_call(
                name,
                arguments,
                server=here.server,
                place=here.place,
                folder=parent_folder,
                in_copy=in_copy,
            ):
                return ToolResult(
                    tool_call_id=tool_call_id,
                    name=name,
                    status="error",
                    output=REFUSED,
                    error_code="approval_denied",
                    decision_class=decision_class,
                )
        if effect == "ask" and self.approval_handler is None:
            raise UnclassifiedToolCall(
                f"tool '{name}' requires approval but no approval handler is attached"
            )
        at_end = self.asks_at_end_fn is not None and self.asks_at_end_fn()
        if (
            at_end
            and name == "shell"
            and tool.provenance is None
            and not effective_skip_all
            and not autonomy
            and not (line is not None and line.refused is not None)
        ):
            already = await self._joins_held(
                tool_call_id,
                tool,
                arguments,
                session,
                policy,
                decision_class=decision_class,
            )
            if already is not None:
                return already
        by_part = line is not None and bool(line.asks or line.free or line.refused)
        if ahead or (effect == "ask" and at_end and by_part):
            whole = PartJudged(gate_class, PolicyDecision(effect, effect_reason, decision.rule))
            return await self._ask_not_now(
                tool_call_id,
                tool,
                arguments,
                whole,
                line if at_end else None,
                session,
                ahead=ahead,
                decision_class=decision_class,
            )
        asked: About | None = None
        listed: CallKey | None = None
        if effect == "ask":
            assert self.approval_handler is not None
            # TD-5471: a signed-in site's card names the site, and its yes
            # covers the site for the rest of the chat.
            site = request.signed_in_site
            if site is not None:
                why_site = site_reason(site)
                if effect_reason == decision.reason and decision.rule is None:
                    effect_reason = why_site
                elif effect_reason:
                    sep = " " if effect_reason.endswith((".", "!", "?")) else ". "
                    effect_reason = f"{effect_reason}{sep}{why_site}"
                else:
                    effect_reason = why_site
            summary = format_summary(seen_as, seen_with, self.workspace)
            if request.page is not None:
                # TD-5591: its scripts read the whole folder, so the question says which.
                summary = request.page.title
                if effect_reason == decision.reason and decision.rule is None:
                    effect_reason = request.page.reason
                else:
                    effect_reason = f"{effect_reason} {request.page.reason}"
            cards = site_cards(session)
            if site is not None:
                cards[tool_call_id] = site
            asked = await self._about(name, arguments, session, canonical_writes)
            try:
                with asking_about(asked):
                    approval = await self.approval_handler(
                        tool_call_id,
                        tool,
                        arguments,
                        gate_class,
                        summary,
                        effect_reason,
                    )
            finally:
                cards.pop(tool_call_id, None)
            listed = approval.listed
            if approval.approved and site is not None:
                chat_sites(session).add(site)
            if not approval.approved:
                log.info(
                    "approval held for the end" if approval.held else "approval denied",
                    extra={
                        "extra_fields": {
                            "tool_call_id": tool_call_id,
                            "tool": name,
                            "message": approval.message,
                        }
                    },
                )
                return ToolResult(
                    tool_call_id=tool_call_id,
                    name=name,
                    status="error",
                    output=approval.message,
                    error_code=HELD_CODE
                    if approval.held
                    else FILE_CHANGED
                    if approval.changed
                    else "approval_denied",
                    decision_class=decision_class,
                )
            # Plan mode turned on while the call waited: skip-all or a
            # late Allow must not run a changing call now (TD-5161). Only
            # the plan-mode rule is asked again: no second worker judgment.
            if self.classifier.plan_mode_refuses(request):
                return ToolResult(
                    tool_call_id=tool_call_id,
                    name=name,
                    status="error",
                    output=planning_refusal(request),
                    error_code=PLAN_MODE_REFUSED,
                    decision_class=decision_class,
                )

        # Stop came while the call was judged, asked about or held by a hook:
        # what would change something is not begun any more.
        if tool.mutates or tool.actuates or tool.provenance is not None:
            stopped = _stopped(tool_call_id, name, session, decision_class)
            if stopped is not None:
                return stopped

        # What let the call run without asking, for the audit (TD-5103):
        # the read-only list, only when no policy rule or approval decided.
        allowed_by = reads if effect == "auto" and decision.rule is None else ()

        # 3.25 Diff snapshot (TD-604).  A successful mutation reports the
        # change it made: snapshot the canonical write targets before the
        # handler runs, then diff against their state afterwards.
        before_snapshots: dict[str, str | None] = {}
        if tool.mutates and canonical_writes:
            before_snapshots = {
                field: snapshot_text(canonical) for field, canonical in canonical_writes.items()
            }
            # TD-5125: the person's own changes to these files, kept on the
            # session branch before the write buries them.
            if self.checkpointer is not None and session is not None:
                try:
                    await self.checkpointer.preimage(
                        list(canonical_writes.values()), tool_name=name, tool_call_id=tool_call_id
                    )
                except Exception:  # defense in depth; preimage traps its own errors
                    log.exception(
                        "checkpoint pre-image raised unexpectedly",
                        extra={"extra_fields": {"tool_call_id": tool_call_id, "tool": name}},
                    )

        # 3.26 Actuation verification (TD-709, dev): capture the before-state
        #      so a successful actuation can be judged against the after-state.
        #      Best-effort — a probe failure means no verification, never a block.
        verify_before: str | None = None
        if tool.actuates and self.verifier is not None and self.state_probe is not None:
            try:
                verify_before = await self.state_probe.snapshot(name, arguments)
            except Exception:
                log.warning(
                    "state probe failed before actuation; verification skipped",
                    extra={"extra_fields": {"tool_call_id": tool_call_id, "tool": name}},
                )

        # TD-5585: how the project is before the call. The first one of a message
        # may wait here for the message's own point; a Stop can come meanwhile.
        waited = await covered.begins(tool, bool(classification.allowed_by), canonical_writes)
        if waited and (stopped := _stopped(tool_call_id, name, session)) is not None:
            return stopped

        # TD-5593: the yes was for what the person saw. Since then the file may have
        # changed, or the page gone to another site.
        if asked is not None and (asked.files or (asked.place and not asked.in_front)):
            now = await self._about(name, arguments, session, canonical_writes)
            others = [path for path, mark in asked.files.items() if now.files.get(path) != mark]
            if others or now.place != asked.place:
                return ToolResult(
                    tool_call_id=tool_call_id,
                    name=name,
                    status="error",
                    output=file_changed(others)
                    if others
                    else place_changed(asked.place, now.place),
                    error_code=FILE_CHANGED if others else "page_changed",
                    decision_class=decision_class,
                )

        # TD-5587: from here on the call may have done something: a restart in the
        # middle of it does not run it again.
        place = session.turn_place if isinstance(session, Session) else None
        if place is not None and not runs_again(tool):
            await place.begins(tool_call_id, name, arguments)
            if (stopped := _stopped(tool_call_id, name, session)) is not None:
                return stopped

        transcript: tuple[WorkerStep, ...] = ()
        try:
            with result_cap(self.max_result_chars), covered.runs():
                returned = await handler(session=session, tool_call_id=tool_call_id, **arguments)
        except (HandlerRefusal, DesktopError) as e:
            log.info(
                "tool handler refused",
                extra={
                    "extra_fields": {
                        "tool_call_id": tool_call_id,
                        "tool": name,
                        "code": e.code,
                    }
                },
            )
            return ToolResult(
                tool_call_id=tool_call_id,
                name=name,
                status="error",
                output=e.message + _hook_note(hook_context),
                error_code=e.code,
                decision_class=decision_class,
                allowed_by=allowed_by,
                transcript=e.transcript if isinstance(e, HandlerRefusal) else (),
            )
        except Exception as e:
            log.exception(
                "tool handler failed",
                extra={
                    "extra_fields": {
                        "tool_call_id": tool_call_id,
                        "tool": name,
                        "error": str(e),
                    }
                },
            )
            return ToolResult(
                tool_call_id=tool_call_id,
                name=name,
                status="error",
                output=f"Tool '{name}' failed: {e}" + _hook_note(hook_context),
                error_code="handler_error",
                allowed_by=allowed_by,
                transcript=e.transcript if isinstance(e, HandlerFailed) else (),
            )
        # A delegate's worker transcript is for the window (TD-5117); only
        # the text reaches the model. Images (TD-5130) reach the model as
        # vision parts and nothing else.
        images: tuple[ToolImage, ...] = ()
        check_code: int | None = None
        if isinstance(returned, HandlerOutput):
            output, transcript, images = returned.text, returned.transcript, returned.images
            check_code = returned.check_code
        else:
            output = returned

        # 3.2.0 After-write hooks (TD-5135). A formatter or linter runs on
        #      the files the write changed, before the checkpoint and the
        #      diff, so both show the file as the hook left it. What they
        #      report goes to the model in this result. Never raises.
        hook_runs: tuple[AfterWriteRun, ...] = ()
        if name in WRITE_TOOLS and canonical_writes and session is not None:
            try:
                hook_runs, hook_note = await run_after_write(
                    session, list(canonical_writes.values())
                )
            except asyncio.CancelledError:
                # Stopped mid-hook (TD-5161): the write already happened,
                # so it still gets its checkpoint, or rewind cannot undo it.
                if tool.mutates and self.checkpointer is not None:
                    with contextlib.suppress(Exception):
                        kept = await asyncio.shield(
                            self.checkpointer.checkpoint(
                                list(canonical_writes.values()),
                                tool_name=name,
                                tool_call_id=tool_call_id,
                                decision_class=decision_class,
                                decision_rule=(
                                    classification.rule.id if classification.rule else None
                                ),
                            )
                        )
                        # No result comes out of a stopped call to carry it.
                        self.checkpointer.not_told(kept.notice)
                raise
            if hook_note:
                output = f"{output}\n\n{hook_note}"
            # TD-5139: what a language server now finds in the files, after
            # the hooks so it judges the file as the formatter left it.
            from ..lsp.diagnostics import diagnostics_after_write

            lsp_note = await diagnostics_after_write(session, list(canonical_writes.values()))
            if lsp_note:
                output = f"{output}\n\n{lsp_note}"

        covered.over()
        if asked is not None and listed is not None and asked.files and self.answers is not None:
            wrote = await self._about(name, arguments, session, canonical_writes)
            await self.answers.wrote(listed, asked.files, wrote.files)

        # 3.2.1 Touch-tracking (TD-503).  The handler ran, so the call's
        #      path targets are genuinely in play: record them on the
        #      session so path-scoped steering rules can activate at the
        #      next assembly.  Refusals and handler errors returned above
        #      never reach here — only real touches count.
        if session is not None and tool.path_fields:
            record = getattr(session, "record_touched", None)
            if record is not None:
                touched = [v for f in tool.path_fields for v in (path_values(arguments, f) or ())]
                record(touched)

        # 3.2.2 Actuation verification (TD-709, dev).  A refuted actuation
        #      is annotated so the loop sees it and can re-check or retry;
        #      verified and unavailable stay silent.  Never raises.
        verification: Verification | None = None
        if tool.actuates and self.verifier is not None and self.state_probe is not None:
            try:
                verify_after = await self.state_probe.snapshot(name, arguments)
                verification = await self.verifier.verify(
                    name, arguments, verify_before, verify_after, output
                )
            except Exception:
                log.exception(
                    "actuation verification raised; continuing without it",
                    extra={"extra_fields": {"tool_call_id": tool_call_id, "tool": name}},
                )
                verification = None
            if verification is not None and verification.status == "refuted":
                output += (
                    "\n\n[verification: refuted — the action may not have had its "
                    "intended effect; re-check the current state before continuing]"
                )

        # 3.3 Checkpoint commit (TD-705).  Successful path-bearing
        # mutations are committed to the session branch so every write is
        # attributable to a revertable commit.  Checkpointing is
        # best-effort: it must never fail the write itself.
        checkpoint_commit: str | None = None
        checkpoint_notice = None
        if (
            tool.mutates
            and canonical_writes
            and self.checkpointer is not None
            and session is not None
        ):
            try:
                outcome = await self.checkpointer.checkpoint(
                    list(canonical_writes.values()),
                    tool_name=name,
                    tool_call_id=tool_call_id,
                    decision_class=decision_class,
                    decision_rule=classification.rule.id if classification.rule else None,
                )
                checkpoint_commit = outcome.commit
                checkpoint_notice = outcome.notice
            except Exception:  # defense in depth; checkpoint traps its own errors
                log.exception(
                    "checkpoint raised unexpectedly",
                    extra={"extra_fields": {"tool_call_id": tool_call_id, "tool": name}},
                )

        memory_notice = None
        if tool.mutates and canonical_writes and self.memory_committer is not None:
            try:
                memory_outcome = await self.memory_committer.commit(list(canonical_writes.values()))
                memory_notice = memory_outcome.notice
            except Exception:
                log.exception(
                    "memory commit raised unexpectedly",
                    extra={"extra_fields": {"tool_call_id": tool_call_id, "tool": name}},
                )

        # 3.4 Diff of the write (TD-604), for display on the tool_result.
        diff_text: str | None = None
        if tool.mutates and canonical_writes:
            sections: list[str] = []
            for field, canonical in canonical_writes.items():
                section = render_diff(
                    before_snapshots.get(field), snapshot_text(canonical), str(canonical)
                )
                if section:
                    sections.append(section)
            if sections:
                diff_text, _ = truncate_output("\n\n".join(sections), self.max_result_chars)

        # 4. Screenshots: pixels are a vision part, not 50k of base64 text.
        image_png: bytes | None = None
        if name in {"desktop_screenshot", "browser_screenshot"} and isinstance(output, str):
            output, image_png = peel_screenshot_png(output)

        # 4.05 After-tool hooks (TD-5134): what they say goes back with the
        #     result. A block cannot undo the call; the model is told.
        hook_notes = ""
        if hooks is not None:
            hook_notes = await after_tool(
                hooks, tool_call_id, name, arguments, output, hook_context
            )

        # 4. Truncate. fs_read's marker names offset/limit; other tools
        #    keep the historical marker (TD-4839). Hook notes go on after,
        #    so a long result cannot cut them off.
        truncated_output, truncated = truncate_output(output, self.max_result_chars, tool_name=name)
        truncated_output += hook_notes

        # 4.1 Decisions ledger (TD-704).  A Class A/B decision that
        #     executed appends to .tst/autonomy/DECISIONS.md and emits
        #     decision_logged.  Best-effort: the ledger must never fail
        #     the tool result.  Class A without a commit is refused by
        #     the ledger (an action that cannot be attributed to a
        #     commit is not Class A) and skipped, not misrecorded.
        if (
            decision_class is not None
            and decision_class.value in ("A", "B")
            and self.ledger is not None
            and session is not None
        ):
            try:
                dc = cast(Literal["A", "B"], decision_class.value)
                # CU-08: the ledger in the workspace gets the length of typed
                # text. SECUX-01: redacted before the cut, or a key cut short at
                # 200 characters would no longer match its pattern.
                shown = json.dumps(mask_typed_text(name, arguments), sort_keys=True)
                what = f"{name} {redact_secrets(shown)[:200]}"
                why = (
                    classification.reason
                    or (classification.rule.id if classification.rule else "")
                    or f"classified {dc}"
                )
                entry = LedgerEntry(
                    decision_class=dc,
                    what=what,
                    why=why,
                    commit=checkpoint_commit,
                )
                try:
                    await self.ledger.append(entry)
                except ValueError:
                    pass  # Class A without a commit — not logged as A (AC 3)
                else:
                    await session.event_log.add(
                        DecisionLoggedEvent(
                            session_id=session.id,
                            decision_class=dc,
                            what=entry.what,
                            why=entry.why,
                            commit=entry.commit,
                            seq=1,  # overwritten by the event log
                        )
                    )
            except Exception:
                log.exception(
                    "ledger append failed",
                    extra={
                        "extra_fields": {
                            "tool_call_id": tool_call_id,
                            "tool": name,
                        }
                    },
                )

        return ToolResult(
            tool_call_id=tool_call_id,
            name=name,
            status="success",
            output=truncated_output,
            truncated=truncated,
            decision_class=decision_class,
            checkpoint_commit=checkpoint_commit,
            checkpoint_notice=checkpoint_notice,
            memory_notice=memory_notice,
            diff=diff_text,
            image_png=image_png,
            images=images,
            verification=verification.status if verification is not None else None,
            allowed_by=allowed_by,
            transcript=transcript,
            hooks=hook_runs,
            check_code=check_code,
        )

    # ── Batch dispatch ────────────────────────────────────────────────

    def _sandbox_promotion(
        self,
        tool_call_id: str,
        name: str,
        arguments: dict[str, Any],
        gate_class: DecisionClass,
        decision: PolicyDecision,
        session: Any,
    ) -> PolicyDecision:
        """A shell ``ask`` that runs unasked inside the sandbox (TD-5138).

        The promise is recorded on the session, and the shell tool refuses
        a promised call it cannot sandbox, so the auto-run never lands on
        the host. Hooks still run after this and can turn it back to ask.
        """
        if name != "shell" or not isinstance(session, Session):
            return decision
        command = arguments.get("command")
        section = session.boundary_config.sandbox
        if shell_sandbox.leaves(section, session.sandbox_defaults, arguments):
            return decision  # TD-5592: it runs on the computer, so the usual rules hold
        if (
            not session.contained
            and isinstance(command, str)
            and shell_sandbox.applies(section, command, autonomy=False)
        ):
            # TD-5295: a partial sandbox refuses under require or
            # on_partial: refuse, and otherwise asks where it would not have.
            weaker = shell_sandbox.partial_decision(
                session.sandbox_defaults, decision, current_status()
            )
            if weaker is not None:
                return weaker
        promoted = shell_sandbox.promote(
            session.boundary_config.sandbox,
            arguments.get("command"),
            decision,
            gate_class,
            autonomy=session.contained,
        )
        if promoted is None:
            return decision
        session.bwrap_promised.add(tool_call_id)
        return promoted

    def _rules(self, run_permissions: RunPermissions | None) -> PolicyConfig:
        """The workspace's rules, with those of this run and of this helper."""
        own = self.policy if self.policy is not None else PolicyConfig()
        return with_worker_rules(with_run_rules(own, run_permissions), self.worker_rules)

    async def _judged_by_part(
        self,
        tool_call_id: str,
        tool: Tool,
        arguments: dict[str, Any],
        gate_class: DecisionClass,
        decision: PolicyDecision,
        session: Any,
    ) -> LineJudged | None:
        """A shell line that asks, each part of it judged as a call of its own (TD-5593). None:
        only the line as a whole counts. A ``cd`` at its front to where the shell starts counts
        for nothing, except with the rules that mean the line as it is written."""
        command, hooks = arguments.get("command"), hook_runner(session)
        if (
            tool.name != "shell"
            or tool.provenance is not None
            or not isinstance(command, str)
            or (self.ask_everything_fn is not None and self.ask_everything_fn(tool.name))
            # What a hook would say of a part nobody knows without running it.
            or (hooks and any(hook.matches(tool.name) for hook in hooks.active("before_tool")))
        ):
            return None
        run_permissions = self.run_permissions_fn() if self.run_permissions_fn is not None else None
        rules = self._rules(run_permissions)

        def sandboxed(text: str) -> bool:
            if not isinstance(session, Session) or session.contained:
                return False
            section = session.boundary_config.sandbox
            alone = {**arguments, "command": text}
            return shell_sandbox.applies(
                section, text, autonomy=False
            ) and not shell_sandbox.leaves(section, session.sandbox_defaults, alone)

        async def judge(part: str) -> PartJudged:
            assert self.classifier is not None  # the whole line was classified
            await asyncio.sleep(0)  # a line may have hundreds
            alone = {**arguments, "command": part}
            req = await self.with_browser_site(build_decision_request(tool, alone), session)
            found = await self.classifier.classify(req)
            part_class = found.decision_class or DecisionClass.B
            said = resolve_explained(rules, tool, alone, part_class, self.workspace)
            asks = said.effect == "ask"
            said = self._sandbox_promotion(
                tool_call_id, tool.name, alone, part_class, said, session
            )
            if isinstance(session, Session):  # nothing of this call runs
                session.bwrap_promised.discard(tool_call_id)
            if found.refused:
                said = PolicyDecision("never", found.reason, None)
            reads = found.allowed_by if said.effect == "auto" and said.rule is None else ()
            promised = asks and said.effect == "auto"
            only_reads = bool(found.allowed_by)
            return PartJudged(part_class, said, only_reads, reads, sandboxed(part), promised)

        whole = PartJudged(gate_class, decision, sandboxed=sandboxed(command))
        rest = command
        if isinstance(session, Session) and not session.contained:
            rest = past_start(command, session.workspace_path)
        if rest == command:
            return await judge_line(command, whole, judge)
        return await judge_rest(rest, whole, judge)

    async def _joins_held(
        self,
        tool_call_id: str,
        tool: Tool,
        arguments: dict[str, Any],
        session: Any,
        rules: PolicyConfig,
        *,
        decision_class: DecisionClass | None,
    ) -> ToolResult | None:
        """Whether a shell line visibly starts a currently held script or program out of another
        program: it joins that held entry and does not run, even where a rule allows the outer
        program (TD-5593)."""
        asks = (
            self.held_asks_fn()
            if self.held_asks_fn is not None
            else (session.asks if isinstance(session, Session) else None)
        )
        if asks is None:
            return None
        waiting = [
            ask
            for ask in asks.waiting_calls()
            if ask.kind == "call"
            and ask.tool_name == "shell"
            and isinstance(ask.arguments.get("command"), str)
        ]
        if not waiting:
            return None
        command = arguments.get("command")
        if not isinstance(command, str):
            return None
        folder = (
            str(self.workspace)
            if self.workspace is not None
            else (session.workspace_path if isinstance(session, Session) else "")
        )
        parent_folder = asks._session.workspace_path or folder
        in_copy = bool(folder and parent_folder and folder != parent_folder)
        key = call_key("shell", arguments, folder=parent_folder, in_copy=in_copy)
        if asks.is_answered(key) or asks.has_waiting_key(key):
            return None
        candidate = started_in(command, folder)
        if not candidate:
            return None

        free_cache: dict[str, bool] = {}

        hooks = hook_runner(session)

        async def is_free(text: str) -> bool:
            if text not in free_cache:
                if self.ask_everything_fn is not None and self.ask_everything_fn(tool.name):
                    free_cache[text] = False
                    return False
                assert self.classifier is not None
                alone = {**arguments, "command": text}
                req = await self.with_browser_site(build_decision_request(tool, alone), session)
                found = await self.classifier.classify(req)
                part_class = found.decision_class or DecisionClass.B
                said = resolve_explained(rules, tool, alone, part_class, self.workspace)
                said = self._sandbox_promotion("", tool.name, alone, part_class, said, session)
                if isinstance(session, Session):
                    session.bwrap_promised.discard("")
                free = not found.refused and said.effect == "auto"
                if free and hooks is not None:
                    gate = await before_tool(hooks, "", tool.name, alone, part_class, said.effect)
                    if gate.block is not None or gate.ask is not None:
                        free = False
                free_cache[text] = free
            return free_cache[text]

        cand_targets = {c.target for c in candidate}
        held_entries: list[tuple[str, list[Any]]] = []
        for ask in waiting:
            ask_copy = bool(ask.worker is not None and ask.worker.worktree_branch)
            ask_cwd = folder if ask_copy == in_copy else parent_folder
            ask_cmd = str(ask.arguments["command"])
            for started in started_in(ask_cmd, ask_cwd):
                if started.target not in cand_targets:
                    continue
                if ask_copy != in_copy and isinstance(started.target, ScriptTarget):
                    continue
                if not matches_held(candidate, [(started.text, [started])]):
                    continue
                if await is_free(started.text):
                    continue
                held_entries.append((started.text, [started]))
        if not held_entries:
            return None
        matched = matches_held(candidate, held_entries)
        if not matched:
            return None
        if isinstance(session, Session):
            session.bwrap_promised.discard(tool_call_id)
        rest = past_start(command, folder) if folder and not in_copy else command
        chains = cut_line(rest)
        others = sum(map(len, chains)) >= 2 and any(
            not matches_held(started_in(part.text, folder), held_entries)
            for chain in chains
            for part in chain
        )
        log.info(
            "approval held under another name",
            extra={"extra_fields": {"tool_call_id": tool_call_id, "matched": matched}},
        )
        return ToolResult(
            tool_call_id=tool_call_id,
            name=tool.name,
            status="error",
            output=held(matched, others=others),
            error_code=HELD_CODE,
            decision_class=decision_class,
        )

    async def _ask_not_now(
        self,
        tool_call_id: str,
        tool: Tool,
        arguments: dict[str, Any],
        whole: PartJudged,
        line: LineJudged | None,
        session: Any,
        *,
        ahead: bool,
        decision_class: DecisionClass | None,
    ) -> ToolResult:
        """Ask about a call that doesn't run now, whatever the answer was: a shell line of which
        only some parts ask, all of them as one entry, or one called to ask *ahead*."""

        def unrun(text: str, code: str = NOT_BEGUN_CODE) -> ToolResult:
            return ToolResult(
                tool_call_id=tool_call_id,
                name=tool.name,
                status="error",
                output=text,
                error_code=code,
                decision_class=decision_class,
            )

        if isinstance(session, Session):
            session.bwrap_promised.discard(tool_call_id)
        if whole.decision.effect == "auto":
            return unrun(NO_YES_NEEDED)
        if line is not None and line.refused is not None:
            return unrun(f"Refused by policy: {line.refused.reason}", "policy_denied")
        if line is not None and line.free:
            return unrun(NO_YES_NEEDED if ahead else ONE_BY_ONE)
        assert self.approval_handler is not None  # looked at before
        by_part = line is not None and bool(line.asks)
        asks = line.asks if line is not None and line.asks else {arguments["command"]: whole}
        waits: list[str] = []
        allowed: list[str] = []
        with asking_not_now(ahead):
            for part, judged in asks.items():
                alone = {**arguments, "command": part}
                said = await self.approval_handler(
                    tool_call_id,
                    tool,
                    alone,
                    judged.decision_class,
                    format_summary(tool, alone, self.workspace),
                    judged.decision.reason,
                )
                if said.message == ASKS_AT_ONCE:
                    return unrun(ASKS_AT_ONCE)
                if not (said.held or said.approved):
                    no = by_part and said.message == REFUSED
                    return unrun(refused_part(part) if no else said.message, "approval_denied")
                (waits if said.held else allowed).append(part)
        if not waits:
            return unrun(ALLOWED_ALREADY if ahead else allowed_alone(allowed))
        log.info(
            "approval held for the end",
            extra={"extra_fields": {"tool_call_id": tool_call_id, "ahead": ahead}},
        )
        others = bool(allowed) or (line is not None and bool(line.others))
        shown = waits if by_part else ()
        return unrun(asked_ahead(shown, others) if ahead else held(shown, others), HELD_CODE)

    async def dispatch_many(
        self,
        tool_calls: list[tuple[str, str, dict[str, Any]]],
        session: Any = None,
        *,
        on_result: Callable[[ToolResult], Awaitable[None]] | None = None,
    ) -> list[ToolResult]:
        """Dispatch multiple tool calls in order, neighbours together where safe.

        Args:
            tool_calls: List of ``(tool_call_id, name, arguments)`` tuples.
            session: Optional session object, passed to each handler.
            on_result: Awaited with each call's result as soon as that call
                ends, before the rest of the batch (TD-5423): a batch cut
                short by a cancel or a crash still reported the calls that
                ran.

        Returns:
            Results in the same order as the input tool calls: by *position*
            in ``tool_calls``, never by ``tool_call_id``, which the client
            supplies and may repeat.
        """
        # In the model's order (TD-5500): neighbouring parallel-safe calls run
        # together, every other call runs alone at its own place, so a read
        # after an edit sees the edit.  The groups are consecutive, so their
        # results are already in the caller's order (TD-607).
        calls: list[tuple[str, str, dict[str, Any], bool]] = []
        for tc_id, sent, args in tool_calls:
            name, args = resolve_call(self.registry, sent, args)
            tool = self.registry.get(name)
            calls.append((tc_id, name, args, tool is not None and tool.parallel_safe))

        results: list[ToolResult] = []
        for together, group in groupby(calls, key=lambda call: call[3]):
            if together:
                results += await self._run_together(
                    [(tc_id, name, args) for tc_id, name, args, _ in group], session, on_result
                )
                continue
            for tc_id, name, args, _ in group:
                call = self._unless_stopped(tc_id, name, args, session)
                results.append(await _reported(call, on_result))
        return results

    async def _unless_stopped(
        self, tc_id: str, name: str, args: dict[str, Any], session: Any
    ) -> ToolResult:
        """One call of a batch; after a Stop only the answer that it did not run."""
        stopped = _stopped(tc_id, name, session)
        return stopped or await self.dispatch(tc_id, name, args, session)

    async def _run_together(
        self,
        calls: list[tuple[str, str, dict[str, Any]]],
        session: Any,
        on_result: Callable[[ToolResult], Awaitable[None]] | None,
    ) -> list[ToolResult]:
        """Run parallel-safe *calls* at the same time; their results, in order.

        ``return_exceptions`` governs what ``gather`` *returns*, so the
        outcomes are read from its result list; ``task.result()`` would
        re-raise and take the whole batch down with one failing call.
        """

        async def one(tc_id: str, name: str, args: dict[str, Any]) -> ToolResult:
            async with (
                session.beside() if isinstance(session, Session) else contextlib.nullcontext()
            ):
                call = self._unless_stopped(tc_id, name, args, session)
                return await _reported(call, on_result)

        outcomes: list[ToolResult | BaseException] = await asyncio.gather(
            *(one(*call) for call in calls), return_exceptions=True
        )
        results: list[ToolResult] = []
        for (tc_id, name, _), outcome in zip(calls, outcomes, strict=True):
            if not isinstance(outcome, BaseException):
                results.append(outcome)
                continue
            # A chokepoint bypass (prime §2.6) and anything that is not an
            # ordinary error stay loud, exactly as they do for a call that
            # runs alone.  A dispatch that failed for one call must not
            # decide the fate of its siblings.
            if isinstance(outcome, UnclassifiedToolCall) or not isinstance(outcome, Exception):
                raise outcome
            log.exception(
                "concurrent dispatch failed",
                exc_info=outcome,
                extra={"extra_fields": {"tool_call_id": tc_id, "tool": name}},
            )
            failed = ToolResult(
                tool_call_id=tc_id,
                name=name,
                status="error",
                output=f"Concurrent dispatch failed: {outcome}",
                error_code="concurrent_error",
            )
            if on_result is not None:
                await on_result(failed)
            results.append(failed)
        return results

    # ── Validation ────────────────────────────────────────────────────

    def _unreadable_args(self, tool: Tool, arguments: dict[str, Any]) -> str | None:
        """What is wrong with arguments the handler could not even be called with.

        ``None`` when it can be. Without this, a name the tool does not have
        reached the handler and came back as Python's own error (TD-5498).
        """
        known = tool.parameters.get("properties", {})
        if RAW in arguments and RAW not in known:
            return raw_problem(tool.name, str(arguments[RAW]))
        unknown = [name for name in arguments if name not in known]
        if not unknown or tool.parameters.get("additionalProperties"):
            return None
        if tool.provenance is not None:
            # Someone else's schema may leave out what its tool takes: an MCP
            # server judges its own, and a plugin's handler says what it takes.
            handler = self._handlers.get(tool.name)
            unknown = [name for name in unknown if handler and not _takes(handler, name)]
        return unknown_arguments(tool, unknown) if unknown else None

    @staticmethod
    def _validate_args(tool: Tool, arguments: dict[str, Any]) -> str | None:
        """Validate *arguments* against the tool's JSON Schema.

        Returns an error message string, or ``None`` if valid.
        """
        if not tool.parameters:
            # No schema means no parameters expected
            if arguments:
                return (
                    f"Tool '{tool.name}' accepts no arguments, "
                    f"but received: {json.dumps(arguments)}"
                )
            return None

        try:
            _validator(tool.parameters).validate(arguments)
        except _RefusedRef as e:
            return f"Invalid schema for '{tool.name}': {e}"
        except jsonschema.ValidationError as e:
            path = " → ".join(str(p) for p in e.path) if e.path else "(root)"
            return (
                f"Invalid arguments for '{tool.name}': "
                f"{path}: {e.message}. "
                f"Expected schema: {json.dumps(tool.parameters, indent=2)}"
            )
        return None


def _stopped(
    tool_call_id: str, name: str, session: object, decision_class: DecisionClass | None = None
) -> ToolResult | None:
    """The answer to a call that comes after Stop, or after the chat was closed (TD-5574).

    A reply's calls run one after the other, and only the shell looked for
    itself: a file change behind a long command was still written after the
    person had pressed Stop. The shell goes on answering in its own words.
    None: nobody stopped, the call goes on.
    """
    if name == "shell" or not isinstance(session, Session):
        return None
    if session.cancel_requested:
        why = "Not run: the chat was closed."
    elif session.stop_turn_requested:
        why = "Not run: the person pressed Stop."
    else:
        return None
    return ToolResult(
        tool_call_id=tool_call_id,
        name=name,
        status="error",
        output=why,
        error_code=TURN_STOPPED,
        decision_class=decision_class,
    )


async def _reported(
    call: Coroutine[Any, Any, ToolResult],
    on_result: Callable[[ToolResult], Awaitable[None]] | None,
) -> ToolResult:
    """*call*'s result, handed to *on_result* the moment it is known."""
    result = await call
    if on_result is not None:
        await on_result(result)
    return result


def _takes(handler: Callable[..., Any], argument: str) -> bool:
    """Whether *handler* can be called with a keyword *argument*."""
    parameters = inspect.signature(handler).parameters
    return argument in parameters or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters.values()
    )


def _hook_note(context: str) -> str:
    """A ``before_tool`` hook's context on a failed call (TD-5161).

    ``after_tool`` carries it on success; a refused or failed handler
    returns early, so the note is added here instead of being dropped.
    """
    return f"\n\n[hooks]\n{context}" if context else ""


class _RefusedRef(Exception):
    """A schema pointed outside itself; nothing was fetched (SUPPLY-02)."""


# An empty registry retrieves nothing: its default ``retrieve`` refuses every
# URI. Without one, jsonschema's deprecated default registry opens the URI
# (http, https or file) with no timeout, on the event loop, before the
# classifier sees the call.
@cache
def _no_fetch() -> Registry[Any]:
    from referencing import Registry

    return Registry()


def _validator(schema: dict[str, Any]) -> Any:
    cls = jsonschema.validators.validator_for(schema)
    cls.check_schema(schema)
    return _CheckedValidator(cls(schema, registry=_no_fetch()))


class _CheckedValidator:
    """Turns a refused reference into ``_RefusedRef`` instead of a crash."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def validate(self, instance: Any) -> None:
        from referencing.exceptions import Unresolvable

        try:
            self._inner.validate(instance)
        except Unresolvable as e:
            raise _RefusedRef(f"it refers to {e} outside itself, which is not fetched") from e
