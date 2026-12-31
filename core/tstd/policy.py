"""Approval policy model (TD-801) — per-workspace rules in ``.tst/config.yaml``.

A policy maps ``(tool, argument pattern) → auto | ask | never``.  Rules are
globs over the tool name and a normalized *argument summary*.  Deny comes
first (TD-5101): any matching ``never`` rule refuses, then any matching
``ask`` rule asks, and only then can ``auto`` apply; specificity picks the
reported rule within one effect.  A shell command is judged segment by
segment (:mod:`tstd.policy_shell`), and ``auto`` needs a rule for every
segment.  When no rule applies, the effect derives from the decision class
(spec §12.2): A → ``auto``, B → ``ask``, C → the configured
``class_c_default`` (``ask`` unless the workspace says ``never``).

The boundary always wins (prime directive §2 territory): dispatch refuses
boundary-crossing calls *before* policy is ever consulted (TD-602 ordering),
and this resolver adds a second layer — a class-C call never resolves to
``auto``, even when a rule says so.  Policy can tighten the wall, never
widen it.
"""

from __future__ import annotations

import copy
import fnmatch
import json
import os
import tempfile
import threading
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .autonomy.classifier import DecisionClass
from .clip_text import one_line
from .config import ConfigError
from .data_version import tolerated
from .logging import get_logger
from .plain_checks import CHECK_PROGRAMS, CHECK_TOOLS, INTERPRETERS
from .policy_shell import split_command
from .policy_shell_parts import LinePart, cut_line
from .protocol import PolicyRuleSummary, RunPermissions
from .store_recovery import keep_damaged

if TYPE_CHECKING:
    # Type hints only.  A runtime import would cycle: tools/__init__ →
    # dispatch → policy (TD-802 wires the policy gate into dispatch).
    from .held_asks import CallKey
    from .tools.registry import Tool

log = get_logger("tstd.policy")

# ── Models ──────────────────────────────────────────────────────────────

# Same vocabulary as tools.registry.SideEffectClass, defined here so policy
# stays importable from dispatch without a cycle (TD-802).
PolicyEffect = Literal["auto", "ask", "never"]


class PolicyRule(BaseModel):
    """One ``(tool, argument pattern) → effect`` rule.

    Attributes:
        tool: Tool name or glob (``fs_*``) the rule applies to.
        args: Glob over the argument summary (see :func:`summarize_arguments`).
            ``"**"`` (the default) matches any call of the tool.
        effect: What the policy allows without asking.

    Unknown keys are refused (TD-5506): with ``match:`` for ``args:`` the rule
    kept the default ``args`` and covered every call of the tool.
    """

    model_config = ConfigDict(extra="forbid")

    tool: str
    args: str = "**"
    effect: PolicyEffect


class PolicyConfig(BaseModel):
    """The ``policy:`` section of ``.tst/config.yaml``.

    Unknown keys are refused, as in ``boundary``: ``rule:`` for ``rules:``
    dropped a ``never`` rule without a word (TD-5506).
    """

    model_config = ConfigDict(extra="forbid")

    rules: list[PolicyRule] = Field(default_factory=list)
    class_c_default: Literal["ask", "never"] = Field(
        default="ask",
        description="Effect for class-C calls with no matching rule: ask (default) or never",
    )
    approval_timeout_seconds: float | None = Field(
        default=None,
        ge=0,
        description="How long an approval request waits before being treated "
        "as a denial.  None (the default) waits indefinitely (TD-802).",
    )


class RunPolicyRule(PolicyRule):
    """A rule from ``tst run --allow`` or ``--deny`` (TD-5118).

    It lives only in the policy one turn is judged by (:func:`with_run_rules`)
    and is never saved. A refusal or approval reason names it as this run's.
    """


def with_run_rules(config: PolicyConfig, run: RunPermissions | None) -> PolicyConfig:
    """*config* with one turn's ``tst run`` rules beside its own (TD-5118).

    Deny rules are ``never`` and allow rules ``auto``. Resolution is deny
    first whatever the order, so an allow never beats the workspace's own
    ``ask`` or ``never``, and :func:`resolve_explained` still keeps a Class C
    call from running without asking. *config* itself is not changed.
    """
    if run is None or not (run.allow or run.deny):
        return config
    extra: list[PolicyRule] = [
        *(RunPolicyRule(tool=r.tool, args=r.args, effect="never") for r in run.deny),
        *(RunPolicyRule(tool=r.tool, args=r.args, effect="auto") for r in run.allow),
    ]
    return config.model_copy(update={"rules": [*config.rules, *extra]})


class WorkerPolicyRule(PolicyRule):
    """A rule from a named worker's definition (TD-5133).

    Only ``ask`` or ``never``: the definition loader refuses ``auto``, and
    resolution is deny first, so one can only tighten what the workspace
    policy allows. It lives only in that worker's child dispatcher.
    """

    worker: str = ""


def with_worker_rules(config: PolicyConfig, rules: Sequence[PolicyRule]) -> PolicyConfig:
    """*config* with a named worker's rules beside its own (TD-5133).

    A rule that would loosen (``auto``) is dropped here too, so a caller
    that skipped the loader still cannot widen the policy. *config* itself
    is not changed.
    """
    tighter = [r for r in rules if r.effect != "auto"]
    if not tighter:
        return config
    return config.model_copy(update={"rules": [*config.rules, *tighter]})


