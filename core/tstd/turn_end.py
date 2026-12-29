"""What the end of a turn leads to: by the steps that are left, and by what the reply says.

The steps that are not done are of these kinds (:func:`left_on`):

- ``own``: on the list the agent sent or took up for this job;
- ``app``: the app put it there, opened it again after the agent had ticked it off, or
  kept it when a later list of the agent's left it out. A mark on the step says so
  (``by_app``, ``kept_open``), over turns and restarts, until the agent names the step
  in a list of its own;
- ``waits``: blocked; ``answered``: blocked, and the person has written since, so they
  may have given what it waits for;
- ``older``: from before the person's last message, and not taken up since.

=================  ===========================  ==============================================
Not done           The reply                    What follows
=================  ===========================  ==============================================
own                first end, or work since     ``send_back``
own                no work, only a promise      ``promise``, once
own                no work since                ``stuck``: advice once a turn, then the end
app, no own        "met"                        closed as done first (:func:`met_closes`), if
                                                the app itself put it on, or work followed
app, no own        "met", no work since         ``name_app``, once
app, no own        "met" again                  ``leave_app``: named, and nothing waits for it
app, no own        anything else                as own, only that the first note about a step
                                                the agent had ticked or left is ``name_app``
answered, no more  "met", or no call at all     ``name_answered``, once
answered, no more  "met" again                  ``leave_answered``: an older step from then on
waits, or none     anything                     ``review``: the rounds, then the goal
none, one step     the work is as its check     ``compare`` with its message, once; ``judge``,
                   that passed saw it           and no review
older, or none     the turn worked              ``compare`` with its message, once; ``judge``
older, or none     the turn only answered       ``ask_older``, once for the same work, and when
                                                the message names a step of it
=================  ===========================  ==============================================

So "Goal: met" is stuck only while a step of the agent's own is left. The last
two rows are for a turn with no list of its own; one that changed nothing and only
promises is asked to do it (``promise``) before it ends or is compared. "Goal: needs the
user" that says only what an older step waits for already is "met" here: this job has all
it needs. So is "Goal: not met" that names only older steps, once the agent was told twice
that they are from before the message: that note puts nothing on the list. When the message
has a word of the older step, as if it brought the thing, the agent's need for it is a new one.

A question can stay without an answer: the reply is empty, the model's server refuses the
call, or a cap that the person set is reached. The turn is ``quiet`` then: the table is
read once more for the reply before the question, as if the app had nothing to ask. Only
where that leads to a review round, nobody has compared the finished work with the
request: the job ends as not checked, with the reason why no answer came.

``todo_loop.py`` does what the table says; nothing else decides it.
"""

from __future__ import annotations

from collections.abc import Container, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

from .goal_end import GoalState
from .protocol import TaskListItem
from .task_list import OPEN_STATUSES, UNFINISHED

Move = Literal[
    "send_back",
    "promise",
    "stuck",
    "not_met",
    "needs_user",
    "name_app",
    "leave_app",
    "name_answered",
    "leave_answered",
    "review",
    "compare",
    "judge",
    "ask_older",
    "end",
]


@dataclass(frozen=True)
class Left:
    """The steps that are not done, by kind."""

    own: Sequence[TaskListItem] = ()
    app: Sequence[TaskListItem] = ()
    waits: Sequence[TaskListItem] = ()
    answered: Sequence[TaskListItem] = ()
    older: Sequence[TaskListItem] = ()


def left_on(
    items: Iterable[TaskListItem],
    *,
    older: Container[str] = (),
    answered: Container[str] = (),
    let_go: Container[str] = (),
    marks: bool = True,
) -> Left:
    """The unfinished *items* by kind.

    *older* and *answered* name the steps of those kinds, *let_go* those of the app's that
    nothing waits for any more. Without *marks* every open step is the agent's own.
    """
    kinds: dict[str, list[TaskListItem]] = {}
    for item in items:
        if item.status not in UNFINISHED or item.content in let_go:
            continue
        if item.content in older:
            kind = "older"
        elif item.status not in OPEN_STATUSES:
            kind = "answered" if item.content in answered else "waits"
        else:
            kind = "app" if marks and (item.by_app or item.kept_open) else "own"
        kinds.setdefault(kind, []).append(item)
    return Left(**kinds)


