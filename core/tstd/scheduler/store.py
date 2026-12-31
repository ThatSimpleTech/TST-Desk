"""Persist scheduled jobs under the user data dir (TD-3803).

Path: ``{data_dir}/scheduler/jobs.json``. Atomic replace. Not the
workspace, not git. This module does not start a session and has no
event loop — jobs stay inert until TD-3804.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from ..data_version import read_only
from ..logging import get_logger
from ..store_recovery import Recovery, keep_backup, read_backup, set_aside
from .history import delete_history, forget_history, restore_history
from .models import Job, JobDraft, JobValidationError, validate_draft

log = get_logger("tstd.scheduler.store")

_ENVELOPE_VERSION = 1
_JOBS_FILE = "jobs.json"
# Re-entrant: ``save_job`` lists under the same lock it holds, and a
# park settle must read and write as one step. A miss that saved a
# stale copy would put ``parked_session_id`` back after the watcher
# had cleared it. History has its own lock; never take that one while
# this one is held (``delete_job`` takes this one first, then history).
_STORE_LOCK = threading.RLock()


@dataclass
class _Deleted:
    """A deleted job, kept so the person can have it back (TD-5533)."""

    job: Job
    #: Its place in the list.
    index: int
    #: The jobs whose ``then`` named it.
    linked: tuple[str, ...]


#: Per data dir, the jobs deleted since this process started, oldest first.
#: Memory only: a deleted job is off the disk at once, and gone for good when
#: the engine stops.
_DELETED: dict[str, dict[str, _Deleted]] = {}


def jobs_path(data_dir: str | Path) -> Path:
    """``{user_data_dir}/scheduler/jobs.json``."""
    return Path(data_dir) / "scheduler" / _JOBS_FILE


def list_jobs(data_dir: str | Path) -> list[Job]:
    """Load jobs. Absent or unreadable is empty; malformed rows are dropped."""
    with _STORE_LOCK:
        return _read_jobs(data_dir)


def get_job(data_dir: str | Path, job_id: str) -> Job | None:
    with _STORE_LOCK:
        for job in _read_jobs(data_dir):
            if job.id == job_id:
                return job
    return None


def save_job(data_dir: str | Path, job: Job | JobDraft) -> Job:
    """Validate (if needed) and persist. Does not run the job."""
    record = job if isinstance(job, Job) else validate_draft(job)
    with _STORE_LOCK:
        return _upsert(data_dir, record)


def transform_job(
    data_dir: str | Path,
    job_id: str,
    mutate: Callable[[Job], Job | None],
) -> Job | None:
    """Read-modify-write one job. None when it is missing or mutate declines.

    The lock is held across the read and the write so two updates of one
    row cannot put back a field the other just cleared. ``mutate`` must
    not touch the history log: this lock is not the history lock.

    A job deleted meanwhile is still missing to the caller, but the change
    lands on the copy kept for ``restore_job``. A run that ends after its
    job was deleted would otherwise leave that copy due for the same slot,
    or waiting for an approval that was already answered.
    """
    with _STORE_LOCK:
        jobs = _read_jobs(data_dir)
        for index, item in enumerate(jobs):
            if item.id != job_id:
                continue
            updated = mutate(item)
            if updated is None:
                return None
            jobs[index] = updated
            _write_jobs(Path(data_dir), jobs)
            return updated
        gone = _deleted(data_dir).get(job_id)
        if gone is not None:
            gone.job = mutate(gone.job) or gone.job
    return None


def delete_job(data_dir: str | Path, job_id: str) -> bool:
    """Remove a job by id, and its run history. False when it was not present.

    ``restore_job`` brings both back until this process ends.
    """
    with _STORE_LOCK:
        jobs = _read_jobs(data_dir)
        found = next((n for n, item in enumerate(jobs) if item.id == job_id), None)
        if found is None:
            return False
        _deleted(data_dir)[job_id] = _Deleted(
            job=jobs[found],
            index=found,
            linked=tuple(item.id for item in jobs if item.then == job_id),
        )
        # A follow-on that named this job would otherwise point at nothing.
        # Clearing it here, under the same lock as the delete, is what the
        # next job_list shows (TD-3817).
        kept = [
            item.model_copy(update={"then": None}) if item.then == job_id else item
            for item in jobs
            if item.id != job_id
        ]
        _write_jobs(Path(data_dir), kept)
        # The id came from a row that validated, so it is a single path segment.
        # History lock is taken second. Callers that update a run take the
        # history lock only, then this one, and never the other way around.
        delete_history(data_dir, job_id)
    return True


def restorable_jobs(data_dir: str | Path) -> list[str]:
    """Ids of the deleted jobs ``restore_job`` can bring back, oldest first."""
    with _STORE_LOCK:
        return list(_deleted(data_dir))


def restore_job(data_dir: str | Path, job_id: str) -> Job | None:
    """Undo ``delete_job``: the row, its place, its links and its history.

    None when there is nothing to bring back. A link the list has changed
    under is left off: a follow-on that is itself gone, and one that would
    now make a loop.
    """
    with _STORE_LOCK:
        gone = _deleted(data_dir).pop(job_id, None)
        if gone is None:
            return None
        jobs = _read_jobs(data_dir)
        links = {item.id: item.then for item in jobs}
        job = gone.job
        if job.then is not None and (
            job.then not in links or _reaches(links, job.then, gone.linked)
        ):
            job = job.model_copy(update={"then": None})
        links[job.id] = job.then
        jobs = [
            item.model_copy(update={"then": job_id})
            if item.id in gone.linked and item.then is None
            else item
            for item in jobs
        ]
        jobs.insert(gone.index, job)
        _write_jobs(Path(data_dir), jobs)
        restore_history(data_dir, job_id)
        return job


def _reaches(links: dict[str, str | None], start: str, targets: tuple[str, ...]) -> bool:
    """Whether following ``then`` from *start* comes to one of *targets*."""
    seen: set[str] = set()
    current: str | None = start
    while current is not None and current not in seen:
        if current in targets:
            return True
        seen.add(current)
        current = links.get(current)
    return False


def _deleted(data_dir: str | Path) -> dict[str, _Deleted]:
    return _DELETED.setdefault(str(Path(data_dir)), {})


#: Per data dir, what the last unreadable jobs.json came back as (ERR2B-04).
_RECOVERIES: dict[str, Recovery] = {}


def recovery(data_dir: str | Path) -> Recovery | None:
    """The jobs.json recovery this process made for *data_dir*, if any."""
    return _RECOVERIES.get(str(Path(data_dir)))


#: Per data dir, the rows of the last read that this build cannot validate
#: (ARTSCHED-32). They are written back unchanged by every save, so a row a
#: newer build or a hand edit wrote is never lost here.
_UNREADABLE: dict[str, list[dict[str, Any]]] = {}


def unreadable_jobs(data_dir: str | Path) -> int:
    """How many rows of jobs.json this build could not read, as of the last read."""
    return len(_UNREADABLE.get(str(Path(data_dir)), []))


def _read_jobs(data_dir: str | Path) -> list[Job]:
    path = jobs_path(data_dir)
    if not path.exists():
        return []
    error = ""
    try:
        raw: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        error, raw = str(exc), None
    rows = None if error else _rows_from_envelope(raw)
    if rows is None:
        rows = _recover(data_dir, path, error or "the file is not a jobs list this build reads")
    jobs, unreadable = _validate_rows(rows)
    _UNREADABLE[str(Path(data_dir))] = unreadable
    return jobs


def _validate_rows(rows: list[Any]) -> tuple[list[Job], list[dict[str, Any]]]:
    jobs: list[Job] = []
    unreadable: list[dict[str, Any]] = []
    for entry in rows:
        if not isinstance(entry, dict):
            continue
        try:
            jobs.append(Job.model_validate(entry))
        except (ValidationError, JobValidationError):
            log.warning(
                "keeping a scheduled job this build cannot read",
                extra={"extra_fields": {"id": entry.get("id")}},
            )
            unreadable.append(entry)
    return jobs, unreadable


def _upsert(data_dir: str | Path, record: Job) -> Job:
    jobs = _read_jobs(data_dir)
    for index, item in enumerate(jobs):
        if item.id == record.id:
            jobs[index] = record
            _write_jobs(Path(data_dir), jobs)
            return record
    if _deleted(data_dir).pop(record.id, None) is not None:
        # Saved again under a deleted job's id: this one owns it now.
        forget_history(data_dir, record.id)
    jobs.append(record)
    _write_jobs(Path(data_dir), jobs)
    return record


def _recover(data_dir: str | Path, path: Path, error: str) -> list[Any]:
    """ERR2B-04: keep the unreadable file, never write over it, read the backup."""
    kept = set_aside(path)
    backup = read_backup(path)
    rows = _rows_from_envelope(backup) if backup is not None else None
    found = rows or []
    _RECOVERIES[str(Path(data_dir))] = Recovery(
        store="jobs",
        kept_as=kept.name if kept is not None else path.name,
        from_backup=len(found),
        rebuilt=0,
        error=error,
    )
    if rows:
        # The backup is the store now, so the next read finds a good file.
        jobs, unreadable = _validate_rows(rows)
        _UNREADABLE[str(Path(data_dir))] = unreadable
        _write_jobs(Path(data_dir), jobs)
    return found


def _rows_from_envelope(raw: Any) -> list[Any] | None:
    if isinstance(raw, dict):
        version = raw.get("version", _ENVELOPE_VERSION)
        if version != _ENVELOPE_VERSION:
            log.warning(
                "scheduler store version unsupported, starting empty",
                extra={"extra_fields": {"version": version}},
            )
            return None
        raw = raw.get("jobs")
    if not isinstance(raw, list):
        return None
    # Entries that are all no job at all are no jobs list (TD-5606).
    return raw if not raw or any(isinstance(row, dict) for row in raw) else None


def _write_jobs(data_dir: Path, jobs: list[Job]) -> None:
    if read_only() is not None:  # UPGRADE-02: a newer version's folder
        return
    path = jobs_path(data_dir)
    ids = {job.id for job in jobs}
    carried = [row for row in _UNREADABLE.get(str(data_dir), []) if row.get("id") not in ids]
    payload = {
        "version": _ENVELOPE_VERSION,
        "jobs": [job.model_dump() for job in jobs] + carried,
    }
    text = json.dumps(payload, indent=2)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".jobs.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        # Owner-only before the rename. POSIX mode bits only: on Windows
        # os.chmod can merely toggle the read-only flag (TD-1406).
        os.chmod(tmp, 0o600)
        keep_backup(path)  # ERR2B-04: the last good copy
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise
