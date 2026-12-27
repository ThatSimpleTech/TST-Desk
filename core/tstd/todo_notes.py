"""The notes the todo loop sends the model (TD-5459, TD-5482).

Kept apart from the loop itself (``todo_loop.py``) so the wording reads
in one place. ``loop.review`` picks a set: ``basic`` is the wording from
before TD-5482, unchanged; ``punch_list`` puts every concrete thing the
request names on the list and checks each one by the kind of work.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .config import LoopReview

if TYPE_CHECKING:
    from .job_checks import LeftCheck

#: Every note the todo loop adds starts so, so the model can tell it from the user.
NOTE_PREFIX = "[TST Desk]"

_GUIDE_HEAD = (
    "Give each item the real check that shows it works. Code, library or service: the tests, "
    "build, type-check or lint that cover it, with a failing test first where it fits. App "
    "(desktop, mobile, CLI or server): launch it, use the changed flow, read its output and "
    "logs. Website, UI, visual or 3D: render it, take screenshots at the sizes that matter, "
)

_GUIDE_TAIL = (
    "R&D, experiment or data: run it on the real data and compare the result with the "
    "question and any baseline, recording the numbers. Docs or writing: re-read it against "
    "the request, point by point."
)

#: How to check each kind of work, sent once rather than on every request.
CHECK_GUIDE = _GUIDE_HEAD + "and look at each item. " + _GUIDE_TAIL

#: ``loop.review: punch_list`` (TD-5482): a close-up of each named part,
#: and a measured scene for 3D.
PUNCH_CHECK_GUIDE = (
    _GUIDE_HEAD + "and close-ups of each named part from more than one angle; for 3D, also "
    "script the scene to measure the gaps and contacts between objects. " + _GUIDE_TAIL
)

LIST_ASK = (
    f"{NOTE_PREFIX} This turn is doing real work and has no todo list yet. Before the next "
    "step, write it with task_list: first every deliverable or requirement the user's message "
    "names, so nothing named is dropped, then your own steps. " + CHECK_GUIDE
)

PUNCH_LIST_ASK = (
    f"{NOTE_PREFIX} This turn is doing real work and has no todo list yet. Before the next "
    "step, write it with task_list: first every concrete thing the user's message names, each "
    'as its own item with its check (each deliverable, detail and placement, such as "the '
    'sign hangs above the door"), so nothing named is dropped, then your own steps. '
    + PUNCH_CHECK_GUIDE
)

REVIEW = (
    f"{NOTE_PREFIX} Review round {{round}}: every todo item is done or blocked. Before you "
    "finish:\n"
    "1. Run each item's check on the work as it is now. Actually run the tests, take fresh "
    "screenshots or rerun the experiment; do not rely on earlier results.\n"
    "2. Compare what you see with the user's request, item by item.\n"
    "3. Add a todo item for each problem you find, then work them.\n"
    "If this round finds nothing to fix, end with your final reply: how each item was checked, "
    "and anything not done."
)

#: The punch list (TD-5482), shared by its review round and its end check.
_PUNCH_STEPS = (
    "1. Re-read the user's request. Every concrete thing it names (a part, a detail, a "
    "placement, what rests on what) needs its own item with a check; add any that are missing."
    "\n2. Check each item on the work as it is now, with fresh results. Use the checks that fit "
    "the work:\n"
    "- Visual, UI or 3D: fresh screenshots, then close-ups of each named part from several "
    "angles, compared with your earlier screenshots. For 3D, also script the scene to report "
    "gaps and contacts between objects (bounding boxes): what should rest on or attach to "
    "something must touch it, and what should not intersect must not. Look closely at any "
    "shape meant to look natural.\n"
    "- Code: run the tests that cover each item.\n"
    "- App: launch it, use each flow and read its output.\n"
    "- Anything else: run the item's own check.\n"
    "3. Add a todo item for each problem you find, then work them.\n"
)

PUNCH_REVIEW = (
    f"{NOTE_PREFIX} Review round {{round}}: every todo item is done or blocked. Before you "
    "finish, go through the request as a punch list:\n" + _PUNCH_STEPS + "If this round finds "
    "nothing to fix, end with your final reply: how each item was checked, and anything not "
    "done."
)

#: Ends a review's note when files changed after the last check that passed.
CHANGED_SINCE_PASS = "Files changed after the last check passed: {files}"

RUN_CHECKS = (
    f"{NOTE_PREFIX} This review round ran no checks. Run each item's check now on the work as it "
    "is, rather than recalling earlier results. Then add an item for any problem, or give your "
    "final reply."
)

PUNCH_RUN_CHECKS = (
    f"{NOTE_PREFIX} This review round ran no checks: no tests, script, app run or fresh "
    "screenshot. Reading files is not a check. Run each item's check now on the work as it is. "
    "Then add an item for any problem, or give your final reply."
)

#: ``punch_list``: checks that failed or gave no result, and have not passed
#: since, with how each fell short (TD-5502, TD-5521).
PUNCH_CHECKS_LEFT = (
    f"{NOTE_PREFIX} These checks have not passed on the work as it is now:\n{{left}}\n"
    "Fix what they found and run each again so that its own exit code shows (no pipe and nothing "
    "after it), or add an item for the problem. If one was never meant to pass (a server you "
    "stopped, files that should differ) or cannot pass, say so in your final reply."
)

#: ``punch_list``: no check has a result: refused, timed out, or still running.
PUNCH_CHECKS_UNENDED = (
    f"{NOTE_PREFIX} No check this review round has passed: the last one {{state}}. Get its "
    "result, or run the check another way. If it cannot run, say so in your final reply."
)
CHECK_STILL_RUNS = "is still running in the background"
CHECK_NOT_RUN = "was refused, failed to start or did not run to its end"
CHECK_SAYS_NOTHING = "ended with an exit code that does not say whether it passed"


def checks_left_text(left: Iterable[LeftCheck]) -> str:
    """The note that names every check in *left*, with how it fell short."""
    lines = "\n".join(f"- `{check.command}`: {check.reason}" for check in left)
    return PUNCH_CHECKS_LEFT.format(left=lines)


#: The first request of a turn: what the last ending named (TD-5521).
_LEFT_BEFORE = "[Checks that had not passed when the last job ended]"
_LEFT_COUNT = "If you work on, these count until they pass on the work as it is then:"
_LEFT_ONLY_NAMED = (
    "From before. These say nothing about this job, unless it changes the same files, works on "
    "the same steps or runs them:"
)


def left_before_text(count: Iterable[LeftCheck], before: Iterable[LeftCheck]) -> str | None:
    """Which checks of the last ending count in this job, and which are only named."""
    parts = [
        "\n".join([head, *(f"- `{check.command}`: {check.reason}" for check in checks)])
        for head, checks in ((_LEFT_COUNT, list(count)), (_LEFT_ONLY_NAMED, list(before)))
        if checks
    ]
    return "\n".join([_LEFT_BEFORE, *parts]) if parts else None


REMIND_NO_LIST = (
    f"{NOTE_PREFIX} Reminder: this task has several steps. Keep a todo list with task_list."
)

REMIND_STALE = (
    f"{NOTE_PREFIX} Reminder: your todo list has not changed in a while. Update it with "
    "task_list if it no longer matches the work."
)

END_CHECK = (
    f"{NOTE_PREFIX} Before you finish, check the work once against the user's request: run "
    "each item's check on the work as it is now and compare the result with the request. Fix "
    "what falls short, then give your final reply: how each item was checked, and anything "
    "not done."
)

PUNCH_END_CHECK = (
    f"{NOTE_PREFIX} Before you finish, check the work once against the user's request as a "
    "punch list:\n" + _PUNCH_STEPS + "Then give your final reply: how each item was checked, "
    "and anything not done."
)


@dataclass(frozen=True)
class ReviewTexts:
    """The notes one ``loop.review`` sends (TD-5482)."""

    list_ask: str
    review: str
    run_checks: str
    end_check: str


#: ``basic`` is the wording from before ``loop.review``, unchanged.
REVIEW_TEXTS: dict[LoopReview, ReviewTexts] = {
    "basic": ReviewTexts(LIST_ASK, REVIEW, RUN_CHECKS, END_CHECK),
    "punch_list": ReviewTexts(PUNCH_LIST_ASK, PUNCH_REVIEW, PUNCH_RUN_CHECKS, PUNCH_END_CHECK),
}

PAUSE_REASON = (
    "The model stopped twice with {open} todo item{s} still open and did nothing in between. "
    "Resume to send it back to the next item, or Stop to end the turn."
)
