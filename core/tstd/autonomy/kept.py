"""An unattended run, kept so that a restart goes on with it (TD-5587).

``sessions/<id>/run.json`` has the charter that was signed, how long the run has worked, and what
its caps, breakers and checks have counted. It is written when the run begins, with each
step of a turn (``turn.json`` says which), and at the end of each turn. It goes when the
run has ended, when a turn of it failed, and when the person stopped it: such a run is
not taken up again.

A restart asks what the start asked: is the charter still signed, and is the sandbox
there (``start.may_go_on``). If so, the turn that was cut goes on as in any chat, or the
next one begins. If not, the run ends and says why.

The hours that a charter allows are hours at work. Those in which TST Desk was off do not
count, nor do those in which an update held the run between two steps. The time that it waits
for its model server does, as with a scheduled job.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, ValidationError

from ..logging import get_logger
from ..protocol import DaemonEvent, TurnComplete
from .charter import Charter

if TYPE_CHECKING:
    from ..session import Session

log = get_logger("tstd.autonomy.kept")

#: What this version writes. A file with another number is not read.
VERSION = 1


class _Counts(BaseModel):
    """What the run has counted, under the names that the session has for it."""

    model_config = ConfigDict(extra="forbid")

    autonomy_turns: int
    autonomy_review_rounds: int = 0
    autonomy_class_b: bool
    autonomy_refusals: list[str]
    red_dod_streak: int
    no_dod_progress_streak: int
    last_dod_green_count: int | None
    file_write_counts: dict[str, int]
    last_tool_fingerprint: tuple[tuple[str, str], ...] | None
    tool_loop_streak: int
    semantic_no_progress_streak: int
    autonomy_last_check_sha: str | None
    autonomy_last_good_sha: str | None
    autonomy_drift_streak: int
    autonomy_ledger_seen: int
    autonomy_checked_at: float
    autonomy_note: str
    autonomy_private: str


class KeptRun(BaseModel):
    """What ``run.json`` holds."""

    model_config = ConfigDict(extra="forbid")

    v: int = VERSION
    charter: Charter
    #: The model calls so far: the run's own, and its helpers'.
    calls: tuple[int, int]
    #: The seconds that the run has worked, and the last line that its chat had then.
    worked: float
    seen: int
    #: A turn has ended and the next one is not queued: the run's own checks were due.
    between: bool
    counts: _Counts

    @classmethod
    def of(cls, session: Session, *, between: bool) -> KeptRun | None:
        """*session*'s run as it is now, or None when it has none."""
        if not session.autonomy or session.charter is None:
            return None
        runtime = session.delegate_runtime
        return cls(
            charter=session.charter,
            calls=(runtime.iterations, runtime.child_calls)
            if runtime is not None
            else session.autonomy_calls,
            worked=round(max(0.0, time.time() - session.autonomy_started), 3),
            seen=session.event_log.last_seq,
            between=between,
            counts=_Counts(**{name: getattr(session, name) for name in _Counts.model_fields}),
        )

    @classmethod
    def read(cls, row: object) -> KeptRun | None:
        """A file's content, or None when it is not what this version writes."""
        if not isinstance(row, dict) or row.get("v") != VERSION:
            return None
        try:
            return cls.model_validate(row)
        except ValidationError:
            return None

    def put_back(self, session: Session, events: Sequence[DaemonEvent] = ()) -> None:
        """Give *session* what the run had counted, and the time that it worked after that, as
        far as its log shows it. *events* are those before the restart."""
        after = [event.ts for event in events if event.seq > self.seen and event.ts]
        more = max(0.0, after[-1] - after[0]) if after else 0.0
        session.autonomy_started = time.time() - self.worked - more
        for name in _Counts.model_fields:
            setattr(session, name, getattr(self.counts, name))
        session.autonomy_calls = self.calls


async def keep_run(session: Session, *, between: bool = False) -> None:
    """Write down how far the run is. Nothing in a chat, nor for a run on Grok."""
    if session.run_hook is None or session.engine == "grok":
        return
    kept = KeptRun.of(session, between=between)
    if kept is not None:
        await _save(session, kept.model_dump(mode="json"))


async def run_over(session: Session) -> None:
    """The run has ended, or the person stopped it: a restart does not go on with it."""
    if session.autonomy:
        await forget_run(session)


async def forget_run(session: Session) -> None:
    """Remove what is kept of a run."""
    await _save(session, None)


async def turn_over(session: Session, event: TurnComplete) -> None:
    """A turn of the run has ended. It goes on by itself unless the turn failed or was stopped."""
    if event.failed or event.error_code == "stopped":
        await run_over(session)
    else:
        await keep_run(session, between=True)


async def _save(session: Session, row: dict[str, Any] | None) -> None:
    if session.run_hook is None:
        return
    try:
        await session.run_hook(row)
    except OSError as e:
        log.warning(
            "how far an unattended run is could not be saved",
            extra={"extra_fields": {"session_id": session.id, "error": str(e)}},
        )
