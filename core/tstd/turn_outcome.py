"""How a job ended: done and checked, done and not checked, or it needs the person (TD-5521).

A turn whose every item was blocked, or whose last check still failed, ended
like any other: "Turn complete". For a scheduled job that label is the first
thing the person sees. The loop already knows better, so the turn's end says
which of the three it was, and lists what is left with its reason. It is a
report, made once the turn is over: it stops nothing and sends nothing back.

Only a job has an outcome: a turn that wrote a file or set out to, worked from a
list, or was judged by a done-check. A question and its answer have none, and
neither do plan mode, unattended steps and helpers, which have their own ends.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from .goal_end import NEVER_MADE, NO_ANSWER, WRITE_WHEN_READY
from .protocol import TaskListItem, TurnComplete, TurnNeed, TurnOutcome
from .unmerged import UNMERGED
from .work_checks import named_files, shown_file

if TYPE_CHECKING:
    from .goal_steps import TurnGoalSteps
    from .job_checks import LeftCheck
    from .stop_check import TurnStopCheck
    from .todo_loop import TurnTodoLoop

#: What a need shows of a done-check's item, or of what a reply named as missing.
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
    "short": "left as done",
    "dropped": "dropped",
    "left": "left open",
    "unclear": "not clear",
    "changed": "files changed after the last check passed",
    "ask": "waits for your answer",
}
#: Needs that wait for nobody: they are named, and never make it "Needs you".
NAMED_ONLY = frozenset({"dropped", "left", "unclear"})
#: Those that are commands: the rest of what an earlier job left is work.
CHECKS = frozenset({"check", "unsettled"})
_PLAN = "The approved plan"


@dataclass(frozen=True)
class TurnEnding:
    """The outcome, None when the turn was no job, and what it leaves for the person to look at."""

    outcome: TurnOutcome | None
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
    never_made = _never_made(todo)
    asked = stop_check.outcome or steps.gave_up_on_goal
    unmerged = _unmerged(todo, todo.unmerged.left)
    merged = bool(unmerged) and todo.unmerged.worked
    if not (work.edited or never_made or todo.touched or asked or merged):
        # It only answered, and did not say whether the older work was asked for; or it
        # worked where the app sees no file change, and ended without a clear answer.
        only = [*_unclear(todo), *_own_plan(todo)]
        older = _older(todo, todo.older_open()) if todo.older_left else _off_the_list(todo)
        if todo.told_on:  # "Continue", and it only ran the check again (TD-5580)
            older = [*_left("check", work.failing), *unmerged, *older]
        return TurnEnding(None, only, older) if only or older else None
    work.set_gone_aside()
    needs = [*_goal(steps), *_items(todo), *_checks(todo, stop_check)]
    settled = stop_check.outcome == "passed" and stop_check.ran_command
    open_checks = [] if settled else work.unsettled
    unsettled = _left("unsettled", open_checks)
    counts = todo.left_named()
    left = [*_unclear(todo), *never_made, *unmerged, *_let_go(todo), *_still_open(counts)]
    dropped = _dropped(todo)
    short = _short(steps, [*needs, *dropped])
    named = [*needs, *unsettled, *short, *left, *dropped]
    # The last round allowed is over, so no round will run a check that failed
    # and has not passed since, whatever else passed after it. A command that is
    # not plainly a check may have failed at what no longer matters.
    given_up = todo.at_limit and any(check.failed and check.plainly for check in open_checks)
    before = [
        *_left("check", (check for check in work.from_before if not check.unsettled)),
        *_left("unsettled", (check for check in work.from_before if check.unsettled)),
        *_older(todo, [item for item in todo.older_open() if item not in counts]),
        *_unmerged(todo, todo.unmerged.older),
        *_older_short(todo, steps),
    ]
    # A check of this job is not told again as one from before (TD-5580).
    checks = {need.text for need in named if need.kind in ("check", "unsettled")}
    before = [n for n in before if n.kind not in ("check", "unsettled") or n.text not in checks]
    if needs or given_up:
        return TurnEnding("needs_you", named, before)
    if unsettled or left:
        return TurnEnding("unchecked", named, before)
    if stop_check.outcome == "passed" and not steps.short:
        return TurnEnding("checked", named, before)
    judged = work.last == "passed" and not work.unchecked and not todo.round_unchecked
    # A step left done though it fell short waits for the comparison with the goal.
    unanswered = steps.left_unanswered or bool(steps.short) or todo.goal_unsettled
    if judged and stop_check.outcome is None and not unanswered:
        return TurnEnding("checked", named, before)
    changed = work.changed_since_pass if not steps.short else None
    why = [TurnNeed(kind="changed", text=changed)] if changed else []
    return TurnEnding("unchecked", [*why, *named], before)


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
    """The steps of this turn that are not done, when it worked from the list."""
    if not todo.touched:
        return []
    items = todo.session.task_list
    blocked = [
        TurnNeed(kind="blocked", text=item.content, reason=blocked_reason(item))
        for item in items
        if item.status == "blocked" and item.content not in todo.older
    ]
    return [
        *blocked,
        *(TurnNeed(kind="open", text=item.content, reason=item.note) for item in todo.own_open()),
    ]


def blocked_reason(item: TaskListItem) -> str | None:
    """What the ending says of a blocked step (TD-5607): the agent's sentence to the user, or
    else its reason. What comes without them wakes nobody here, so they are to write then."""
    if item.ask or not item.waits_for:
        return item.ask or item.note
    end = "" if item.waits_for[-1] in ".!?\u2026" else "."
    return f"{item.waits_for}{end} {WRITE_WHEN_READY}"


def _let_go(todo: TurnTodoLoop) -> list[TurnNeed]:
    """The app's own open steps that the agent did not tick off when asked: the goal is met
    without them, or the agent would have said so."""
    return [*_still_open(todo.let_go()), *_own_plan(todo)]


def _still_open(steps: Iterable[TaskListItem]) -> list[TurnNeed]:
    return [TurnNeed(kind="left", text=item.content, reason=item.note) for item in steps]


def _own_plan(todo: TurnTodoLoop) -> list[TurnNeed]:
    """The approved plan this turn was to carry out, when no step on the list stands for it."""
    if not (todo.compares and todo.open_plan) or todo.unfinished():
        return []
    return [TurnNeed(kind="left", text=_PLAN, reason=_first_line(todo.open_plan))]


def _never_made(todo: TurnTodoLoop) -> list[TurnNeed]:
    """What the turn's changes were to write: they came back unrun, and none was made."""
    if not todo.goal_unsettled:
        return []
    return [
        TurnNeed(kind="left", text=file[:NEED_TEXT_CHARS], reason=NEVER_MADE)
        for file in todo.never_made
    ]