@dataclass(frozen=True)
class PolicyDecision:
    """The outcome of resolving a call against policy, with provenance.

    ``rule`` is the rule that decided the effect, or ``None`` when the
    decision-class default applied.  ``reason`` is the human-readable
    explanation carried by ``approval_request`` (TD-802).
    """

    effect: PolicyEffect
    reason: str
    rule: PolicyRule | None


@dataclass(frozen=True)
class ApprovalOutcome:
    """The result of an approval round-trip (TD-802).

    ``message`` is the structured denial text returned to the model on a
    non-approval (user denial or timeout); empty when approved.
    ``unattended`` marks the refusal a ``tst run --on-ask
    deny-and-continue`` turn gives instead of asking (TD-5118): no person
    answered, so it binds that turn only and is never remembered as theirs.
    ``held``: refused for now, and asked at the end of the turn (TD-5593).
    ``listed``: which answer of such a list allowed it. ``changed``: one did, but for
    what the file was then.
    """

    approved: bool
    message: str = ""
    unattended: bool = False
    held: bool = False
    listed: CallKey | None = None
    changed: bool = False


# ── Argument summaries ──────────────────────────────────────────────────


def summarize_arguments(
    tool: Tool, arguments: dict[str, Any], workspace: Path | None = None
) -> str:
    """Reduce a tool call to the string policy patterns match against.

    Metadata-driven, mirroring ``build_decision_request`` (TD-702) — never
    a guess over raw text:

    - a tool with ``path_fields`` → the first path, workspace-relative
      POSIX when a workspace is known (``src/app.py``), else as given; for
      a list of paths, its first element (TD-5143). :func:`summarize_each`
      gives every element, and that is what rules are checked against
    - a tool with ``host_fields`` → the host
    - any tool with a string ``command`` argument → the command line
      (the shell tool's v0.1 convention, so ``npm test*`` rules read
      naturally).  Rules are checked against each of its segments, not
      this whole line, except that ``ask`` and ``never`` see it too (TD-5101)
    - anything else → canonical JSON (sorted keys, compact)
    """
    for field in tool.path_fields:
        raw = arguments.get(field)
        if isinstance(raw, list) and raw and all(isinstance(v, str) for v in raw):
            raw = raw[0]
        if isinstance(raw, str):
            if workspace is not None:
                try:  # not Path.resolve(), which raises on a link to itself
                    real = Path(os.path.realpath(raw))
                    return real.relative_to(os.path.realpath(workspace)).as_posix()
                except (OSError, ValueError):
                    pass  # outside the workspace — match against the absolute path
            return Path(raw).as_posix()
    for field in tool.host_fields:
        raw = arguments.get(field)
        if isinstance(raw, str):
            return raw
    command = arguments.get("command")
    if isinstance(command, str):
        return command
    return json.dumps(arguments, sort_keys=True, separators=(",", ":"))


def summarize_each(
    tool: Tool, arguments: dict[str, Any], workspace: Path | None = None
) -> list[str]:
    """One summary per path when the first present path field holds a list (TD-5143).

    Policy checks its rules against every one, so a ``never`` rule on any
    element refuses the call. Anything else is one summary, as before.
    """
    for field in tool.path_fields:
        raw = arguments.get(field)
        if isinstance(raw, list) and raw and all(isinstance(v, str) for v in raw):
            return [summarize_arguments(tool, {**arguments, field: v}, workspace) for v in raw]
        if isinstance(raw, str):
            break
    return [summarize_arguments(tool, arguments, workspace)]


# ── Read guards (TD-5103) ───────────────────────────────────────────────

#: The built-in reads that run without asking inside the workspace (TD-5141).
READ_TOOLS = ("fs_read", "fs_list", "fs_grep")


def read_guards(config: PolicyConfig) -> tuple[str, ...]:
    """The ``args`` of every ``ask`` or ``never`` rule over a built-in read.

    The read-only shell list (TD-5103) reads the same files, so these
    rules guard it too: a listed command that names a file one matches,
    or that can print a file it does not name, asks as any shell call
    does. ``auto`` rules and rules for other tools are not guards.
    """
    return tuple(
        dict.fromkeys(
            rule.args
            for rule in config.rules
            if rule.effect != "auto"
            and any(fnmatch.fnmatchcase(name, rule.tool) for name in READ_TOOLS)
        )
    )


# ── Resolution ──────────────────────────────────────────────────────────


def _specificity(rule: PolicyRule) -> tuple[int, int, int]:
    """Sort key: exact tool beats glob, fewer wildcards beats more, longer
    literal pattern beats shorter.  Higher is more specific."""
    tool_exact = 0 if any(c in rule.tool for c in "*?[") else 1
    arg_wildcards = sum(rule.args.count(c) for c in "*?[")
    return (tool_exact, -arg_wildcards, len(rule.args))


