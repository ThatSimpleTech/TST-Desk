"""Decision classifier — static rule table (TD-701).

The classifier models the A/B/C decision classes from spec §12.2 and
classifies unambiguous proposed actions *without* a model call, using a
data-driven rule table.

Autonomy is a contract, not a switch (§12.1): inside a declared boundary
the agent has blanket authority, and it stops when it would step outside
the wall.  That wall is what the rule table encodes.  The rules here are
the *obvious* cases — the ones that must never reach the model:

- any path outside the workspace → C, always
- a network call to a host outside the allowlist → C
- a GitHub or browser call of an unattended run whose charter keeps the
  network off → refused, and the run goes on (TD-5579)
- a write to a steering file (``AGENTS.md`` / ``CLAUDE.md`` /
  ``.tst/rules/**``, slash-command trees ``.tst/commands/**`` /
  ``.claude/commands/**`` — TD-4501, any ``SKILL.md`` — TD-4502, named
  worker definitions ``.tst/agents/**`` / ``.tstdesk/agents/**`` —
  TD-5133, and the
  signed charter at ``.tst/autonomy/CHARTER.md`` — TD-4001) → C, even
  inside the workspace
- a write to a path that runs code later (any ``.git``, ``.vscode``,
  ``.idea`` or ``.husky`` segment; git's global folder ``.config/git``;
  ``.envrc``, ``.gitconfig``, shell startup files and git hook-manager
  configs by basename) → C, through the fs tools and the shell
  write-target table, read as ``cmd.exe`` reads it too on Windows
  (TD-5108, TD-5157)
- a write under ``.tst/memory/`` → A (spec §5; not steering)
- a spent/spend/time/iteration cap that is already exceeded → C
- an in-workspace edit inside ``writable_paths`` → A
- a built-in read (``fs_read`` / ``fs_list`` / ``fs_grep``) inside the
  workspace → A, with no worker call (TD-5141); a user policy rule
  (``ask`` / ``never``) still decides whether it runs
- a shell command made only of the static read-only list → A (TD-5103);
  every other shell command → B (TD-4805)
- an MCP tool with no declared path or host metadata → B, never A
  (TD-4402; even if ``side_effect_class`` was reset to ``auto``)
- the builtin ``task_list``, which touches no file or host → A (TD-5122)
- while plan mode is on, every call that could change something → C and
  refused outright, ahead of every other rule (TD-5123): the policy gate,
  skip-all and an ``auto`` rule never see it
- the builtin ``exit_plan_mode``, whose plan review is the one prompt → A
  (TD-5123)
- the builtin ``tool_search``, which only reads the registry → A (TD-5127)
- the builtin ``session_search``, which only reads the local session
  index → A (TD-5129)
- the builtin ``shell_job_output``, ``wait_for`` and ``shell_job_stop``, which read,
  wait for and end only the session's own background jobs → A (TD-5137, TD-5602);
  starting a job is a ``shell`` call and is judged like one

Anything the table cannot decide is left unclassified so the worker-tier
classifier (TD-703) can handle it, defaulting to **B** — fail toward
asking, never toward acting.
"""

from __future__ import annotations

import contextlib
import fnmatch
import os
import re
import shlex
import tempfile
from collections.abc import Callable, Iterable, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from enum import StrEnum
from itertools import pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..connectors.github_classify import GITHUB_READ_TOOLS
from ..policy_shell import host_dialects
from ..shell_read_only import match as read_only_match
from ..shell_read_only import probe_repo_config
from .charter import CHARTER_RELATIVE_PARTS
from .cmd_targets import cmd_write_targets
from .container_paths import host_path
from .destructive import Danger, at_home, read_danger, unplaceable

if TYPE_CHECKING:
    from ..browser.served import ServedPage

# ── Decision classes (spec §12.2) ─────────────────────────────────────


class DecisionClass(StrEnum):
    """The three decision classes an action is placed in before it runs.

    - **A — Taste:** reversible, inside the workspace, no contract with
      anything external.  Decide, log, never ask.
    - **B — Structural:** reversible but costly to unwind.  Decide if the
      charter covers it, log with rationale, surface in the summary.
    - **C — Boundary:** irreversible, outside the workspace, or over a
      declared cap.  Stop, always, notify.
    """

    A = "A"
    B = "B"
    C = "C"


# ── Boundary and request models ────────────────────────────────────────

_STEERING_BASENAMES = frozenset({"AGENTS.md", "CLAUDE.md"})
_STEERING_RULES_DIR_PARTS = (".tst", "rules")
_MEMORY_DIR_PARTS = (".tst", "memory")
# The shipped read tools (TD-5141). The rule also requires no provenance,
# so a plugin or MCP tool that borrows one of these names is not covered.
# ``wait_for`` reads only when it waits for a file: it looks whether it is there (TD-5602).
_BUILTIN_READ_TOOLS = frozenset({"fs_read", "fs_list", "fs_grep", "wait_for"})
# The language-server tools (TD-5139): each reads one in-workspace file and
# asks the user's own configured server, a local child process, about it.
LSP_READ_TOOLS = frozenset({"lsp_definition", "lsp_references", "lsp_symbols"})
# The approval policy lives here (spec §6). Not a steering file by name,
# but a write to it rewrites the guardrails — the self-escalation the
# steering refusal exists to prevent (TD-4803).
_POLICY_FILE_PARTS = (".tst", "config.yaml")
# The signed charter (spec §12.4, TD-4001): the human's contract with the
# run, committed before start. Read-only to the agent, Class C like
# steering — while its sibling DECISIONS.md ledger stays writable, so only
# the single file is protected, not the autonomy directory.  Folded from
# charter.CHARTER_RELATIVE_PARTS: one source of truth for the path.
_CHARTER_FILE_PARTS = tuple(p.casefold() for p in CHARTER_RELATIVE_PARTS)
# Paths that run code later (TD-5108). Writing one runs nothing now, but
# git, a login shell, direnv or an editor runs what it says the next time
# it starts, outside the classifier and the wall. Matched at any depth: a
# nested ``.git`` holding HEAD and config makes its folder a repo, direnv
# loads the ``.envrc`` of any folder you cd into, and an editor opens a
# nested project with its own ``.vscode``. The hook managers are here
# because the user's own ``git commit`` runs what they name; the daemon's
# own git runs no hooks (``git_safe``). Lefthook reads any of its base or
# ``-local`` names, dotted or not, in four formats.
# Stored case-folded; compared through ``_fold``.
_EXEC_LATER_DIRS = frozenset({".git", ".vscode", ".idea", ".husky"})
_LEFTHOOK_FILES = frozenset(
    f"{dot}{stem}.{ext}"
    for dot in ("", ".")
    for stem in ("lefthook", "lefthook-local")
    for ext in ("yml", "yaml", "toml", "json")
)
_EXEC_LATER_FILES = frozenset(
    {
        ".envrc",
        ".gitconfig",
        ".profile",
        ".bashrc",
        ".bash_profile",
        ".bash_login",
        ".bash_logout",
        ".bash_aliases",
        ".zshrc",
        ".zshenv",
        ".zprofile",
        ".zlogin",
        ".zlogout",
        ".pre-commit-config.yaml",
        *_LEFTHOOK_FILES,
    }
)


# git's global config folder (TD-5157): ``$XDG_CONFIG_HOME/git``, else
# ``~/.config/git``. Its ``config`` is read like ``~/.gitconfig`` and can
# include other files, ``attributes`` routes files through filter drivers,
# and ``ignore`` sits beside them. A segment naming the folder that holds
# it is ``.config`` or a reference to ``XDG_CONFIG_HOME`` as a shell or
# cmd command writes it (``$XDG_CONFIG_HOME``, ``${XDG_CONFIG_HOME:-…}``,
# ``%XDG_CONFIG_HOME%``); the variable's own value is checked separately.
_GIT_GLOBAL_DIR = "git"


def _names_config_home(segment: str) -> bool:
    return segment.strip("{}\"'") == ".config" or "xdg_config_home" in segment


def _git_global_dirs() -> list[Path]:
    """Where git looks for its global folder: ``~/.config/git`` always counts.

    Git reads ``$XDG_CONFIG_HOME/git`` when the variable is set and
    ``~/.config/git`` when it is not. The default is checked either way:
    the shell or the user's own git may not see the daemon's environment.
    """
    dirs: list[Path] = []
    with contextlib.suppress(RuntimeError, KeyError):  # no home folder to find
        dirs.append(Path.home() / ".config" / _GIT_GLOBAL_DIR)
    xdg = os.environ.get("XDG_CONFIG_HOME", "")
    if xdg and os.path.isabs(xdg):
        dirs.append(Path(xdg) / _GIT_GLOBAL_DIR)
    return dirs


def _in_git_global_dir(folded: Sequence[str], path: Path) -> bool:
    """Whether *path* is in, or is, git's global config folder.

    By name (a ``.config/git`` pair of segments, or ``XDG_CONFIG_HOME``
    written out), else by where it is: a workspace that is ``~/.config``
    itself only shows ``git/config`` by name.
    """
    if any(_names_config_home(a) and b == _GIT_GLOBAL_DIR for a, b in pairwise(folded)):
        return True
    where = _fold(canonical_path(path).parts)
    seen = _SEEN.get()
    bases = seen.git_folders if seen is not None else None
    if bases is None:
        bases = [_fold(canonical_path(folder).parts) for folder in _git_global_dirs()]
        if seen is not None:
            seen.git_folders = bases
    return any(where[: len(base)] == base for base in bases)


def _fold(parts: Sequence[str]) -> tuple[str, ...]:
    """Case-fold path parts for guard comparisons (TD-4804).

    APFS and NTFS — the shipped-default filesystems — are case-insensitive,
    so a verbatim tuple match lets ``.tst/RULES/…`` past the steering
    check while the filesystem lands it in ``.tst/rules/``. Folding is
    unconditional: on a case-sensitive filesystem a literal ``.tst/RULES/``
    directory is over-refused as steering, and that is accepted — the
    guard fails closed, and a case-variant of a reserved name is never
    legitimate.
    """
    return tuple(p.casefold() for p in parts)


@dataclass(frozen=True)
class Boundary:
    """The declared wall an action may not cross without asking.

    Attributes:
        workspace_root: Canonical path of the workspace.  ``None`` when the
            classifier is used before a workspace is established; in that
            case any path is treated as outside the workspace.
        writable_patterns: Glob patterns (relative to the workspace) the
            agent may write to.  Slash-less patterns match the basename at
            any depth; ``**`` matches everything.  Default is ``("**",)``,
            i.e. workspace-only writes.
        allowed_hosts: Hosts the agent may reach on the network.  Empty
            (the default) means no network calls are allowed.
        cap_exceeded: ``True`` when any declared cap (spend, wall-clock,
            iterations) is already over its limit.
        shell_read_only: The read-only shell list entries in force
            (TD-5103, ``shell.read_only`` in ``config.yaml``). Empty, the
            default, means no shell command is Class A.
        read_guards: The ``args`` globs of the user's ``ask`` and
            ``never`` rules for the built-in reads, read on every call so
            a rule saved mid-session counts (TD-5103,
            :func:`tstd.policy.read_guards`). A listed shell command that
            names a file one matches, or that can print a file it does not
            name, is not Class A while there is one.
        plan_mode: Whether the session is planning (TD-5123), read on
            every call so turning plan mode on or off mid-turn counts. A
            delegate child shares its parent's classifier, so the child is
            judged by its parent's plan mode.
        browser_asks: ``computer_use.browser_asks`` (TD-5471). Off, the
            default, acting in the agent's own browser is Class A; on, it
            asks like desktop actuation.
        container: Shell commands run in the unattended container
            (TD-5506), so the paths they name are its paths: the workspace
            is at ``/workspace``, and its own ``/tmp`` and home are inside.
    """

    workspace_root: Path | None
    writable_patterns: tuple[str, ...] = ("**",)
    allowed_hosts: frozenset[str] = frozenset()
    cap_exceeded: bool = False
    shell_read_only: frozenset[str] = frozenset()
    read_guards: Callable[[], Sequence[str]] = field(default=lambda: (), compare=False)
    plan_mode: Callable[[], bool] = field(default=lambda: False, compare=False)
    interactive_web: bool = False
    browser_asks: bool = False
    container: bool = False


@dataclass(frozen=True)
class DecisionRequest:
    """A proposed tool call, reduced to the signals the rule table needs.

    Path extraction from raw tool arguments is the caller's job (TD-702);
    by the time a request reaches the classifier the relevant paths, hosts
    and mutation intent are already resolved and absolute.

    Attributes:
        tool_name: The tool being called.
        arguments: The raw tool arguments, retained for diagnostics.
        reads: Absolute paths the call reads.
        writes: Absolute paths the call writes.
        hosts: Hosts the call would reach over the network.
        is_mutation: ``True`` when the call mutates state (writes) rather
            than only reading.
        actuates: Desktop computer-use only (TD-3301). ``None`` means the
            existing path/host table applies. ``False`` is capture-only
            (Class A). ``True`` is actuation (Class B).
        side_effect_class: The tool's declared approval floor (TD-4808).
            ``never`` classifies C alongside the other refusals, ahead of
            every grant; ``ask`` is at least B via the terminal floor
            rule, so specific grants (memory, in-workspace edit) keep
            their deliberate class.
        provenance: Copied from ``Tool.provenance``. MCP tools are
            ``mcp:<server-id>`` (TD-4402). Builtins leave this ``None``.
        has_path_host_metadata: ``True`` when the tool declared
            ``path_fields``, ``host_fields``, or a ``host_resolver``.
            An MCP tool without that declaration cannot be Class A.
        read_only: Copied from ``Tool.read_only``: an MCP tool the user
            listed in ``read_only_tools`` (TD-5123). Plan mode reads it
            for ``mcp:`` tools only.
        signed_in_site: A browser action's site, set by the dispatcher
            only when the person is signed in there and has not allowed it
            for this chat or always (TD-5471). It asks once.
        page: The page from the disk a browser tool opens, set by the
            dispatcher with the folder it is served from, which is among
            the ``reads`` then (TD-5591).
        in_space: The shell command runs in the chat's closed-off space without
            asking, set by the dispatcher (TD-5592). What its walls hold is no
            reason to ask then: a yes would not let it out.
    """

    tool_name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    reads: tuple[Path, ...] = ()
    writes: tuple[Path, ...] = ()
    hosts: frozenset[str] = frozenset()
    is_mutation: bool = False
    actuates: bool | None = None
    side_effect_class: str = "auto"
    provenance: str | None = None
    has_path_host_metadata: bool = False
    read_only: bool = False
    signed_in_site: str | None = None
    page: ServedPage | None = None
    in_space: bool = False


# ── Rule table ─────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Rule:
    """A single classification rule.

    ``match`` is a pure predicate over the request and boundary.  Rules are
    evaluated in table order; the first match wins, so irreversible Class C
    rules are declared before the reversible Class A rule.
    """

    id: str
    description: str
    decision_class: DecisionClass
    match: Callable[[DecisionRequest, Boundary], bool]
    #: What let the call through, for the audit (TD-5103): the read-only
    #: list entries a ``shell-read-only`` call used.
    allowed_by: Callable[[DecisionRequest, Boundary], tuple[str, ...]] | None = None
    #: The call is refused when this rule fires (TD-5123): dispatch returns
    #: the refusal before the policy gate, so no rule, approval or skip-all
    #: can run it.
    refuses: bool = False


@dataclass(frozen=True)
class Classification:
    """The outcome of running a request through the rule table.

    Attributes:
        decision_class: The class assigned, or ``None`` when no rule fired
            (the case is ambiguous and must go to the worker-tier
            classifier, TD-703).
        rule: The rule that fired, or ``None`` when unclassified.  Kept for
            explainability — every classification can say *which rule*
            decided it and why.
        reason: A short human-readable explanation of the decision.
        allowed_by: The read-only list entries that made a shell call
            Class A (TD-5103); empty for every other call.
    """

    decision_class: DecisionClass | None = None
    rule: Rule | None = None
    reason: str = ""
    allowed_by: tuple[str, ...] = ()

    @property
    def refused(self) -> bool:
        """The rule that fired refuses the call outright (TD-5123)."""
        return self.rule is not None and self.rule.refuses


# ── Path resolution helpers ────────────────────────────────────────────


def canonical_path(path: Path) -> Path:
    """Resolve *path* to an absolute, symlink-free canonical form.

    Symlink traversal is resolved here so a symlink inside the workspace
    that points outside is correctly detected as outside (mirrors the
    boundary enforcement in TD-602).
    """
    seen = _SEEN.get()
    if seen is None:
        return Path(os.path.abspath(os.path.realpath(path)))
    known = seen.places.get(path)
    if known is None:
        known = seen.places[path] = Path(seen.resolved(os.fspath(path)))
    return known


class _Seen:
    """What the rules have read for one call (TD-5605). ``cp cache/* out/`` names every file
    in ``cache``, and each rule asks for each of them where it really is."""

    def __init__(self) -> None:
        self.places: dict[Path, Path] = {}
        self.git_folders: list[tuple[str, ...]] | None = None
        self._folders: dict[str, str] = {}
        self._danger: dict[tuple[str, Path | None], Danger] = {}

    def resolved(self, path: str) -> str:
        """``realpath``, with the folder that many files stand in resolved once."""
        folder, name = os.path.split(path)
        if os.name != "posix" or not folder or name in ("", ".", ".."):
            return os.path.abspath(os.path.realpath(path))
        real = self._folders.get(folder)
        if real is None:
            real = self._folders[folder] = os.path.abspath(os.path.realpath(folder))
        file = os.path.join(real, name)
        return os.path.abspath(os.path.realpath(file)) if os.path.islink(file) else file

    def danger(self, command: str, root: Path | None) -> Danger:
        read = self._danger.get((command, root))
        if read is None:
            read = self._danger[command, root] = read_danger(command, root)
        return read


#: Set while one call is classified, and only then: the next one looks again.
_SEEN: ContextVar[_Seen | None] = ContextVar("seen_by_the_rules", default=None)


def _read_danger(command: str, root: Path | None) -> Danger:
    seen = _SEEN.get()
    return read_danger(command, root) if seen is None else seen.danger(command, root)


def is_in_workspace(boundary: Boundary, path: Path) -> bool:
    """Whether *path* resolves to the workspace root or below it."""
    if boundary.workspace_root is None:
        return False
    return canonical_path(path).is_relative_to(canonical_path(boundary.workspace_root))


def relative_parts(path: Path, workspace_root: Path) -> list[str]:
    """Path segments of *path* relative to *workspace_root*, or ``[]`` if outside."""
    try:
        return list(canonical_path(path).relative_to(canonical_path(workspace_root)).parts)
    except ValueError:
        return []


def path_matches(pattern: str, rel_parts: list[str]) -> bool:
    """Match a workspace-relative path against a writable glob *pattern*.

    ``**`` spans zero or more segments; a pattern with no ``/`` matches the
    basename at any depth (same semantics as TD-503 ``appliesTo``).
    """
    pat = pattern.replace("\\", "/").strip("/")
    pat_parts = [p for p in pat.split("/") if p]
    if "/" not in pat:
        if pat == "**":
            return True
        # Slash-less pattern matches the basename at any depth.
        return bool(rel_parts) and any(fnmatch.fnmatchcase(seg, pat) for seg in rel_parts)
    return match_segments(pat_parts, list(rel_parts))


def match_segments(pat_parts: list[str], path_parts: list[str]) -> bool:
    """Segment-wise recursive matcher with ``**`` support."""
    if not pat_parts:
        return not path_parts
    head = pat_parts[0]
    if head == "**":
        for i in range(len(path_parts) + 1):
            if match_segments(pat_parts[1:], path_parts[i:]):
                return True
        return False
    if not path_parts:
        return False
    if fnmatch.fnmatchcase(path_parts[0], head):
        return match_segments(pat_parts[1:], path_parts[1:])
    return False


def is_memory_write(boundary: Boundary, path: Path) -> bool:
    """Whether *path* is under ``.tst/memory/`` (spec §5).

    Memory is git-tracked and reversible. It is not steering: the two
    trees share ``.tst/`` and must not share a glob. ``AGENTS.md`` /
    ``CLAUDE.md`` as a basename stay steering even if dropped here.
    """
    relative = relative_parts(path, boundary.workspace_root) if boundary.workspace_root else []
    if len(relative) < 2 or _fold(relative[:2]) != _MEMORY_DIR_PARTS:
        return False
    return relative[-1].upper() not in {s.upper() for s in _STEERING_BASENAMES}


def is_steering_write(boundary: Boundary, path: Path) -> bool:
    """Whether *path* is a core steering file the daemon keeps read-only (prime §2.4).

    Core steering files — ``AGENTS.md``, ``CLAUDE.md``, anything under
    ``.tst/rules/``, the approval policy at ``.tst/config.yaml``, and the
    signed charter at ``.tst/autonomy/CHARTER.md`` — are read-only to the
    agent. Project skills (``SKILL.md``), slash commands, custom subagent
    definitions (``.tst/agents/``), and ``.tst/memory/`` remain writable.
    """
    relative = relative_parts(path, boundary.workspace_root) if boundary.workspace_root else []
    if not relative:
        return False
    basename = relative[-1].upper()
    if basename in {s.upper() for s in _STEERING_BASENAMES}:
        return True
    if is_memory_write(boundary, path):
        return False
    if _fold(relative) == _POLICY_FILE_PARTS:
        return True
    if _fold(relative) == _CHARTER_FILE_PARTS:
        return True
    return _fold(relative[:2]) == _STEERING_RULES_DIR_PARTS


def _takes_steering_away(boundary: Boundary, path: Path) -> bool:
    """Whether removing *path* removes a steering file: ``AGENTS.md``, all of ``.tst`` (TD-5579)."""
    if is_steering_write(boundary, path):
        return True
    root = boundary.workspace_root
    folded = _fold(relative_parts(path, root)) if root is not None else ()
    held = (_STEERING_RULES_DIR_PARTS, _POLICY_FILE_PARTS, _CHARTER_FILE_PARTS)
    return bool(folded) and any(folded == parts[: len(folded)] for parts in held)


def is_exec_later_write(boundary: Boundary, path: Path) -> bool:
    """Whether writing *path* can make code run later (TD-5108).

    True for any path with a ``.git``, ``.vscode``, ``.idea`` or
    ``.husky`` segment, anything in git's global folder (``.config/git``
    or ``$XDG_CONFIG_HOME/git``, TD-5157), and for shell startup files,
    ``.envrc``, ``.gitconfig`` and git hook-manager configs by basename,
    at any depth.  Inside the workspace only the workspace-relative
    segments count, so a workspace that itself lives under such a folder
    is not caught whole.  Outside it the whole canonical path counts: a
    shell redirect to ``~/.bashrc`` has no workspace-relative form.
    Segments case-fold (TD-4804).
    """
    root = boundary.workspace_root
    if root is not None and is_in_workspace(boundary, path):
        parts = relative_parts(path, root)
    else:
        parts = list(canonical_path(path).parts)
    # The path as written counts too (TD-5157): a shell redirect to
    # ~/.config/git/config that is a symlink into a dotfiles workspace
    # resolves to a name that says nothing.
    lexical = Path(os.path.abspath(path))
    written = list(lexical.parts)
    roots = () if root is None else (Path(os.path.abspath(root)), canonical_path(root))
    for base in roots:
        if lexical.is_relative_to(base):
            written = list(lexical.relative_to(base).parts)
            break
    return any(_names_exec_later(_fold(view), path) for view in (parts, written))


def _names_exec_later(folded: tuple[str, ...], path: Path) -> bool:
    if not folded:
        return False
    if folded[-1] in _EXEC_LATER_FILES or any(p in _EXEC_LATER_DIRS for p in folded):
        return True
    return _in_git_global_dir(folded, path)


def writes_match_writable(boundary: Boundary, request: DecisionRequest) -> bool:
    """Whether every write target falls within ``writable_patterns``."""
    if boundary.workspace_root is None:
        return False
    for write in request.writes:
        rel_parts = relative_parts(write, boundary.workspace_root)
        if not rel_parts:
            # Write resolves outside the workspace — handled as C by another rule.
            return False
        # Spec §5: the agent may write memory even when writable_paths is tight.
        if is_memory_write(boundary, write):
            continue
        if not any(path_matches(p, rel_parts) for p in boundary.writable_patterns):
            return False
    return True


# ── The rules (declared, in priority order) ────────────────────────────


def _rule_unsafe_path(req: DecisionRequest, boundary: Boundary) -> bool:
    """A path the call touches has a Windows-unsafe form (TD-602).

    Drive-relative/absolute, UNC, 8.3 short names, and alternate data
    streams are refused fail-closed by the guard; the classifier mirrors
    that so the audit event carries C for these refusals too.

    No canonical form is passed: the rule runs on every classification and
    the cheap string checks short-circuit ahead of the 8.3 rule, so a UNC
    path is judged without asking the OS to resolve ``\\\\server\\share``
    first.  Windows still expands short names there — ``windows_unsafe_reason``
    resolves for itself when it reaches that rule (TD-1406).
    """
    from ..tools.boundary import windows_unsafe_reason  # local import: no cycle

    return any(windows_unsafe_reason(str(p)) is not None for p in (*req.reads, *req.writes))


def _rule_outside_workspace(req: DecisionRequest, boundary: Boundary) -> bool:
    """Any path the call touches resolves outside the workspace root."""
    return any(not is_in_workspace(boundary, p) for p in (*req.reads, *req.writes))


_BUILTIN_WEB_TOOLS = frozenset({"web_search", "web_fetch"})


def _rule_network_new_host(req: DecisionRequest, boundary: Boundary) -> bool:
    """The call reaches a host not on the network allowlist."""
    if boundary.interactive_web and req.provenance is None and req.tool_name in _BUILTIN_WEB_TOOLS:
        return False
    return any(host not in boundary.allowed_hosts for host in req.hosts)


#: What an unattended call is told when its tool needs the network (TD-5579).
NETWORK_OFF = (
    "Refused: this run's charter keeps the network off (`network: deny`), and that covers "
    "GitHub, the browser and the web tools. Go on without {name}. If the work cannot be done "
    "without it, say so in your report."
)
#: And what still goes with ``browser_check`` (TD-5592).
PAGE_WITH_NET_OFF = (
    " browser_check can open a page of the project by its file or folder, with everything else "
    "blocked; a page that needs a server can't be looked at in this run."
)


