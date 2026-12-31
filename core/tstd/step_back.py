"""Taking a goal step back that did not help (TD-5466), from the undo store (TD-5585).

What this chat did since the step's first call goes back: files that a command
or a helper changed as well as the file tools' own. A file that somebody else
changed too stays, or keeps their part (:mod:`tstd.undo_plan`), and is named.
What git keeps, commits and branches, is left as it is.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from typing import TYPE_CHECKING, NamedTuple

from .file_rewind_log import RewindError
from .logging import get_logger
from .undo_plan import UndoFile, UndoPlan, plan_undo, put_back
from .undo_steps import OWN
from .undo_store import PutBack

if TYPE_CHECKING:
    from .session import Session

log = get_logger("tstd.undo")

OFF = "undo is off here"
NOTHING = "the step changed no file"


class SteppedBack(NamedTuple):
    """The files that are back, and what is not: why nothing is, or sentences to add."""

    undone: list[str]
    why: str | None


async def step_back(session: Session, calls: Collection[str]) -> SteppedBack:
    """Put back what the step that began with *calls* changed."""
    undo = session.undo
    if undo is None:
        return SteppedBack([], OFF)
    anchor = await undo.before_calls(calls)
    if anchor is None:
        return SteppedBack([], OFF if await undo.is_off() else NOTHING)
    try:
        plan = await plan_undo(anchor, session.id, undo.seq)
        mine = [f for f in plan.files if f.lost is None and not f.asks and not _still_runs(f)]
        back = await put_back(anchor, session.id, undo.seq, plan, mine) if mine else None
    except RewindError as e:
        extra = {"extra_fields": {"session_id": session.id, "error": e.message}}
        log.warning("goal step undo failed", extra=extra)
        return SteppedBack([], OFF)
    undone = [*back.written, *back.removed] if back is not None else []
    missed = _missed(plan, back)
    if undone:
        return SteppedBack(undone, f"Not undone: {'; '.join(missed)}." if missed else None)
    return SteppedBack([], "; ".join(missed) or NOTHING)


def _still_runs(file: UndoFile) -> bool:
    """A program that the agent left running writes it: that isn't the step's work."""
    return file.change.by == "running"


def _missed(plan: UndoPlan, back: PutBack | None) -> list[str]:
    """What the step changed, or may have, and what stays even so."""
    stay = [f for f in plan.files if f.asks and f.lost is None and _had_a_part(f)]
    lost = [f.path for f in plan.files if f.lost is not None and _had_a_part(f)]
    lost += list(back.not_done) if back is not None else []
    clauses = []
    if by_hand := [f.path for f in stay if "hand" in f.change.parts]:
        clauses.append(f"{_were(by_hand)} edited by hand after the step, so left alone")
    if other := [f.path for f in stay if "hand" not in f.change.parts]:
        clauses.append(f"{_were(other)} also changed by something else, so left alone")
    if runs := [f.path for f in plan.files if _still_runs(f)]:
        clauses.append(f"{_were(runs)} written by a program that still runs, so left alone")
    if lost:
        clauses.append(f"{', '.join(lost)} could not be put back")
    if plan.not_covered.get(".") == "slow":
        clauses.append("what commands changed is not known in a folder this large")
    return clauses


def _had_a_part(file: UndoFile) -> bool:
    return any(part in OWN or part == "unsure" for part in file.change.parts)


def _were(names: Sequence[str]) -> str:
    return f"{', '.join(names)} {'was' if len(names) == 1 else 'were'}"


__all__ = ["NOTHING", "OFF", "SteppedBack", "step_back"]