def _args_match(rule: PolicyRule, summary: str) -> bool:
    """Whether *rule*'s args glob matches the call's argument summary.

    ``ask`` and ``never`` rules also match ignoring case (TD-5141): on
    macOS and Windows ``.ENV`` opens ``.env``, and with built-in reads
    auto-running, a rule that guards a file must not miss it. ``auto``
    stays exact, so case never widens what runs without asking.
    """
    if fnmatch.fnmatchcase(summary, rule.args):
        return True
    return rule.effect != "auto" and fnmatch.fnmatchcase(summary.casefold(), rule.args.casefold())


def _class_default(decision_class: DecisionClass, config: PolicyConfig) -> PolicyEffect:
    if decision_class is DecisionClass.A:
        return "auto"
    if decision_class is DecisionClass.B:
        return "ask"
    return config.class_c_default


def resolve(
    config: PolicyConfig,
    tool: Tool,
    arguments: dict[str, Any],
    decision_class: DecisionClass,
    workspace: Path | None = None,
    skip_all: bool = False,
    autonomy: bool = False,
) -> PolicyEffect:
    """Resolve the policy effect for a classified tool call.

    ``never`` beats ``ask`` beats ``auto``, whatever their specificity, and
    ``auto`` needs a rule for every path or shell segment (TD-5101).  No
    rule → the decision-class default.  A class-C call never resolves to
    ``auto`` — policy cannot grant what the boundary forbids.  Thin wrapper
    over :func:`resolve_explained` (TD-802).
    """
    return resolve_explained(
        config,
        tool,
        arguments,
        decision_class,
        workspace,
        skip_all=skip_all,
        autonomy=autonomy,
    ).effect


@dataclass(frozen=True)
class _Targets:
    """What a call's rules are checked against (TD-5101).

    ``allow`` holds one text per unit (a path, or a shell segment); an
    ``auto`` rule applies only when every unit matches one.  None means no
    ``auto`` rule may apply: the command could not be split with confidence.
    ``deny`` holds every text ``ask`` and ``never`` rules are checked against.
    """

    allow: tuple[str, ...] | None
    deny: tuple[str, ...]


def _command_line(tool: Tool, arguments: dict[str, Any]) -> str | None:
    """The command line when it is what :func:`summarize_arguments` returns."""
    for name in (*tool.path_fields, *tool.host_fields):
        raw = arguments.get(name)
        if isinstance(raw, str) or (
            name in tool.path_fields
            and isinstance(raw, list)
            and raw
            and all(isinstance(v, str) for v in raw)
        ):
            return None
    command = arguments.get("command")
    return command if isinstance(command, str) else None


def _targets(tool: Tool, arguments: dict[str, Any], workspace: Path | None) -> _Targets:
    command = _command_line(tool, arguments)
    if command is None:
        each = tuple(summarize_each(tool, arguments, workspace))
        return _Targets(each, each)
    split = split_command(command)
    allow = (split.allow_texts or (command,)) if split.complete else None
    return _Targets(allow, tuple(dict.fromkeys((command, *split.ruled_texts))))


def _named(rule: PolicyRule) -> str:
    named = f"`{rule.tool}: {rule.args}`"
    if isinstance(rule, RunPolicyRule):
        return f"{named} (this run)"
    if isinstance(rule, WorkerPolicyRule):
        return f"{named} (worker {rule.worker})"
    return named


def _on(text: str) -> str:
    return one_line(text, 80)


def _decide(
    config: PolicyConfig, tool: Tool, targets: _Targets, decision_class: DecisionClass
) -> PolicyDecision:
    """Deny first: never, then ask, then auto for every unit, then the class default.

    Within one effect the most specific rule is the one reported; on a tie,
    the first declared.  The text a never or ask rule matched is named when
    it is not the whole call.
    """
    rules = [rule for rule in config.rules if fnmatch.fnmatchcase(tool.name, rule.tool)]
    for effect in ("never", "ask"):
        hits = [
            (rule, text)
            for rule in rules
            if rule.effect == effect
            for text in targets.deny
            if _args_match(rule, text)
        ]
        if hits:
            # max() keeps the first of equals, and hits run in declaration order.
            rule = max((r for r, _ in hits), key=_specificity)
            text = next(t for r, t in hits if r is rule)
            where = "" if text == targets.deny[0] else f" (on `{_on(text)}`)"
            return PolicyDecision(
                rule.effect, f"policy rule {_named(rule)} → {effect}{where}", rule
            )
    if targets.allow is not None:
        covering: list[PolicyRule] = []
        for unit in targets.allow:
            autos = [r for r in rules if r.effect == "auto" and _args_match(r, unit)]
            if not autos:
                break
            covering.append(max(autos, key=_specificity))
        else:
            named = list(dict.fromkeys(_named(r) for r in covering))
            label = "policy rule" if len(named) == 1 else "policy rules"
            return PolicyDecision("auto", f"{label} {', '.join(named)} → auto", covering[0])
    effect = _class_default(decision_class, config)
    reason = {
        DecisionClass.A: "decision class A runs automatically",
        DecisionClass.B: "decision class B requires approval",
        DecisionClass.C: (
            "decision class C requires approval"
            if config.class_c_default == "ask"
            else "decision class C is forbidden by policy"
        ),
    }[decision_class]
    return PolicyDecision(effect, reason, None)


