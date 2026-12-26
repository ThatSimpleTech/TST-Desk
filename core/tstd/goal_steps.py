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
  (TD-5524, :mod:`tstd.app_goal`), and the work goes on. A model that
  answers in words instead is asked too, always where nobody can answer it;
  a turn that ends with such a call unrun says so (:mod:`tstd.sent_back`).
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
  both.
- **Finishing an item is asked too.** Marking items done asks whether
  each, as it stands, meets the goal's bar with its check run: yes, no or
  not sure. No, or not sure, reopens it.

``per_item`` (TD-5481, the default) asks only the item question, worded
to name the check run and what it showed, and takes "yes" only when a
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

An item goes back once for each change (TD-5521). Marked done again and
short again with nothing changed since, it stays done: asked for more, the
model went round in a circle. Until that is settled the turn does not end as
checked. After a no only a yes settles it, so the item is asked about again,
with the next ones marked done, once something has changed.

In both, only a check or a look ends the wait after a not sure, and a no
never makes an edit wait. Reads and
searches are never asked: they complete no work. Each answer logs a
``goal_check`` event, the turn's record of how its steps went. Plan mode,
unattended runs and delegate children are left alone.

``loop.enforcement`` (TD-5459) decides how much runs: ``enforce`` has all
of it; ``end_check`` keeps the goal gate but asks no step or item
question; ``remind`` and ``off`` have neither.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from jsonschema import Draft202012Validator

from .after_write import WRITE_TOOLS
from .app_goal import APP_WROTE, app_goal, app_goal_is_over
from .config import GoalCheckMode, LoopEnforcement, LoopReview
from .file_rewind import apply_rewind, plan_rewind
from .file_rewind_log import RewindError
from .logging import get_logger
from .protocol import GoalAnswer, GoalCheck, TaskListItem, WorkGoal
from .provider import ChatMessage, ToolDefinition
from .sent_back import SentBack, asks_the_person, last_turn_left_calls_unrun
from .step_checks import SHOWED_NOTHING, StepChecks
from .step_undo import StepPreimages, StepUndo, uncopied_labels
from .task_list import ListRefused, next_open, note_goal_change, read_call, set_task_list
from .todo_loop import CHECK_GUIDE, NOTE_PREFIX, add_note
from .todo_notes import PUNCH_CHECK_GUIDE
from .tools.task_list import TASK_LIST_TOOL
from .verdict import NOT_FAILED_TO, SIGNS
from .work_checks import EDIT_TOOLS, NOT_ENDED, is_change, took_effect

if TYPE_CHECKING:
    from .session import Session
    from .tools.results import ToolResult

log = get_logger(__name__)

Scope = Literal["step", "item"]

#: The error code of a call the gate sent back unrun.
GATE_CODE = "goal_gate"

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
COMMAND_CAME_BACK = (
    f"{NOTE_PREFIX} Not run, because no goal is written: {{commands}}. If the user's message asks "
    "for what this does, write the goal with task_list and run it. If your answer stands "
    "without it, say so in one line."
)

#: The model answered in words where a goal was asked for.
STILL_NO_GOAL = (
    f"{NOTE_PREFIX} The goal is still not written, so nothing you tried has run. {LIST_ONLY}"
)

UNDONE = (
    f"{NOTE_PREFIX} Not run: the last step was just undone because you answered not closer. "
    "Look at the files as they are now, then try a different approach."
)

CHECK_FIRST = (
    NOTE_PREFIX + " Not run: you answered not sure, so run the check first{check}, before any "
    "more edits."
)

#: Per item (TD-5481): what a "yes" rests on.
CHECK_KINDS = (
    "a command such as the tests, a build or the app, or a screenshot; where nothing can be "
    "run, a look at what you changed"
)

#: Per item: an edit while a "yes" with no check behind it waits for one.
NO_CHECK_YET = (
    NOTE_PREFIX + " Not run: no check has run since your last edit. Run the check first{check}, "
    "before any more edits."
)

#: What the record says of a "yes" with no check behind it, and the item's note.
_UNCHECKED = "Yes, with no check after the last edit"
_NO_CHECK_NOTE = "No check ran after the last edit"


def goal_line(goal: WorkGoal | None) -> str:
    if goal is None:
        return "Goal: none written yet."
    return f"Goal: {goal.request} Top quality means: {goal.quality}"


def step_question(goal: WorkGoal | None) -> str:
    """The note after a step that changed the work."""
    return (
        f"{NOTE_PREFIX} {goal_line(goal)} Does the work you just did bring the project closer "
        "to it, at top quality? Answer on the first line of your next reply: closer, not "
        "closer, or not sure, then a comma and why. Rest it on something you saw after the "
        "change: a test result, a fresh screenshot compared with the one before, a number. If "
        "you have not checked yet, the answer is not sure. A step that is not closer is undone; "
        'to keep it, write "not closer, keep: <why>".'
    )


def item_question(goal: WorkGoal | None, items: Sequence[str]) -> str:
    """The note after the model marked items done."""
    names = "; ".join(f'"{name}"' for name in items)
    return (
        f"{NOTE_PREFIX} You marked {names} done. {goal_line(goal)} Does it, as it stands, meet "
        "the goal's quality bar, with its check run? Answer on the first line of your next "
        "reply: yes, no, or not sure, then a comma and why. An item that falls short, or that "
        "you are not sure of, is reopened."
    )


def item_check_question(goal: WorkGoal | None, items: Sequence[str]) -> str:
    """Per item (TD-5481): the one question for items marked done."""
    names = "; ".join(f'"{name}"' for name in items)
    return (
        f"{NOTE_PREFIX} You marked {names} done. {goal_line(goal)} Does it meet that bar? "
        "Answer on the first line of your next reply: yes, no, or not sure, a comma, then the "
        "check you ran and what it showed. Yes needs a check that passed after your last edit "
        f"({CHECK_KINDS}). No, or not sure, reopens it."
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
    kept = False
    if answer == "not_closer" and scope == "step":
        keep = _KEEP.match(reason)
        if keep is not None:
            kept = True
            reason = keep.group(1).strip()
    return answer, reason[:_REASON_CHARS], kept


#: The request itself is at fault: a bad request, or one that cannot be processed.
_REQUEST_REFUSED = frozenset({400, 422})


def _yes_needs(run: str, shortfall: str | None) -> str:
    """What a "yes" with no passed check behind it is told; *run* names the check."""
    if shortfall is None:
        return (
            f" Yes needs a check run after your last edit, and none ran ({CHECK_KINDS}). "
            f"Run {run} now."
        )
    text = f" Yes needs a check that passes after your last edit, and the last one {shortfall}. "
    if shortfall == NOT_ENDED:
        return text + "Read it with shell_job_output until it ends, or run it again."
    if shortfall == SHOWED_NOTHING:
        return text + f"Look at what you changed, or run another check ({CHECK_KINDS})."
    return (
        text + f"Fix what it found, then run {run} again. If it cannot pass, mark the item "
        "blocked with the reason in note."
    )


def _with_note(item: TaskListItem, text: str) -> TaskListItem:
    """*item* with *text* after its note, the newest kept when it is too long."""
    note = f"{item.note} | {text}" if item.note else text
    return item.model_copy(update={"note": note[-_NOTE_CHARS:]})


def sets_goal(calls: Sequence[tuple[str, Mapping[str, Any]]]) -> bool:
    """True when the batch writes a goal: its changes may run with it.

    A call ``task_list`` refuses writes none (TD-5524), whether the goal or an
    item is at fault, nor does one with no items: an empty list clears the goal.
    """
    return any(
        name == "task_list" and arguments.get("goal") is not None and _saves_goal(arguments)
        for name, arguments in calls
    )


def _saves_goal(arguments: Mapping[str, Any]) -> bool:
    """The two checks a ``task_list`` call meets before it is saved, in their order."""
    if not Draft202012Validator(TASK_LIST_TOOL.parameters).is_valid(dict(arguments)):
        return False
    try:
        _, goal = read_call(arguments["tasks"], arguments["goal"], None)
    except ListRefused:
        return False
    return goal is not None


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
        unattended: bool = False,
    ) -> None:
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
        # Calls sent back because no goal is written, and the replies that
        # sent them (TD-5524).
        self.sent_back = SentBack()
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
        self._asks_the_person = False
        # Nobody can answer this turn: a scheduled run, or one that denies every ask.
        self._unattended = unattended
        # The person's last message got words for an answer and its call never
        # ran, so this one is not turned away the same way.
        self._at_once = last_turn_left_calls_unrun(session.event_log.all_events)
        self._words_sent_back = False
        self.acted = False
        self.undone_this_reply = False
        self.needs_check = False
        self._check_first = CHECK_FIRST
        # The checks of the items it was put back for, which it was told to run.
        self._named: list[str] = []
        # A "yes" per item needs a check that passed after the last edit.
        self._checks = StepChecks(session)
        # How much had changed when each item was last put back: it goes back once
        # for each change.
        self._put_back: dict[str, int] = {}
        # The items left done though they fell short, and how many checks had passed
        # by then; None where the agent itself said no.
        self._short: dict[str, int | None] = {}
        self.step_seq: int | None = None
        # The change tools the step ran, for the note when nothing can undo it.
        self._step_tools: list[str] = []
        # A step answered not sure: it stays open, with what can undo it,
        # until the batch with its check joins it.
        self._step_open = False
        self._batch_seq: int | None = None
        self._before: list[TaskListItem] = []
        # The check that the app named, as the reply found it: it may write the list anew.
        self._asked_for = ""
        # Notes made while reading a reply wait until its tool results are
        # in: a message between a call and its result breaks the request.
        self._held: list[str] = []
        # TD-5478: outside git, the step's own copies of the files it wrote.
        self.preimages = StepPreimages(
            session, lambda: self.active() and self.asks_steps and self.per_change
        )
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

    @property
    def fell_short(self) -> bool:
        """An item stands as done though it fell short, and nothing has settled it: no
        yes about it, nor, where the agent only lacked a check, one that passed since."""
        return any(passes in (None, self._checks.passes) for passes in self._left_done().values())

    def _left_done(self) -> dict[str, int | None]:
        """The items that stand as done though they fell short, as in ``_short``."""
        done = {item.content for item in self.session.task_list if item.status == "done"}
        return {name: passes for name, passes in self._short.items() if name in done}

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
        self._last_chance, self._only_list = self._only_list, False
        self._asks_the_person = asks_the_person(text)
        root = self._root()
        changes = any(is_change(name, arguments, root) for name, arguments in calls)
        if self.active() and self.session.work_goal is None and not sets_goal(calls):
            # Before the gate reads the reply's changes, so that they run. With other
            # calls it waits: a list that is saved or cleared comes first.
            if self._last_chance and (changes or not (calls or self._after_words != "list")):
                await self._write_goal(messages)
            elif changes and self._at_once and (goal := self._app_goal(messages)) is not None:
                await self._save_goal(goal)
        if not self.active() or not self.asks_steps or self.pending is None:
            return
        scope = self.pending
        found = read_answer(text, scope)
        if found is None:
            if calls and not changes:
                self.unanswered = True
                return
            self.asks += 1
            if self.asks <= MAX_ASKS:
                self.unanswered = True
                return
            await self._record(scope, "unanswered", None)
            self.left_unanswered = self.left_unanswered or scope == "item"
            await self._clear()
            return
        answer, reason, kept = found
        if scope == "item":
            self.left_unanswered = False
        if scope == "step":
            await self._act_on_step(answer, reason, kept, messages)
        else:
            await self._act_on_items(answer, reason, messages)
        await self._clear()

    async def drop_last_jobs_goal(self) -> None:
        """A goal the app wrote lasts for its job (TD-5524): the person's next message
        is asked for its own. A goal the model wrote stays, as ``task_list`` says."""
        session = self.session
        if self.active() and app_goal_is_over(session.work_goal, session.event_log.all_events):
            await set_task_list(session, session.task_list)

    def pending_line(self) -> str | None:
        """The open question as one line for the pinned block, or None."""
        if not self.active() or not self.asks_steps or self.pending is None:
            return None
        if self.pending == "item":
            why = (
                "then a comma and why"
                if self.per_change
                else "a comma, then the check you ran and what it showed"
            )
            return (
                f"{NOTE_PREFIX} Still to answer, on the first line of your reply: do the items "
                f"you marked done meet the goal's bar? yes, no, or not sure, {why}."
            )
        return (
            f"{NOTE_PREFIX} Still to answer, on the first line of your reply: did your last "
            "change bring the project closer to the goal? closer, not closer, or not sure, then "
            "a comma and why."
        )

    def question(self) -> str:
        """The pending question, worded for its scope."""
        goal = self.session.work_goal
        if self.pending == "item":
            if self.per_change:
                return item_question(goal, self.pending_items)
            return item_check_question(goal, self.pending_items)
        return step_question(goal)

    def refusal(
        self, name: str, arguments: Mapping[str, Any], *, goal_in_batch: bool
    ) -> str | None:
        """Why this call must come back unrun, or None to run it."""
        if not self.active():
            return None
        if not is_change(name, arguments, self._root()):
            # Reads and searches run, also before an answer: they are how
            # the model checks its work.
            return None
        if self.unanswered:
            return f"Not run: answer the question first.\n{self.question()}"
        if self.session.work_goal is None and not goal_in_batch:
            self.sent_back.add(name, arguments, self._root())
            self._goalless_now = True
            if self._goalless_replies == 0 or self.gave_up_on_goal:
                return self._no_goal
            return f"{self._no_goal} {LIST_ONLY}"
        if self.undone_this_reply:
            return UNDONE
        if self.needs_check and name in EDIT_TOOLS:
            return self._check_first.format(check=self._check_hint())
        return None

    @property
    def goalless(self) -> bool:
        """Changes came back for want of a goal, and none has been written since."""
        return self.sent_back.calls > 0 and self.session.work_goal is None

    @property
    def _after_words(self) -> Literal["end", "once", "list"]:
        """What a reply in words leads to while a call is unrun for want of a goal.

        ``list``: the goal is asked for with nothing else on offer. A change to a
        file is work, and so is every call where nobody can answer the words.
        ``end``: a question about a change is for the person to answer, and a check
        that came back was there to look. ``once``: another command may be either,
        so the first words are sent back, and the next ones are the end.
        """
        if self._unattended:
            return "list"
        if self.sent_back.edits:
            return "end" if self._asks_the_person else "list"
        return "once" if self.sent_back.did_more and not self._words_sent_back else "end"

    def not_run(self, *, changed: bool) -> str | None:
        """What the turn's end says of the calls that never ran for want of a goal;
        *changed* when others did change files."""
        if not self.goalless or self.gave_up_on_goal or not self.active():
            return None
        return self.sent_back.line(changed=changed)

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
        if self.session.work_goal is not None:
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
        checked = self._checks.track(ran, root)
        self.needs_check = self.needs_check and not checked and not self._ran_as_told(ran)
        tools = [
            name
            for name, arguments, result in ran
            if took_effect(result) and is_change(name, arguments, root)
        ]
        changed = bool(tools)
        joins = self._step_open and not self.needs_check and (changed or checked)
        if joins:
            self._step_open = False
            tools = [*self._step_tools, *tools]
        done_before = {item.content for item in self._before if item.status == "done"}
        newly_done = [
            item.content
            for item in self.session.task_list
            if item.status == "done" and item.content not in done_before
        ]
        await self.preimages.end_batch(
            [name for name in tools if name not in WRITE_TOOLS] if changed else None, join=joins
        )
        if (changed or joins) and self.per_change:
            self.pending = "step"
            if not joins:
                self.step_seq = self._batch_seq
            self._step_tools = tools
            self.deferred_items.extend(newly_done)
        elif newly_done or self.deferred_items:
            self.pending = "item"
            asked = [*self.deferred_items, *newly_done]
            # What was left done after a no, once something has changed.
            again = [
                name
                for name, passes in self._left_done().items()
                if passes is None
                and name not in asked
                and self._put_back[name] != self._checks.changes
            ]
            self.pending_items = [*again, *asked]
            self.deferred_items = []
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

    async def at_turn_end(self, messages: list[ChatMessage]) -> Literal["end", "retry"]:
        """The reply that ended the turn: ask again, or go on after acting on its answer.

        Words after a call came back for want of a goal may not be the end
        (TD-5524): see :attr:`_after_words`.
        """
        if not self.active():
            await self.preimages.clear()
            return "end"
        await self.at_cut(messages)
        if self.unanswered or self.acted:
            return "retry"
        then = self._after_words if self.goalless and not self.gave_up_on_goal else "end"
        if then == "list":
            self._only_list = True
            await self._note(messages, STILL_NO_GOAL)
            return "retry"
        if then == "once":
            self._words_sent_back = True
            commands = self.sent_back.commands()
            await self._note(messages, COMMAND_CAME_BACK.format(commands=commands))
            return "retry"
        await self.preimages.clear()
        return "end"

    # ── Acting on an answer ──────────────────────────────────────────────

    async def _act_on_step(
        self, answer: GoalAnswer, reason: str, kept: bool, messages: list[ChatMessage]
    ) -> None:
        if answer == "closer":
            await self._record("step", answer, reason)
            return
        if answer == "not_sure":
            self._wait_for_a_check(CHECK_FIRST)
            self._step_open = True
            self.acted = True
            await self._record("step", answer, reason)
            self._held.append(
                f"{NOTE_PREFIX} Run the check now{self._check_hint()}, before any more edits."
            )
            return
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

    async def _act_on_items(
        self, answer: GoalAnswer, reason: str, messages: list[ChatMessage]
    ) -> None:
        names = list(self.pending_items)
        # TD-5481: per item, a yes needs a check run after the last edit,
        # and one that passed (TD-5502).
        unchecked = answer == "closer" and not self.per_change and self.unchecked
        shortfall = self.shortfall if unchecked else None
        if unchecked:
            answer = "not_sure"
            said = f"Yes, but the last check {shortfall}" if shortfall else _UNCHECKED
            reason = f"{said}: {reason}"[:_REASON_CHARS] if reason else said
        changes = self._checks.changes
        stay = [name for name in names if self._put_back.get(name) == changes]
        back = [name for name in names if name not in stay]
        if answer == "closer":
            for name in back:  # a yes to the same work that was a no settles nothing
                self._short.pop(name, None)
            await self._record("item", answer, reason, item="; ".join(names)[:200])
            return
        if answer == "not_closer":
            self.needs_check = False  # it said what is missing, so it may work on it
        for group, kept in ((back, False), (stay, True)):
            if group:
                await self._record("item", answer, reason, item="; ".join(group)[:200], kept=kept)
        self._put_back |= dict.fromkeys(back, changes)
        passes = None if answer == "not_closer" else self._checks.passes
        self._short |= dict.fromkeys(stay, passes)
        label = "Fell short" if answer == "not_closer" else "Not sure it meets the bar"

        def note(item: TaskListItem) -> str:
            if unchecked:
                why = f"The last check {shortfall}" if shortfall else _NO_CHECK_NOTE
                return f"{why}. Check: {item.check}" if item.check else why
            return f"{label}: {reason}" if reason else label

        def told(item: TaskListItem) -> TaskListItem:
            if item.content not in names or item.status != "done":
                return item
            text = note(item)
            if item.content in stay:
                return item if text in (item.note or "") else _with_note(item, text)
            return _with_note(item.model_copy(update={"status": "in_progress"}), text)

        reopened = [told(item) for item in self.session.task_list]
        await set_task_list(self.session, reopened, self.session.work_goal)
        if not back:
            # They stay as the agent marked them and the turn goes on, so nothing waits.
            self.needs_check = self.needs_check and self._step_open
            return
        checks = [i.check for i in reopened if i.content in back and i.check]
        # After a check that fell short, edits run: they fix what it found.
        if answer == "not_sure" and shortfall is None:
            self._wait_for_a_check(NO_CHECK_YET if unchecked else CHECK_FIRST, checks)
        self.acted = True
        text = f"{NOTE_PREFIX} Reopened: {'; '.join(back)}."
        if unchecked:
            run = f"its check ({checks[0]})" if len(back) == 1 and checks else "the check"
            text += _yes_needs(run, shortfall)
        else:
            text += " Run its check, then finish it."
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
        found = next_open(items)
        if found is None:
            return
        index = found[0] - 1
        updated = [*items[:index], _with_note(items[index], text), *items[index + 1 :]]
        await set_task_list(self.session, updated, self.session.work_goal)

    def _wait_for_a_check(self, told: str, checks: Sequence[str] = ()) -> None:
        """No edit runs before a check does. *checks* are those of the items put back."""
        self.needs_check = True
        self._check_first = told
        self._named = list(checks)

    def _ran_as_told(self, ran: Sequence[tuple[str, Mapping[str, Any], ToolResult]]) -> bool:
        """Whether a check that the app named was run word for word. That ends the wait,
        whatever it shows, and checks no step: else who does as told never gets on."""
        named = [check.split() for check in (self._asked_for, *self._named) if check]
        return any(
            name == "shell"
            and took_effect(result)
            and str(arguments.get("command") or "").split() in named
            for name, arguments, result in ran
        )

    def _check_hint(self) -> str:
        check = self._open_check()
        return f" ({check})" if check else ""

    def _open_check(self) -> str:
        """The check to run now: the open item's, or else the goal's."""
        found = next_open(self.session.task_list)
        if found is not None and found[1].check:
            return found[1].check
        goal = self.session.work_goal
        return goal.check if goal is not None else ""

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
            found = next_open(session.task_list)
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
