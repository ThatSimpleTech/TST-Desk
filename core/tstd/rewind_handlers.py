"""The daemon's side of "Restore files to here" (TD-5125).

``preview_restore_files`` answers this connection with the files and diff a
restore would undo; ``restore_files`` restores what the person saw and logs
``files_restored`` so every window (and a phone) shows it. Both name the user
turn by its ``user_turn`` id, found in the session's own log: the window never
supplies a seq or a commit.

What the undo store has a point for goes back from there, whatever changed it
(TD-5585, :mod:`tstd.undo_plan`), and such a restore can be taken back in the
same way. For an older message the session branch still knows the agent's own
file edits (:mod:`tstd.file_rewind`).
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING

from .file_rewind import RewindError, apply_rewind, plan_rewind
from .logging import get_logger, redact_secrets
from .protocol import (
    FilesRestored,
    FilesRestorePreview,
    PreviewRestoreFiles,
    RestoreFileEntry,
    RestoreFiles,
    RestoreGitState,
    RestoreLeftOut,
    UserTurn,
    build_error,
)
from .restore_diff import is_name_only
from .undo_calls import Anchor
from .undo_plan import GONE, Repository, UndoDone, UndoFile, apply_undo, plan_undo

if TYPE_CHECKING:
    from .session import Session

log = get_logger("tstd.rewind")

# One restore per session at a time: a second click from another window
# waits, then finds the first one's commit and is told the preview is stale.
_locks: dict[str, asyncio.Lock] = {}

_REFUSALS: dict[str, str] = {
    "turn_in_progress": "Files can be restored when the turn ends.",
    "turn_not_found": "That message isn't in this session's history any more.",
    "rewind_autonomy": "Files can be restored when the unattended run is over.",
    "rewind_run_unknown": (
        "TST Desk kept no copy of the files at this message, so there is nothing to restore "
        "them from. The run's own branch in git has what the agent did."
    ),
    "rewind_grok": (
        "Grok changes files with its own tools, and TST Desk kept no copy of the files at this "
        "message, so there is nothing to restore them from."
    ),
}

_CHANGES = {"added": "delete", "removed": "recreate", "changed": "modify"}


def _refusal(msg: PreviewRestoreFiles | RestoreFiles, code: str, message: str = "") -> str:
    return build_error(
        code,
        message or _REFUSALS.get(code, code),
        session_id=msg.session_id,
        in_reply_to=msg.type,
    )


def _turn_seq(session: Session, turn_id: str) -> int | None:
    """The seq of the ``user_turn`` the window's row stands for."""
    for event in session.event_log.all_events:
        if isinstance(event, UserTurn) and event.turn_id == turn_id:
            return event.seq
    return None


def _run_goes_on(session: Session) -> bool:
    """Whether an unattended run isn't over: between two of its steps no turn is open."""
    return (
        session.autonomy
        and session.charter is not None
        and session.autonomy_stop_reason is None
        and bool(session.VALID_TRANSITIONS.get(session.state))
    )


def _check(session: Session, msg: PreviewRestoreFiles | RestoreFiles) -> str | int:
    """The turn's seq, or the code of why the session can't restore now."""
    if session.turn_in_flight:
        return "turn_in_progress"
    if _run_goes_on(session):
        return "rewind_autonomy"
    seq = _turn_seq(session, msg.turn_id)
    return "turn_not_found" if seq is None else seq


async def _anchor(
    session: Session, msg: PreviewRestoreFiles | RestoreFiles, seq: int
) -> Anchor | None:
    """Where the undo store has what the request is about; None: it doesn't know the message."""
    if msg.undoes is None:
        return await session.undo.anchor(seq) if session.undo is not None else None
    for event in session.event_log.all_events:
        if event.seq == msg.undoes and isinstance(event, FilesRestored) and session.undo:
            if event.undo_point is None:
                break
            anchor = await session.undo.anchor_at(event.root, event.undo_point)
            if anchor is not None:
                return anchor
    raise GONE


def _check_branch(session: Session) -> None:
    """Refuse where the session branch can't know the message either."""
    if session.engine == "grok":
        raise RewindError("rewind_grok", _REFUSALS["rewind_grok"])
    if session.autonomy and session.charter is not None:  # it is on a branch of its own
        raise RewindError("rewind_run_unknown", _REFUSALS["rewind_run_unknown"])


#: The branch never knew the message.
_NOT_THE_BRANCHS = {"rewind_grok", "rewind_run_unknown", "rewind_unavailable", "rewind_predates"}


def _truer(session: Session, seq: int, e: RewindError) -> RewindError:
    """Where the undo had the message once, "it is gone" says more than why git has nothing."""
    had = session.undo is not None and session.undo.had(seq)
    return GONE if had and e.code in _NOT_THE_BRANCHS else e


async def preview_restore(session: Session, msg: PreviewRestoreFiles) -> str:
    """Answer with what restoring to ``msg.turn_id`` would change. Writes nothing."""
    seq = _check(session, msg)
    if isinstance(seq, str):
        return _refusal(msg, seq)
    try:
        anchor = await _anchor(session, msg, seq)
        if anchor is not None:
            preview = await _preview_undo(session, msg, seq, anchor)
        else:
            _check_branch(session)
            preview = await _preview_branch(session, msg, seq)
    except RewindError as e:
        e = _truer(session, seq, e)
        return _refusal(msg, e.code, e.message)
    except Exception as e:
        log.exception("restore preview failed", extra={"extra_fields": {"session_id": session.id}})
        return _refusal(msg, "rewind_failed", f"Couldn't work out what to restore: {e}")
    # A direct reply skips the event log's scrub (TD-1405): a diff of a
    # file the agent wrote a key into must not carry it to the window.
    preview.diff = redact_secrets(preview.diff)
    return preview.model_dump_json()