#: What a decision says when nobody was asked, by which choice of the person
#: that was: for every chat (TD-804), or for this one (TD-5586).
SKIP_ALL_REASON = "skip-all approvals is on"
FREE_REASON = "this chat works freely"
#: And of a shell line that would run without a question in calls of their own (TD-5593).
EACH_PART_RUNS = "each part of the line runs without asking"


def resolve_explained(
    config: PolicyConfig,
    tool: Tool,
    arguments: dict[str, Any],
    decision_class: DecisionClass,
    workspace: Path | None = None,
    skip_all: bool = False,
    autonomy: bool = False,
    skip_reason: str = SKIP_ALL_REASON,
) -> PolicyDecision:
    """Like :func:`resolve`, but carries the deciding rule and a
    human-readable reason for the approval gate (TD-802).

    ``skip_all`` (TD-804 / TD-806) promotes any ``ask`` to ``auto``,
    including ``shell`` and Class C. It cannot override a ``never``
    rule. The filesystem boundary still refuses steering-file writes
    through the fs tools; a Class C shell redirect will run. Turning
    it on is skip-everything: the user accepted that. ``skip_reason`` is
    what the decision says then; one chat may be set to it too (TD-5586).
    """
    # Every path of a list (TD-5143) and every segment of a shell command
    # (TD-5101) is checked: one never refuses, and auto must cover them all.
    decision = _decide(config, tool, _targets(tool, arguments, workspace), decision_class)

    if decision_class is DecisionClass.C and decision.effect == "auto" and not skip_all:
        # The wall stands unless skip-all is on (TD-806). A never rule
        # still refuses either way.
        return PolicyDecision(
            config.class_c_default,
            f"{decision.reason}, but decision class C may not run automatically",
            decision.rule,
        )
    # TD-806: skip-all takes every ask, including Class C and shell.
    # never stays never. The fs-tool boundary still refuses before
    # this function is consulted.
    if skip_all and decision.effect == "ask":
        decision = PolicyDecision(
            "auto",
            skip_reason,
            decision.rule,
        )
    # TD-4101: autonomy never prompts A/B and never auto-runs C.
    # Applied after skip-all so a Class C skip-all grant is still refused.
    if autonomy and decision_class is DecisionClass.C and decision.effect != "never":
        return PolicyDecision(
            "never",
            "it can do lasting harm, and only the user can allow that",
            decision.rule,
        )
    if autonomy and decision.effect == "ask":
        return PolicyDecision(
            "auto",
            "autonomy: Class A/B never prompts",
            decision.rule,
        )
    return decision


def format_summary(tool: Tool, arguments: dict[str, Any], workspace: Path | None = None) -> str:
    """Human-readable one-liner for an approval card (TD-802).

    "Write src/app.py" / "Read src/app.py" / "Run `npm test`" /
    "Reach api.example.com" / "Call tool({json})". A list of paths names
    the first and counts the rest: "Read app.apk (+1 more)" (TD-5143).
    """
    summary = summarize_arguments(tool, arguments, workspace)
    if tool.path_fields:
        verb = "Write" if tool.mutates else "Read"
        rest = len(summarize_each(tool, arguments, workspace)) - 1
        more = f" (+{rest} more)" if rest > 0 else ""
        return f"{verb} {summary}{more}"
    if isinstance(arguments.get("command"), str):
        return f"Run `{summary}`"
    if tool.host_fields:
        return f"Reach {summary}"
    return f"Call {tool.name}({summary})"


# ── Persistence (.tst/config.yaml) ──────────────────────────────────────


def _config_path(workspace: str | Path) -> Path:
    return Path(workspace) / ".tst" / "config.yaml"


def load_policy(workspace: str | Path) -> PolicyConfig:
    """Load the ``policy:`` section of ``.tst/config.yaml``.

    Returns the default (empty rules, C → ask) when the file or section is
    absent.  Other sections (``boundary:``, ``caps:``) are not this
    loader's concern.

    Raises:
        ConfigError: If the file is invalid YAML, not a mapping, or the
            policy section fails validation.  The message names the
            offending key.
    """
    path = _config_path(workspace)
    if not path.exists():
        return PolicyConfig()

    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise ConfigError(f"Failed to read {path}: {e}") from e

    try:
        data: Any = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise ConfigError(f"Invalid YAML in {path}: {e}") from e

    # An empty or comment-only file (e.g. the scaffolded template, TD-1103)
    # means "no rules", not an error.
    if data is not None and not isinstance(data, dict):
        raise ConfigError(f"{path} must contain a YAML mapping at the top level")
    return policy_from_mapping(path, data)


class UnknownPolicyKey(ConfigError):
    """The ``policy:`` section has a key TST Desk does not read (TD-5506).

    Attributes:
        kept: What still holds: the section's ``ask`` and ``never`` rules.
            One misspelled rule must not lift the limits beside it.
    """

    def __init__(self, message: str, kept: PolicyConfig) -> None:
        super().__init__(message)
        self.kept = kept