def _rule_network_off(req: DecisionRequest, boundary: Boundary) -> bool:
    """An unattended call to a built-in tool that works over the network, with it off (TD-5579).

    The container has no network then, but GitHub and the agent's browser run
    beside it. ``web_search`` and ``web_fetch`` name their hosts, so
    ``network-new-host`` has them. Controlling the desktop is no network, and
    neither is a look at a page from the disk: ``browser_check`` opens it in a
    browser that reaches nothing then (TD-5592).
    """
    if req.tool_name == "browser_check" and req.provenance is None:
        opens = str(req.arguments.get("open") or "").strip()
        if req.reads or not opens:
            return False
    return (
        boundary.container
        and not boundary.allowed_hosts
        and req.provenance is None
        and req.tool_name.startswith(("github_", "browser_"))
    )


def _rule_steering_write(req: DecisionRequest, boundary: Boundary) -> bool:
    """The call writes a steering file, regardless of writable_paths."""
    return req.is_mutation and any(is_steering_write(boundary, p) for p in req.writes)


def _rule_exec_later_write(req: DecisionRequest, boundary: Boundary) -> bool:
    """The call writes a path that runs code later (TD-5108).

    Class C, not a refusal: the user can approve it, unlike a steering
    write.  It sits ahead of ``memory-file-write`` so a ``.git`` planted
    under ``.tst/memory/`` is not waved through as memory.
    """
    return req.is_mutation and any(is_exec_later_write(boundary, p) for p in req.writes)


# ── Shell command targets (TD-4805) ────────────────────────────────────
#
# The fs tools declare their paths; the shell's targets live inside an
# opaque command string.  The static table extracts the common scripted
# write forms — redirection, ``tee``, ``cp``, ``mv``, ``sed -i`` and what
# else :mod:`tstd.autonomy.destructive` reads (TD-5579) — and judges them
# against the steering set and the paths that run code later (TD-5108).  Everything
# else about a shell command stays invisible to the table, which is why
# the shell also gets a Class B floor: a model's reading of an opaque
# string is never the sole gate on running it.

_REDIRECT_TOKENS = frozenset({">", ">>", "&>", "&>>", ">&", ">|"})
_SEGMENT_SEPARATORS = frozenset({"|", "&", ";", "||", "&&"})


_CMD_WRAPPERS = frozenset({"sudo", "env", "command", "nohup", "nice", "time", "exec"})
_WRAPPER_VALUE_FLAGS = frozenset({"-u", "-g", "-C", "-h", "-p", "-n"})


def _shell_write_targets(command: str) -> list[str]:
    """Best-effort write-target extraction from a shell command string.

    Tokenizes with ``punctuation_chars`` so ``> file`` and ``>file`` both
    split.  Covers redirection (``>``, ``>>``, ``&>``, ``&>>``, plus
    ``>&``/``>|`` — TD-4817; descriptor dups like ``2>&1`` extract a
    numeric non-target, which never matches a steering path) and ``tee``
    arguments (only when ``tee`` is in command position, not when ``tee``
    appears as a search pattern or argument like ``grep tee AGENTS.md``).
    A zsh clobber mark rides the target as a leading ``!``
    (``>!file``, ``>&!file``, spaced ``>! file``) and is stripped before
    the steering check.
    """
    lexer = shlex.shlex(command, posix=True, punctuation_chars=">|&;")
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError:
        return []
    targets: list[str] = []
    at_cmd_pos = True
    in_wrapper = False
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token in _SEGMENT_SEPARATORS:
            at_cmd_pos = True
            in_wrapper = False
            i += 1
            continue
        if token in _REDIRECT_TOKENS and i + 1 < len(tokens):
            target = tokens[i + 1]
            advance = 2
            if target == "!" and i + 2 < len(tokens):
                # zsh spaced clobber: `>! file` / `>&! file`
                target = tokens[i + 2]
                advance = 3
            target = target.lstrip("!")
            if target:
                targets.append(target)
            i += advance
            continue
        if at_cmd_pos:
            if "=" in token and not token.startswith("="):
                # Leading VAR=value assignment before the command.
                i += 1
                continue
            if in_wrapper and token.startswith("-"):
                i += 2 if token in _WRAPPER_VALUE_FLAGS and i + 1 < len(tokens) else 1
                continue
            if token in _CMD_WRAPPERS:
                in_wrapper = True
                i += 1
                continue
            in_wrapper = False
            if Path(token).name == "tee":
                j = i + 1
                while j < len(tokens) and tokens[j] not in _SEGMENT_SEPARATORS:
                    if not tokens[j].startswith("-"):
                        targets.append(tokens[j])
                    j += 1
                i = j
                continue
            at_cmd_pos = False
        i += 1
    return targets


def _shell_path(token: str, boundary: Boundary, root: Path) -> Path | None:
    """The file a shell word names, or None for the container's own scratch."""
    target = Path(token if boundary.container else at_home(token))
    if boundary.container and not (target.is_absolute() and is_in_workspace(boundary, target)):
        return host_path(token, root)
    return target if target.is_absolute() else root / target


def _shell_command(req: DecisionRequest) -> str | None:
    command = req.arguments.get("command")
    return command if req.tool_name == "shell" and isinstance(command, str) else None


def _shell_places(names: Iterable[str], boundary: Boundary, root: Path) -> list[Path]:
    """The files that shell words name, workspace-joined."""
    places = (_shell_path(name, boundary, root) for name in dict.fromkeys(names))
    return [place for place in places if place is not None]


#: ``>! file`` writes ``file`` in zsh, and in bash one that is called ``!``.
_ZSH_CLOBBER = re.compile(r">&?!")


def _shell_target_paths(command: str, danger: Danger, boundary: Boundary) -> list[Path]:
    """The files the shell call writes, as far as its words say."""
    if boundary.workspace_root is None:
        return []
    tokens = list(danger.written)
    if not danger.cut or _ZSH_CLOBBER.search(command):
        tokens += _shell_write_targets(command)
    if "cmd" in host_dialects():
        # Windows runs it through cmd /c, where \ separates folders (TD-5157).
        tokens += [*_shell_write_targets(command), *cmd_write_targets(command)]
    return _shell_places(tokens, boundary, boundary.workspace_root)


def _walled(boundary: Boundary, path: Path, root: Path | None) -> bool:
    """Whether the chat's closed-off space holds *path* itself (TD-5592): all outside the project,
    and in it what is guarded by name at the top. The same names further down are not held."""
    from ..shell_sandbox import GUARDED_NAMES  # local import: no cycle

    if root is None or not is_in_workspace(boundary, path):
        return True
    return next(iter(relative_parts(path, root)), None) in GUARDED_NAMES


def _rule_shell_steering_write(req: DecisionRequest, boundary: Boundary) -> bool:
    """A shell command writes or removes a steering file (TD-4805, TD-5579)."""
    command, root = _shell_command(req), boundary.workspace_root
    if command is None or root is None:
        return False
    danger = _read_danger(command, root)
    written = _shell_target_paths(command, danger, boundary)
    removed = _shell_places(danger.removed, boundary, root)
    if req.in_space:
        written = [t for t in written if not _walled(boundary, t, root)]
        removed = [t for t in removed if not _walled(boundary, t, root)]
    return any(is_steering_write(boundary, t) for t in written) or any(
        _takes_steering_away(boundary, t) for t in removed
    )


def _rule_shell_exec_later_write(req: DecisionRequest, boundary: Boundary) -> bool:
    """A shell command writes a path that runs code later (TD-5108)."""
    command = _shell_command(req)
    if command is None:
        return False
    danger = _read_danger(command, boundary.workspace_root)
    places = _shell_target_paths(command, danger, boundary)
    if req.in_space:
        places = [t for t in places if not _walled(boundary, t, boundary.workspace_root)]
    return any(is_exec_later_write(boundary, t) for t in places)


#: Where a file is nobody's: it goes with the next start, or it is no file.
_TEMP_DIRS = ("/tmp", "/var/tmp", "/private/tmp", "/private/var/tmp", "/var/folders")
_NO_FILE = re.compile(r"/dev/(?:null|tty|full|std(?:in|out|err)|(?:fd|shm|tcp|udp|pts)/.*)")


def _is_temporary(place: Path) -> bool:
    folders = {*_TEMP_DIRS, tempfile.gettempdir(), os.environ.get("TMPDIR") or "/tmp"}
    path = os.path.normpath(place)
    return _NO_FILE.fullmatch(path) is not None or any(
        path.startswith(os.path.join(folder, "")) for folder in folders
    )


def _is_stored_key(place: Path) -> bool:
    """Whether *place* is, or is in, a store of keys: those the shell sandbox hides.

    What ``~/.ssh`` holds besides keys (its settings, the known hosts, public keys) is none.
    """
    from ..shell_sandbox import DEFAULT_HIDDEN_HOME  # local import: no cycle

    parts = Path(os.path.normpath(place)).parts
    for store in DEFAULT_HIDDEN_HOME:
        names = tuple(store.split("/"))
        for at in range(len(parts) - len(names) + 1):
            if parts[at : at + len(names)] == names:
                return store != ".ssh" or not _NO_KEY.fullmatch(parts[-1])
    return False


_NO_KEY = re.compile(r"config|known_hosts.*|authorized_keys|.*\.pub")


