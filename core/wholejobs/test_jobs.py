"""Every job as a test: ``uv run pytest wholejobs``.

They start together, some side by side, and each test waits for its own. Settings, as
environment variables: ``WHOLE_JOBS_ENGINE`` (another engine's command),
``WHOLE_JOBS_PARTS`` (how many side by side), ``WHOLE_JOBS_KEEP`` (a folder for the
recordings). Without the parts of Linux the box needs the jobs are skipped, unless
``WHOLE_JOBS_REQUIRED`` is set: GitHub's check must not stop running them quietly.
"""

from __future__ import annotations

import os
import shlex
from collections.abc import Iterator
from pathlib import Path

import pytest

from . import box
from .job import every
from .run import PARTS, How, Runs, running

KINDS = every()


@pytest.fixture(scope="session")
def runs(request: pytest.FixtureRequest) -> Iterator[Runs]:
    """The jobs that were picked, started once for all tests."""
    if lack := box.missing():
        if os.environ.get("WHOLE_JOBS_REQUIRED"):
            pytest.fail(lack)
        pytest.skip(lack)
    picked = [i.callspec.params["name"] for i in request.session.items if hasattr(i, "callspec")
              and getattr(i, "function", None) is test_job]  # fmt: skip
    keep = os.environ.get("WHOLE_JOBS_KEEP")
    how = How(
        engine=tuple(shlex.split(os.environ.get("WHOLE_JOBS_ENGINE", ""))),
        parts=int(os.environ.get("WHOLE_JOBS_PARTS", PARTS)),
        keep=Path(keep).absolute() if keep else None,
    )
    with running([KINDS[name] for name in dict.fromkeys(picked)], how) as started:
        yield started


@pytest.mark.parametrize("name", list(KINDS))
def test_job(runs: Runs, name: str) -> None:
    result = runs.results[name].result()
    if result.known:
        pytest.xfail(result.told())
    marked = KINDS[name].known_fault and not KINDS[name].by_chance
    if result.good and marked and not os.environ.get("WHOLE_JOBS_ENGINE"):
        pytest.fail(f"{result.told()}: take the mark away", pytrace=False)
    if not result.good:
        pytest.fail(result.told(), pytrace=False)