@dataclass(frozen=True)
class Reply:
    """What the reply that ends the turn says."""

    #: Its goal line, once the app had asked for one.
    state: GoalState | None = None
    #: "Goal: met", and nothing beside it is named as not done.
    met: bool = False
    #: It ends with what the agent will do next.
    promises: bool = False
    #: It is only "Nothing to do now".
    nothing_now: bool = False


@dataclass(frozen=True)
class Turn:
    """What the turn did, and what it was asked, since the person's last message."""

    #: It has a list to work from, and that holds only what the app put there.
    listed: bool = False
    list_of_app: bool = False
    #: Tool calls: all of them, and those since the app's last note.
    calls: int = 0
    since: int = 0
    #: It changed something, or a change came back unrun.
    acted: bool = False
    #: It is held to a job: it changed something, or goes on with what the chat has.
    works: bool = False
    #: It made the calls that make a job without a list.
    began: bool = False
    #: The app sent it back to its open steps in this round.
    sent_back: bool = False
    #: The steps it was asked about by name.
    asked_about: frozenset[str] = field(default=frozenset())
    promise_asked: bool = False
    compared: bool = False
    #: Older work is open that the agent was not asked about.
    older_new: bool = False
    #: The app's question got no answer, so nothing is asked.
    quiet: bool = False
    #: The job was one step, and the work is as the check of it that passed saw it (TD-5594).
    small: bool = False


def not_asked(steps: Iterable[TaskListItem], turn: Turn) -> list[TaskListItem]:
    """Those of *steps* that the agent is still to be asked about by name."""
    if turn.quiet:
        return []
    return [step for step in steps if step.content not in turn.asked_about]


def next_move(left: Left, reply: Reply, turn: Turn) -> Move:
    """The table above."""
    promises = reply.promises and not (turn.promise_asked or turn.quiet)
    if left.own or (left.app and not reply.met):
        if not left.own and all(step.by_app for step in left.app):
            # The step is what the reply said was missing: what it says now takes its place.
            if reply.state == "not_met" and turn.since:
                return "not_met"
            if reply.state == "needs_user":
                return "needs_user"
        if turn.since or not turn.sent_back:
            if turn.quiet and not left.own:
                return "leave_app"
            kept = [step for step in left.app if step.kept_open]
            return "name_app" if not left.own and not_asked(kept, turn) else "send_back"
        return "promise" if promises else "stuck"
    if left.app:
        return "name_app" if not_asked(left.app, turn) else "leave_app"
    if left.answered and (reply.met or not turn.calls):
        if not_asked(left.answered, turn):
            return "name_answered"
        return "leave_answered" if reply.met else "end"
    if turn.small and not turn.quiet:
        return "judge" if turn.compared else "compare"
    if turn.listed and not (turn.list_of_app and reply.met):
        # Asked about its steps and with no call made, there is no work to review.
        return "judge" if reply.met and turn.asked_about and not turn.calls else "review"
    if turn.works or turn.compared or (turn.began and not reply.nothing_now):
        if promises and not turn.acted:
            return "promise"
        if turn.compared:
            return "judge"
        return "end" if turn.quiet else "compare"
    if turn.older_new and not turn.quiet:
        return "ask_older"
    return "promise" if promises and not turn.acted else "end"


def met_closes(step: TaskListItem, opened_at: Mapping[str, int], calls: int) -> bool:
    """Whether "Goal: met" closes *step*: the app itself put it on the list, or the agent
    worked since the app opened it. *opened_at* has the calls it had made by then."""
    return step.by_app or (step.kept_open and calls > opened_at.get(step.content, calls))
