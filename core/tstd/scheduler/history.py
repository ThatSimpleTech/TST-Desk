"""One JSONL file of runs per job (TD-3811).

``jobs.json`` keeps a single receipt (``last_*``). Each fire used to
overwrite it, so the pane could not show an earlier run or the session
it happened in. The log lives under the user data dir —
``{data_dir}/scheduler/history/<job_id>.jsonl`` — and never in the
workspace, which is git-tracked and moves independently of the daemon.

The module is synchronous, like the job store. Callers write it with
``asyncio.to_thread``. A line that does not parse is skipped: one bad
record must not hide the rest or fail the request that asked for them.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import ConfigDict, ValidationError, field_validator

from ..data_version import read_only
from ..late_model import BaseModel
from ..logging import get_logger
from ..protocol import CardState, TurnOutcome
from .models import (
    DeliveryStatus,
    JobValidationError,
    KnownCard,
    KnownOutcome,
    RunStatus,
    normalize_next_run,
    normalize_summary,
)
from .schedule import as_utc

log = get_logger("tstd.scheduler.history")

# A job that fires every minute would grow without a bound. Fifty is
# enough to see what changed; the row's last_* is the newest either way.
HISTORY_CAP = 50

RunTrigger = Literal["schedule", "manual", "chained"]

_HISTORY_DIR = "history"
# One lock per file. Append and an in-place settle both rewrite the
# whole log; without this a miss line and a parked-line update lose
# each other's write. Not the jobs.json lock — callers finish the
# history write, release this, then save the job.
_GUARD = threading.Lock()
_LOCKS: dict[str, threading.Lock] = {}
#: Logs of deleted jobs that can still be brought back (TD-5533), by path.
#: In memory, so a deleted job's log is off the disk at once. A run or an
#: approval that ends meanwhile is written here, not to a file nobody owns.
_KEPT: dict[str, list[JobRun]] = {}
#: Logs whose job came back. A run stamped while the job was gone may be
#: written after the undo, and its line belongs in the job's log then.
_RESTORED: set[str] = set()


@dataclass(frozen=True)
class HistoryClose:
    """What ``close_waiting_run`` did to the matching line.

    ``flipped`` is true only when a line that was still ``waiting`` was
    rewritten, or a missing line was appended. A line that is already
    ok or failed is left alone so a later revive cannot turn a settled
    run into "approval never answered".
    """

    flipped: bool
    status: RunStatus | None
    summary: str | None
    outcome: TurnOutcome | None = None
    card: CardState | None = None


class JobRun(BaseModel):
    """One fire, scheduled or Run now."""

    model_config = ConfigDict(extra="ignore")

    started_at: str
    scheduled_for: str | None = None
    trigger: RunTrigger
    status: RunStatus
    # As ``Job.last_outcome`` (TD-5521).
    outcome: KnownOutcome = None
    # As ``Job.last_card`` (TD-5607).
    card: KnownCard = None
    summary: str | None = None
    session_id: str | None = None
    # 1-based try and the budget for this slot (TD-3814). Null when the
    # job does not retry, and on every Run now: a manual fire is not an
    # attempt of the slot.
    attempt: int | None = None
    attempts: int | None = None
    # Set on a chained fire: which job's ok run started this one (TD-3817).
    # The summary stays the turn's text, so the parent is not lost in it.
    note: str | None = None
    # Mail outcome for this fire (TD-3820). Null unless the channel is email.
    delivery: DeliveryStatus | None = None
    delivery_error: str | None = None

    @field_validator("started_at")
    @classmethod
    def _started_at_iso(cls, value: str) -> str:
        return normalize_next_run(value)

    @field_validator("scheduled_for")
    @classmethod
    def _scheduled_for_iso(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return normalize_next_run(value)

    @field_validator("summary", "delivery_error")
    @classmethod
    def _summary_is_safe(cls, value: str | None) -> str | None:
        # model_copy does not re-validate, and neither does a hand-edited
        # line. Constructing the model is what redacts before the write
        # and again on the way out.
        return normalize_summary(value)

    @field_validator("session_id")
    @classmethod
    def _session_or_none(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip()
        return text or None

    @field_validator("note")
    @classmethod
    def _note_is_safe(cls, value: str | None) -> str | None:
        return normalize_summary(value)

    @field_validator("attempt", "attempts")
    @classmethod
    def _attempt_number(cls, value: int | None) -> int | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError("must be a whole number")
        return value


def history_path(data_dir: str | Path, job_id: str) -> Path:
    """``{data_dir}/scheduler/history/<job_id>.jsonl``.

    The id is a single path segment, the same rule as ``Job.id``. A name
    that climbs out of the history directory is refused before any open.
    """
    if Path(job_id).name != job_id or not job_id.strip() or job_id in {".", ".."}:
        raise JobValidationError("id must be a single path segment")
    root = Path(data_dir) / "scheduler" / _HISTORY_DIR
    path = root / f"{job_id}.jsonl"
    if path.parent != root:
        raise JobValidationError("id must be a single path segment")
    return path


def list_runs(data_dir: str | Path, job_id: str) -> list[JobRun]:
    """Runs for one job, newest first. A missing file is an empty log."""
    return list(reversed(_read_runs(history_path(data_dir, job_id))))


def append_run(
    data_dir: str | Path,
    job_id: str,
    *,
    started_at: datetime | str,
    scheduled_for: str | None,
    trigger: RunTrigger,
    status: RunStatus,
    summary: str | None,
    session_id: str | None,
    attempt: int | None = None,
    attempts: int | None = None,
    note: str | None = None,
    deleted: bool = False,
    outcome: TurnOutcome | None = None,
    card: CardState | None = None,
) -> JobRun:
    """Append one run and drop the oldest past the cap.

    The file is rewritten, not seek-appended: a crash mid-append would
    leave a torn line, and the cap has to drop from the front anyway.
    Corrupt lines already in the file are left out of the rewrite.
    *deleted* is a run whose job went while it ran: its line is kept only
    where the job itself is, and never starts a file.
    """
    path = history_path(data_dir, job_id)
    stamp = started_at if isinstance(started_at, str) else as_utc(started_at).isoformat()
    record = JobRun(
        started_at=stamp,
        scheduled_for=scheduled_for,
        trigger=trigger,
        status=status,
        outcome=outcome,
        card=card,
        summary=summary,
        session_id=session_id,
        attempt=attempt,
        attempts=attempts,
        note=note,
    )
    with _history_lock(path):
        if deleted and str(path) not in _KEPT and str(path) not in _RESTORED:
            return record
        runs = _load(path)
        runs.append(record)
        _write_capped(path, runs)
    return record


def set_run_delivery(
    data_dir: str | Path,
    job_id: str,
    started_at: str,
    delivery: DeliveryStatus,
    error: str | None,
) -> None:
    """Stamp mail outcome on the line that started at *started_at*.

    Match the stamp, not "the last line": a park watch can append while
    this rewrite runs. The run's own status is left as it was.
    """
    path = history_path(data_dir, job_id)
    want = _norm_stamp(started_at)
    if want is None:
        return
    safe = normalize_summary(error) if error else None
    with _history_lock(path):
        runs = _load(path)
        index: int | None = None
        for i, run in enumerate(runs):
            if _norm_stamp(run.started_at) == want:
                index = i
        if index is None:
            return
        runs[index] = runs[index].model_copy(
            update={"delivery": delivery, "delivery_error": safe},
        )
        _save(path, runs)


def close_waiting_run(
    data_dir: str | Path,
    job_id: str,
    *,
    started_at: str,
    session_id: str | None,
    status: RunStatus,
    summary: str | None,
    trigger: RunTrigger,
    scheduled_for: str | None,
    note: str | None = None,
    outcome: TurnOutcome | None = None,
    card: CardState | None = None,
) -> HistoryClose:
    """Rewrite the parked line, or append one if it was never written.

    Match on ``started_at``. When both sides name a session, it has to
    be the same one, so a newer park's line is not the one that settles.
    A line that is no longer ``waiting`` is returned as it stands.
    """
    path = history_path(data_dir, job_id)
    with _history_lock(path):
        runs = _load(path)
        index = _waiting_index(runs, started_at, session_id)
        if index is None:
            record = JobRun(
                started_at=started_at or as_utc(datetime.now(UTC)).isoformat(),
                scheduled_for=scheduled_for,
                trigger=trigger,
                status=status,
                outcome=outcome,
                card=card,
                summary=summary,
                session_id=session_id,
                note=note,
            )
            runs.append(record)
            _write_capped(path, runs)
            return _closed(record, flipped=True)
        current = runs[index]
        if current.status != "waiting":
            return _closed(current, flipped=False)
        record = JobRun(
            started_at=current.started_at,
            scheduled_for=current.scheduled_for,
            trigger=current.trigger,
            status=status,
            outcome=outcome,
            card=card,
            summary=summary,
            session_id=current.session_id,
            attempt=current.attempt,
            attempts=current.attempts,
            # The parent note was written when the run parked. Settling
            # the line must not drop it.
            note=current.note,
        )
        runs[index] = record
        _save(path, runs)
        return _closed(record, flipped=True)


def _closed(run: JobRun, *, flipped: bool) -> HistoryClose:
    return HistoryClose(flipped, run.status, run.summary, run.outcome, run.card)


def delete_history(data_dir: str | Path, job_id: str) -> None:
    """Take the job's log off the disk. ``restore_history`` can put it back."""
    path = history_path(data_dir, job_id)
    with _history_lock(path):
        _KEPT[str(path)] = _read_runs(path)
        _RESTORED.discard(str(path))
        path.unlink(missing_ok=True)