def _unmerged(todo: TurnTodoLoop, conflicts: Iterable[Path]) -> list[TurnNeed]:
    """The files that a git command left with a conflict in them."""
    root = Path(todo.session.workspace_path) if todo.session.workspace_path else None
    files = [shown_file(str(file), root) for file in conflicts]
    text = named_files(files, NEED_TEXT_CHARS)
    return [TurnNeed(kind="left", text=text, reason=UNMERGED)] if text else []


def _first_line(plan: str) -> str:
    return plan.strip().split("\n")[0].lstrip("# ")[:_REASON_CHARS]


def _unclear(todo: TurnTodoLoop) -> list[TurnNeed]:
    """The end that was not clear: what the reply named as missing, or that it did not say.

    Steps that stayed short, and changes that were never made, are named each by itself.
    """
    if not todo.goal_unsettled or todo.reason_named:
        return []
    named = [_missing(todo.goal_left)] if todo.goal_left else []
    why = todo.no_answer_why if todo.goal_answer == "unanswered" else ""
    if why or not named:
        named.append(TurnNeed(kind="unclear", text=NO_ANSWER, reason=why[:_REASON_CHARS] or None))
    return named


def _missing(missing: str) -> TurnNeed:
    long = len(missing) > NEED_TEXT_CHARS
    cut = missing[: NEED_TEXT_CHARS - 1] + "\u2026" if long else missing
    return TurnNeed(kind="unclear", text=cut, reason=missing if cut != missing else None)


