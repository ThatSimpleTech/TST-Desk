"""Cache-aware prompt assembly (TD-305).

Assembles the system prompt in the stable-prefix order from spec §4.5:

    [1]  TST Desk base system prompt  ← never changes
    [1b] Workspace root (absolute)    ← constant for the session (TD-1810)
    [2]  Steering block (resolved)    ← changes only when files change
    [2b] Room of one reply (TD-5557)  ← changes only with the model or its setting
         Scratch folder (one line)    ← constant for the chat (TD-5479)
    [3]  Memory block (relevant)      ← changes between sessions
    [4]  Workspace manifest           ← changes as files change
    [5]  Conversation                 ← appended by the loop, per turn

Blocks 1-2 are the provider prefix-cache target: on a long session they
are the difference between full-price and cache-read pricing on the
brain tier.  The assembler therefore returns, alongside the full text,
a SHA-256 of the
prefix and its token count, so tests and logs can assert that the
prefix stayed byte-identical across turns.

Within a turn the whole system message has to hold, not only blocks
1-2 (TD-5194).  A local OpenAI-compatible server with a prompt cache
reuses the prompt up to the first byte that differs from its last
request, and the system message comes first: a manifest that gained the
file a tool just wrote made every later call of the turn re-read the
whole conversation.  :class:`TurnPrompts` keeps each tier's assembled
prompt for the rest of the turn; the next turn assembles afresh.

Per-tier composition (spec §4.6, TD-508) is delegated to
:func:`assemble_for_tier_sync`; this module adds the base prompt, the
memory placeholder, and the prefix hash on top.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from ..output_cap import reply_room_words
from ..router import TierName
from ..scratch import prompt_line, scratch_dir
from .assembler import AssembledSteering, newly_matched_rules
from .manifest import ManifestConfig, WorkspaceManifest
from .skills import list_workspace_skills, render_loaded_skills, render_skill_catalog
from .tier import TierContextConfig, assemble_for_tier_sync
from .tokens import heuristic_count

#: Block [1] — the TST Desk base system prompt. Never changes.  Every
#: tier gets it, the delegate worker included, so the file-change rule
#: (TD-5009) and the reply-language rule (TD-5467) live here rather than
#: in a per-call preamble.
BASE_SYSTEM_PROMPT = (
    "You are TST Desk, a local agent workspace that plans, edits, and "
    "verifies work in the user's repository. Follow the steering "
    "instructions below, use the provided tools, and report concisely. "
    "Reply in the language the user writes in, even deep into a long task. "
    "When you need the public web, fire several web_search queries in one "
    "turn (different angles), web_fetch the two or three best URLs, then "
    "answer from those pages. Do not stop at snippets. "
    "Create or change file contents with fs_edit (exact replacement) or "
    "fs_write (a new or whole file), not with shell redirects, heredocs, "
    "tee, sed -i or inline scripts, which skip the diff view and review. "
    "The shell is fine for deleting, moving or renaming files, formatters, "
    "code generators and package managers. "
    "Search file contents with fs_grep and find files with fs_list globs "
    "(src/**/*.ts), not shell grep, rg, find or ls: they run without asking. "
    "Finish well: list what done means; write a runnable first version early; "
    "check it for real (tests, build, run it; for anything visual, look at a "
    "screenshot with fs_read); fix and recheck, but never send, pay or import "
    "twice to prove it; end with the result: what you made or found, what does "
    "not work or is missing, and what you need from the user."
)

#: Block [3] placeholder until the memory story lands (spec §5).  Keeps
#: the memory slot positionally stable in the prompt so a real memory
#: block can slot in without reordering the cache prefix.
MEMORY_PLACEHOLDER = "<!-- memory: none loaded for this session -->"

#: Opening label of block [1b].  Exposed so callers can find the one line
#: that *states* the root: the path itself also occurs in the block's worked
#: example, and as the head of a longer path in every steering provenance
#: comment, so counting occurrences of the path answers a different
#: question.  Label plus root is the statement; the label alone is not.
WORKSPACE_ROOT_LABEL = "Workspace root:"

#: Block [1b] — the workspace root (TD-1810).  ``fs_*`` tools accept a
#: workspace-relative or absolute path; the guard joins the relative form
#: to this root.  The worked example is spelled out rather than implied.
#:
#: The resolution rule is stated as a rule, not as a claim about what the
#: rest of the prompt contains.  Only the brain tier is given the
#: workspace manifest (``tier.py``), so a block asserting that workspace
#: files *are listed* relative to the root would be false on the worker
#: and the validator, which get no listing at all.  The same bytes go to
#: every tier — that shared head is the point of the position — so the
#: sentence has to be true without knowing which blocks follow it.
_WORKSPACE_ROOT_TEMPLATE = (
    "{label} {root}\n"
    "That is an absolute path on this machine. A path written relative to "
    'the workspace is joined to it: "src/app.py" means "{root}/src/app.py". '
    "Pass either form to tools. A path that walks above this root is refused."
)

#: Characters that may not appear in a stated root.  ``\n`` ends the label
#: line early and silently re-reads the tail of the path as prose, which
#: breaks the feature without breaking anything visibly; ``\r`` does the
#: same on the consumer's side.  The rest are non-printing characters that
#: a model, a log line, or the inspector may render, strip, or normalise
#: differently, so a root containing one could not be shown to equal the
#: root the path guard enforces.  C0 (tab included), DEL, C1 \u2014 which carries
#: U+0085 NEL, a line break to anything that follows Unicode UAX-14 \u2014 and the
#: Unicode line and paragraph separators.
_FORBIDDEN_ROOT_CHARS = (
    frozenset(chr(code) for code in range(0x20))
    | frozenset(chr(code) for code in range(0x7F, 0xA0))
    | {"\u2028", "\u2029"}
)


def workspace_root_block(workspace_path: str | Path) -> str:
    """Render block [1b]: the absolute workspace root, stated once.

    The root is rendered resolved and with POSIX separators for the same
    reason the manifest renders its entries that way (TD-1406): the model
    concatenates the two, and on Windows a backslash root would also have
    to survive JSON string escaping inside a tool-call argument.

    Args:
        workspace_path: Path to the workspace root.  Resolved, so a
            relative or symlinked path still yields the canonical root
            the path guard will accept.

    Returns:
        The rendered block text.

    Raises:
        ValueError: If the resolved root contains a control character.
            Refusing is deliberate.  Escaping would put a string in the
            prompt that is not the path, and emitting anyway is the one
            outcome with no symptom: the model would read a truncated
            root, join it with a listed entry, and hand the path guard an
            absolute path that points somewhere else.  A workspace root
            that cannot be stated verbatim cannot be stated at all, and
            §6 forbids the silent failure.
    """
    root = Path(workspace_path).resolve().as_posix()
    offenders = sorted(_FORBIDDEN_ROOT_CHARS.intersection(root))
    if offenders:
        codepoints = ", ".join(f"U+{ord(ch):04X}" for ch in offenders)
        raise ValueError(
            f"workspace root contains control characters ({codepoints}) and "
            "cannot be stated in the system prompt; rename or relocate the "
            "workspace directory"
        )
    return _WORKSPACE_ROOT_TEMPLATE.format(label=WORKSPACE_ROOT_LABEL, root=root)


@dataclass(frozen=True)
class AssembledPrompt:
    """The assembled system prompt plus its cache-prefix fingerprint.

    Attributes:
        tier: The tier this prompt was assembled for.
        text: The full system prompt - blocks 1-4 in stable-prefix
            order, ready to be placed before the conversation.
        prefix: Blocks 1-2 (base + workspace root + steering) - the
            provider prefix-cache target.
        prefix_hash: SHA-256 of *prefix*.
        prefix_tokens: Heuristic token count of the whole *prefix* — the
            base prompt and block [1b] included.  This is the cache
            figure, not the cost of the user's steering files; read
            *steering_tokens* for that.
        steering_tokens: Heuristic token count of the steering block
            alone, or 0 for a tier that received no steering.  Split out
            because the two numbers answer different questions and the
            prefix figure answers the steering one wrongly: block [1b] is
            session-constant machinery, not something the user wrote.
        steering: The underlying :class:`AssembledSteering` from the
            context assembler.  Carried so the loop can emit the
            instruction stack and detect steering changes (TD-509).
        has_skills: The user has skills the model may load: the brain's
            prompt lists them, and the call offers ``load_skill`` (TD-5595).
    """

    tier: TierName
    text: str
    prefix: str
    prefix_hash: str
    prefix_tokens: int
    steering_tokens: int
    steering: AssembledSteering
    has_skills: bool = False

    def for_replies_of(self, max_output_tokens: int) -> str:
        """*text* with what one reply may hold (TD-5557), for the agent that runs the turn.

        The words follow the prefix that chats in one workspace share, ahead of the chat's
        own scratch line. They are put in here and not when the prompt is assembled, so
        that a turn that moves to a model with another limit keeps every other byte.
        """
        return (
            f"{self.prefix}\n\n{reply_room_words(max_output_tokens)}{self.text[len(self.prefix) :]}"
        )


class PromptAssembler:
    """Assembles the per-tier system prompt in stable-prefix order.

    Wraps :func:`assemble_for_tier_sync` (TD-508) with the base prompt,
    a memory placeholder for the brain tier, and the workspace manifest.
    The last assembled prompt is kept on ``last_assembled`` so tests and
    the loop can observe prefix stability across turns.
    """

    def __init__(
        self,
        workspace_path: str | Path,
        *,
        home_dir: str | Path | None = None,
        manifest_config: ManifestConfig | None = None,
        tier_config: TierContextConfig | None = None,
        claude_global_fallback: bool = False,
        scratch_id: str | None = None,
    ) -> None:
        """Create an assembler bound to *workspace_path*.

        Args:
            workspace_path: Path to the workspace root.
            home_dir: Override home directory (test seam).
            manifest_config: Optional manifest limits (depth/caps).
            tier_config: Optional per-tier context config override.
            claude_global_fallback: Pass ``config.steering`` through.
                Default false matches the shipped config (TD-4845).
            scratch_id: The chat whose scratch folder the prompt names
                (TD-5479), or ``None`` for no such line.
        """
        self._workspace = Path(workspace_path)
        self._scratch_id = scratch_id
        self._home_dir = home_dir
        self._manifest = WorkspaceManifest(manifest_config or ManifestConfig())
        self._tier_config = tier_config
        self._claude_global_fallback = claude_global_fallback
        self.last_assembled: AssembledPrompt | None = None

    def for_workspace(self, workspace_path: str | Path) -> PromptAssembler:
        """The same assembler bound to another root (TD-5126).

        A delegate child in its own git worktree is told that root, and
        reads its steering there: the root its tools are bound to.
        """
        twin = PromptAssembler(
            workspace_path,
            home_dir=self._home_dir,
            tier_config=self._tier_config,
            claude_global_fallback=self._claude_global_fallback,
            scratch_id=self._scratch_id,
        )
        twin._manifest = self._manifest
        return twin

    def invalidate_manifest(self) -> None:
        """Read the workspace map afresh at the next assembly (TD-5194).

        The loop calls this as a turn starts: the map is then sent
        unchanged for the whole turn, so it must not be one the debounce
        kept from before the last turn's writes.
        """
        self._manifest.invalidate(self._workspace)

    async def assemble(
        self,
        tier: TierName,
        *,
        task: str | None = None,
        matched_paths: set[str] | None = None,
        memory: str | None = None,
        project_context: str | None = None,
        diff: str | None = None,
        test_output: str | None = None,
        approved_imports: frozenset[Path] = frozenset(),
        denied_imports: frozenset[Path] = frozenset(),
        loaded_skills: list[str] | None = None,
    ) -> AssembledPrompt:
        """Assemble the system prompt for *tier*.

        Runs the filesystem work in a worker thread so the event loop
        is never blocked (AGENTS.md §6).
        """
        return await asyncio.to_thread(
            self.assemble_sync,
            tier,
            task=task,
            matched_paths=matched_paths,
            memory=memory,
            project_context=project_context,
            diff=diff,
            test_output=test_output,
            approved_imports=approved_imports,
            denied_imports=denied_imports,
            loaded_skills=loaded_skills,
        )

    def assemble_sync(
        self,
        tier: TierName,
        *,
        task: str | None = None,
        matched_paths: set[str] | None = None,
        memory: str | None = None,
        project_context: str | None = None,
        diff: str | None = None,
        test_output: str | None = None,
        approved_imports: frozenset[Path] = frozenset(),
        denied_imports: frozenset[Path] = frozenset(),
        loaded_skills: list[str] | None = None,
    ) -> AssembledPrompt:
        """Synchronous variant of :meth:`assemble` (tests, CLI)."""
        # The brain tier carries the workspace manifest; others don't.
        manifest_text: str | None = None
        if tier == "brain":
            manifest_text = self._manifest.build(self._workspace).text

        # Brain always occupies the memory slot. Empty load keeps the
        # placeholder (TD-2201); a selected set replaces it.
        memory_block: str | None
        if tier == "brain":
            memory_block = memory if memory is not None else MEMORY_PLACEHOLDER
        else:
            memory_block = None

        context = assemble_for_tier_sync(
            tier,
            workspace_path=self._workspace,
            home_dir=self._home_dir,
            task=task,
            matched_paths=matched_paths,
            manifest_text=manifest_text,
            memory=memory_block,
            project_context=project_context if tier == "brain" else None,
            diff=diff,
            test_output=test_output,
            config=self._tier_config,
            approved_imports=approved_imports,
            denied_imports=denied_imports,
            claude_global_fallback=self._claude_global_fallback,
        )

        # Stable-prefix order: base, then the workspace root, then the
        # tier blocks in TD-508's insertion order (steering → memory →
        # manifest for brain; steering → task → relevant files for
        # worker; steering → diff → test output for validator).
        #
        # The root sits ahead of steering, not after it (TD-1810).  It is
        # constant for the session, and steering is the earliest block
        # that can change mid-session (a reload, TD-509) — anything after
        # a changed byte is re-tokenised, so the root would pay for every
        # steering edit if it followed.  Every tier gets it: the worker
        # calls the same fs_* tools, and a per-tier position would split
        # the base+root prefix the tiers currently share.
        root_block = workspace_root_block(self._workspace)
        steering_block = context.blocks.get("steering")
        prefix_parts = [BASE_SYSTEM_PROMPT, root_block]
        if steering_block is not None:
            prefix_parts.append(steering_block)
        prefix = "\n\n".join(prefix_parts)

        # Skills sit after the cache prefix (TD-4502) and must not enter
        # prefix_hash. Brain gets the catalog + loaded bodies; worker gets
        # already-loaded bodies so an active skill never vanishes after handoff.
        skill_parts: list[str] = []
        names = loaded_skills if loaded_skills is not None else []
        catalog = ""
        if tier in ("brain", "worker"):
            discovered = list_workspace_skills(
                self._workspace,
                self._home_dir,
                claude_global_fallback=self._claude_global_fallback,
            )
            catalog = render_skill_catalog(discovered)
            if catalog and tier == "brain":
                skill_parts.append(catalog)
            bodies = render_loaded_skills(discovered, names)
            if bodies:
                skill_parts.append(bodies)

        # The scratch line (TD-5479) is constant for the chat but differs
        # between chats, so it follows the prefix that chats in one
        # workspace share.
        scratch_parts: list[str] = []
        if self._scratch_id is not None:
            scratch_parts.append(prompt_line(scratch_dir(self._workspace, self._scratch_id)))
        after_prefix = [block for key, block in context.blocks.items() if key != "steering"]
        parts = prefix_parts + scratch_parts + skill_parts + after_prefix
        text = "\n\n".join(parts)
        prefix_hash = hashlib.sha256(prefix.encode("utf-8")).hexdigest()

        # Counted separately, not derived by subtraction: the prefix is
        # joined with separators, so prefix minus base minus root is off by
        # the joins, and a figure that is nearly right is the failure mode
        # this split exists to remove.
        steering_tokens = heuristic_count(steering_block).count if steering_block else 0

        assembled = AssembledPrompt(
            tier=tier,
            text=text,
            prefix=prefix,
            prefix_hash=prefix_hash,
            prefix_tokens=heuristic_count(prefix).count,
            steering_tokens=steering_tokens,
            steering=context.steering,
            has_skills=bool(catalog),
        )
        self.last_assembled = assembled
        return assembled


@dataclass(frozen=True)
class TurnPrompt:
    """One tier's system prompt, kept for the rest of a turn (TD-5194).

    Attributes:
        assembled: What the turn's first call of this tier was sent.
        memory: The memory block it was assembled with, or ``None``.
        project_context: The pinned project context it carried, or ``None``.
        loaded_skills: The skills whose bodies it carries, in order.
    """

    assembled: AssembledPrompt
    memory: str | None
    project_context: str | None
    loaded_skills: tuple[str, ...]


class TurnPrompts:
    """The system prompt each tier is sent for the rest of one turn (TD-5194).

    Made fresh at every turn's start.  A tier's first call of the turn
    assembles its prompt and keeps it here; every later call of that tier
    resends the same text, so the request differs from the last one only
    after the conversation it already sent.  Files the turn writes,
    steering or memory edited mid-turn, and new skills on disk reach the
    prompt at the next turn.

    Two changes still rebuild it mid-turn, because the turn needs them on
    its next call: a path-scoped rule whose globs match a file the turn
    touched (TD-503), and a skill loaded mid-turn, by ``load_skill``
    (TD-4502) or by a message sent mid-turn (TD-5160), whose body lives
    in the prompt.  Each costs one re-read of the prompt, once.
    """

    def __init__(self) -> None:
        self._by_tier: dict[TierName, TurnPrompt] = {}

    def reuse(
        self,
        tier: TierName,
        *,
        touched_paths: set[str],
        loaded_skills: Iterable[str],
    ) -> TurnPrompt | None:
        """The prompt *tier* keeps for this turn, or ``None`` to assemble.

        ``None`` when this turn has not assembled one for *tier* yet, when
        the loaded skills changed, or when a touched path now matches a
        scoped rule the kept prompt left out.
        """
        kept = self._by_tier.get(tier)
        if kept is None or kept.loaded_skills != tuple(loaded_skills):
            return None
        if newly_matched_rules(kept.assembled.steering, touched_paths):
            return None
        return kept

    def keep(
        self,
        tier: TierName,
        assembled: AssembledPrompt,
        *,
        memory: str | None,
        project_context: str | None,
        loaded_skills: Iterable[str],
    ) -> None:
        """Keep *assembled* as *tier*'s prompt for the rest of the turn."""
        self._by_tier[tier] = TurnPrompt(
            assembled=assembled,
            memory=memory,
            project_context=project_context,
            loaded_skills=tuple(loaded_skills),
        )