def restore_history(data_dir: str | Path, job_id: str) -> None:
    """Write a deleted job's log again, with what ended since."""
    path = history_path(data_dir, job_id)
    with _history_lock(path):
        runs = _KEPT.pop(str(path), [])
        _RESTORED.add(str(path))
        if runs:
            _write_runs(path, runs)


def forget_history(data_dir: str | Path, job_id: str) -> None:
    """Drop a deleted job's log: its id is a new job's now."""
    path = history_path(data_dir, job_id)
    with _history_lock(path):
        _KEPT.pop(str(path), None)
        _RESTORED.discard(str(path))


def _load(path: Path) -> list[JobRun]:
    """The log to change: the kept one while its job is deleted, else the file's."""
    kept = _KEPT.get(str(path))
    return _read_runs(path) if kept is None else list(kept)


def _save(path: Path, runs: list[JobRun]) -> None:
    if str(path) in _KEPT:
        _KEPT[str(path)] = runs
    else:
        _write_runs(path, runs)


def _history_lock(path: Path) -> threading.Lock:
    key = str(path)
    with _GUARD:
        lock = _LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _LOCKS[key] = lock
        return lock


def _waiting_index(runs: list[JobRun], started_at: str, session_id: str | None) -> int | None:
    want = _norm_stamp(started_at)
    if want is None:
        return None
    fallback: int | None = None
    for index, run in enumerate(runs):
        if _norm_stamp(run.started_at) != want:
            continue
        if session_id and run.session_id and run.session_id != session_id:
            continue
        if run.status == "waiting":
            return index
        fallback = index
    return fallback