def _rule_shell_dangerous(req: DecisionRequest, boundary: Boundary) -> bool:
    """A shell command that spec §12.2 names as a boundary action (APPROVE-02, TD-5579).

    It deletes or overwrites something outside the workspace, runs as root,
    force-pushes, deletes files git does not know, installs a system package,
    or shows or copies a stored key. It still asks, as every shell command
    does; Class C makes the card show it as dangerous and withholds Always
    allow. Deleting the workspace itself counts, and so does the home folder,
    however it is written (``~``, ``$HOME``). In the unattended container the
    container's own ``/tmp``, home and packages are not outside (TD-5506).
    A temporary file outside counts where the words alone show that it is
    deleted, moved or copied over (``rm -rf /tmp/x``), and nowhere else: the
    more a line is read, the more of an agent's own scratch work it shows.

    In the chat's closed-off space (TD-5592) nothing outside can be written, no key read and no
    right raised, and ``/tmp`` is its own. There it counts when all of the project would go, what
    git doesn't know, or the original's git, which a chat's own copy shares; and a forced push.
    """
    command = _shell_command(req)
    if command is None:
        return False
    root = boundary.workspace_root
    danger = _read_danger(command, root)
    if req.in_space:
        if danger.cleans or danger.force_push:
            return True
        return root is not None and _reaches_past_walls(danger, boundary, root)
    if danger.privileged or danger.disk_tool or danger.force_push or danger.cleans:
        return True
    if danger.installs and not boundary.container:
        return True
    if root is None:
        return bool(danger.targets or danger.search_roots)

    def outside(token: str) -> bool:
        if not boundary.container and unplaceable(at_home(token)):
            return True
        place = _shell_path(token, boundary, root)
        return place is not None and not is_in_workspace(boundary, place)

    def whole_workspace(token: str) -> bool:
        place = _shell_path(token, boundary, root)
        return place is not None and canonical_path(place) == canonical_path(root)

    if any(whole_workspace(t) for t in danger.targets):
        return True
    named = {t for t in (*danger.search_roots, *danger.targets, *danger.written) if outside(t)}
    if any(t in danger.plain or not _is_temporary(Path(at_home(t))) for t in named):
        return True
    shown = [] if boundary.container else filter(outside, danger.shown)
    return any(_is_stored_key(place) for place in _shell_places(shown, boundary, root))


def _reaches_past_walls(danger: Danger, boundary: Boundary, root: Path) -> bool:
    """Whether a command in the closed-off space deletes or overwrites what is open there though
    it isn't work in the project: all of the project, or git's folders outside it (TD-5592)."""
    from ..sandbox.git_walls import git_walls  # local import: only a command in there needs it

    whole = canonical_path(root)

    def places(names: Iterable[str]) -> list[Path]:
        return [canonical_path(p) for p in _shell_places(names, boundary, root)]

    if any(whole.is_relative_to(p) for p in places(danger.targets)):
        return True
    named = places([*danger.targets, *danger.search_roots, *danger.written])
    outside = [p for p in named if not p.is_relative_to(whole)]
    if any(whole.is_relative_to(p) for p in outside):
        return True
    walls = git_walls(root) if outside else None
    shared = [p for p in walls.open if not p.is_relative_to(whole)] if walls else []
    return any(p.is_relative_to(s) or s.is_relative_to(p) for p in outside for s in shared)


def _read_only_entries(req: DecisionRequest, boundary: Boundary) -> tuple[str, ...]:
    """The read-only list entries covering a builtin shell call (TD-5103).

    Only the shipped tool qualifies: an MCP or plugin tool named ``shell``
    carries provenance and gets no grant.
    """
    command = req.arguments.get("command")
    if req.tool_name != "shell" or req.provenance is not None or not isinstance(command, str):
        return ()
    return read_only_match(
        command, boundary.shell_read_only, boundary.workspace_root, boundary.read_guards()
    )


async def prepare_read_only(req: DecisionRequest, boundary: Boundary) -> None:
    """Read what the read-only rule needs that only a subprocess can tell (TD-5160).

    The rule is static, so the git config a listed git command will see is
    read here, just before the call is classified. Without it, git entries
    ask. It is read with the list off too: the pins, and so the object
    format, apply to an approved git command as well.
    """
    command = req.arguments.get("command")
    if req.tool_name != "shell" or req.provenance is not None or not isinstance(command, str):
        return
    if boundary.workspace_root is not None:
        await probe_repo_config(command, boundary.workspace_root, entries=boundary.shell_read_only)


def _rule_shell_floor(req: DecisionRequest, boundary: Boundary) -> bool:
    """Every shell command is at least Class B (TD-4805), unless the
    static read-only list covers it (TD-5103).

    The static table cannot see a shell command's targets, so the only
    path to A was the worker tier's reading of an opaque string.  Auto-run
    for shell belongs to the user's saved always-allow rules (TD-803) and
    to the fixed, parsed list in :mod:`tstd.shell_read_only`, never to
    model judgment.
    """
    return req.tool_name == "shell" and not _read_only_entries(req, boundary)


def _rule_shell_read_only(req: DecisionRequest, boundary: Boundary) -> bool:
    """Every command of the line is on the read-only list (TD-5103).

    Static, so no worker call: the list is code, parsed, and only
    shrinks by config.  It sits after ``mcp-undeclared-fields`` like
    every A grant, and ``shell-floor`` above stands aside only for it.
    A user policy rule still decides first: policy falls back to the
    class default only when no rule matches.
    """
    return bool(_read_only_entries(req, boundary))


#: Builtins that only read, or change nothing but the session's own
#: state, so they run while planning (TD-5123). An allowlist on purpose:
#: ``mutates`` is not enough (the GitHub write tools declare none), so a
#: builtin not named here is refused until someone decides it reads.
#: ``shell`` (its read-only list), ``delegate`` (not ``kind: worker``) and
#: capture-only computer use are judged in :func:`plan_mode_allows`.
PLAN_READ_ONLY_BUILTINS: frozenset[str] = frozenset(
    {
        "fs_read",
        "fs_list",
        "fs_grep",
        "web_search",
        "web_fetch",
        "load_skill",
        "task_list",
        "ask_user",
        "consult",
        "send_file",
        # TD-5254: shows text in the Artifacts pane; it changes nothing but
        # the session's own state, and a draft is worth seeing while planning.
        "show_artifact",
        # TD-5263: reading the job list is a read; proposing one is not here.
        "schedule_list",
        "exit_plan_mode",
        # TD-5127: loads deferred MCP definitions; each loaded tool is
        # still judged on its own, so an unlisted one stays refused.
        "tool_search",
        # TD-5129: reads the local index of earlier sessions' text.
        "session_search",
        # TD-5137: reads a background job's buffer. ``shell_job_stop`` is not
        # here: it kills a process, and planning changes nothing.
        "shell_job_output",
        "wait_for",
        # TD-5299: a background worker's record; stopping one ends work, too.
        "delegate_output",
        "delegate_stop",
    }
    | LSP_READ_TOOLS
    | GITHUB_READ_TOOLS
)


def plan_mode_allows(req: DecisionRequest, boundary: Boundary) -> bool:
    """Whether *req* may run while the session is planning (TD-5123).

    Plan mode analyzes without changing anything, so only calls that read
    run: a builtin on :data:`PLAN_READ_ONLY_BUILTINS`, a shell command made
    only of the static read-only list (TD-5103), a capture-only desktop or
    browser tool, ``delegate`` unless it asks for the writing ``worker``
    child (``workflow`` unless one of its tasks does), and an MCP tool the
    user listed in its server's ``read_only_tools``. A plugin tool (or any
    other tool with provenance) is never read-only here: nothing vouches
    for it.
    """
    if req.provenance is not None:
        return req.provenance.startswith("mcp:") and req.read_only
    if req.tool_name == "shell":
        return bool(_read_only_entries(req, boundary))
    if req.is_mutation or req.writes:
        return False
    if req.actuates is not None:
        return req.actuates is False
    if req.tool_name == "delegate":
        return req.arguments.get("kind") != "worker"
    if req.tool_name == "workflow":
        # TD-5195: like delegate, research only; a task with no kind runs
        # as research while planning.
        tasks = req.arguments.get("tasks")
        items = tasks if isinstance(tasks, list) else []
        return not any(isinstance(t, dict) and t.get("kind") == "worker" for t in items)
    return req.tool_name in PLAN_READ_ONLY_BUILTINS


def _rule_plan_mode(req: DecisionRequest, boundary: Boundary) -> bool:
    """Plan mode is on and the call could change something (TD-5123)."""
    return boundary.plan_mode() and not plan_mode_allows(req, boundary)


def plan_mode_refuses(req: DecisionRequest, boundary: Boundary) -> bool:
    """Whether plan mode refuses *req* right now (TD-5123, TD-5161).

    The plan-mode rule alone, with no other rule and no worker call: the
    dispatcher asks it again after an approval wait, since plan mode may
    have been turned on while the call was parked.
    """
    return _rule_plan_mode(req, boundary)


