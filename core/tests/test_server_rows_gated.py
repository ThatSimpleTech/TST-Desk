"""Model servers that fail, and a scheduled job's report, with the goal gate on.

The same tests as in the modules they come from, where the gate is off.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.machine_helpers import loopback_serve
from tests.test_scheduled_outcome import test_what_a_job_sends_is_its_report_once
from tests.test_server_wait import _short, test_a_server_that_always_fails_ends_at_the_call_cap
from tests.test_server_wait_restart import (
    test_a_restart_in_the_middle_of_a_wait_goes_on_waiting_and_finishes as goes_on_waiting,
)
from tests.test_server_wait_restart import work
from tests.test_size_recovery import (
    test_a_larger_reply_limit_refused_as_too_large_shrinks_the_chat,
)

#: What pytest finds here by its name: the tests, and the fixtures they need.
__all__ = [
    "_short",
    "test_a_larger_reply_limit_refused_as_too_large_shrinks_the_chat",
    "test_a_server_that_always_fails_ends_at_the_call_cap",
    "test_what_a_job_sends_is_its_report_once",
    "work",
]

pytestmark = [pytest.mark.goal_gate, pytest.mark.server_wait]


@pytest.mark.long_wait
@pytest.mark.parametrize("ending", ["stop", "crash"])
async def test_a_restart_in_the_middle_of_a_wait(
    tmp_path: Path, work: Path, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    monkeypatch.setattr("tstd.ws.serve", loopback_serve())
    await goes_on_waiting(tmp_path, work, ending)
