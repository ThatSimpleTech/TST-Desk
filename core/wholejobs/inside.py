"""One job, from its first line to its verdict. Runs in the box (``box.py``)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
import traceback
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from . import box
from .always import look
from .checks import JobFailed, known
from .engine import EngineError, left_running
from .job import Job, Kind, every
from .record import Recording


async def _play(kind: Kind, job: Job) -> None:
    """The job itself, then what holds for every job, then the engine's end."""
    await job.model.start()
    try:
        try:
            async with asyncio.timeout(kind.limit):
                await kind.run(job)
                job.trouble()
                if left := sum(model.left() for model in job.models):
                    raise JobFailed(f"{left} answers of the job were never asked for")
        except (JobFailed, EngineError) as e:
            if kind.fault(str(e)):
                # Ended as a good job is, so that two runs with the same fault are the same.
                await _over(job)
            raise
        await _over(job)
        job.trouble()
    finally:
        with contextlib.suppress(Exception):
            if job.engine.running:
                await job.engine.kill()
        for model in job.models:
            await model.stop()


async def _over(job: Job) -> None:
    """The windows ask for the settings and the list a last time and leave; the engine is quit.

    At rest first. What a turn leaves behind, its row in the audit log and its mark in the list
    of chats, comes a moment after the window was told that it is over.
    """
    await job.saved()
    open_ones = [window for window in job.windows if window.open]
    for window in open_ones:
        if window.all("setup_state"):  # another computer is not sent them
            await window.ask("get_setup_state", "setup_state")
        await window.ask("list_sessions", "session_list")
    # Only now: the settings say of a phone whether it is there.
    for window in open_ones:
        await window.leave()
    await job.engine.end()


def _why(error: BaseException) -> str:
    if isinstance(error, TimeoutError):
        return "the job was not over in its time"
    if isinstance(error, (JobFailed, EngineError)):
        return str(error)
    return f"{type(error).__name__}: {error}"


def play(name: str, engine: Sequence[str], watch: bool) -> int:
    """Play the job and write its recording; 0 when all is as it should be."""
    kind = every()[name]
    known.fault = kind.fault
    recording = Recording(box.RECORD)
    job = Job(recording, engine, watch)
    facts: dict[str, Any] = {
        "job": name,
        "protects": kind.protects,
        "engine": list(engine),
        "began": datetime.now(UTC).isoformat(timespec="milliseconds"),
    }
    why = where = ""
    try:
        asyncio.run(_play(kind, job))
    except Exception as e:  # every kind of failure is the job's result
        why, where = _why(e), traceback.format_exc()
    facts["left_running"] = left_running()
    recording.folders("after", {"project": job.work, "data": job.data})
    found = [*known.met, *filter(None, [why])]
    if not why or kind.fault(why):  # else it is not over, and its folders are as they are
        found += look(job, facts["left_running"])
    # A fault the job is not marked with does not hide behind one it is marked with.
    new = [each for each in found if not kind.fault(each)]
    facts |= {
        "good": not found,
        "why": "; ".join(dict.fromkeys(new or found)),
        "known_fault": kind.fault(found[0]) if found and not new else "",
        "seconds": recording.at(),
        **job.note(),
    }
    if where:
        (recording.folder / "why.txt").write_text(where, encoding="utf-8")
    recording.finish(facts)
    return 1 if found else 0


if __name__ == "__main__":
    asked = json.loads(sys.argv[1])
    sys.exit(play(asked["job"], asked["engine"], asked["watch"]))
