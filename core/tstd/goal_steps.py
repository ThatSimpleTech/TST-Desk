"""The goal comes first, and each step that changed the work is compared with it (TD-5466).

The owner: "the harness needs to enforce the goal write and a step
comparison to the goal": does the work just completed bring the project
closer to the stated goal, at top quality? On top of the todo loop
(TD-5459):

- **The goal comes first.** A call that changes the work (``todo_loop.
  is_change``) comes back unrun until the session holds a goal: the
  user's request in the model's words, what top quality means, and how it
  will be checked. The model writes it with ``task_list``; it heads the
  list and rides with it at the end of every request. A model that goes on
  without one is offered ``task_list`` alone for one request; when that
  brings none, the app writes it from the user's own message
  (TD-5524, :mod:`tstd.app_goal`), and the work goes on. In a chat that has
  had a goal, a small follow-up runs without one
  (``TurnTodoLoop.runs_free``). A model that answers in words instead is
  asked too, always where nobody can answer it; a turn that ends with such
  a call unrun says so (:mod:`tstd.sent_back`).
- **Each changing step is asked** (``loop.goal_check: per_change``).
  After a batch in which a change ran and its result came back, a note
  asks: closer, not closer or not sure, and why, resting on something seen
  after the change. The model answers on the first line of its next
  reply, so no extra model call is made. A reply that does not answer gets
  its calls back unrun with the question, twice at most; then the step
  goes through as ``unanswered``.
- **The answer is acted on.** ``closer``: carry on. ``not closer``: the
  step is undone from its checkpoints (TD-705, TD-5125), or outside git
  from the copies its file writes kept (TD-5478, :mod:`tstd.step_undo`),
  unless the model says why it stays ("not closer, keep: ..."), and the
  open item's note records what did not work. ``not sure``: edits wait
  until a check runs, and the step stays open: the check's batch joins
  it, so the answer after the check is for both, and not closer undoes
  both. The wait begins with the next reply: an edit that came with the
  answer was written before anybody asked for a check, so it runs and
  belongs to that step (TD-5588). Not sure once more, with no change seen
  since the last time: the step is left as it is and the turn goes on, with
  no question before the next change.
- **Finishing an item is asked too.** Marking items done asks whether
  each does its own part of the goal, to the goal's quality: yes, no or
  not sure. What other steps still have to do does not count against it:
  a step that only looked round was sent back for as long as the pages
  were not written. No, or not sure, reopens it.

``per_item`` (TD-5481, the default) asks only the item question, worded
to name the check run or what falls short, and takes "yes" only when a
check (:class:`~tstd.step_checks.StepChecks`: a command off the read-only
list, a browser or desktop tool, or a look at what was edited) ran after
the last edit. A command that exited non-zero is no such check, nor is one
still running as a background job until ``shell_job_output`` shows it ended
with 0 (TD-5502): the item reopens with the exit code in its note, and no
look answers that. It does end the wait after a not sure, so the model can
fix what the check found. A look is a check here because for many steps it
is the only one: an archive, a copy, a new name. One that shows nothing of
the change is none (TD-5521). How the job ends still rests on what was run
(:mod:`tstd.turn_outcome`). A "yes" without a check counts as not sure.
Nothing is undone: an item spans many steps, and reopening it with its note
is the remedy. Asking after every change cost about twice the calls on small
tasks and was nearly always "closer".

**An item is reopened once for each change** (TD-5521). Marked done again with
no change seen since it was reopened (no edit after which the files are
not as before, and no check that ended differently than its last run), it
stays as the model marked it: three test jobs went round here for as long
as they ran. Its note keeps what fell short, the comparison with the goal
before the turn's end names it (``goal_end.py``), and until that is settled
the job does not end as checked, its ending names the item with what
fell short (``turn_outcome.py``), and so for a later one that goes on with
the same list. "Met" settles it, and so does a yes when it is marked done anew once
something has changed; where the agent only lacked a check, a test or a build
that passed since does too, unless it had been a no before. It is not asked about
with the items that are marked done after it: one answer is for all that a question
names, so what an old one lacks would reopen the finished ones, and a yes to them
would settle it. So an item that had a no and is marked done again with others is
asked about first, and the others with the next question (TD-5580). An item
is the same one when its text is, or when the list takes the new text for the old
(:func:`~tstd.task_list.merge_left_out`).

In both, only a check, or a look that counts as one, ends the wait after
a not sure, and so does a "no": the model has just said what is missing,
so it may work on it. A check that the app named ends it too when it is run
word for word, whatever it shows, and once an edit came back for want of an
item's check any look does. An item left as done waits for nothing
either. A look
ends the wait and asks nothing anew: a step open since a not sure is asked
about again after a check, or with the next change. Reads and searches are
never asked: they complete no work. Each answer logs a ``goal_check``
event, the turn's record of how its steps went. Plan mode, unattended runs
and delegate children are left alone.

A turn that waits for its model server goes on after a restart
(``server_wait.py``): the open question, the items put back or left as done
and what the checks said are in the chat's row, with where the todo loop
stands (:meth:`TurnGoalSteps.place`). Between turns the row keeps the items
that fell short (:meth:`TurnGoalSteps.kept`), so the next message after a
restart knows them too.

``loop.enforcement`` (TD-5459) decides how much runs: ``enforce`` has all
of it; ``end_check`` keeps the goal gate but asks no step or item
question; ``remind`` and ``off`` have neither.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NamedTuple

from .after_write import WRITE_TOOLS
from .app_goal import APP_WROTE, app_goal
from .config import GoalCheckMode, LoopEnforcement, LoopReview
from .file_rewind import apply_rewind, plan_rewind
from .file_rewind_log import RewindError
from .late import jsonschema
from .logging import get_logger
from .protocol import GoalAnswer, GoalCheck, TaskListItem, WorkGoal
from .provider import ChatMessage, ToolDefinition
from .run_again import may_run_again
from .sent_back import SentBack, asks_the_person, last_turn_left_calls_unrun
from .step_actions import StepActions
from .step_checks import LOOKS, SHOWED_NOTHING, StepChecks
from .step_undo import StepPreimages, StepUndo, uncopied_labels
from .task_list import (
    UNFINISHED,
    ListRefused,
    next_open,
    note_goal_change,
    read_call,
    read_changes,
    sends_changes,
    set_task_list,
)
from .todo_loop import CHECK_GUIDE, NOTE_PREFIX, add_note
from .todo_notes import NOT_TWICE, PUNCH_CHECK_GUIDE
from .tools.task_list import TASK_LIST_TOOL
from .verdict import NOT_FAILED_TO, SIGNS
from .work_checks import EDIT_TOOLS, NOT_ENDED, is_change, took_effect
from .work_checks import GATE_CODE as GATE_CODE

if TYPE_CHECKING:
    from .session import Session
    from .tools.results import ToolResult

log = get_logger(__name__)

Scope = Literal["step", "item"]

#: How many times a reply that does not answer is asked again.
MAX_ASKS = 2

#: The longest ``undo_note`` a ``goal_check`` event carries.
_UNDO_NOTE_CHARS = 300

_NOTE_CHARS = 500
_REASON_CHARS = 500

NO_GOAL = (
    f"{NOTE_PREFIX} Not run: write the goal first. Call task_list with goal (request: the "
    "user's request in your words; quality: what top quality means for this task; check: how "
    "it will be checked) and your todo list, starting with every item the user's message "
    "names. " + CHECK_GUIDE + " Then make this call again."
)

#: ``NO_GOAL`` under ``loop.review: punch_list`` (TD-5482): the list asks for
#: every concrete thing the request names, as the todo loop's own ask does.
PUNCH_NO_GOAL = (
    f"{NOTE_PREFIX} Not run: write the goal first. Call task_list with goal (request: the "
    "user's request in your words; quality: what top quality means for this task; check: how "
    "it will be checked) and your todo list: first every concrete thing the user's message "
    "names, each as its own item with its check (each deliverable, detail and placement), then "
    "your own steps. " + PUNCH_CHECK_GUIDE + " Then make this call again."
)

#: After ``NO_GOAL`` the second time (TD-5524).
LIST_ONLY = (
    "The next request offers only task_list, so write the goal there. Every other tool comes "
    "back right after."
)

#: The model answered in words after a command came back, which it may have meant
#: only to look: whether the person asked for what it does is for the model to say.
#: The model answered in words where a goal was asked for.
STILL_NO_GOAL = (
    f"{NOTE_PREFIX} The goal is still not written, so nothing you tried has run. {LIST_ONLY}"
)

UNDONE = (
    f"{NOTE_PREFIX} Not run: the last step was just undone because you answered not closer. "
    "Look at the files as they are now, then try a different approach."
)

CHECK_FIRST = (
    NOTE_PREFIX + " Not run: you answered not sure, so check the result first{check}, before any "
    "more edits."
)

#: Per item (TD-5481): what a "yes" rests on. Each only looks at the result: a step that
#: sent the letters is not to run again (TD-5609).
CHECK_KINDS = (
    "tests, a build or the app; a screenshot of a page; or read, search or list what you edited"
)

#: Per item: an edit while a "yes" with no check behind it waits for one.
NO_CHECK_YET = (
    NOTE_PREFIX + " Not run: no check has run since your last edit. Check the result first{check}, "
    "before any more edits."
)

#: What the record says of a "yes" with no check behind it, and the item's note.
_UNCHECKED = "Yes, with no check after the last edit"
_NO_CHECK_NOTE = "No check ran after the last edit"


def goal_line(goal: WorkGoal | None) -> str:
    if goal is None:
        return "Goal: none written yet."
    return f"Goal: {goal.request} Top quality means: {goal.quality}"


#: How every such question ends: what the answer means stands above it, and below it
#: nothing but the lines themselves.
_FIRST_LINE = "Answer on the first line of your next reply, with one of these lines:\n"
_SAY_CLOSER = "Closer, <why>\nNot closer, <why>\nNot closer, keep: <why>\nNot sure, <why>"


def step_question(goal: WorkGoal | None) -> str:
    """The note after a step that changed the work."""
    return (
        f"{NOTE_PREFIX} {goal_line(goal)} Does the work you just did bring the project closer "
        "to it, at top quality? Rest the answer on something you saw after the change: a test "
        "result, a fresh screenshot compared with the one before, a number. If you have not "
        "checked yet, it is not sure. A step that is not closer is undone, unless you say to keep "
        f"it. {_FIRST_LINE}{_SAY_CLOSER}"
    )


#: What the first line of an answer about finished items holds, by ``goal_check``.
_SAY_WHY = "Yes, <why>\nNo, <why>\nNot sure, <why>"
_SAY_CHECK = (
    "Yes, <the check that passed>\nNo, <what falls short>\nNot sure, <what is still to check>"
)
_NEXT_LINE = "First line of your next reply:\n"


def _marked_done(goal: WorkGoal | None, items: Sequence[str]) -> str:
    """The question about finished items: each one's own part, and nothing of the others'.
    The goal is not said again: the list that ends the request is headed by it (TD-5589)."""
    names, each = "; ".join(f'"{name}"' for name in items), "it" if len(items) == 1 else "each"
    whole = "the goal below" if goal is not None else "the request"
    return (
        f"{NOTE_PREFIX} You marked {names} done. Does {each} do its own part of {whole}, to its "
        "quality? (Other steps don't count.)"
    )


def item_question(goal: WorkGoal | None, items: Sequence[str]) -> str:
    """The note after the model marked items done."""
    return f"{_marked_done(goal, items)} A no or not sure reopens it. {_NEXT_LINE}{_SAY_WHY}"


def item_check_question(goal: WorkGoal | None, items: Sequence[str]) -> str:
    """Per item (TD-5481): the one question for items marked done."""
    return (
        f"{_marked_done(goal, items)} A yes needs a check that passed after your last edit and "
        f"does nothing twice; a no or not sure reopens it. {_NEXT_LINE}{_SAY_CHECK}"
    )


#: Dashes a model may put after a label or a word: hyphen, en and em dash.
_DASHES = "\\-\u2013\u2014"
_LEAD = re.compile(
    r"^[\s>*_`#\u2022"
    + SIGNS
    + _DASHES
    + r"]*(?:(?:answer|step|item)\s*[:"
    + _DASHES
    + r"]\s*)?[\s*_`]*",
    re.IGNORECASE,
)
#: The word is the answer only when a comma, colon, dash, full stop or the
#: line's end follows it (TD-5502): "No problem, the tests pass" is not a no.
#: A hyphen inside a word ("No-op") is not a dash.
_WORD = re.compile(
    r"^(not\s+closer|closer|not\s+sure|unsure|yes|no|fail(?:s|ed)?|falls\s+short)\b[\s*_`]*"
    r"(?:(?:[:,.\u2013\u2014]|(?<!\w)-|-(?!\w))[:,.;!" + _DASHES + r"]*"
    # The mark that closes "**Yes:** ...", not one that opens the reason.
    r"(?:(?:\*{1,2}|_{1,2})(?=\s|$))?|$)\s*(.*)$",
    re.IGNORECASE | re.DOTALL,
)
#: A written fail needs no mark after it: "Fail because the tests break".
_FAIL = re.compile(
    rf"^(?:it\s+)?(fail(?:s|ed|ing|ure)?|falls\s+short)\b{NOT_FAILED_TO}(?![-\w])[\s*_`:]*(.*)$",
    re.IGNORECASE | re.DOTALL,
)
#: The line sent back as it was given answers nothing.
_UNFILLED = re.compile(r"<\s*(?:why|the\s+check\s+that|what)\b[^<>]*>\W*$", re.IGNORECASE)
_KEEP = re.compile(r"^keep\b\s*[:" + _DASHES + r"]?\s*(.*)$", re.IGNORECASE | re.DOTALL)

_STEP_WORDS: dict[str, GoalAnswer] = {
    "closer": "closer",
    "not closer": "not_closer",
    "not sure": "not_sure",
    "unsure": "not_sure",
}
_ITEM_WORDS: dict[str, GoalAnswer] = {
    "yes": "closer",
    "no": "not_closer",
    "not sure": "not_sure",
    "unsure": "not_sure",
    # A model may answer an item in the step's words; they mean the same.
    "closer": "closer",
    "not closer": "not_closer",
    # A written fail is a no, however it is put (TD-5520).
    "fail": "not_closer",
    "fails": "not_closer",
    "failed": "not_closer",
    "failing": "not_closer",
    "failure": "not_closer",
    "falls short": "not_closer",
}


def read_answer(text: str, scope: Scope) -> tuple[GoalAnswer, str, bool] | None:
    """``(answer, reason, kept)`` from the reply's first line, or None.

    Markdown marks and an ``Answer:`` label before the word are skipped.
    ``kept`` is a "not closer, keep: <why>" for a step.
    """
    first = next((line for line in text.splitlines() if line.strip()), "")
    line = _LEAD.sub("", first, count=1)
    match = _WORD.match(line) or _FAIL.match(line)
    if match is None:
        return None
    word = " ".join(match.group(1).lower().split())
    answer = (_STEP_WORDS if scope == "step" else _ITEM_WORDS).get(word)
    if answer is None:
        return None
    reason = match.group(2).strip()
    if _UNFILLED.search(reason):
        return None
    kept = False
    if answer == "not_closer" and scope == "step":
        keep = _KEEP.match(reason)
        if keep is not None:
            kept = True
            reason = keep.group(1).strip()
    return answer, reason[:_REASON_CHARS], kept


#: The request itself is at fault: a bad request, or one that cannot be processed.
_REQUEST_REFUSED = frozenset({400, 422})


def _yes_needs(run: str, shortfall: str | None, files: str | None, *, again: bool) -> str:
    """What a "yes" with no passed check behind it is told (TD-5609). *run* is the item's
    check when it changes nothing, else "", *files* are the edited ones, and *again*: the
    last check was a test or a build, which may run once more."""
    look = f"with something that changes nothing ({CHECK_KINDS}); {NOT_TWICE}."
    if shortfall is None:
        edit = f"your last edit ({files})" if files else "your last edit"
        now = f"Run its check ({run}) now." if run else f"Check the result now {look}"
        return f" Yes needs a check after {edit}, and none ran. {now}"
    text = f" Yes needs a check that passes after your last edit, and the last one {shortfall}. "
    if shortfall == NOT_ENDED:
        or_else = ", or run it again" if again else f", but {NOT_TWICE}"
        return f"{text}Read it with shell_job_output until it ends{or_else}."
    if shortfall == SHOWED_NOTHING:
        return f"{text}Look at what you changed, or check it {look}"
    then = f"run a check of the result that passes and changes nothing; {NOT_TWICE}"
    if again:
        then = f"run {f'its check ({run})' if run else 'it'} again"
    return (
        f"{text}Fix what it found, then {then}. If it cannot pass, mark the item blocked with "
        "the reason in note."
    )


def _is_one(command: str, checks: Sequence[str]) -> bool:
    """Whether *command* is one of *checks* word for word, as far as the list held it: a
    long one is cut there, with a mark at its end (``task_list.item_from_call``)."""
    ran = " ".join(command.split())
    return any(
        ran == check or (check[-1] == "\u2026" and ran.startswith(check[:-1].rstrip()))
        for check in (" ".join(check.split()) for check in checks)
    )


def _with_note(item: TaskListItem, text: str) -> TaskListItem:
    """*item* with *text* after its note, the newest kept when it is too long."""
    note = f"{item.note} | {text}" if item.note else text
    return item.model_copy(update={"note": note[-_NOTE_CHARS:]})


def sets_goal(calls: Sequence[tuple[str, Mapping[str, Any]]], session: Session) -> bool:
    """True when the batch writes a goal: its changes may run with it.

    A call ``task_list`` refuses writes none (TD-5524), whether the goal or an
    item is at fault, nor does one with no items when *session* has no list: an empty
    list clears the goal.
    """
    return any(
        name == "task_list"
        and arguments.get("goal") is not None
        and _saves_goal(arguments, session)
        for name, arguments in calls
    )


def _saves_goal(arguments: Mapping[str, Any], session: Session) -> bool:
    """The two checks a ``task_list`` call meets before it is saved, in their order."""
    if not jsonschema.Draft202012Validator(TASK_LIST_TOOL.parameters).is_valid(dict(arguments)):
        return False
    sent = arguments["tasks"], arguments["goal"]
    try:
        _, goal = read_changes(*sent) if sends_changes(session, *sent) else read_call(*sent)
    except ListRefused:
        return False
    return goal is not None


#: What a turn keeps of its steps across a restart: the
#: open question, when each step was put back, what an edit waits for, and how often it was
#: asked for a goal. What the ones left as done fall short in, the checks, and the calls that
#: came back for want of a goal go beside it.
_PLACE = (
    *("pending", "pending_items", "deferred_items", "asks", "left_unanswered"),
    *("needs_check", "_items_wait", "_check_first", "_named", "_item_answers", "_reopened_at"),
    *("_said_no", "_never_ran", "_told_again", "_looked_at"),
    *("step_seq", "_step_tools", "_step_open", "_unsure_at"),
    *("asked_at_end", "ended_by"),
    *("gave_up_on_goal", "_goalless_replies", "_only_list", "_at_once"),
)
#: And in the middle of a reply's calls: what the reply said and led to (TD-5587).
_MIDWAY = (
    *("unanswered", "acted", "undone_this_reply", "asks_the_person", "_last_chance"),
    *("_held", "_held_back", "_batch_seq", "_asked_for", "_wait_from_next"),
)


class ShortStep(NamedTuple):
    """An item that stayed done though it fell short."""

    why: str
    #: Which of the turn's answers about items said so last.
    answer: int
    #: How many tests, builds and the like had passed by then, when the agent only lacked
    #: a check; None where it said no itself.
    passes: int | None = None


class TurnGoalSteps:
    """One interactive turn's goal gate and step comparisons."""

    def __init__(
        self,
        session: Session,
        turn_id: str,
        mode: LoopEnforcement = "enforce",
        goal_check: GoalCheckMode = "per_item",
        *,
        review: LoopReview = "punch_list",
        asked: str = "",
        retry: bool = False,
        place: Mapping[str, Any] | None = None,
        unattended: bool = False,
    ) -> None:
        """*retry*: it is a failed turn, tried again. *place* is where a restart cut the turn off
        while it waited, as :meth:`TurnTodoLoop.place` has it."""
        self.session = session
        self._no_goal = NO_GOAL if review == "basic" else PUNCH_NO_GOAL
        self.turn_id = turn_id
        self.gate = mode in ("enforce", "end_check")
        self.asks_steps = mode == "enforce"
        # TD-5481: ``per_item`` asks only when items are marked done.
        self.per_change = goal_check == "per_change"
        self.pending: Scope | None = None
        self.pending_items: list[str] = []
        self.deferred_items: list[str] = []
        self.asks = 0
        self.unanswered = False
        # The latest question about finished items got no answer at all, so
        # nothing says they meet the goal's bar (TD-5521).
        self.left_unanswered = False
        # The turn's end asked a question, after the reply with this id.
        self.asked_at_end = False
        self.ended_by: str | None = None
        # Calls sent back because no goal is written, and the replies that
        # sent them (TD-5524).
        self.sent_back = SentBack()
        # The commands among them, once there is a goal, until one more runs.
        self._never_ran = ""
        self._goalless_replies = 0
        self._goalless_now = False
        # The message that started the job: the app's goal is made of its words.
        self._asked = asked
        # The next request offers ``task_list`` alone; then the reply to it is
        # being read, and a goal it does not write the app does.
        self._only_list = False
        self._last_chance = False
        #: No message says what to do, so not even the app could write a goal.
        self.gave_up_on_goal = False
        # What the app's goal said when the chat was last told of it.
        self._announced: WorkGoal | None = None
        #: The latest reply ends in a question to the person.
        self.asks_the_person = False
        # Nobody can answer this turn: a scheduled run, or one that denies every ask.
        self._unattended = unattended
        # The person's last message got words for an answer and its call never
        # ran, so this one is not turned away the same way.
        self._at_once = last_turn_left_calls_unrun(session.event_log.all_events)
        self.acted = False
        self.undone_this_reply = False
        self.needs_check = False
        # It began with the reply that is being read, whose own edits still run (TD-5588).
        self._wait_from_next = False
        # The wait for a check began with an answer about items.
        self._items_wait = False
        self._check_first = CHECK_FIRST
        # The checks of the items it was put back for, which it was told to run.
        self._named: list[str] = []
        # A "yes" per item needs a check that passed after the last edit.
        self._loop = session.todo_loop
        self._checks = StepChecks(session, self._loop.work.files if self._loop else None)
        # What each step did itself: another step's file does not make it old (TD-5609).
        self._actions = StepActions()
        # Items by their text: how much had changed when each was reopened, and
        # what the ones left as done since then fall short in.
        self._reopened_at: dict[str, int] = {}
        self._short: dict[str, ShortStep] = {}
        # The item it is asked about was looked at before the next one was begun.
        self._looked_at = False
        # The items that got a no, and no yes since.
        self._said_no: list[str] = []
        # Those of them that an earlier turn left, and no answer of this one was about.
        self._carried: frozenset[str] = frozenset()
        self._item_answers = 0
        self.step_seq: int | None = None
        # The change tools the step ran, for the note when nothing can undo it.
        self._step_tools: list[str] = []
        # A step answered not sure: it stays open, with what can undo it,
        # until the batch with its check joins it.
        self._step_open = False
        # How much had changed when the latest answer about a change was not sure.
        self._unsure_at: int | None = None
        self._batch_seq: int | None = None
        self._before: list[TaskListItem] = []
        # The check that the app named, as the reply found it: it may write the list anew.
        self._asked_for = ""
        # An edit came back for want of a check, and the reply after that one is read.
        self._held_back = self._told_again = False
        # Notes made while reading a reply wait until its tool results are
        # in: a message between a call and its result breaks the request.
        self._held: list[str] = []
        # TD-5478: outside git, the step's own copies of the files it wrote.
        self.preimages = StepPreimages(
            session, lambda: self.active() and self.asks_steps and self.per_change
        )
        if session.goal_steps is not None:
            if retry:
                self._take_over(session.goal_steps)
            else:
                self._carry(session.goal_steps)
        if place is not None:
            self._stand_at(place.get("steps", {}))
        session.goal_steps = self

    def active(self) -> bool:
        """False for plan mode, unattended runs, delegate children and modes without a goal."""
        if not self.gate:
            return False
        session = self.session
        if session.autonomy or session.delegate_depth >= 1:
            return False
        router = session.router
        return not (router is not None and router.plan_mode)

    @property
    def unchecked(self) -> bool:
        """An edit ran and no check has passed since."""
        return self._checks.unchecked

    @property
    def shortfall(self) -> str | None:
        """How the check that ran since the last edit fell short, or None."""
        return self._checks.shortfall

    def _take_over(self, failed: TurnGoalSteps) -> None:
        """Tried again, it is the same work: what its steps fell short in is still open,
        and a check that ends as it did before is no change."""
        files = self._checks.files
        files.edited |= failed._checks.files.edited
        self._checks = failed._checks
        self._checks.files = files
        self._actions = failed._actions
        self._reopened_at = dict(failed._reopened_at)
        self._short = dict(failed._short)
        self._said_no = list(failed._said_no)
        self._carried = failed._carried
        self._item_answers = failed._item_answers
        self._unsure_at = failed._unsure_at
        self.sent_back, self._never_ran = failed.sent_back, failed._never_ran
        self._goalless_replies = failed._goalless_replies

    def place(self, *, midway: bool = False) -> dict[str, Any]:
        """Where the steps stand, for the chat's row and ``turn.json``: a restart goes on
        from there. *midway*: the calls of a reply are about to run."""
        if midway:
            before = [item.model_dump(mode="json") for item in self._before]
            now = {name: getattr(self, name) for name in _MIDWAY}
            return {**self.place(), "midway": {**now, "before": before}}
        return {
            **{name: getattr(self, name) for name in _PLACE},
            "short": {name: list(short) for name, short in self._short.items()},
            "carried": sorted(self._carried),
            "checks": self._checks.place(),
            "actions": self._actions.place(),
            "sent_back": self.sent_back.place(),
        }

    def kept(self) -> dict[str, Any] | None:
        """What a later turn has to know, for the chat's row: the steps put back that are
        still open, and those left as done. None when there are none."""
        short = self.lasting()
        unfinished = {i.content for i in self.session.task_list if i.status in UNFINISHED}
        if not short and unfinished.isdisjoint(self._reopened_at):
            return None
        return {**self.place(), "short": {name: list(left) for name, left in short.items()}}

    def after_restart(self, *, cut: bool) -> None:
        """What a turn that was *cut* off did after the row was written is not known,
        so it counts as a change."""
        self._checks.changes += cut

    def _stand_at(self, place: Mapping[str, Any]) -> None:
        for name in _PLACE:
            setattr(self, name, place.get(name, getattr(self, name)))
        self._short = {name: ShortStep(*short) for name, short in place.get("short", {}).items()}
        self._carried = frozenset(place.get("carried", ()))
        self._checks.stand_at(place.get("checks", {}))
        self._actions.stand_at(place.get("actions", {}))
        self.sent_back = SentBack.at(place.get("sent_back", {}))
        if midway := place.get("midway"):
            for name in _MIDWAY:
                setattr(self, name, midway.get(name, getattr(self, name)))
            self._before = [TaskListItem.model_validate(item) for item in midway["before"]]

    def _carry(self, before: TurnGoalSteps) -> None:
        """Keep the steps that earlier turns left done though they fell short."""
        self._short = before.lasting()
        if self._short:
            self._checks.go_on_from(before._checks)
            self._reopened_at = {name: before._reopened_at[name] for name in self._short}
            self._said_no = [name for name in before._said_no if name in self._short]
            self._carried = frozenset(self._short)
            self._item_answers = before._item_answers

    def lasting(self) -> dict[str, ShortStep]:
        """The steps left as done that the next turn still knows: it does for as long as no
        other job's list has taken the place of theirs."""
        other = self._loop is not None and self._loop.touched
        return {
            name: short for name, short in self._short.items() if self._counts(name) or not other
        }

    def _counts(self, name: str) -> bool:
        """Whether a step that was left is this turn's: one from an earlier turn is when
        this one goes on with that list."""
        if name not in self._carried:
            return True
        return self._loop is not None and self._loop.goes_on_with(name)

    @property
    def short(self) -> dict[str, ShortStep]:
        """The items that stayed done though they fell short, until something settles them:
        the comparison with the goal, a yes, or, where the agent only lacked a check, one
        that passed since."""
        return {
            name: short
            for name, short in self._short.items()
            if self._counts(name) and short.passes in (None, self._checks.passes)
        }

    @property
    def older_short(self) -> dict[str, ShortStep]:
        """Those of an earlier job that this one has nothing to do with (TD-5580)."""
        return {name: short for name, short in self._short.items() if not self._counts(name)}

    def settle(self) -> None:
        """The comparison that named them found the goal met."""
        self._short = {n: short for n, short in self._short.items() if not self._counts(n)}

    def renamed(self, old: str, new: str) -> None:
        """The list knows *new* as the step it had as *old*: what is known of it goes along."""
        self._actions.renamed(old, new)
        if old in self._reopened_at:
            self._reopened_at[new] = self._reopened_at.pop(old)
        if old in self._short:
            self._short[new] = self._short.pop(old)
        self._carried = frozenset(new if name == old else name for name in self._carried)
        for names in (self.pending_items, self.deferred_items, self._said_no):
            names[:] = [new if name == old else name for name in names]
        self._before = [
            item.model_copy(update={"content": new}) if item.content == old else item
            for item in self._before
        ]

    def _unchanged(self, name: str) -> bool:
        """Whether no change was seen since the item was last reopened."""
        return self._counts(name) and self._reopened_at.get(name) == self._checks.changes

    def _ask_about(self, names: Sequence[str]) -> None:
        """Make the finished items *names* the question: those that had a no before come
        alone, so that no answer about them is one for the others."""
        done = {item.content for item in self.session.task_list if item.status == "done"}
        names = [name for name in dict.fromkeys(names) if name in done] or list(names)
        again = [name for name in names if name in self._said_no]
        self.pending, self.asks = "item", 0
        self.pending_items = list(again or names)
        self.deferred_items = [name for name in names if again and name not in again]

    def _root(self) -> Path | None:
        path = self.session.workspace_path
        return Path(path) if path else None

    # ── The reply ────────────────────────────────────────────────────────

    async def on_reply(
        self,
        text: str,
        messages: list[ChatMessage],
        calls: Sequence[tuple[str, Mapping[str, Any]]] = (),
    ) -> None:
        """Read the answer to the pending question from the reply, and act on it.

        A reply with no answer that only reads (or searches) is the model
        checking before it answers: its calls run and it is not counted.
        One that tries a change, or ends the turn, is asked again, at most
        :data:`MAX_ASKS` times.
        """
        self.unanswered = False
        self.acted = False
        self.undone_this_reply = False
        self._wait_from_next = False
        self._last_chance, self._only_list = self._only_list, False
        asked, self.asked_at_end = self.asked_at_end, False
        self.asks_the_person = asks_the_person(text)
        root = self._root()
        changes = any(is_change(name, arguments, root) for name, arguments in calls)
        if self.active() and self._goal() is None and not sets_goal(calls, self.session):
            # Before the gate reads the reply's changes, so that they run. With other
            # calls it waits: a list that is saved or cleared comes first.
            if self._last_chance and (changes or not (calls or self._after_words != "list")):
                await self._write_goal(messages)
            elif self._at_once and any(
                is_change(name, arguments, root) and not self._runs_free(name, arguments)
                for name, arguments in calls
            ):
                goal = self._app_goal(messages)
                if goal is not None:
                    await self._save_goal(goal)
        if not self.active() or not self.asks_steps or self.pending is None:
            return
        scope = self.pending
        found = read_answer(text, scope)
        if found is None:
            if calls and not changes:
                self.unanswered = True
                self.asked_at_end = asked
                return
            self.asks += 1
            if self.asks <= MAX_ASKS:
                self.unanswered = True
                return
            await self._leave_unanswered(scope)
            return
        answer, reason, kept = found
        if scope == "item":
            self.left_unanswered = False
        if scope == "step":
            await self._act_on_step(answer, reason, kept, messages)
        else:
            await self._act_on_items(answer, reason, messages)
        await self._clear()

    async def _leave_unanswered(self, scope: Scope) -> None:
        await self._record(scope, "unanswered", None)
        self.left_unanswered = self.left_unanswered or scope == "item"
        await self._clear()

    async def no_answer(self, messages: list[ChatMessage]) -> bool:
        """Whether the turn's end asked a question, which will get no answer: the question goes,
        and the turn ends without it."""
        if not (self.asked_at_end and self.active()):
            return False
        self.asked_at_end = self._only_list = False
        if messages and messages[-1].check:
            messages.pop()
            await self.session.conversation_changed()
        if self.pending is not None:
            await self._leave_unanswered(self.pending)
        return True

    def pending_line(self) -> str | None:
        """The open question as one line for the pinned block, or None."""
        if not self.active() or not self.asks_steps or self.pending is None:
            return None
        if self.pending == "item":
            return (
                f"{NOTE_PREFIX} Still to answer, on the first line of your next reply: the "
                "question about what you marked done."
            )
        return (
            f"{NOTE_PREFIX} Still to answer. Did your last change bring the project closer to "
            f"the goal? {_FIRST_LINE}{_SAY_CLOSER}"
        )

    def question(self) -> str:
        """The pending question, worded for its scope."""
        goal = self.session.work_goal
        if self.pending == "item":
            if self.per_change or self._standing(self.pending_items) == self.pending_items:
                return item_question(goal, self.pending_items)
            return item_check_question(goal, self.pending_items)
        return step_question(goal)

    def refusal(
        self, name: str, arguments: Mapping[str, Any], *, goal_in_batch: bool
    ) -> str | None:
        """Why this call must come back unrun, or None to run it."""
        why = self._refusal(name, arguments, goal_in_batch=goal_in_batch)
        if why is not None and self.session.todo_loop is not None:
            self.session.todo_loop.came_back_unrun(name, arguments)
        return why

    def _refusal(
        self, name: str, arguments: Mapping[str, Any], *, goal_in_batch: bool
    ) -> str | None:
        if not self.active():
            return None
        if not is_change(name, arguments, self._root()):
            # Reads and searches run, also before an answer: they are how
            # the model checks its work.
            return None
        if self.unanswered:
            return f"Not run: answer the question first.\n{self.question()}"
        free = self._runs_free(name, arguments)
        if self._goal() is None and not goal_in_batch and not free:
            self.sent_back.add(name, arguments, self._root())
            self._goalless_now = True
            if self._goalless_replies == 0 or self.gave_up_on_goal:
                return self._no_goal
            return f"{self._no_goal} {LIST_ONLY}"
        if self.undone_this_reply:
            return UNDONE
        if self.needs_check and not self._wait_from_next and name in EDIT_TOOLS:
            self._held_back = True
            return self._check_first.format(check=self._check_hint())
        return None

    def _goal(self) -> WorkGoal | None:
        """The goal of this turn's job: one written for the job before it is not.

        The one the app wrote in this turn is. A change right after the question
        about older work takes that work up.
        """
        loop = self.session.todo_loop
        other = loop is not None and loop.old_job and not (loop.own_goal or loop.older_asked)
        return None if other else self.session.work_goal

    def _runs_free(self, name: str, arguments: Mapping[str, Any]) -> bool:
        loop = self.session.todo_loop
        return loop is not None and loop.runs_free(name, arguments)

    def _next_open(self) -> tuple[int, TaskListItem] | None:
        """The next open item of this turn's own."""
        loop = self.session.todo_loop
        return next_open(self.session.task_list, loop.older if loop is not None else ())

    @property
    def goalless(self) -> bool:
        """Changes came back for want of a goal, and none has been written since."""
        return self.sent_back.calls > 0 and self._goal() is None

    @property
    def _after_words(self) -> Literal["end", "once", "list"]:
        """What a reply in words leads to while a call is unrun for want of a goal.

        ``list``: the goal is asked for with nothing else on offer. A change to a
        file is work, and so is every call where nobody can answer the words.
        ``end``: a question about a change is for the person to answer, and a check
        that came back was there to look. ``once``: another command may be either,
        so the first words are sent back, and the next ones are the end. That question and
        the one about a promise are the same one, and a turn gets it once
        (``TurnTodoLoop.ask_for_work``).
        """
        if self._unattended:
            return "list"
        if self.sent_back.edits:
            return "end" if self.asks_the_person else "list"
        asked = self._loop is None or self._loop.promise_asked
        return "once" if self.sent_back.did_more and not asked else "end"

    def not_run(self, *, changed: bool) -> str | None:
        """What the turn's end says of the calls that never ran for want of a goal;
        *changed* when others did change files."""
        if self.gave_up_on_goal or not self.active():
            return None
        if not self.goalless:
            # There is a goal now, and the command was not tried again (TD-5580). A change to
            # the files is named by the turn's needs (``TurnTodoLoop.never_made``).
            return f"Not run: {self._never_ran}" if self._never_ran else None
        acted = self._loop is not None and self._loop.acted_on_screen
        return self.sent_back.line(changed=changed, acted=acted)

    def offered(self, tools: list[ToolDefinition] | None) -> list[ToolDefinition] | None:
        """*tools*, or ``task_list`` alone once the goal was asked for twice (TD-5524).

        Then writing the goal is the one thing the model can do. A tool is not
        forced: not every provider takes a forced choice.
        """
        if tools is None or not self._only_list or not self.active():
            return tools
        alone = [t for t in tools if t.function is not None and t.function.name == "task_list"]
        return alone or tools

    def refused_for_the_list(self, status: int) -> bool:
        """Whether the provider refused the request that offered ``task_list`` alone.

        A host may do so when the model calls a tool that was not offered. What
        is wrong with the key, the account or the model has a status of its own.
        """
        return self._only_list and self.active() and status in _REQUEST_REFUSED

    async def on_refused(self, messages: list[ChatMessage]) -> None:
        """That request brought no goal, so the app writes it (TD-5524)."""
        self._only_list = False
        await self._write_goal(messages)
        await self._flush(messages)

    async def _write_goal(self, messages: Sequence[ChatMessage]) -> None:
        """Write the goal in the person's words, or give up when no message has any."""
        goal = self._app_goal(messages)
        if goal is None:
            self.gave_up_on_goal = True
        else:
            await self._save_goal(goal)

    def _app_goal(self, messages: Sequence[ChatMessage]) -> WorkGoal | None:
        return app_goal(self._asked, messages, self.session.event_log.all_events)

    async def _save_goal(self, goal: WorkGoal) -> None:
        session = self.session
        await set_task_list(session, session.task_list, goal)
        if session.todo_loop is not None:
            session.todo_loop.own_goal = True
        # Once per text: a call that clears the list takes the goal with it.
        if goal != self._announced:
            await note_goal_change(session, None, goal, by_app=True)
            self._announced = goal
        self._goal_written()
        # A reply in plain text does not end the turn: the work is still to do.
        self.acted = True
        note = APP_WROTE.format(goal=goal)
        if note not in self._held:
            self._held.append(note)

    def _goal_written(self) -> None:
        """There is a goal: a later one that goes missing is asked for from the start."""
        self._never_ran = self.sent_back.commands() or self._never_ran
        self.sent_back = SentBack()
        self._goalless_replies = 0

    def before_batch(self) -> None:
        """Mark where the batch starts in the log, and the list before it."""
        # Counted by reply: one reply's five edits are one time it was told.
        if self._goalless_now:
            self._goalless_now = False
            self._goalless_replies += 1
            self._only_list = self._goalless_replies > 1
        # A checkpoint records the log's seq when it commits, which can be
        # this one: the rewind takes commits after its seq, so start one back.
        # The previous step's commits all sit at or before it.
        self._batch_seq = max(0, self.session.event_log.last_seq - 1)
        self._before = list(self.session.task_list)
        self._asked_for = self._open_check()

    async def after_batch(
        self,
        messages: list[ChatMessage],
        calls: Sequence[tuple[str, Mapping[str, Any]]],
        results: Sequence[ToolResult],
    ) -> None:
        """Ask about the step when a change ran, or about items newly marked done."""
        active = self.active()
        if self._goal() is not None:
            self._goal_written()
        elif active and self._last_chance and not self.gave_up_on_goal:
            # The list-only reply had calls, and none of them saved a goal.
            await self._write_goal(messages)
        if active:
            await self._flush(messages)
        if not active or not self.asks_steps:
            await self.preimages.end_batch(None)
            return
        ran = [
            (name, arguments, result)
            for (name, arguments), result in zip(calls, results, strict=False)
            if result.error_code != GATE_CODE
        ]
        root = self._root()
        # A check ends the wait for one; a look at the work is one here.
        if self._checks.track(ran, root) or self._ran_as_told(ran):
            self.needs_check = self._items_wait = False
        self._actions.track(ran, self._before, self.session.task_list, root, self._checks.files)
        self._told_again = self._told_again or self._held_back
        if any(is_change(name, arguments, root) for name, arguments, _ in ran):
            self._never_ran = ""
        tools = [
            name
            for name, arguments, result in ran
            if took_effect(result) and is_change(name, arguments, root)
        ]
        changed = bool(tools)
        # A look ends the wait, but says no more of the step than the one before it did:
        # the step is asked about again after a check, or with the next change.
        joins = self._step_open and not self.needs_check and (changed or self._checks.ran_check)
        # What came with the answer belongs to the step that waits, and is asked about with it.
        grows = self._step_open and self.needs_check and self._wait_from_next and changed
        if joins or grows:
            self._step_open = grows
            tools = [*self._step_tools, *tools]
        done_before = {item.content for item in self._before if item.status == "done"}
        newly_done = [
            item.content
            for item in self.session.task_list
            if item.status == "done" and item.content not in done_before
        ]
        await self.preimages.end_batch(
            [name for name in tools if name not in WRITE_TOOLS] if changed else None,
            join=joins or grows,
        )
        if grows:
            self._step_tools = tools
            self.deferred_items.extend(newly_done)
            return
        # A change it stays unsure of was left: a check that ends as before says no more of it.
        left = not self._step_open and self._unsure_at == self._checks.changes
        # A small follow-up has no goal of its own to compare a step with.
        small = self.session.todo_loop is not None and self._goal() is None
        if (joins or (changed and not left)) and self.per_change and not small:
            self.pending = "step"
            if not joins:
                self.step_seq = self._batch_seq
            self._step_tools = tools
            self.deferred_items.extend(newly_done)
        elif newly_done or self.deferred_items:
            # A question that only got a look so far is still open: its items come along.
            waits = self.pending_items if self.pending == "item" else []
            self._ask_about([*waits, *self.deferred_items, *newly_done])
            # The reply looked at this one step and began the next: what it wrote for that
            # does not take the look back (TD-5580).
            begun = any(item.status == "in_progress" for item in self.session.task_list)
            self._looked_at = self._checks.went_on and len(self.pending_items) == 1 and begun
        else:
            return
        self.asks = 0
        await self._note(messages, self.question())

    async def at_cut(self, messages: list[ChatMessage]) -> None:
        """The reply was cut and the turn goes on: pass on what it led to, or ask again."""
        if not self.active():
            return
        await self._flush(messages)
        if self.unanswered:
            await self._note(messages, self.question())

    async def at_turn_end(
        self, messages: list[ChatMessage], response_id: str | None = None
    ) -> Literal["end", "retry"]:
        """The reply that ended the turn: ask again, or go on after acting on its answer.

        Words after a call came back for want of a goal may not be the end
        (TD-5524): see :attr:`_after_words`.
        """
        if not self.active():
            await self.preimages.clear()
            return "end"
        self.ended_by = response_id
        await self.at_cut(messages)
        if self.unanswered or self.acted:
            self.asked_at_end = self.unanswered and not self.acted
            return "retry"
        if self.deferred_items and self.asks_steps and self.pending is None:
            self._ask_about(self.deferred_items)
            await self._note(messages, self.question())
            self.asked_at_end = True
            return "retry"
        then = self._after_words if self.goalless and not self.gave_up_on_goal else "end"
        self.asked_at_end = then != "end"
        if then == "list":
            self._only_list = True
            await self._note(messages, STILL_NO_GOAL)
            if self._loop is not None:
                await self._loop.asked_for_work()
            return "retry"
        if then == "once" and self._loop is not None:
            await self._loop.ask_for_work(messages, unrun=self.sent_back.commands())
            return "retry"
        await self.preimages.clear()
        return "end"

    # ── Acting on an answer ──────────────────────────────────────────────

    async def _act_on_step(
        self, answer: GoalAnswer, reason: str, kept: bool, messages: list[ChatMessage]
    ) -> None:
        still = answer == "not_sure" and self._unsure_at == self._checks.changes
        self._unsure_at = self._checks.changes if answer == "not_sure" else None
        if answer == "closer":
            await self._record("step", answer, reason)
            return
        if still:
            # It is left as it is and the turn goes on: so does what waited for its check.
            self.needs_check = self.needs_check and self._items_wait
            self._step_open = False
            await self._record("step", answer, reason, kept=True)
            return
        if answer == "not_sure":
            self._items_wait = False
            self._wait_for_a_check(CHECK_FIRST)
            self._step_open = True
            self.acted = True
            await self._record("step", answer, reason)
            self._held.append(
                f"{NOTE_PREFIX} Check the result now{self._check_hint()}, before any more edits."
            )
            return
        self.needs_check = False
        if kept:
            await self._record("step", answer, reason, kept=True)
            return
        undone, why = await self._undo()
        await self._note_on_open_item(f"Did not work: {reason}" if reason else "Did not work")
        await self._record("step", answer, reason, undone=undone, undo_note=why)
        # Calls planned on the undone files come back unrun; with nothing
        # undone, the files are as the model left them, so its calls run.
        self.undone_this_reply = bool(undone)
        self.acted = True
        if undone:
            text = (
                f"{NOTE_PREFIX} Undone: {', '.join(undone)} "
                f"{'is' if len(undone) == 1 else 'are'} back as before that step."
            )
            if why:
                text += f" {why}"
        else:
            text = f"{NOTE_PREFIX} Nothing was undone ({why}): revert that step by hand."
        self._held.append(
            text + " The open item's note records what did not work, so try something else."
        )

    def _standing(self, names: Sequence[str]) -> list[str]:
        """Those of *names* that no edit since made old: each did something and was looked at,
        and then another step wrote its report (TD-5609)."""
        if not self.unchecked or self.shortfall is not None:
            return []
        return [name for name in names if self._actions.stands(name)]

    async def _accept(self, names: Sequence[str], stay: Sequence[str], reason: str) -> None:
        """A yes about *names*. To the same work that was a no a moment ago, that of *stay*,
        it settles nothing."""
        for name in names:
            if name not in stay:
                self._short.pop(name, None)
                if name in self._said_no:
                    self._said_no.remove(name)
        await self._record("item", "closer", reason, item="; ".join(names)[:200])

    async def _act_on_items(
        self, answer: GoalAnswer, reason: str, messages: list[ChatMessage]
    ) -> None:
        names = list(self.pending_items)
        self._item_answers += 1
        stay = [name for name in names if self._unchanged(name)]
        self._carried -= set(names)
        # TD-5481: per item, a yes needs a check run after the last edit,
        # and one that passed (TD-5502).
        self._checks.late_looks()
        unchecked = answer == "closer" and not self.per_change and self.unchecked
        unchecked, self._looked_at = unchecked and not self._looked_at, False
        shortfall = self.shortfall if unchecked else None
        if unchecked and (standing := self._standing(names)):
            await self._accept(standing, stay, reason)
            names = [name for name in names if name not in standing]
            stay = [name for name in stay if name in names]
            if not names:
                return
        if unchecked:
            answer = "not_sure"
            said = f"Yes, but the last check {shortfall}" if shortfall else _UNCHECKED
            reason = f"{said}: {reason}"[:_REASON_CHARS] if reason else said
        if answer == "closer":
            await self._accept(names, stay, reason)
            return
        if answer == "not_closer":
            # It said what is missing, so it may work on it.
            self.needs_check = self._items_wait = False
            self._said_no.extend(name for name in names if name not in self._said_no)
        back = [name for name in names if name not in stay]
        for group, kept in ((back, False), (stay, True)):
            if group:
                await self._record("item", answer, reason, item="; ".join(group)[:200], kept=kept)
        label = "Fell short" if answer == "not_closer" else "Not sure it does its part"
        checks = {item.content: item.check for item in self.session.task_list if item.check}
        may_run = {name: ch for name, ch in checks.items() if self._may_run(ch, [name])}

        def why(name: str) -> str:
            if unchecked:
                text = f"The last check {shortfall}" if shortfall else _NO_CHECK_NOTE
                return f"{text}. Check: {may_run[name]}" if name in may_run else text
            return f"{label}: {reason}" if reason else label

        def told(item: TaskListItem) -> TaskListItem:
            if item.status != "done" or item.content not in names:
                return item
            text = why(item.content)
            if item.content in stay:
                return item if text in (item.note or "") else _with_note(item, text)
            opened = {"status": "in_progress", "kept_open": not item.by_app}
            return _with_note(item.model_copy(update=opened), text)

        if self.session.todo_loop is not None:
            self.session.todo_loop.opened(back)
        for name in back:
            self._reopened_at[name] = self._checks.changes
            self._short.pop(name, None)
        passes = self._checks.passes
        left = {
            name: ShortStep(
                why(name), self._item_answers, None if name in self._said_no else passes
            )
            for name in stay
        }
        self._short.update(left)
        items = [told(item) for item in self.session.task_list]
        await set_task_list(self.session, items, self.session.work_goal)
        if not back:
            # They stay done and the turn goes on: so does what waited for their check.
            self.needs_check = self.needs_check and not self._items_wait
            return
        to_run = [check for name in back if (check := checks.get(name))]
        # After a check that fell short, edits run: they fix what it found.
        if answer == "not_sure" and shortfall is None:
            self._items_wait = self._items_wait or not self.needs_check
            self._wait_for_a_check(NO_CHECK_YET if unchecked else CHECK_FIRST, to_run)
        self.acted = True
        text = f"{NOTE_PREFIX} Reopened: {'; '.join(back)}."
        run = may_run.get(back[0], "") if len(back) == 1 else ""
        if unchecked:
            # What has not ended was begun in the background, and nobody read its end.
            ended = [self._checks.last_command or ""]
            last = self._checks.unread if shortfall == NOT_ENDED else ended
            again = bool(last) and all(self._may_run(command, back) for command in last)
            text += _yes_needs(run, shortfall, self._checks.names_since, again=again)
        else:
            text += f" Check the result ({run or NOT_TWICE}), then finish it."
        self._held.append(text)

    async def _undo(self) -> tuple[list[str], str | None]:
        """Put back the files the step changed: from its copies, or from the session branch.

        ``(undone, why)``: *why* says why nothing was undone, or, from the
        copies, also what was not when something was.
        """
        if self.preimages.holds_step():
            done = await self.preimages.undo()
            return done.undone, done.why()
        if self.step_seq is None:
            return [], "the step's start was not recorded"
        workspace = Path(self.session.workspace_path)
        try:
            plan = await plan_rewind(workspace, self.session.id, self.step_seq)
            if not plan.files:
                return [], "the step changed no checkpointed file"
            result = await apply_rewind(
                workspace,
                self.session.id,
                self.step_seq,
                turn_id=self.turn_id,
                plan_id=plan.plan_id,
                include_hand_edited=[],
                log_seq=self.session.event_log.last_seq,
            )
        except Exception as e:
            if isinstance(e, RewindError) and e.code == "rewind_unavailable":
                return [], self._no_checkpoints()
            log.warning(
                "goal step undo failed",
                extra={"extra_fields": {"session_id": self.session.id, "error": str(e)}},
            )
            return [], "checkpoints are off here"
        undone = [*result.restored, *result.removed]
        if not undone and result.left_alone:
            return [], "the files were also edited by hand, so they were left alone"
        return undone, None

    def _no_checkpoints(self) -> str:
        """Why nothing was undone in a workspace that is not a git repository.

        The step kept no copies: it made no file-tool write, so only what
        its shell commands (or other calls) changed is to name; or its
        writes got no copy, and there are no checkpoints either.
        """
        others = [name for name in self._step_tools if name not in WRITE_TOOLS]
        if others and len(others) == len(self._step_tools):
            return StepUndo(uncopied=uncopied_labels(others)).why() or ""
        return "checkpoints are off here"

    async def _note_on_open_item(self, text: str) -> None:
        items = self.session.task_list
        found = self._next_open()
        if found is None:
            return
        index = found[0] - 1
        updated = [*items[:index], _with_note(items[index], text), *items[index + 1 :]]
        await set_task_list(self.session, updated, self.session.work_goal)

    def _wait_for_a_check(self, told: str, checks: Sequence[str] = ()) -> None:
        """No edit of a later reply runs before a check does. *checks* are those of the
        items put back."""
        self._wait_from_next = not self.needs_check
        self.needs_check = True
        self._held_back = self._told_again = False
        self._check_first = told
        self._named = list(checks)

    def _ran_as_told(self, ran: Sequence[tuple[str, Mapping[str, Any], ToolResult]]) -> bool:
        """Whether a check that the app named was run word for word, or, since an edit came
        back for want of an item's, anything that looks: most are written in words ("the
        commit is in git log"), so nothing says which command is meant. That ends the wait,
        whatever it shows, and checks no step: else who does as told never gets on."""
        named = [check for check in (self._asked_for, *self._named) if check]
        return any(
            took_effect(result)
            and (
                (name == "shell" and _is_one(str(arguments.get("command") or ""), named))
                or (self._told_again and self._items_wait and self._looks(name, arguments))
            )
            for name, arguments, result in ran
        )

    def _looks(self, name: str, arguments: Mapping[str, Any]) -> bool:
        reads = name == "shell" and not is_change(name, arguments, self._root())
        return reads or name in LOOKS

    def _check_hint(self) -> str:
        check, found = self._open_check(), self._next_open()
        of = [found[1].content] if found is not None and found[1].check else []
        return f" ({check if self._may_run(check, of) else NOT_TWICE})"

    def begun(self) -> dict[str, str]:
        """The open steps that already did something, or were marked done and came back, each
        with its check, "" for one that may not run again: it may be what the step did."""
        return {
            item.content: check if self._may_run(check, [item.content]) else ""
            for item in self.session.task_list
            if item.status in UNFINISHED and (item.kept_open or self._actions.acted(item.content))
            for check in [item.check or ""]
        }

    def _open_check(self) -> str:
        """The check to run now: the open item's, or else the goal's."""
        found = self._next_open()
        if found is not None and found[1].check:
            return found[1].check
        goal = self.session.work_goal
        return goal.check if goal is not None else ""

    def _may_run(self, check: str, steps: Sequence[str]) -> bool:
        """Whether the app may tell the agent to run *check* once more for *steps*. A script
        named for a check may where all of them edited something: then it is no step's work."""
        edited = bool(steps) and all(map(self._actions.edited, steps))
        return may_run_again(check, scripts=edited)

    async def _clear(self) -> None:
        self.pending = None
        self.pending_items = []
        self.asks = 0
        # The question is answered: the step can no longer be undone, unless
        # it stays open for its check.
        if not self._step_open:
            await self.preimages.clear()

    async def _record(
        self,
        scope: Scope,
        answer: GoalAnswer,
        reason: str | None,
        *,
        item: str | None = None,
        kept: bool = False,
        undone: Sequence[str] = (),
        undo_note: str | None = None,
    ) -> None:
        session = self.session
        if item is None and scope == "step":
            found = self._next_open()
            item = found[1].content if found is not None else None
        await session.event_log.add(
            GoalCheck(
                session_id=session.id,
                scope=scope,
                answer=answer,
                reason=reason or None,
                item=item,
                kept=kept,
                undone=list(undone)[:200],
                undo_note=undo_note[:_UNDO_NOTE_CHARS] if undo_note else None,
                seq=1,
            )
        )
        log.info(
            "goal check",
            extra={
                "extra_fields": {
                    "session_id": session.id,
                    "scope": scope,
                    "answer": answer,
                    "kept": kept,
                    "undone": len(undone),
                }
            },
        )

    async def _flush(self, messages: list[ChatMessage]) -> None:
        held, self._held = self._held, []
        for text in held:
            await self._note(messages, text)

    async def _note(self, messages: list[ChatMessage], text: str) -> None:
        await add_note(self.session, messages, text)


def restore_goal_steps(session: Session, kept: Any, *, cut: bool) -> None:
    """On revive, take over what the chat's row *kept* (:meth:`TurnGoalSteps.kept`).

    *cut*: a turn was running when the app stopped.
    """
    if kept is None:
        return
    try:
        TurnGoalSteps(session, "", place={"steps": kept}).after_restart(cut=cut)
    except (AttributeError, KeyError, TypeError, ValueError):
        log.warning(
            "stored goal steps are unreadable",
            extra={"extra_fields": {"session_id": session.id}},
        )