def _norm_stamp(value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    try:
        return normalize_next_run(value)
    except JobValidationError:
        return None


def _write_capped(path: Path, runs: list[JobRun]) -> None:
    if len(runs) > HISTORY_CAP:
        runs = runs[-HISTORY_CAP:]
    _save(path, runs)


def _read_runs(path: Path) -> list[JobRun]:
    """Oldest first. An unreadable file or a bad line is skipped, not raised."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError) as exc:
        log.warning(
            "scheduler history unreadable, treating as empty",
            extra={"extra_fields": {"path": str(path), "error": str(exc)}},
        )
        return []
    runs: list[JobRun] = []
    for line in text.split("\n"):  # not splitlines(): a text may hold U+2028 (TD-5568)
        if not line.strip():
            continue
        try:
            raw = json.loads(line)
            runs.append(JobRun.model_validate(raw))
        except (json.JSONDecodeError, ValidationError, JobValidationError):
            # The line can hold a secret that failed to parse. Log that it
            # was dropped, not what it said.
            log.warning(
                "skipping corrupt scheduler history line",
                extra={"extra_fields": {"path": str(path)}},
            )
    return runs


def _write_runs(path: Path, runs: list[JobRun]) -> None:
    if read_only() is not None:  # UPGRADE-02: a newer version's folder
        return
    text = "".join(run.model_dump_json() + "\n" for run in runs)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".history.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        # Owner-only before the rename. POSIX mode bits only: on Windows
        # os.chmod can merely toggle the read-only flag (TD-1406).
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise
