"""``python -m wholejobs``: run jobs, compare two recordings. ``--help`` says how."""

from __future__ import annotations

import argparse
import contextlib
import shlex
import shutil
import signal
import sys
from collections.abc import Iterator, Sequence
from concurrent.futures import as_completed
from contextlib import contextmanager
from pathlib import Path

from .compare import compare_all, recorded
from .job import Kind, every
from .run import PARTS, How, left_behind, running


class _Stopped(BaseException):
    """Somebody wants the run to end: like ``KeyboardInterrupt``, for each way to say so."""

    def __init__(self, signal: signal.Signals) -> None:
        super().__init__(signal)
        self.signal = signal


@contextmanager
def _stoppable() -> Iterator[None]:
    """End in order at Ctrl-C, when told to, and when the terminal is closed.

    Whoever says it twice does not wait for that: the kernel ends the boxes then.
    """
    before = {n: signal.getsignal(n) for n in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}

    def stop(number: int, _frame: object) -> None:
        for each in before:
            signal.signal(each, signal.SIG_DFL)
        raise _Stopped(signal.Signals(number))

    for number, held in before.items():
        if held is not signal.SIG_IGN:  # as with nohup
            signal.signal(number, stop)
    try:
        yield
    finally:
        for number, held in before.items():
            signal.signal(number, held)


def _chosen(names: Sequence[str]) -> list[Kind]:
    kinds = every()
    subjects = {kind.subject for kind in kinds.values()}
    if wrong := [n for n in names if n not in kinds and n not in subjects]:
        raise SystemExit(f"no such job: {', '.join(wrong)} (--list names them)")
    return [k for k in kinds.values() if not names or k.name in names or k.subject in names]


def _engine(text: str | None) -> tuple[str, ...]:
    """The command's words; a program or file named beside us is given its whole path."""
    if text is None:
        return ()
    words = shlex.split(text)
    if not words:
        raise SystemExit("--engine needs a command")
    if "/" not in words[0]:
        words[0] = shutil.which(words[0]) or words[0]
    return tuple(str(Path(w).absolute()) if "/" in w and Path(w).exists() else w for w in words)


def _run(args: argparse.Namespace) -> int:
    kinds = _chosen(args.jobs)
    if args.list:
        for kind in kinds:
            print(f"{kind.subject}  {kind.name}\n    {kind.protects}")
            for fault in kind.known_fault.values():
                print(f"    a known fault: {fault}")
        return 0
    keep = Path(args.keep).absolute() if args.keep else None
    how = How(_engine(args.engine), args.parts, keep, args.watch, tuple(Path(s) for s in args.show))
    try:
        with _stoppable():
            return _results(kinds, how)
    except _Stopped as stop:
        with contextlib.suppress(OSError):  # the terminal may be gone
            print(f"stopped by {stop.signal.name}; what was still at work has ended", flush=True)
        return 128 + stop.signal
    finally:
        for folder in left_behind():
            with contextlib.suppress(OSError):
                print(f"left by a run that was killed: {folder}", flush=True)


def _results(kinds: Sequence[Kind], how: How) -> int:
    bad = known = 0
    with running(kinds, how) as runs:
        for done in as_completed(runs.results.values()):
            result = done.result()
            known += result.known
            bad += not result.good and not result.known
            print(result.told(), flush=True)
    faults = f", {known} red with a known fault" if known else ""
    print(f"{len(kinds) - bad - known} of {len(kinds)} jobs good{faults}")
    return 1 if bad else 0


def _compare(args: argparse.Namespace) -> int:
    one, other = Path(args.one), Path(args.other)
    if not (names := recorded(one, other)):
        raise SystemExit(f"no recordings in {one} or {other}")
    kinds = {k.name: k for k in _chosen(args.jobs) if args.jobs or k.name in names}
    differ = compare_all(one, other, kinds)
    for name in names:
        if not args.jobs and name not in kinds:
            print(f"NOT COMPARED  {name}: there is no such job any more")
            differ = 1
    return differ


def main(argv: Sequence[str] | None = None) -> int:
    """The command line."""
    words = list(sys.argv[1:] if argv is None else argv)
    if words[:1] == ["compare"]:
        parser = argparse.ArgumentParser(prog="python -m wholejobs compare")
        parser.add_argument("one", help="the --keep folder of one run")
        parser.add_argument("other", help="the --keep folder of the other run")
        parser.add_argument("jobs", nargs="*", help="only these jobs or files of jobs")
        return _compare(parser.parse_args(words[1:]))
    parser = argparse.ArgumentParser(
        prog="python -m wholejobs",
        description="Run whole jobs against an engine. `compare ONE OTHER` compares recordings.",
    )
    parser.add_argument("jobs", nargs="*", help="only these jobs or files of jobs; all without")
    parser.add_argument("--engine", help="the engine's command; the source beside us without")
    parser.add_argument("--parts", type=int, default=PARTS, help="jobs side by side (%(default)s)")
    parser.add_argument("--keep", help="keep every job's recording in this folder")
    parser.add_argument("--list", action="store_true", help="name the jobs and what they protect")
    parser.add_argument("--watch", action="store_true", help="note opened files (needs strace)")
    parser.add_argument("--show", action="append", default=[], help="a folder the engine needs")
    return _run(parser.parse_args(words))


if __name__ == "__main__":
    sys.exit(main())