def _short(steps: TurnGoalSteps, needs: list[TurnNeed]) -> list[TurnNeed]:
    """The steps left as done though they fell short; what else is said of one says why too."""
    said = {need.text for need in needs}
    return [
        TurnNeed(kind="short", text=name, reason=" ".join(step.why.split())[:_REASON_CHARS])
        for name, step in steps.short.items()
        if name not in said
    ]


def _older_short(todo: TurnTodoLoop, steps: TurnGoalSteps) -> list[TurnNeed]:
    """The same of an earlier job, named once like its open steps."""
    left = [
        TurnNeed(kind="short", text=name, reason=" ".join(step.why.split())[:_REASON_CHARS])
        for name, step in steps.older_short.items()
    ]
    told = todo.told_steps() if left else {}
    return [need for need in left if need.text not in told]


def _dropped(todo: TurnTodoLoop) -> list[TurnNeed]:
    """The steps the agent took off the job: the person reads which, and why."""
    return [
        TurnNeed(kind="dropped", text=item.content, reason=item.note) for item in todo.dropped()
    ]


def _older(todo: TurnTodoLoop, steps: Iterable[TaskListItem]) -> list[TurnNeed]:
    """The work from before the message that is no part of how this job ended. Each of the
    *steps*, open or blocked, is named once (last_ending.py). A plan is named when no step
    on the list is there."""
    left = [
        TurnNeed(
            kind="blocked" if item.status == "blocked" else "open",
            text=item.content,
            reason=blocked_reason(item) if item.status == "blocked" else item.note,
        )
        for item in steps
    ]
    told = todo.told_steps() if left else {}
    new = [need for need in left if told.get(need.text) != need]
    off_list = _off_the_list(todo)
    listed = bool(todo.older_open())
    return [*new, *(need for need in off_list if not (listed and need.text == _PLAN))]


def _off_the_list(todo: TurnTodoLoop) -> list[TurnNeed]:
    """The older work that no list shows: an approved plan, and what a job left without a
    clear end. It is named until it is done."""
    plan = todo.older_plan if todo.compares else ""
    return [
        *([TurnNeed(kind="left", text=_PLAN, reason=_first_line(plan))] if plan else []),
        *([_missing(todo.older_unclear)] if todo.older_unclear else []),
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


def outcome_title(outcome: str | None) -> str | None:
    """How a job ended, in its title alone. None for a turn that was no job."""
    return _TITLES.get(outcome or "")


def waits_for_answer(ending: TurnEnding | None, need: TurnNeed | None) -> TurnEnding | None:
    """*ending* of a turn that leaves *need*, what the chat held for the end (TD-5593)."""
    if need is None:
        return ending
    before = ending.before if ending is not None else []
    return TurnEnding("needs_you", [need, *(ending.needs if ending is not None else [])], before)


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
    title = outcome_title(outcome)
    if title is None:
        return not_run
    # What failed goes first, so that the cut never takes it. That the agent did not
    # answer is in the chat: here "not checked" says enough, unless there is a reason.
    told = [need for need in needs if need.get("text") != NO_ANSWER or need.get("reason")]
    left = _in_one_line([_need_line(need) for need in sorted(told, key=_no_failure)])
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
    kind = need.get("kind")
    how = "has not passed" if kind in CHECKS else "is still open"
    how = "is blocked" if kind == "blocked" else how
    return f"{need.get('text')} {how}{_in_brackets(need)}"


def _in_brackets(need: Mapping[str, Any]) -> str:
    # A check's report can run over many lines; the last says how it ended.
    reason = str(need.get("reason") or "").strip().rpartition("\n")[2]
    return f" ({reason})" if reason else ""


def ending_of(event: TurnComplete) -> str | None:
    """:func:`ending_line` for the event itself."""
    needs, before = ([need.model_dump() for need in left] for left in (event.needs, event.before))
    return ending_line(event.outcome, needs, before, event.not_run)
