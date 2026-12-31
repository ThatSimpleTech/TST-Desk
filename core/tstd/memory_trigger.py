"""Run distill when a chat has been quiet or on End session (TD-2302).

A quit asks for nothing: the answer was nearly always cut off, and paid for
(TD-5581). The proposal waits in the chat's log until the person answers it,
also after a restart. Unchanged memory yields no event.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from . import folder_trust
from .config import ModelConfig
from .held_folder import leads_out, not_through
from .instruction_text import read_instructions
from .memory_distill import (
    DistillProposal,
    DistillProvider,
    DistillTurn,
    MemoryChange,
    distill_session,
    memory_basename,
)
from .memory_store import memory_dir, memory_max_lines, replace_memory_file
from .note_merge import onto
from .protocol import (
    DaemonEvent,
    MemoryFileDiff,
    MemoryFileEdit,
    MemoryProposal,
    MemoryProposalDecision,
    TurnComplete,
)
from .provider import content_as_text
from .session import Session


class NoteUnreadableError(Exception):
    """The note file there is text in a form nobody can tell (TD-5605)."""


@dataclass(frozen=True)
class DistillEmit:
    """A proposal ready to park and broadcast."""

    proposal_id: str
    proposal: DistillProposal
    event: MemoryProposal


def completed_turn_count(session: Session) -> int:
    """Successful user turns in this session's log."""
    return sum(
        1
        for event in session.event_log.all_events
        if isinstance(event, TurnComplete) and not event.failed
    )


def turns_from_conversation(session: Session) -> tuple[DistillTurn, ...]:
    out: list[DistillTurn] = []
    for msg in session.conversation:
        text = content_as_text(msg.content)
        if msg.role not in {"user", "assistant"} or not text:
            continue
        out.append(DistillTurn(msg.role, text))
    return tuple(out)


def proposal_event(session_id: str, proposal_id: str, proposal: DistillProposal) -> MemoryProposal:
    return MemoryProposal(
        session_id=session_id,
        proposal_id=proposal_id,
        files=[
            MemoryFileDiff(
                action=change.action,
                path=change.relative.as_posix(),
                diff=change.diff,
                before=change.before,
                after=change.after,
            )
            for change in proposal.changes
        ],
        seq=1,
    )


def open_proposal(events: Sequence[DaemonEvent]) -> DistillEmit | None:
    """The proposal in a chat's log that waits for an answer (TD-5581).

    The last one: a newer one takes the older one's place on the screen too.
    """
    decided: set[str] = set()
    for event in reversed(events):
        if isinstance(event, MemoryProposalDecision):
            decided.add(event.proposal_id)
        elif isinstance(event, MemoryProposal):
            if event.proposal_id in decided:
                return None
            changes = tuple(
                MemoryChange(f.action, Path(f.path), f.before, f.after, f.diff) for f in event.files
            )
            return DistillEmit(event.proposal_id, DistillProposal(changes), event)
    return None


def notes_home(session: Session) -> str:
    """The folder whose notes *session* reads for a proposal and writes.

    For a chat with its own copy of a project that is the project: the copy
    goes when the chat is closed, and the notes went with it (TD-5581).
    """
    return session.workspace_path if session.worktree is None else session.worktree.project


async def distill_if_due(
    session: Session,
    provider: DistillProvider,
    config: ModelConfig,
) -> DistillEmit | None:
    """Distill when the session had a completed turn and memory changed.

    Does not write. ``None`` means skip the proposal event.
    """
    if completed_turn_count(session) < 1:
        return None
    result = await distill_session(
        notes_home(session),
        turns_from_conversation(session),
        provider,
        config,
        session.cost_tracker,
    )
    if result is None:
        return None
    proposal_id = str(uuid.uuid4())
    return DistillEmit(
        proposal_id=proposal_id,
        proposal=result,
        event=proposal_event(session.id, proposal_id, result),
    )


def _onto(now: str | None, before: str, after: str) -> str:
    """*now* with what *before* -> *after* changes.

    A proposal can wait for long, and two chats of one project each have
    theirs: what was written since stays (TD-5581).
    """
    return after if now is None or now == before else onto(now, before, after)


def _write_note(root: Path, change: MemoryChange, after: str, max_lines: int) -> Path | None:
    """Put one accepted change into the project's notes; the file, or None if nothing was there."""
    path = root / change.name
    if leads_out(path, root.parent.parent):
        raise NoteUnreadableError(not_through(path, root.parent.parent))
    try:
        # Also one an editor saved in Windows-1252; it is written as UTF-8.
        now = read_instructions(path) if path.is_file() else None
    except UnicodeDecodeError as e:
        raise NoteUnreadableError(
            f"{path.name} is not saved as UTF-8 text, so the note could not be added to it. "
            "Nothing was changed. Save it as UTF-8 in your editor, then accept the note again."
        ) from e
    text = _onto(now, change.before or "", after)
    if not text:
        if now is None:
            return None
        path.unlink()
        return path
    # The card showed what changes, not the whole file: it is trusted only if
    # the rest was, or the file is new (as in ``write_steering_file``).
    seen = now is None or folder_trust.allows_file(root.parent.parent, "memory", path)
    replace_memory_file(path, text, max_lines, by_user=seen)
    return path


async def apply_proposal(
    workspace: str | Path,
    proposal: DistillProposal,
    session: object,
) -> list[Path]:
    """Write accepted changes through the memory store, not ``fs_write``."""
    root = memory_dir(workspace)
    max_lines = memory_max_lines(session)
    written: list[Path] = []
    for change in proposal.changes:
        after = "" if change.action == "delete" else change.after or ""
        path = await asyncio.to_thread(_write_note, root, change, after, max_lines)
        if path is not None:
            written.append(path)
    return written


async def apply_edits(
    workspace: str | Path,
    proposal: DistillProposal,
    files: Sequence[MemoryFileEdit],
    session: object,
) -> list[Path]:
    """Write the edited bytes, not the original proposal (TD-2403).

    Empty content is a delete. Paths that were not in the parked
    proposal, or that fail the memory-basename rules, are dropped.
    """
    changes = {change.name: change for change in proposal.changes}
    root = memory_dir(workspace)
    max_lines = memory_max_lines(session)
    written: list[Path] = []
    for edit in files:
        name = memory_basename(edit.path)
        # Taken out, so a second edit of the same file is dropped.
        change = changes.pop(name, None) if name is not None else None
        if change is None:
            continue
        path = await asyncio.to_thread(_write_note, root, change, edit.content, max_lines)
        if path is not None:
            written.append(path)
    return written