async def _preview_branch(
    session: Session, msg: PreviewRestoreFiles, seq: int
) -> FilesRestorePreview:
    plan = await plan_rewind(Path(session.workspace_path), session.id, seq)
    return FilesRestorePreview(
        session_id=session.id,
        turn_id=msg.turn_id,
        plan_id=plan.plan_id,
        files=[
            RestoreFileEntry(
                path=f.path,
                change=f.change,
                hand_edited=f.hand_edited,
                name_only=is_name_only(f.path),
            )
            for f in plan.files
        ],
        diff=plan.diff,
        diff_truncated=plan.diff_truncated,
    )


async def _preview_undo(
    session: Session, msg: PreviewRestoreFiles, seq: int, anchor: Anchor
) -> FilesRestorePreview:
    plan = await plan_undo(anchor, session.id, seq)
    return FilesRestorePreview(
        session_id=session.id,
        turn_id=msg.turn_id,
        plan_id=plan.plan_id,
        files=[_entry(file) for file in plan.files],
        diff=plan.diff.text,
        diff_truncated=plan.diff.cut,
        covers="project",
        not_covered=[RestoreLeftOut(path=p, why=w) for p, w in sorted(plan.not_covered.items())],
        git_state=[_git_state(repository) for repository in plan.git],
        undoes=msg.undoes,
    )


def _entry(file: UndoFile) -> RestoreFileEntry:
    change = file.change
    return RestoreFileEntry.model_validate(
        {
            "path": change.path,
            "change": _CHANGES[change.how],
            # What can't come back is no tick either, also for a phone that doesn't know `lost`.
            "hand_edited": file.asks or file.lost is not None,
            "kind": change.kind,
            "by": change.by,
            "by_command": change.command,
            "chats": list(change.chats),
            "keeps_others": file.keeps_others,
            "lost": file.lost,
            "name_only": is_name_only(change.path),
        }
    )


def _git_state(repository: Repository) -> RestoreGitState:
    state = repository.state
    return RestoreGitState(
        folder=state.folder,
        by=state.by,
        branch=state.branch[0],
        branch_now=state.branch[1],
        commits=repository.gone,
        commits_back=repository.back,
    )


async def restore_files(session: Session, msg: RestoreFiles) -> str | None:
    """Restore what the preview showed; log ``files_restored``, or answer an error."""
    lock = _locks.setdefault(session.id, asyncio.Lock())
    async with lock:
        seq = _check(session, msg)
        if isinstance(seq, str):
            return _refusal(msg, seq)
        session.folder_busy = "restoring files"
        try:
            anchor = await _anchor(session, msg, seq)
            if anchor is not None:
                restored = await _restore_undo(session, msg, seq, anchor)
            else:
                _check_branch(session)
                restored = await _restore_branch(session, msg, seq)
        except RewindError as e:
            e = _truer(session, seq, e)
            return _refusal(msg, e.code, e.message)
        except Exception as e:
            log.exception("restore failed", extra={"extra_fields": {"session_id": session.id}})
            return _refusal(msg, "rewind_failed", f"Restoring stopped part way: {e}")
        finally:
            session.folder_busy = None
        log.info(
            "files restored to a turn",
            extra={
                "extra_fields": {
                    "session_id": session.id,
                    "turn_seq": seq,
                    "restored": len(restored.restored),
                    "removed": len(restored.removed),
                    "left_alone": len(restored.left_alone),
                    "not_done": len(restored.not_done),
                }
            },
        )
        await session.event_log.add(restored)
        return None


async def _restore_branch(session: Session, msg: RestoreFiles, seq: int) -> FilesRestored:
    result = await apply_rewind(
        Path(session.workspace_path),
        session.id,
        seq,
        turn_id=msg.turn_id,
        plan_id=msg.plan_id,
        include_hand_edited=msg.include_hand_edited,
        log_seq=session.event_log.last_seq,
    )
    return FilesRestored(
        session_id=session.id,
        turn_id=msg.turn_id,
        restored=list(result.restored),
        removed=list(result.removed),
        left_alone=list(result.left_alone),
        lfs_pointers=list(result.pointers),
        root=result.root,
        not_done=[RestoreLeftOut(path=path, why="changed") for path in result.changed],
        seq=1,
    )


async def _restore_undo(
    session: Session, msg: RestoreFiles, seq: int, anchor: Anchor
) -> FilesRestored:
    done: UndoDone = await apply_undo(
        *(anchor, session.id, seq, msg.plan_id),
        ticked=msg.include_hand_edited,
        git=msg.git_state,
    )
    back = done.put_back
    return FilesRestored(
        session_id=session.id,
        turn_id=msg.turn_id,
        restored=list(back.written) if back else [],
        removed=list(back.removed) if back else [],
        left_alone=list(done.left_alone),
        root=str(anchor.store.folder),
        not_done=[RestoreLeftOut(path=p, why=w) for p, w in back.not_done.items()] if back else [],
        git_state=list(back.git) if back else [],
        undo_point=back.before if back else None,
        undoes=msg.undoes,
        seq=1,
    )
