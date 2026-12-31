"""Run jobs from outside their boxes: some side by side, each in a folder of its own."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import box
from .engine import beside
from .job import Kind

#: Jobs side by side when nothing else is said.
PARTS = max(1, min(4, (os.cpu_count() or 1) // 2))


@dataclass(frozen=True)
class Result:
    """How one job went, and where its recording is."""

    kind: Kind
    facts: dict[str, Any]
    folder: Path

    @property
    def good(self) -> bool:
        """Whether everything was as a person should get it."""
        return bool(self.facts["good"])

    @property
    def known(self) -> bool:
        """Whether it is red with the fault the job is marked with, and with nothing else."""
        return bool(self.facts.get("known_fault"))

    def told(self) -> str:
        """The result in a line, or a few for one that failed."""
        numbers = f"{self.facts.get('seconds', 0):.1f} s, {self.facts.get('model_calls', 0)} calls"
        numbers = "; ".join([numbers, *self.facts.get("told", [])])
        if self.good:
            gone = "\n      the fault it is marked with did not show" * bool(self.kind.known_fault)
            return f"good  {self.kind.name}  ({numbers}){gone}"
        if self.known:
            return (
                f"known {self.kind.name}  ({numbers})\n"
                f"      {self.facts['why']}\n"
                f"      a known fault: {self.facts['known_fault']}"
            )
        return (
            f"BAD   {self.kind.name}  ({numbers})\n"
            f"      protects: {self.kind.protects}\n"
            f"      {self.facts['why']}\n"
            f"      recording: {self.folder}"
        )


@dataclass(frozen=True)
class How:
    """What a run of jobs is told on the command line."""

    engine: tuple[str, ...] = ()
    parts: int = PARTS
    #: Where the recordings stay; None throws those of good jobs away.
    keep: Path | None = None
    #: Write down every file the engine opens and every address it calls.
    watch: bool = False
    show: tuple[Path, ...] = field(default=())


class Runs:
    """The jobs of one run, started together, their results as they come."""

    def __init__(self, kinds: Sequence[Kind], how: How, folder: Path) -> None:
        if lack := box.missing():
            raise SystemExit(f"cannot run whole jobs here: {lack}")
        self._how = how
        self._folder = folder
        self._engine = list(how.engine) or beside()
        self._show = box.shown(self._engine, how.show)
        self._byte_code = folder / "byte-code"
        self._byte_code.mkdir(parents=True)
        if not how.engine:
            _compile(self._byte_code)
        self._pool = ThreadPoolExecutor(max_workers=how.parts)
        self._running: set[subprocess.Popen[bytes]] = set()
        self._stopped = False
        self.results: dict[str, Future[Result]] = {
            kind.name: self._pool.submit(self._one, kind)
            for kind in sorted(kinds, key=lambda k: not k.long)
        }

    def stop(self) -> None:
        """Begin no more jobs and end those that run; with a box ends all that is in it."""
        self._stopped = True
        self._pool.shutdown(wait=False, cancel_futures=True)
        for process in list(self._running):
            process.kill()
        self._pool.shutdown(wait=True)

    def _one(self, kind: Kind) -> Result:
        job = self._folder / "jobs" / kind.name
        job.mkdir(parents=True)
        asked = {"job": kind.name, "engine": self._engine, "watch": self._how.watch}
        start = f"import sys; sys.path.insert(0, {str(box.CORE)!r}); "
        inner = [
            *(sys.executable, "-X", f"pycache_prefix={box.BYTE_CODE}", "-c"),
            start + "import runpy; runpy.run_module('wholejobs.inside', run_name='__main__')",
            json.dumps(asked),
        ]
        command = box.command(job, self._show, inner, self._byte_code)
        with open(job / "box.txt", "wb") as told:
            process = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=told, stderr=told, start_new_session=True
            )
            self._running.add(process)
            code = process.wait()
            self._running.discard(process)
        return self._result(kind, job, code)

    def over(self) -> list[Result]:
        """The results so far."""
        return [f.result() for f in self.results.values() if f.done() and not f.cancelled()]

    def _result(self, kind: Kind, job: Path, code: int) -> Result:
        if self._stopped:  # half a recording is none, and does not take the place of a whole one
            return Result(kind, {"good": False, "why": "the run was stopped"}, job)
        record = job / "record"
        ending = record / "job.json"
        said = (job / "box.txt").read_text("utf-8", "replace")
        if ending.is_file():
            facts = json.loads(ending.read_text(encoding="utf-8"))
        else:
            facts = {"good": False, "why": f"the box ended with {code}: {said[-1500:].strip()}"}
        if said:
            (record / "box.txt").write_text(said, encoding="utf-8")
        if self._how.keep is None:
            return Result(kind, facts, record)
        kept = self._how.keep / kind.name
        shutil.rmtree(kept, ignore_errors=True)
        shutil.copytree(record, kept, symlinks=True)
        return Result(kind, facts, kept)


def _compile(folder: Path) -> None:
    """The engine's byte code, once for all jobs of the run and not beside the source."""
    source = str(box.CORE / "tstd")
    words = f"import compileall, sys; sys.path.insert(0, {str(box.CORE)!r}); "
    words += f"compileall.compile_dir({source!r}, quiet=2); import tstd.daemon"
    command = [sys.executable, "-X", f"pycache_prefix={folder}", "-c", words]
    # Outside the box, so with no home: the import that brings in the libraries finds none.
    subprocess.run(command, check=True, env={**box.environment(), "HOME": str(folder)})


@contextmanager
def running(kinds: Sequence[Kind], how: How) -> Iterator[Runs]:
    """The jobs, started; at the end only the folders of jobs that failed stay."""
    folder = Path(tempfile.mkdtemp(prefix=_FOLDERS))
    red: list[Result] = []
    try:
        with _marked(folder):
            runs = Runs(kinds, how, folder)
            try:
                yield runs
            finally:
                red = [r for r in runs.over() if not (r.good or r.known)]
                runs.stop()
    finally:
        failed = set() if how.keep else {r.kind.name for r in red}
        for job in (folder / "jobs").glob("*") if failed else [folder]:
            if job.name not in failed:
                shutil.rmtree(job, ignore_errors=True)
        shutil.rmtree(folder / "byte-code", ignore_errors=True)


#: How the temporary folder of a run is called, and the file in it that a run holds a lock on.
_FOLDERS, _MARK = "whole-jobs-", "a-run-is-at-work"


@contextmanager
def _marked(folder: Path) -> Iterator[None]:
    """Mark the folder as one that somebody works in, for as long as this process is there."""
    with open(folder / "new-mark", "w", encoding="utf-8") as mark:
        fcntl.flock(mark, fcntl.LOCK_EX)
        (folder / "new-mark").rename(folder / _MARK)
        try:
            yield
        finally:
            (folder / _MARK).unlink()


def left_behind() -> list[Path]:
    """The folders of runs that were killed before they could remove them."""
    found = []
    for mark in sorted(Path(tempfile.gettempdir()).glob(f"{_FOLDERS}*/{_MARK}")):
        with contextlib.suppress(OSError), open(mark, encoding="utf-8") as held:
            fcntl.flock(held, fcntl.LOCK_SH | fcntl.LOCK_NB)
            found.append(mark.parent)
    return found