def policy_from_mapping(path: Path, data: dict[str, Any] | None) -> PolicyConfig:
    """The ``policy:`` section of an already-parsed config; ``None`` is the defaults.

    Shared by :func:`load_policy` and the trust gate (TD-5113).

    Raises:
        ConfigError: Naming the offending key. :class:`UnknownPolicyKey` when
            that is all that is wrong, with the rules that still hold.
    """
    if data is None:
        return PolicyConfig()
    section: Any = data.get("policy", {})
    try:
        return PolicyConfig.model_validate(section)
    except ValidationError as e:
        unknown: list[tuple[int | str, ...]] = []
        refused: str | None = None
        for error in e.errors():
            loc = ".".join(str(p) for p in error["loc"])
            message = f"Invalid policy config in {path}: policy.{loc}: {error['msg']}"
            if error["type"] != "extra_forbidden":
                raise ConfigError(message) from e
            if refused is None and not tolerated(f"policy.{loc}"):
                refused = message
            unknown.append(error["loc"])
        closed = _closed(section, unknown)
        if refused is not None:
            raise UnknownPolicyKey(refused, closed) from e
        return closed


def _closed(section: Any, unknown: list[tuple[int | str, ...]]) -> PolicyConfig:
    """The section without the *unknown* keys, and nothing unasked.

    TD-5399's rule for a safety section, used for a newer version's keys and
    for misspelled ones: what this build cannot read may be what narrowed an
    ``auto`` rule, so those go. The ``ask`` and ``never`` rules stay.
    """
    known = copy.deepcopy(section)
    for *parents, key in unknown:
        part = known
        for parent in parents:
            part = part[parent]
        del part[key]
    config = PolicyConfig.model_validate(known)
    config.rules = [rule for rule in config.rules if rule.effect != "auto"]
    return config


def save_policy(workspace: str | Path, config: PolicyConfig) -> None:
    """Write the ``policy:`` section of ``.tst/config.yaml``.

    Section-preserving: ``boundary:``, ``caps:``, and any other keys are
    carried through untouched.  Atomic write (temp file + replace), the
    pattern TD-604 established for workspace files.
    """
    path = _config_path(workspace)
    existing: dict[str, Any] = {}
    if path.exists():
        try:
            loaded: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (UnicodeDecodeError, yaml.YAMLError) as e:
            raise ConfigError(f"Invalid YAML in {path}: {e}") from e
        if loaded is None:
            loaded = {}  # empty or comment-only file — start sections fresh
        if not isinstance(loaded, dict):
            raise ConfigError(f"{path} must contain a YAML mapping at the top level")
        existing = loaded

    existing["policy"] = config.model_dump(mode="json")

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".config.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            yaml.safe_dump(existing, f, sort_keys=False)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


# ── External-import approvals (TD-505) ─────────────────────────────────


def load_approved_imports(workspace: str | Path) -> frozenset[Path]:
    """Load the ``approved_external_imports`` allowlist from ``.tst/config.yaml``.

    Returns the absolute paths of external imports the user has approved
    for *workspace*.  Empty when the file or key is absent.  Entries are
    strings; each is expanded (``~``) and resolved so it compares cleanly
    against the assembler's resolved import paths.

    Raises:
        ConfigError: If the file is invalid YAML, not a mapping, or the
            key is not a list of non-empty strings.
    """
    path = _config_path(workspace)
    if not path.exists():
        return frozenset()
    try:
        data: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError) as e:
        raise ConfigError(f"Invalid YAML in {path}: {e}") from e
    # An empty or comment-only file (the TD-1103 scaffold) means no approvals.
    if data is not None and not isinstance(data, dict):
        raise ConfigError(f"{path} must contain a YAML mapping at the top level")
    return approved_imports_from_mapping(path, data)


def approved_imports_from_mapping(path: Path, data: dict[str, Any] | None) -> frozenset[Path]:
    """``approved_external_imports`` of an already-parsed config (TD-5113).

    Raises:
        ConfigError: If the key is not a list of non-empty strings.
    """
    if data is None:
        return frozenset()
    raw: Any = data.get("approved_external_imports", [])
    if not isinstance(raw, list):
        raise ConfigError(f"Invalid approved_external_imports in {path}: expected a list")

    result: set[Path] = set()
    for entry in raw:
        if not isinstance(entry, str) or not entry.strip():
            raise ConfigError(f"Invalid approved_external_imports entry in {path}: {entry!r}")
        result.add(Path(entry).expanduser().resolve())
    return frozenset(result)


def save_approved_imports(workspace: str | Path, paths: Iterable[Path]) -> None:
    """Write the ``approved_external_imports`` allowlist (TD-505).

    Section-preserving like :func:`save_policy`: only this one key is
    touched; ``policy``, ``boundary``, and ``caps`` pass through.  Atomic
    write (temp file + replace).
    """
    path = _config_path(workspace)
    existing: dict[str, Any] = {}
    if path.exists():
        try:
            loaded: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (UnicodeDecodeError, yaml.YAMLError) as e:
            raise ConfigError(f"Invalid YAML in {path}: {e}") from e
        if loaded is None:
            loaded = {}  # empty or comment-only file — start sections fresh
        if not isinstance(loaded, dict):
            raise ConfigError(f"{path} must contain a YAML mapping at the top level")
        existing = loaded

    existing["approved_external_imports"] = sorted(str(p) for p in paths)

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".config.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            yaml.safe_dump(existing, f, sort_keys=False)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