def _rule_mcp_undeclared_fields(req: DecisionRequest, _boundary: Boundary) -> bool:
    """MCP tools with no declared path/host metadata are never Class A.

    Missing ``path_fields`` and ``host_fields`` (and no ``host_resolver``)
    fail toward B, even if someone re-registers the tool as
    ``side_effect_class="auto"`` so the ask floor would not fire.  The
    worker must not grant A either — this is a static match, not a
    fall-through.  Declared host/path metadata leaves the rule silent so
    ``network-new-host`` and in-workspace writes still apply.  Computer-use
    tools are ``tstd.desktop``, not ``mcp:`` provenance.
    """
    provenance = req.provenance
    if provenance is None or not provenance.startswith("mcp:"):
        return False
    return not req.has_path_host_metadata


def _rule_memory_write(req: DecisionRequest, boundary: Boundary) -> bool:
    """The call writes only under ``.tst/memory/`` (Class A, TD-2102)."""
    return (
        req.is_mutation
        and bool(req.writes)
        and all(is_memory_write(boundary, p) for p in req.writes)
    )


def _rule_cap_exceeded(req: DecisionRequest, boundary: Boundary) -> bool:
    """A declared cap is already exceeded."""
    return boundary.cap_exceeded


def _rule_desktop_capture(req: DecisionRequest, _boundary: Boundary) -> bool:
    """A capture cannot actuate (TD-3301), but it shows the screen (CU-07).

    Every capture but the agent's own browser page's, so an MCP server's
    ``<server>__screenshot`` asks too.
    """
    return req.actuates is False and not req.tool_name.startswith("browser_")


def _rule_page_capture(req: DecisionRequest, _boundary: Boundary) -> bool:
    """A capture of the agent's own browser page only (TD-3301): no screen in it."""
    return req.actuates is False and req.tool_name.startswith("browser_")


def _rule_browser_signed_in_site(req: DecisionRequest, _boundary: Boundary) -> bool:
    """The model acts on a site where the person is signed in (TD-5471).

    Asked once per site, whatever ``browser_asks`` says: the person's own
    accounts are on the other side of that click. The dispatcher sets the
    site only for an action and only until the site is allowed.
    """
    return (
        req.signed_in_site is not None
        and req.provenance is None
        and req.tool_name.startswith("browser_")
    )


def _rule_browser_actuation(req: DecisionRequest, boundary: Boundary) -> bool:
    """Acting in the agent's own browser runs unasked (TD-5471), the owner's call.

    Only the built-in ``browser_*`` tools: an MCP or plugin tool with a
    browser-like name still asks. ``browser_asks`` sends them back to
    ``desktop-actuation``. Plan mode refuses them earlier either way.
    """
    return (
        req.actuates is True
        and req.provenance is None
        and req.tool_name.startswith("browser_")
        and not boundary.browser_asks
    )


def _rule_desktop_actuation(req: DecisionRequest, _boundary: Boundary) -> bool:
    """Desktop pointer/keyboard actuation is Class B (TD-3301)."""
    return req.actuates is True


def _rule_show_artifact(req: DecisionRequest, boundary: Boundary) -> bool:
    """``show_artifact`` puts text in the session's Artifacts pane (TD-5254).

    It writes only daemon state under the session's own data dir: an index
    row, and for given text one capped file whose name the daemon makes.
    No workspace file, no host. A call with text and no path names no path
    at all, so without this rule it would fall to the worker classifier and
    ask every time. Only the builtin matches: an MCP or plugin tool of that
    name carries provenance and gets no grant. An outside or unsafe path
    never gets here; the two boundary rules come first.
    """
    return (
        req.tool_name == "show_artifact"
        and req.provenance is None
        and not req.is_mutation
        and not req.writes
        and not req.hosts
        and len(req.reads) <= 1
        and all(is_in_workspace(boundary, p) for p in req.reads)
    )


#: Files that install or run software when opened, on a phone or a computer (ANDROID-01).
INSTALLABLE_SUFFIXES = frozenset(
    {
        ".apk",
        ".apks",
        ".apkm",
        ".xapk",
        ".aab",
        ".ipa",
        ".exe",
        ".msi",
        ".msix",
        ".appx",
        ".appxbundle",
        ".dmg",
        ".pkg",
        ".mpkg",
        ".deb",
        ".rpm",
        ".appimage",
        ".snap",
        ".flatpakref",
        ".jar",
    }
)


def _rule_send_installable(req: DecisionRequest, _boundary: Boundary) -> bool:
    """``send_file`` of something that installs software asks first (ANDROID-01).

    A sent APK opens Android's installer from the phone's card, so the
    agent must not hand one over unasked. Ahead of the in-workspace grant.
    """
    return req.tool_name == "send_file" and any(
        p.suffix.lower() in INSTALLABLE_SUFFIXES for p in req.reads
    )


def _rule_send_file(req: DecisionRequest, boundary: Boundary) -> bool:
    """``send_file`` copies workspace files into the session's own data dir (TD-5143).

    The copy is daemon state, not a workspace write, as a ``desktop-capture``
    screenshot is. Only the builtin matches: an MCP or plugin tool of that
    name carries provenance and gets no grant. An outside path never gets
    here: ``boundary-unsafe-path`` and ``path-outside-workspace`` come first.
    """
    return (
        req.tool_name == "send_file"
        and req.provenance is None
        and not req.is_mutation
        and bool(req.reads)
        and not req.writes
        and not req.hosts
        and all(is_in_workspace(boundary, p) for p in req.reads)
    )


def _rule_steering_proposal(req: DecisionRequest, boundary: Boundary) -> bool:
    """``propose_steering_edit`` writes nothing (TD-5140).

    It parks a diff for the user; only the user's Accept on the card
    writes the file, through the daemon, never through a tool. Asking
    here as well would put two approvals on one edit. Only the builtin
    matches, with exactly one in-workspace read path: an MCP or plugin
    tool of that name carries provenance and gets no grant, and an
    outside path was Class C above.
    """
    return (
        req.tool_name == "propose_steering_edit"
        and req.provenance is None
        and req.side_effect_class == "auto"
        and not req.is_mutation
        and len(req.reads) == 1
        and not req.writes
        and not req.hosts
        and is_in_workspace(boundary, req.reads[0])
    )


def _rule_schedule_tools(req: DecisionRequest, _boundary: Boundary) -> bool:
    """``schedule_propose`` and ``schedule_list`` change nothing (TD-5263).

    The first parks a draft for a card; only the person's Save creates the
    job, through their own window, never through a tool. The second reads
    the daemon's record of this workspace's jobs. An approval card in front
    of a proposal card would be two prompts for one decision. Only the
    builtins match: no provenance, no path, no host.
    """
    return (
        req.tool_name in ("schedule_propose", "schedule_list")
        and req.provenance is None
        and req.side_effect_class == "auto"
        and not req.is_mutation
        and not req.reads
        and not req.writes
        and not req.hosts
    )


def _rule_task_list(req: DecisionRequest, _boundary: Boundary) -> bool:
    """``task_list`` changes only the session's own list (TD-5122).

    No path, no host, no write: the list is daemon state shown in the
    Plan pane, as a ``desktop-capture`` screenshot is daemon state. Only
    the builtin matches: an MCP or plugin tool of that name carries
    provenance and gets no grant, and any path or host on the request
    means it is not the builtin's shape.
    """
    return (
        req.tool_name == "task_list"
        and req.provenance is None
        and req.side_effect_class == "auto"
        and not req.is_mutation
        and not req.reads
        and not req.writes
        and not req.hosts
    )


def _rule_ask_user(req: DecisionRequest, _boundary: Boundary) -> bool:
    """``ask_user`` asks the person a question and changes nothing (TD-5121).

    The question parks the turn like an approval, so asking for approval
    first would put two prompts on one question. Only the builtin, with no
    path, host or write: an MCP or plugin tool of that name carries
    provenance and gets no grant.
    """
    return (
        req.tool_name == "ask_user"
        and req.provenance is None
        and req.side_effect_class == "auto"
        and not req.is_mutation
        and not req.reads
        and not req.writes
        and not req.hosts
    )


def _rule_session_search(req: DecisionRequest, _boundary: Boundary) -> bool:
    """``session_search`` reads the daemon's own session index (TD-5129).

    The index is a file in the data dir holding text the session logs
    already hold, scoped to the caller's workspace; no workspace file,
    host or server is touched, and nothing is written. Only the builtin
    matches: an MCP or plugin tool of that name carries provenance.
    """
    return (
        req.tool_name == "session_search"
        and req.provenance is None
        and req.side_effect_class == "auto"
        and req.actuates is None
        and not req.is_mutation
        and not req.reads
        and not req.writes
        and not req.hosts
    )


def _rule_delegate_job(req: DecisionRequest, _boundary: Boundary) -> bool:
    """``delegate_output`` / ``delegate_stop`` on the session's own workers (TD-5299).

    The worker was started by a ``delegate`` call that was classified like
    any other: reading it reads the daemon's record, and stopping it ends
    only work this session started. No path, host or write. Only the
    builtins match.
    """
    return (
        req.tool_name in ("delegate_output", "delegate_stop")
        and req.provenance is None
        and req.side_effect_class == "auto"
        and req.actuates is None
        and not req.is_mutation
        and not req.reads
        and not req.writes
        and not req.hosts
    )


