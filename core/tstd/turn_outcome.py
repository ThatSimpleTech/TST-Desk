"""How a job ended: done and checked, done and not checked, or it needs the person (TD-5521).

A turn whose every item was blocked, or whose last check still failed, ended
like any other: "Turn complete". For a scheduled job that label is the first
thing the person sees. The loop already knows better, so the turn's end says
which of the three it was, and lists what is left with its reason. It is a
report, made once the turn is over: it stops nothing and sends nothing back.

Only a job has an outcome: a turn that wrote a file, worked from a list, or
was judged by a done-check. A question and its answer have none, and neither
do plan mode, unattended steps and helpers, which have their own ends.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from .protocol import TurnComplete, TurnNeed, TurnOutcome
from .task_list import open_items

if TYPE_CHECKING:
    from .goal_steps import TurnGoalSteps
    from .job_checks import LeftCheck
    from .stop_check import TurnStopCheck
    from .todo_loop import TurnTodoLoop

#: What a need shows of a done-check's item.
NEED_TEXT_CHARS = 200
_REASON_CHARS = 500
# How many a one-line text names before it counts the rest; the chat lists all.
_LINE_NEEDS = 5

#: Heads what an earlier job left, after this one's own ending.
FROM_BEFORE = ". From before: "

_TITLES = {
    "checked": "Done and checked",
    "unchecked": "Done, not checked",
    "needs_you": "Needs you",
}
_NEED_WORDS = {
    "goal": "no goal",
    "blocked": "blocked",
    "open": "not done",
    "check": "check still fails",
    "unsettled": "has not passed",
    "changed": "files changed after the last check passed",
}


@dataclass(frozen=True)
class TurnEnding:
    """The outcome, and what it leaves for the person to look at."""

    outcome: TurnOutcome
    needs: list[TurnNeed] = field(default_factory=list)
    #: What an earlier job left, which did not decide the outcome.
    before: list[TurnNeed] = field(default_factory=list)


def turn_ending(
    todo: TurnTodoLoop, steps: TurnGoalSteps, stop_check: TurnStopCheck
) -> TurnEnding | None:
    """How the turn these three watched ended, or None when it was no job."""
    session = todo.session
    router = session.router
    if session.autonomy or session.delegate_depth >= 1:
        return None
    if router is not None and router.plan_mode:
        return None
    work = todo.work
    if not (work.edited or todo.touched or stop_check.outcome or steps.gave_up_on_goal):
        return None
    work.set_gone_aside()
    needs = [*_goal(steps), *_items(todo), *_checks(todo, stop_check)]
    settled = stop_check.outcome == "passed" and stop_check.ran_command
    open_checks = [] if settled else work.unsettled
    unsettled = _left("unsettled", open_checks)
    # The last round allowed is over, so no round will run a check that failed
    # and has not passed since, whatever else passed after it. A command that is
    # not plainly a check may have failed at what no longer matters.
    given_up = todo.at_limit and any(check.failed and check.plainly for check in open_checks)
    before = [
        need
        for kind in ("check", "unsettled")
        for need in _left(kind, (c for c in work.from_before if c.unsettled == (kind != "check")))
    ]
    if needs or given_up:
        return TurnEnding("needs_you", [*needs, *unsettled], before)
    if unsettled:
        return TurnEnding("unchecked", unsettled, before)
    judged = work.last == "passed" and not work.unchecked and not todo.round_unchecked
    judged = judged and stop_check.outcome is None
    judged = judged and not (steps.left_unanswered or steps.fell_short)
    if stop_check.outcome == "passed" or judged:
        return TurnEnding("checked", before=before)
    changed = work.changed_since_pass
    return TurnEnding(
        "unchecked", [TurnNeed(kind="changed", text=changed)] if changed else [], before
    )


def _goal(steps: TurnGoalSteps) -> list[TurnNeed]:
    """The goal nobody could write, once the turn ended for want of it (TD-5524).

    A command may have been meant only to look, so it is not called a change.
    """
    if not steps.gave_up_on_goal:
        return []
    count, edits = steps.sent_back.calls, steps.sent_back.edits
    if edits == count:
        left, calls = "changes were not made", "changes"
    elif edits == 0:
        left, calls = "commands did not run", "commands"
    else:
        left, calls = "commands and changes did not run", "calls"
    return [
        TurnNeed(
            kind="goal",
            text=f"The agent wrote no goal, and no message says what to do, so its {left}",
            reason=f"{count} {calls} were sent back",
        )
    ]


def _items(todo: TurnTodoLoop) -> list[TurnNeed]:
    """The list's items that are not done, when the turn worked from it or the
    last ending named some."""
    if not todo.touched and not todo.steps_named:
        return []
    items = todo.session.task_list
    blocked = [
        TurnNeed(kind="blocked", text=item.content, reason=item.note)
        for item in items
        if item.status == "blocked"
    ]
    return [
        *blocked,
        *(
            TurnNeed(kind="open", text=item.content, reason=item.note)
            for _, item in open_items(items)
        ),
    ]


def _checks(todo: TurnTodoLoop, stop_check: TurnStopCheck) -> list[TurnNeed]:
    """The checks that still fail: the done-check's items, or the turn's own.

    A goal in words is judged from the reply, so meeting it does not settle a
    command that failed; a done-check that runs commands does (it is the check).
    What the last ending named is listed beside the done-check's items.
    """
    if stop_check.outcome == "failed":
        items = [
            TurnNeed(
                kind="check", text=item[:NEED_TEXT_CHARS], reason=detail[-_REASON_CHARS:] or None
            )
            for item, detail in stop_check.failing
        ]
        return [*items, *_left("check", (c for c in todo.work.failing if c.carried))]
    if stop_check.outcome == "passed" and stop_check.ran_command:
        return []
    return _left("check", todo.work.failing)


def _left(kind: Literal["check", "unsettled"], checks: Iterable[LeftCheck]) -> list[TurnNeed]:
    return [TurnNeed(kind=kind, text=check.command, reason=check.reason) for check in checks]


def ending_line(
    outcome: str | None,
    needs: Iterable[Mapping[str, Any]],
    before: Iterable[Mapping[str, Any]] = (),
    not_run: str | None = None,
) -> str | None:
    """The ending in one line of plain text, for an alert, a receipt and the command line.

    *needs*, *before* and *not_run* are the event's as JSON has them, which is
    what a client reads.
    """
    title = _TITLES.get(outcome or "")
    if title is None:
        return not_run
    # What failed goes first, so that the cut never takes it.
    left = _in_one_line([_need_line(need) for need in sorted(needs, key=_no_failure)])
    line = f"{title}: {left}" if left else title
    old = _in_one_line([_before_line(need) for need in sorted(before, key=_no_failure)])
    line = f"{line}{FROM_BEFORE}{old}." if old else line
    return f"{line.rstrip('.')}. {not_run}" if not_run else line


def _in_one_line(lines: list[str]) -> str:
    more = len(lines) - _LINE_NEEDS
    return "; ".join([*lines[:_LINE_NEEDS], *([f"and {more} more"] if more > 0 else [])])


def _no_failure(need: Mapping[str, Any]) -> bool:
    """False for a check that ran to its end and failed."""
    failed = str(need.get("reason") or "").startswith("exited with")
    return need.get("kind") != "check" and not (need.get("kind") == "unsettled" and failed)


def _need_line(need: Mapping[str, Any]) -> str:
    words = _NEED_WORDS.get(str(need.get("kind")), "left")
    return f"{words}: {need.get('text')}{_in_brackets(need)}"


def _before_line(need: Mapping[str, Any]) -> str:
    return f"{need.get('text')} has not passed{_in_brackets(need)}"


def _in_brackets(need: Mapping[str, Any]) -> str:
    # A check's report can run over many lines; the last says how it ended.
    reason = str(need.get("reason") or "").strip().rpartition("\n")[2]
    return f" ({reason})" if reason else ""


def ending_of(event: TurnComplete) -> str | None:
    """:func:`ending_line` for the event itself."""
    needs, before = ([need.model_dump() for need in left] for left in (event.needs, event.before))
    return ending_line(event.outcome, needs, before)
