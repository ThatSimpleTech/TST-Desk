"""TD-5428's report, as a test that fails without the follow-through check.

A model ended its turn on "I'm still working ... Next I'll ..." with no
tool call, and the turn was shown as finished.
"""

from __future__ import annotations

from pathlib import Path

from tests.test_dispatch import wait_for_turn
from tests.test_progress_guard import _brain_calls, _request_text, _run
from tstd.mock import Script

REPORTED_REPLY = (
    "Yes \u2014 I'm still working on it. I've read the meeting notes so far. "
    "Next I'll extract the unfinished actions and group them by owner."
)


async def test_a_reply_that_says_it_will_continue_is_not_simply_finished(
    tmp_path: Path,
) -> None:
    session, mock, runner = await _run(
        tmp_path,
        {
            "test-brain": [
                Script(kind="stream", content=REPORTED_REPLY),
                Script(kind="stream", content="DONE: Three actions are open."),
            ]
        },
    )
    await wait_for_turn(session, 1, 8.0)
    calls = _brain_calls(mock)
    assert len(calls) == 2, "the turn ended as finished on a reply that says it will continue"
    assert "Follow-through check" in _request_text(calls[1])
    await runner.cancel()