def _rule_delegate_research(req: DecisionRequest, boundary: Boundary) -> bool:
    """Read-only ``delegate(kind="research")`` runs as Class A; child tool calls still gate."""
    if req.tool_name != "delegate" or req.provenance is not None:
        return False
    if req.arguments.get("agent") is not None:
        return False
    kind = req.arguments.get("kind")
    return kind == "research" or (kind is None and boundary.plan_mode())


def _rule_shell_job(req: DecisionRequest, _boundary: Boundary) -> bool:
    """``shell_job_output``, ``wait_for`` and ``shell_job_stop`` on the session's own jobs
    (TD-5137, TD-5602).

    The job was started by a ``shell`` call that was classified like any
    other: reading it reads the daemon's buffer, waiting does nothing, and
    stopping it kills only the process group that call started. No path, host or
    write: a wait for a file is a read (:func:`_rule_builtin_read`). Only the builtins
    match: an MCP or plugin tool of the name carries provenance.
    """
    return (
        req.tool_name in ("shell_job_output", "wait_for", "shell_job_stop")
        and req.provenance is None
        and req.side_effect_class == "auto"
        and req.actuates is None
        and not req.is_mutation
        and not req.reads
        and not req.writes
        and not req.hosts
    )


def _rule_tool_search(req: DecisionRequest, _boundary: Boundary) -> bool:
    """``tool_search`` loads deferred MCP tool definitions (TD-5127).

    It reads the daemon's own registry and changes only which definitions
    the session's next requests carry; no file, host or server is touched.
    A loaded tool is granted nothing: each call to it is classified on its
    own. Only the builtin matches: an MCP or plugin tool of that name
    carries provenance and gets no grant.
    """
    return (
        req.tool_name == "tool_search"
        and req.provenance is None
        and req.side_effect_class == "auto"
        and req.actuates is None
        and not req.is_mutation
        and not req.reads
        and not req.writes
        and not req.hosts
    )


def _rule_consult(req: DecisionRequest, boundary: Boundary) -> bool:
    """``consult`` asks the brain or validator one question (TD-5119).

    It writes nothing, runs nothing and reaches only the session's own
    model endpoints, and config caps it per turn on top of the spend
    cap. Asking on each one would defeat a worker run that consults
    mid-task. Only the builtin matches, with no host on the request and
    any images it shows the adviser inside the workspace (read paths, as
    for ``builtin-read``): an MCP or plugin tool of that name carries
    provenance and gets no grant. A policy rule can still make it ask.
    """
    return (
        req.tool_name == "consult"
        and req.provenance is None
        and req.side_effect_class == "auto"
        and req.actuates is None
        and not req.is_mutation
        and all(is_in_workspace(boundary, p) for p in req.reads)
        and not req.writes
        and not req.hosts
    )


def _rule_load_skill(req: DecisionRequest, _boundary: Boundary) -> bool:
    """``load_skill`` attaches an already-discovered skill body to the prompt.

    It writes nothing and reaches no host; leaving it unclassified sent it to
    the worker LLM classifier (and could fail closed to an approval card).
    """
    return (
        req.tool_name == "load_skill"
        and req.provenance is None
        and req.side_effect_class == "auto"
        and not req.is_mutation
        and not req.reads
        and not req.writes
        and not req.hosts
    )


def _rule_exit_plan_mode(req: DecisionRequest, _boundary: Boundary) -> bool:
    """``exit_plan_mode`` puts a plan in front of the user (TD-5123).

    It parks the turn on the plan review, which is the prompt: asking for
    approval first would put two prompts on one plan. It changes nothing
    itself; only the user's Approve ends plan mode. Only the builtin, with
    no path, host or write: an MCP or plugin tool of that name carries
    provenance and gets no grant.
    """
    return (
        req.tool_name == "exit_plan_mode"
        and req.provenance is None
        and req.side_effect_class == "auto"
        and not req.is_mutation
        and not req.reads
        and not req.writes
        and not req.hosts
    )


def _rule_in_workspace_edit(req: DecisionRequest, boundary: Boundary) -> bool:
    """An in-workspace write inside writable_paths is a reversible Class A edit."""
    if not req.is_mutation or not req.writes:
        return False
    # The C-worthy writes (outside workspace / steering / cap) already
    # fired above; only reach this rule when none of them applied.
    all_in_workspace = all(is_in_workspace(boundary, p) for p in req.writes)
    return all_in_workspace and writes_match_writable(boundary, req)


def _rule_builtin_read(req: DecisionRequest, boundary: Boundary) -> bool:
    """A built-in read inside the workspace is Class A (TD-5141).

    The owner pre-approved the shipped read tools on 2026-10-14, ``.env``
    included: a read changes nothing and the wall already refuses every
    path outside the workspace (``path-outside-workspace`` fired above).
    Before this rule the worker tier judged each read, a model call per
    file for an answer that was always A.

    Narrow on purpose: a builtin (no provenance), still declared
    ``auto``, no writes, no hosts, and every read path canonically in the
    workspace (symlinks resolved). A user policy rule still wins, since
    policy only falls back to the class default when no rule matches.
    """
    return req.tool_name in _BUILTIN_READ_TOOLS and _in_workspace_builtin_read(req, boundary)


def _rule_lsp_read(req: DecisionRequest, boundary: Boundary) -> bool:
    """A language-server lookup on an in-workspace file is Class A (TD-5139).

    The same narrow test as ``builtin-read``. The server is the user's own
    program from ``lsp.servers``, never one the model or the repo named,
    and the answer is locations and names, so asking it is a read.
    """
    return req.tool_name in LSP_READ_TOOLS and _in_workspace_builtin_read(req, boundary)


def _in_workspace_builtin_read(req: DecisionRequest, boundary: Boundary) -> bool:
    return (
        req.provenance is None
        and req.side_effect_class == "auto"
        and not req.is_mutation
        and not req.writes
        and not req.hosts
        and bool(req.reads)
        and all(is_in_workspace(boundary, p) for p in req.reads)
    )


def _rule_outside_writable(req: DecisionRequest, boundary: Boundary) -> bool:
    """An in-workspace write outside the declared ``writable_paths``.

    The charter's boundary forbids it (spec §12.2 "anything the charter
    forbids" → C), and the boundary guard refuses it at the tool layer
    (TD-602).  Making it a C rule keeps classification, enforcement, and
    the audit record consistent: the ``tool_call`` event carries C.
    """
    if not req.is_mutation or not req.writes:
        return False
    # Steering / outside-workspace writes fired earlier; only in-workspace
    # writes reach here.
    all_in_workspace = all(is_in_workspace(boundary, p) for p in req.writes)
    return all_in_workspace and not writes_match_writable(boundary, req)