# ── Always-allow (TD-803) ──────────────────────────────────────────────


def propose_always_allow(
    tool: Tool,
    arguments: dict[str, Any],
    decision_class: DecisionClass,
    workspace: Path | None = None,
) -> PolicyRule | None:
    """Generate the narrowest "always allow" rule for a classified call.

    The rule is scoped to the exact argument summary — never a blanket
    ``args="**"`` grant for the whole tool.  A class-C call returns ``None``:
    the boundary can never be always-allowed, regardless of how the rule is
    phrased (criterion 4).

    A shell command is matched segment by segment (TD-5101), so its rule is
    the one segment's ``auto`` text (``timeout 60 npm test`` → ``npm test``).
    A command of several segments returns ``None``: one rule cannot cover
    them, and a rule per segment would allow ``sh`` on its own after
    ``npm test | sh`` was approved.  Glob characters in the text are
    escaped, so the rule matches the call it was made from and nothing
    wider (``ls *.py`` must not allow ``ls x; …; y.py``, and
    ``src/[id].tsx`` must match itself).
    """
    if decision_class is DecisionClass.C:
        return None
    command = _command_line(tool, arguments)
    if command is None:
        args = summarize_arguments(tool, arguments, workspace)
    else:
        split = split_command(command)
        if not split.complete or len(split.allow_texts) != 1:
            return None
        args = split.allow_texts[0]
    return PolicyRule(tool=tool.name, args=_literal(args), effect="auto")


def propose_allow_tool(
    config: PolicyConfig,
    tool: Tool,
    arguments: dict[str, Any],
    decision_class: DecisionClass,
    workspace: Path | None = None,
) -> PolicyRule | None:
    """The rule "Always allow this tool" would save: *tool* with any input (TD-5586).

    Only for a tool from outside, an MCP server's or a plugin's. Its inputs
    are never twice the same (a title, a text), so the narrow rule of
    :func:`propose_always_allow` answers only the call it was made from. The
    app's own tools keep the narrow rule: ``shell`` with any input is every
    command there is.

    None too for a class-C call, and when the rule would not let this very
    call run, because an ``ask`` or ``never`` rule covers it.
    """
    if tool.provenance is None or decision_class is DecisionClass.C:
        return None
    rule = PolicyRule(tool=_literal(tool.name), args="**", effect="auto")
    if stricter_rule(config, rule) is not None:
        return None
    with_it = add_rule(config.model_copy(update={"rules": list(config.rules)}), rule)
    ran = resolve(with_it, tool, arguments, decision_class, workspace)
    return rule if ran == "auto" else None


def _literal(text: str) -> str:
    """An fnmatch pattern that matches exactly *text*."""
    return "".join(f"[{c}]" if c in "*?[" else c for c in text)


_ESCAPED = {f"[{c}]": c for c in "*?["}


def exact_text(pattern: str) -> str | None:
    """The one text *pattern* matches, or ``None`` when it is a real glob (TD-5149).

    Reads :func:`_literal`'s escapes back, so a rule Always allow saved as
    ``app/[[]id]/page.tsx`` shows as the path it was for, ``app/[id]/page.tsx``.
    Any other ``*``, ``?`` or ``[`` makes it a glob.  ``ask`` and ``never``
    rules also match the text in another case (TD-5141).
    """
    out: list[str] = []
    i = 0
    while i < len(pattern):
        escaped = _ESCAPED.get(pattern[i : i + 3])
        if escaped is not None:
            out.append(escaped)
            i += 3
        elif pattern[i] in "*?[":
            return None
        else:
            out.append(pattern[i])
            i += 1
    return "".join(out)


def rule_summary(rule: PolicyRule) -> PolicyRuleSummary:
    """A rule as clients see it, with its exact text when it has one (TD-5149).

    Only an ``auto`` rule gets one. ``ask`` and ``never`` rules also match
    the text in another case (TD-5141), so "exactly .env" would understate
    what a guard covers; they show as written (TD-5158).
    """
    exact = exact_text(rule.args) if rule.effect == "auto" else None
    return PolicyRuleSummary(tool=rule.tool, args=rule.args, effect=rule.effect, exact=exact)


_STRICTNESS: dict[PolicyEffect, int] = {"auto": 0, "ask": 1, "never": 2}


class StricterRuleError(ValueError):
    """:func:`add_rule` refused to replace a stricter rule (TD-5149).

    ``existing`` is the saved ``ask`` or ``never`` rule with the same
    ``(tool, args)`` as the rule that was being added.
    """

    def __init__(self, existing: PolicyRule) -> None:
        super().__init__(
            f"policy rule {_named(existing)} → {existing.effect} is stricter, "
            "and saving would replace it"
        )
        self.existing = existing


