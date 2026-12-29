"""Leave MCP tool schemas out of the request until searched (TD-5127).

Every MCP tool's schema used to go into every request. Above
``mcp.tool_search.threshold_percent`` of a tier's ``context_window`` they
now stay out: the request carries the builtin ``tool_search`` instead,
whose description names every MCP tool that can be loaded. A tool the
search finds, or one the conversation has already called, is loaded and
sent with its full definition on every later call of the session.

Builtins wait behind ``tool_search`` the same way: those a tier's
``deferred_tools`` names (TD-5173), and with ``tools.core_set`` every one
outside :data:`CORE_TOOLS` and the browser tools (TD-5483), each named in
its description with a one-line summary. A tool the loop's own note tells
the model to call (``workflow`` for Ultracode, say) is loaded for it.
``exit_plan_mode`` and ``load_skill`` are not even named before plan mode is
on or a skill is there (TD-5595). The browser tools go in every request while
the browser is there, after the tools sent from the start, so a browser that
comes mid-session joins the end of the list. A model with a small window
starts with fewer tools and finds the rest by purpose
(:mod:`tstd.small_window`).

The deferred request is a plain ``tools`` array, so any OpenAI-compatible
endpoint takes it; nothing here asks the provider for a feature.

The decision is made once per tier and window for the life of the loop.
The token ratio a tier learns (TD-5007) moves the estimate between
calls, and a tool list that came and went with it would cost the
provider's prompt cache and confuse the model. Loaded tools go at the end
of the list in load order, so loading one leaves the earlier definitions
byte-identical.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from fnmatch import fnmatchcase

from ..browser.backend import is_browser_tool
from ..compaction import estimate_tokens
from ..config import McpToolSearchConfig, TierConfig
from ..context.tokens import TokenCounter
from ..logging import get_logger
from ..provider import ChatMessage, FunctionDefinition, ToolDefinition
from ..small_window import SMALL_CORE_TOOLS, SMALL_WINDOW, by_purpose
from ..tools.registry import Tool, ToolRegistry
from ..tools.tool_search import TOOL_SEARCH_NAME, is_mcp_tool, load_tools, server_of

log = get_logger("tstd.mcp.deferral")

#: Characters the tool-name catalog may add to ``tool_search``'s
#: description. A server past it is named with its tool count only.
CATALOG_BUDGET_CHARS = 4_000

#: Longest summary a deferred builtin gets in the catalog (TD-5483).
SUMMARY_CHARS = 100

#: Builtins every request carries while ``tools.core_set`` is on (TD-5483):
#: what a coding turn uses on most steps, what the base prompt names (files,
#: shell, the web), what the loop asks for on any turn (the todo list,
#: ask_user). Shell's job tools go with shell, whose description names them.
#: ``send_file`` hands over what was made: looked up when the work was done, it
#: changed the start of the request, and the provider read the whole chat again
#: (TD-5588). The ``browser_*`` tools are core too while the loop offers them
#: (:func:`is_browser_tool`), so the model reaches for TST Desk's own browser
#: rather than writing a browser script of its own.
CORE_TOOLS = frozenset(
    {
        "fs_read",
        "fs_list",
        "fs_grep",
        "fs_write",
        "fs_edit",
        "shell",
        "shell_job_output",
        "shell_job_stop",
        "web_search",
        "web_fetch",
        "task_list",
        "ask_user",
        "send_file",
    }
)

#: What the loop's notes tell the model to call (TD-5483).
PLAN_TOOLS = ("exit_plan_mode",)
#: What the list of skills in the system prompt tells it to call.
SKILL_TOOLS = ("load_skill",)
#: What the result of a command that went on in the background names.
JOB_TOOLS = ("shell_job_output", "shell_job_stop")
DELEGATE_TOOLS = ("delegate", "delegate_output", "delegate_stop")
ULTRACODE_TOOLS = ("workflow", *DELEGATE_TOOLS)
#: Of no use before something asks for them (TD-5595). The catalog never names them: it stands
#: at the start of the request, and a line more there would have the whole chat read again.
NOT_YET = frozenset({*PLAN_TOOLS, *SKILL_TOOLS})


def _name(definition: ToolDefinition) -> str | None:
    return definition.function.name if definition.function is not None else None


def core_tools(context_window: int) -> frozenset[str]:
    """The builtins every request to a model with *context_window* carries."""
    return SMALL_CORE_TOOLS if context_window <= SMALL_WINDOW else CORE_TOOLS


def catalog_text(tools: Sequence[Tool], budget: int = CATALOG_BUDGET_CHARS) -> str:
    """The loadable MCP tools by server, names only, within *budget*."""
    by_server: dict[str, list[str]] = {}
    for tool in tools:
        server = server_of(tool)
        by_server.setdefault(server, []).append(tool.name.removeprefix(f"{server}__"))
    lines = ["MCP tools you can load (full name <server>__<tool>):"]
    used = len(lines[0])
    for server in sorted(by_server):
        names = by_server[server]
        line = f"- {server}: {', '.join(names)}"
        if used + len(line) > budget:
            line = f"- {server}: {len(names)} tools, find them by keyword"
        lines.append(line)
        used += len(line) + 1
    return "\n".join(lines)


def _summary(description: str) -> str:
    """The first sentence of *description*, at most :data:`SUMMARY_CHARS`."""
    text = " ".join(description.split())
    end = re.search(r"(?<!e\.g)(?<!i\.e)\.(?=\s|$)", text)
    if end is not None:
        text = text[: end.end()]
    if len(text) <= SUMMARY_CHARS:
        return text
    return text[: SUMMARY_CHARS - 1].rstrip() + "…"


def builtin_catalog_text(definitions: Sequence[ToolDefinition], *, grouped: bool = False) -> str:
    """Deferred builtin tools (TD-5173, TD-5483), one line each.

    *grouped* names them by purpose instead, for a small window (TD-5595).
    """
    said = {d.function.name: d.function.description for d in definitions if d.function is not None}
    lines, alone = by_purpose(list(said)) if grouped else ([], sorted(said))
    head = "Other tools you can load" + (", by what they are for:" if lines else ":")
    return "\n".join([head, *lines, *(f"- {name}: {_summary(said[name])}" for name in alone)])


def deferred_builtins(
    definitions: Sequence[ToolDefinition],
    patterns: Sequence[str],
    exclude: frozenset[str],
    *,
    core: frozenset[str] | None = None,
    browser_waits: bool = False,
) -> frozenset[str]:
    """Names in *definitions* a tier defers by pattern (TD-5173), and with
    *core* (:func:`core_tools`) every one outside it (TD-5483). The browser
    tools are among those only when *browser_waits*, for a small window.

    ``tool_search`` itself and MCP tools (*exclude*) never match: the first
    is how the rest are found, the second have their own rule.
    """
    if not patterns and core is None:
        return frozenset()
    out = set()
    for definition in definitions:
        name = _name(definition)
        if name is None or name == TOOL_SEARCH_NAME or name in exclude:
            continue
        outside = core is not None and name not in core
        if is_browser_tool(name) and not browser_waits:
            outside = False
        if outside or any(fnmatchcase(name, pattern) for pattern in patterns):
            out.add(name)
    return frozenset(out)


def flow_tools(
    *,
    plan_mode: bool,
    ultracode: bool,
    workers_named: bool,
    skills: bool = False,
    jobs: bool = False,
) -> list[str]:
    """Tools the loop's own notes tell the model to call (TD-5483).

    Plan mode's note asks for ``exit_plan_mode``, Ultracode's for
    ``workflow``, and a message naming a worker as ``@name`` for
    ``delegate``. *skills*: the system prompt lists some, for
    ``load_skill``. *jobs*: a command runs in the background, or did, and
    its result named the job tools. Loaded once asked for, they stay for
    the session.
    """
    wanted: list[str] = []
    if skills:
        wanted.extend(SKILL_TOOLS)
    if jobs:
        wanted.extend(JOB_TOOLS)
    if plan_mode:
        wanted.extend(PLAN_TOOLS)
    if ultracode:
        wanted.extend(ULTRACODE_TOOLS)
    if workers_named:
        wanted.extend(DELEGATE_TOOLS)
    return list(dict.fromkeys(wanted))


def called_tools(messages: Iterable[ChatMessage], names: frozenset[str]) -> list[str]:
    """Names in *names* the assistant called in *messages*, first call first."""
    seen: list[str] = []
    for message in messages:
        for call in message.tool_calls or ():
            name = call.function.name if call.function is not None else None
            if name in names and name not in seen:
                seen.append(name)
    return seen


def _browser_at_end(session: object, offered: set[str | None], browser: list[str]) -> None:
    """Keep the *browser* tools after the tools sent from the start (TD-5483).

    They are loaded, so they follow the core set in load order. Ones the
    call no longer offers (the browser went away) are forgotten, so the
    browser coming back puts them at the end again, never in the middle.
    """
    loaded = getattr(session, "loaded_mcp_tools", None)
    if not isinstance(loaded, list):
        return
    loaded[:] = [n for n in loaded if not is_browser_tool(n) or n in offered]
    load_tools(session, browser)


def _set_deferred_builtins(session: object, names: list[str]) -> None:
    """Tell ``tool_search`` which builtins it may load this step (TD-5173)."""
    if hasattr(session, "deferred_builtin_tools"):
        session.deferred_builtin_tools[:] = names


class McpToolDeferral:
    """Decides, per model call, which tool definitions the request carries."""

    def __init__(
        self, registry: ToolRegistry, config: McpToolSearchConfig, *, core_set: bool = False
    ) -> None:
        self._config = config
        # TD-5483: builtins outside CORE_TOOLS wait behind tool_search.
        self._core_set = core_set
        mcp_tools = [t for t in registry.list_tools() if is_mcp_tool(t)]
        self._mcp_names = frozenset(t.name for t in mcp_tools)
        self._catalog = catalog_text(mcp_tools) if mcp_tools else ""
        # (tier, context_window) -> defer. Latched: see the module docstring.
        self._decided: dict[tuple[str, int], bool] = {}

    @property
    def mcp_names(self) -> frozenset[str]:
        return self._mcp_names

    def offer(
        self,
        definitions: list[ToolDefinition] | None,
        *,
        session: object,
        tier: str,
        tier_cfg: TierConfig,
        counter: TokenCounter,
        messages: Sequence[ChatMessage],
        wanted: Sequence[str] = (),
    ) -> list[ToolDefinition] | None:
        """*definitions* as this call should send them.

        *wanted* names tools a loop flow needs now (:func:`flow_tools`); one
        that is deferred is loaded.
        """
        if definitions is None:
            return None
        small = self._core_set and tier_cfg.context_window <= SMALL_WINDOW
        if self._core_set:
            due = {*wanted, *getattr(session, "loaded_mcp_tools", ())}
            due.update(called_tools(messages, NOT_YET))
            definitions = [d for d in definitions if (n := _name(d)) not in NOT_YET or n in due]
        names = {_name(d) for d in definitions}
        builtin = deferred_builtins(
            definitions,
            tier_cfg.deferred_tools,
            self._mcp_names,
            core=core_tools(tier_cfg.context_window) if self._core_set else None,
            browser_waits=small,
        )
        named = builtin - NOT_YET if self._core_set else builtin
        defer_mcp = TOOL_SEARCH_NAME in names and self._defers(tier, tier_cfg, counter, definitions)
        if TOOL_SEARCH_NAME not in names or not (defer_mcp or named):
            _set_deferred_builtins(session, [])
            return [d for d in definitions if _name(d) != TOOL_SEARCH_NAME]
        _set_deferred_builtins(session, sorted(builtin))
        deferred = (self._mcp_names if defer_mcp else frozenset()) | builtin
        browser: list[str] = []
        if self._core_set:
            browser = sorted(
                n for n in names if n is not None and is_browser_tool(n) and n not in builtin
            )
            _browser_at_end(session, names, browser)
        # A tool the conversation already called is in use: keep it
        # offered, also after a restart rebuilt the session from disk.
        load_tools(session, called_tools(messages, deferred))
        load_tools(session, [n for n in wanted if n in builtin])
        loaded = getattr(session, "loaded_mcp_tools", [])
        offered: list[ToolDefinition] = []
        by_name: dict[str, ToolDefinition] = {}
        parts = [self._catalog] if defer_mcp and self._catalog else []
        if named:
            waiting = [d for d in definitions if _name(d) in named]
            parts.append(builtin_catalog_text(waiting, grouped=small))
        for definition in definitions:
            name = _name(definition)
            if name in deferred or name in browser:
                by_name[name] = definition
                continue
            if name == TOOL_SEARCH_NAME:
                definition = self._with_catalog(definition, "\n".join(parts))
            offered.append(definition)
        offered.extend(by_name[n] for n in loaded if n in by_name)
        return offered

    def _with_catalog(self, definition: ToolDefinition, catalog: str) -> ToolDefinition:
        function = definition.function
        if function is None:
            return definition
        return ToolDefinition(
            type=definition.type,
            function=FunctionDefinition(
                name=function.name,
                description=f"{function.description}\n\n{catalog}",
                parameters=function.parameters,
            ),
        )

    def _defers(
        self,
        tier: str,
        tier_cfg: TierConfig,
        counter: TokenCounter,
        definitions: Sequence[ToolDefinition],
    ) -> bool:
        if not self._mcp_names or self._config.mode == "off":
            return False
        key = (tier, tier_cfg.context_window)
        decided = self._decided.get(key)
        if decided is not None:
            return decided
        mcp_defs = [d for d in definitions if _name(d) in self._mcp_names]
        tokens, _ = estimate_tokens([], counter, mcp_defs)
        limit = tier_cfg.context_window * self._config.threshold_percent / 100
        decided = self._config.mode == "always" or tokens > limit
        self._decided[key] = decided
        log.info(
            "mcp tool search decided",
            extra={
                "extra_fields": {
                    "tier": tier,
                    "deferred": decided,
                    "mcp_tools": len(self._mcp_names),
                    "mcp_tool_tokens": tokens,
                    "context_window": tier_cfg.context_window,
                    "threshold_percent": self._config.threshold_percent,
                    "mode": self._config.mode,
                }
            },
        )
        return decided