RULE_TABLE: tuple[Rule, ...] = (
    # First, ahead of every grant and every other refusal: while planning,
    # a call that could change something is refused, not asked (TD-5123).
    # As a C rule that asked, skip-all or an ``auto`` policy rule could
    # still have run it.
    Rule(
        id="plan-mode",
        description="plan mode is on: only calls that read run while planning",
        decision_class=DecisionClass.C,
        match=_rule_plan_mode,
        refuses=True,
    ),
    # Refused, not a stop: the run can go on without the tool.
    Rule(
        id="network-off",
        description="the charter keeps the network off: GitHub and the browser need it",
        decision_class=DecisionClass.C,
        match=_rule_network_off,
        refuses=True,
    ),
    Rule(
        id="boundary-unsafe-path",
        description="action touches a path with a Windows-unsafe form",
        decision_class=DecisionClass.C,
        match=_rule_unsafe_path,
    ),
    Rule(
        id="path-outside-workspace",
        description="action touches a path outside the workspace",
        decision_class=DecisionClass.C,
        match=_rule_outside_workspace,
    ),
    Rule(
        id="network-new-host",
        description="action reaches a network host outside the allowlist",
        decision_class=DecisionClass.C,
        match=_rule_network_new_host,
    ),
    Rule(
        id="steering-file-write",
        description="action writes a steering, slash-command, or SKILL.md file",
        decision_class=DecisionClass.C,
        match=_rule_steering_write,
    ),
    Rule(
        id="shell-steering-write",
        description="shell command writes or removes a steering file",
        decision_class=DecisionClass.C,
        match=_rule_shell_steering_write,
    ),
    Rule(
        id="exec-later-write",
        description="action writes a path that runs code later (.git, shell rc, .envrc, editor)",
        decision_class=DecisionClass.C,
        match=_rule_exec_later_write,
    ),
    Rule(
        id="shell-exec-later-write",
        description="shell command writes a path that runs code later",
        decision_class=DecisionClass.C,
        match=_rule_shell_exec_later_write,
    ),
    Rule(
        id="shell-dangerous",
        description=(
            "shell command deletes or overwrites something outside the workspace,"
            " runs with raised privileges, force-pushes, deletes untracked files,"
            " installs a system package, or reads a stored key"
        ),
        decision_class=DecisionClass.C,
        match=_rule_shell_dangerous,
    ),
    Rule(
        id="cap-exceeded",
        description="a declared spend/wall-clock/iteration cap is exceeded",
        decision_class=DecisionClass.C,
        match=_rule_cap_exceeded,
    ),
    # "never" sits with the refusals, ahead of every A grant: a tool that
    # declares it must not slip to auto via a specific grant like
    # in-workspace-edit (TD-4808; the C-before-A invariant test enforces
    # this placement).
    Rule(
        id="side-effect-never",
        description="tool declares side_effect_class 'never'",
        decision_class=DecisionClass.C,
        match=lambda req, _b: req.side_effect_class == "never",
    ),
    Rule(
        id="path-outside-writable",
        description="action writes in-workspace but outside writable_paths",
        decision_class=DecisionClass.C,
        match=_rule_outside_writable,
    ),
    Rule(
        id="shell-floor",
        description="shell commands always require approval (never model-granted A)",
        decision_class=DecisionClass.B,
        match=_rule_shell_floor,
    ),
    # Before every A grant: an MCP tool that never declared path/host
    # metadata must not be laundered into A by in-workspace-edit (if
    # writes were smuggled onto the request) or by the worker tier
    # (TD-4402).  C rules above still win — never, caps, new hosts.
    Rule(
        id="mcp-undeclared-fields",
        description="MCP tool with no declared path or host metadata — never model-granted A",
        decision_class=DecisionClass.B,
        match=_rule_mcp_undeclared_fields,
    ),
    Rule(
        id="memory-file-write",
        description="action writes a memory file (.tst/memory)",
        decision_class=DecisionClass.A,
        match=_rule_memory_write,
    ),
    Rule(
        id="in-workspace-edit",
        description="in-workspace source edit within writable_paths",
        decision_class=DecisionClass.A,
        match=_rule_in_workspace_edit,
    ),
    Rule(
        id="builtin-read",
        description="built-in read (fs_read, fs_list, fs_grep) inside the workspace",
        decision_class=DecisionClass.A,
        match=_rule_builtin_read,
    ),
    Rule(
        id="lsp-read",
        description="language-server lookup (definition, references, symbols) in the workspace",
        decision_class=DecisionClass.A,
        match=_rule_lsp_read,
    ),
    Rule(
        id="shell-read-only",
        description="shell command on the static read-only list",
        decision_class=DecisionClass.A,
        match=_rule_shell_read_only,
        allowed_by=_read_only_entries,
    ),
    # CU-07: a whole-screen capture sends the desktop to the chat's model, so
    # it asks like any other act; Always allow remembers the person's yes.
    Rule(
        id="desktop-capture",
        description="desktop capture sends the screen to the model",
        decision_class=DecisionClass.B,
        match=_rule_desktop_capture,
    ),
    Rule(
        id="page-capture",
        description="a capture of the agent's own browser page cannot actuate",
        decision_class=DecisionClass.A,
        match=_rule_page_capture,
    ),
    Rule(
        id="browser-signed-in-site",
        description="acting on a site where the person is signed in asks once per site",
        decision_class=DecisionClass.B,
        match=_rule_browser_signed_in_site,
    ),
    Rule(
        id="browser-actuation",
        description="acting in the agent's own browser (computer_use.browser_asks is off)",
        decision_class=DecisionClass.A,
        match=_rule_browser_actuation,
    ),
    Rule(
        id="desktop-actuation",
        description="desktop actuation requires approval",
        decision_class=DecisionClass.B,
        match=_rule_desktop_actuation,
    ),
    Rule(
        id="send-file-installable",
        description="send_file of an app or installer the person could open and install",
        decision_class=DecisionClass.B,
        match=_rule_send_installable,
    ),
    Rule(
        id="send-file-in-workspace",
        description="send_file of in-workspace files",
        decision_class=DecisionClass.A,
        match=_rule_send_file,
    ),
    Rule(
        id="show-artifact",
        description="show_artifact of an in-workspace text file, or of text it is given",
        decision_class=DecisionClass.A,
        match=_rule_show_artifact,
    ),
    Rule(
        id="steering-proposal",
        description="propose_steering_edit parks a diff for the user; writes nothing",
        decision_class=DecisionClass.A,
        match=_rule_steering_proposal,
    ),
    Rule(
        id="schedule-proposal",
        description="schedule_propose parks a draft for the user; schedule_list reads the jobs",
        decision_class=DecisionClass.A,
        match=_rule_schedule_tools,
    ),
    Rule(
        id="task-list",
        description="task_list updates the session's own task list; touches no file or host",
        decision_class=DecisionClass.A,
        match=_rule_task_list,
    ),
    Rule(
        id="ask-user",
        description="ask_user asks the person; the question is the one prompt",
        decision_class=DecisionClass.A,
        match=_rule_ask_user,
    ),
    Rule(
        id="consult",
        description="consult asks the brain or validator a question; writes nothing",
        decision_class=DecisionClass.A,
        match=_rule_consult,
    ),
    Rule(
        id="exit-plan-mode",
        description="exit_plan_mode puts the plan in front of the user; the review is the prompt",
        decision_class=DecisionClass.A,
        match=_rule_exit_plan_mode,
    ),
    Rule(
        id="session-search",
        description="session_search reads the local index of this workspace's earlier sessions",
        decision_class=DecisionClass.A,
        match=_rule_session_search,
    ),
    Rule(
        id="delegate-job",
        description="delegate_output and delegate_stop touch only this session's own workers",
        decision_class=DecisionClass.A,
        match=_rule_delegate_job,
    ),
    Rule(
        id="delegate-research",
        description="read-only delegate(kind='research') spawns an inspection worker",
        decision_class=DecisionClass.A,
        match=_rule_delegate_research,
    ),
    Rule(
        id="shell-job",
        description="shell_job_output, wait_for and shell_job_stop touch only this session's "
        "own jobs",
        decision_class=DecisionClass.A,
        match=_rule_shell_job,
    ),
    Rule(
        id="tool-search",
        description="tool_search loads MCP tool definitions; touches no file, host or server",
        decision_class=DecisionClass.A,
        match=_rule_tool_search,
    ),
    Rule(
        id="load-skill",
        description="load_skill attaches a discovered skill's instructions; writes nothing",
        decision_class=DecisionClass.A,
        match=_rule_load_skill,
    ),
    # GitHub reads have no path or host metadata. A host on the request
    # would be Class C under the default network deny, and a path would
    # be Class A via in-workspace-edit. The grant is the tool name.
    Rule(
        id="github-read",
        description="GitHub read tools are class A",
        decision_class=DecisionClass.A,
        match=lambda req, _b: req.tool_name in GITHUB_READ_TOOLS,
    ),
    # The ask floor is terminal by design (TD-4808): every specific grant
    # above — memory writes, in-workspace edits, desktop capture — keeps
    # its deliberate class, and the floor only catches calls no rule spoke
    # for.  Before this, ``side_effect_class`` was advisory metadata the
    # classifier never read.
    Rule(
        id="side-effect-ask-floor",
        description="tool declares side_effect_class 'ask' — never model-granted A",
        decision_class=DecisionClass.B,
        match=lambda req, _b: req.side_effect_class == "ask",
    ),
)


# ── Classifier ─────────────────────────────────────────────────────────


class DecisionClassifier:
    """Evaluates the static rule table over a proposed tool call.

    Usage::

        boundary = Boundary(workspace_root=Path("/work/proj"))
        classifier = DecisionClassifier(boundary)
        decision = classifier.classify(
            DecisionRequest(tool_name="fs_edit", writes=(Path("/work/proj/src/a.py"),),
                            is_mutation=True)
        )
        assert decision.decision_class is DecisionClass.A
        assert decision.rule.id == "in-workspace-edit"

    Unambiguous cases return a classification naming the rule that fired;
    ambiguous ones return a classification with ``decision_class is None``
    so the worker-tier classifier (TD-703) can decide, defaulting to B.
    """

    def __init__(self, boundary: Boundary) -> None:
        self.boundary = boundary

    def classify(self, request: DecisionRequest) -> Classification:
        """Classify *request* against the rule table.

        Returns:
            A :class:`Classification` naming the first firing rule, or one
            with ``decision_class``/``rule`` as ``None`` if no rule fired.
        """
        token = _SEEN.set(_Seen())
        try:
            return self._classify(request)
        finally:
            _SEEN.reset(token)

    def _classify(self, request: DecisionRequest) -> Classification:
        for rule in RULE_TABLE:
            if rule.match(request, self.boundary):
                allowed = rule.allowed_by(request, self.boundary) if rule.allowed_by else ()
                named = f" ({', '.join(allowed)})" if allowed else ""
                return Classification(
                    decision_class=rule.decision_class,
                    rule=rule,
                    reason=f"[{rule.id}] {rule.description}{named}",
                    allowed_by=allowed,
                )
        return Classification(decision_class=None, rule=None, reason="no rule fired")