def stricter_rule(config: PolicyConfig, rule: PolicyRule) -> PolicyRule | None:
    """The saved rule with *rule*'s ``(tool, args)`` and a stricter effect (TD-5149).

    ``never`` is stricter than ``ask``, which is stricter than ``auto``.
    The strictest such rule, or ``None`` when adding *rule* loosens nothing.
    """
    same = [r for r in config.rules if (r.tool, r.args) == (rule.tool, rule.args)]
    strictest = max(same, key=lambda r: _STRICTNESS[r.effect], default=None)
    if strictest is None or _STRICTNESS[strictest.effect] <= _STRICTNESS[rule.effect]:
        return None
    return strictest


def add_rule(config: PolicyConfig, rule: PolicyRule) -> PolicyConfig:
    """Add a rule, replacing any existing rule with the same ``(tool, args)``.

    Idempotent so re-affirming "always allow" for the same call doesn't pile
    up duplicate rules (they would shadow each other and make the settings
    list noisy).  It never loosens one (TD-5149): replacing the user's
    ``ask`` or ``never`` rule with an ``auto`` one would drop a guard they
    wrote without telling them.

    Raises:
        StricterRuleError: A rule with the same ``(tool, args)`` has a
            stricter effect.  *config* is left as it was.
    """
    existing = stricter_rule(config, rule)
    if existing is not None:
        raise StricterRuleError(existing)
    config.rules = [r for r in config.rules if (r.tool, r.args) != (rule.tool, rule.args)]
    config.rules.append(rule)
    return config


def adopt_policy(live: PolicyConfig, saved: PolicyConfig) -> None:
    """Make *live* hold every setting of *saved*, in place (TD-5149).

    The dispatcher holds the session's ``PolicyConfig`` object, so a policy
    just written to ``.tst/config.yaml`` is copied into that object rather
    than swapped for a new one the dispatcher would never see.
    """
    for name in PolicyConfig.model_fields:
        setattr(live, name, getattr(saved, name))


def remove_rule(config: PolicyConfig, tool: str, args: str) -> bool:
    """Remove every rule matching ``(tool, args)``; return whether any changed.

    ``(tool, args)`` is the rule identity used for individual revocation in
    settings (TD-803).
    """
    before = len(config.rules)
    config.rules = [r for r in config.rules if (r.tool, r.args) != (tool, args)]
    return len(config.rules) < before


# ── Skip-all (TD-804) ──────────────────────────────────────────────────
#
# Machine-wide, not workspace-wide: a `.tst/config.yaml` bit would be
# committed and surprise the next clone.  Lives next to the daemon's
# other user-data files.


_APPROVALS_LOCK = threading.Lock()
#: ``approvals.yaml`` of a running engine as that last read or wrote it; None for no file.
_APPROVALS_OURS: dict[Path, bytes | None] = {}


def skip_all_path(data_dir: str | Path) -> Path:
    """Path of the user-data file that holds the skip-all bit."""
    return Path(data_dir) / "approvals.yaml"


def load_approvals(data_dir: str | Path) -> dict[str, Any]:
    """Everything ``approvals.yaml`` holds. Absent or unreadable is nothing."""
    path = skip_all_path(data_dir)
    if not path.exists():
        return {}
    try:
        data: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        keep_damaged(path, "setting", exc)
        return {}
    if data is None:
        return {}
    if not isinstance(data, dict):
        keep_damaged(path, "setting")
        return {}
    return data


def load_skip_all(data_dir: str | Path) -> bool:
    """Load skip-all from the user data dir. Absent or unreadable is off."""
    # Only YAML true counts. bool("false") is True, which is the wrong
    # read of a hand-edited file.
    return load_approvals(data_dir).get("skip_all") is True


def save_skip_all(data_dir: str | Path, enabled: bool) -> None:
    """Persist skip-all atomically in the user data dir."""

    def change(held: dict[str, Any]) -> None:
        held["skip_all"] = enabled

    change_approvals(data_dir, change)


def own_approvals(data_dir: str | Path) -> None:
    """From here on the file is this engine's (:func:`put_back_approvals`)."""
    path = skip_all_path(data_dir)
    with _APPROVALS_LOCK:
        _APPROVALS_OURS[path] = _approvals_bytes(path)


def put_back_approvals(data_dir: str | Path) -> bool:
    """Whether something else had changed ``approvals.yaml``, which is put back then.

    The running engine goes by what it has in memory, for this as for its other files. A
    command of one chat that works freely wrote ``skip_all: true`` there, and from the next
    start every chat did (TD-5586).
    """
    with _APPROVALS_LOCK:
        return _put_back(skip_all_path(data_dir))


def _put_back(path: Path) -> bool:
    ours = _APPROVALS_OURS.get(path)
    if path not in _APPROVALS_OURS or _approvals_bytes(path) == ours:
        return False
    log.warning("approvals.yaml was changed by something else and is put back")
    if ours is None:
        path.unlink()
    else:
        _replace_approvals(path, ours)
    return True


