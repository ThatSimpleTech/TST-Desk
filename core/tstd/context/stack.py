"""Build the ``instruction_stack`` protocol event from assembled steering.

TD-506: counts are available via ``get_instruction_stack``.  This module
builds the daemon event payload from an ``AssembledSteering``; the daemon
answers the query with it (TD-1201) and the loop pushes it again whenever
steering reloads mid-session (TD-509).
"""

from __future__ import annotations

from tstd.protocol import (
    ImportedFile,
    InstructionStack,
    InstructionStackEntry,
    MemoryStackEntry,
    SkillStackEntry,
)

from .assembler import AssembledSteering
from .imports import ImportDirective
from .memory_loader import MemoryFile, MemoryLoad, memory_tokens
from .skills import Skill


def _flatten_imports(directives: tuple[ImportDirective, ...]) -> list[ImportedFile]:
    """Flatten the import tree, keeping ``depth`` so the UI can re-nest it."""
    flat: list[ImportedFile] = []
    for directive in directives:
        flat.append(
            ImportedFile(
                path=str(directive.path),
                depth=directive.depth,
                issue=directive.issue,
            )
        )
        flat.extend(_flatten_imports(directive.imports))
    return flat


def _memory_entries(files: tuple[MemoryFile, ...]) -> list[MemoryStackEntry]:
    return [
        MemoryStackEntry(
            path=entry.relative.as_posix(),
            tokens=memory_tokens(entry.text),
            reason=entry.reason,
        )
        for entry in files
    ]


def _skill_entries(
    skills: tuple[Skill, ...] | list[Skill] | None,
    loaded_names: frozenset[str] | set[str] | None,
) -> list[SkillStackEntry]:
    if not skills:
        return []
    loaded = loaded_names or set()
    return [
        SkillStackEntry(
            name=skill.name,
            description=skill.description,
            source=skill.source,
            loaded=skill.name in loaded,
            tokens=skill.tokens,
            ignored_keys=list(skill.ignored_keys),
            user_only=skill.user_only,
        )
        for skill in skills
    ]


def build_instruction_stack(
    session_id: str,
    steering: AssembledSteering,
    seq: int = 1,
    *,
    last_cached_tokens: int | None = None,
    last_prompt_tokens: int | None = None,
    cache_observed: bool = False,
    memory: MemoryLoad | None = None,
    skills: tuple[Skill, ...] | list[Skill] | None = None,
    loaded_skill_names: frozenset[str] | set[str] | list[str] | None = None,
) -> InstructionStack:
    """Build the ``instruction_stack`` event for *steering*.

    Each resolved source becomes an ``InstructionStackEntry`` carrying
    its path, precedence label, token count with method, warnings, and
    activity.  The event's totals cover active sources only — inactive
    rules are not in the prompt and cost nothing.  ``last_cached_tokens``
    is the most recent provider-reported cache figure, ``last_prompt_tokens``
    the whole prompt of that call, and
    ``cache_observed`` says whether any call has come back to report one;
    the caller supplies them, this module never derives any.  Deriving
    a cache figure from the stack it is describing is precisely the
    circular claim TD-1811 exists to prevent — a stable prefix is not
    evidence a provider reused it.
    """
    entries = [
        InstructionStackEntry(
            path=str(source.path),
            precedence=source.precedence.label,
            active=source.active,
            tokens=source.token_count.count,
            token_method=source.token_count.method,
            warnings=list(source.warnings),
            subtree=source.subtree,
            is_fallback=source.is_fallback,
            shadowed_path=(str(source.shadowed_path) if source.shadowed_path is not None else None),
            applies_to=list(source.applies_to) if source.applies_to is not None else None,
            imports=_flatten_imports(source.imports),
        )
        for source in steering.sources
    ]
    return InstructionStack(
        seq=seq,
        session_id=session_id,
        sources=entries,
        total_tokens=steering.total_tokens.count,
        token_method=steering.total_tokens.method,
        last_cached_tokens=last_cached_tokens,
        last_prompt_tokens=last_prompt_tokens,
        cache_observed=cache_observed,
        memory=_memory_entries(memory.files) if memory is not None else [],
        memory_dropped=_memory_entries(memory.dropped) if memory is not None else [],
        memory_placeholder=memory is None or memory.block is None,
        skills=_skill_entries(
            skills,
            frozenset(loaded_skill_names) if loaded_skill_names is not None else None,
        ),
    )