def _approvals_bytes(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def change_approvals(data_dir: str | Path, change: Callable[[dict[str, Any]], None]) -> None:
    """Make *change* to what ``approvals.yaml`` holds, keeping the rest (TD-5586)."""
    # The switch and a chat's choice may be saved from two threads at once.
    with _APPROVALS_LOCK:
        _put_back(skip_all_path(data_dir))
        held = load_approvals(data_dir)
        changed = copy.deepcopy(held)
        change(changed)
        if changed != held:
            _write_approvals(skip_all_path(data_dir), changed)


def _write_approvals(path: Path, approvals: dict[str, Any]) -> None:
    text = yaml.safe_dump(approvals, sort_keys=False).encode()
    _replace_approvals(path, text)
    if path in _APPROVALS_OURS:
        _APPROVALS_OURS[path] = text


def _replace_approvals(path: Path, text: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".approvals.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


# ── A shell line, part by part ──────────────────────────────────────────


@dataclass(frozen=True)
class PartJudged:
    """What the gate says of a part of a shell line as a call of its own (TD-5593)."""

    decision_class: DecisionClass
    decision: PolicyDecision
    #: It changes nothing (TD-5103). The entries of the list that say so, when they are why it
    #: is free.
    only_reads: bool = False
    reads: tuple[str, ...] = ()
    #: Inside the sandbox, and free for no other reason than that.
    sandboxed: bool = False
    promised: bool = False


@dataclass(frozen=True)
class LineJudged:
    #: The parts that ask, each as it stands in the line with what follows it behind ``&&``
    #: and ``||``: that waits with it, whatever its own rules say.
    asks: dict[str, PartJudged]
    #: One that would be refused by itself.
    refused: PolicyDecision | None
    #: The parts that run without a question.
    others: tuple[PartJudged, ...]
    #: No part asks, nor does a rule of the person that means the line as a whole: it runs
    #: ``together``, or only ``apart`` where a call for each part would do something else.
    free: Literal["", "together", "apart"]

    @property
    def reads(self) -> tuple[str, ...]:
        """The entries of the list of what only reads that let parts of it run."""
        return tuple(dict.fromkeys(entry for part in self.others for entry in part.reads))


async def judge_line(
    command: str, whole: PartJudged, judge: Callable[[str], Awaitable[PartJudged]]
) -> LineJudged | None:
    """The parts of a shell line that asks. *whole* is what the gate says of the line, and *judge*
    the same gate for one part. None when it can't be cut safely, or asks from its first part on."""
    chains = cut_line(command)
    if sum(map(len, chains)) < 2:
        return None
    asks: dict[str, PartJudged] = {}
    refused: PolicyDecision | None = None
    runs: list[tuple[LinePart, PartJudged]] = []
    for chain in chains:
        for part in chain:
            said = await judge(part.text)
            if said.decision.effect == "auto":
                runs.append((part, said))
                continue
            if part.onward != part.text:
                onward = await judge(part.onward)
                said = onward if onward.decision.effect != "auto" else said
            if said.decision.effect == "never":
                refused = refused or said.decision
            asks.setdefault(part.onward, said)
            break
    if list(asks) == [command.strip()] and refused is None:
        return None
    free: Literal["", "together", "apart"] = ""
    if not asks and whole.decision.rule is None and whole.decision_class is not DecisionClass.C:
        alike = all(s.sandboxed == whole.sandboxed and not s.promised for _, s in runs)
        free = "together" if alike and _nothing_moves(runs) else "apart"
    return LineJudged(asks, refused, tuple(said for _, said in runs), free)


async def judge_rest(
    rest: str, written: PartJudged, judge: Callable[[str], Awaitable[PartJudged]]
) -> LineJudged | None:
    """As :func:`judge_line` for the *rest* of a line behind a ``cd`` that leads nowhere else.
    *written* is what the gate says of the line with it: its rules hold beside those for the
    rest, and it is the line that runs."""
    alone = await judge(rest)
    if alone.decision.effect == "never":
        return LineJudged({}, alone.decision, (), "")
    if written.decision.rule is not None or written.decision_class is DecisionClass.C:
        return await judge_line(rest, written, judge)
    if (
        alone.decision.effect == "auto"
        and alone.sandboxed == written.sandboxed
        and not alone.promised
    ):
        return LineJudged({}, None, (alone,), "together")
    return await judge_line(rest, replace(alone, sandboxed=written.sandboxed), judge)


#: They change where no path leads.
_MOVES_NOTHING = frozenset(
    {"chmod", "date", "echo", "false", "mkdir", "printf", "sleep", "touch", "true"}
)
#: What they are told to do may read any file by itself, as an interpreter's script may.
_TAKES_CODE = CHECK_PROGRAMS | CHECK_TOOLS | {"awk", "sed"}


def _nothing_moves(parts: Sequence[tuple[LinePart, PartJudged]]) -> bool:
    """Whether what the list lets read is still what it looked at when its turn comes.

    ``ln -s /etc x; cat x/passwd``: in a call of its own the second would be looked at after the
    first. Code that may run anyway could do that reading itself. git reads for the list with its
    own programs switched off, for the whole call or not at all."""
    moved = False
    for part, said in parts:
        if not said.reads:
            moved = moved or not (said.only_reads or all(map(_harmless, part.programs)))
        elif moved or any(entry.startswith("git ") for entry in said.reads):
            return False
    return True


def _harmless(program: str) -> bool:
    return program in _MOVES_NOTHING | _TAKES_CODE or bool(INTERPRETERS.match(program))
