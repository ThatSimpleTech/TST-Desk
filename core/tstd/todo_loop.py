"""The todo loop: the model's task list drives a long turn (TD-5459).

The ``task_list`` tool (TD-5122) only showed the user a plan. In one
9.5-hour turn the model never wrote one, and the work stayed wherever it
was looking. This module makes the list steer the turn:

- **Ask for it.** On an interactive turn with no list, the first call that
  changes something (a write, an edit, a shell command off the read-only
  list, a delegate) asks the model for its list, starting with every item
  the user's message names. Once per turn. In a chat that has had a goal,
  the sixth reply with changes does: a small follow-up needs no goal and no
  list, and its end is compared once. A turn that changes nothing is not
  asked. The settings that compare nothing ask at the third tool call, too,
  and never for a second goal or list.
- **Pin it.** Every request ends with the current list and the next open
  item (:func:`request_messages`). It is added to the request only, after
  any trim, so it never goes stale in the conversation.
- **Send it back.** A turn that ends with items pending or in progress
  goes on, pointed at the next open item. Ending twice in a row with no
  tool call in between ends the turn, with its open items named (TD-5580):
  nothing waits for the user, whose next message may go on with them. A
  message that waits already is read in the turn instead. What an end
  leads to is one table, :mod:`tstd.turn_end`: a finished job is never stuck
  over a step that is open because of the app, that waits, or that is older.
- **Review rounds.** Once no item is left to work, a review round
  asks the model to run each item's check on the work as it is now,
  compare it with the request, and add an item for each problem. A round
  that changed the work (a file write or edit outside the scratch folder,
  a delegate or a workflow) is followed by another once the list is
  finished again. A round that changed nothing ends the turn, whatever it
  did to the list or its scratch folder: a model may add an item for the
  review itself, and write a new check script, every round. Whether it
  changed something is read from the files (:mod:`tstd.work_points`): what it
  put in and took out again is no change. After
  ``loop.review_rounds`` rounds (5 by default; 0 means no count) the turn
  ends even when the last round changed the work: some models keep making
  small edits round after round. The user's Stop, or two ends without work
  as above, ends it sooner. A job of one step gets no review once a check
  passed on the work as it is, and, where a person looks at it, the agent did:
  its end is only compared with the goal.
- **Ask a stronger model.** Where one is set up it is asked once a turn, also
  when a failed turn is tried again, for advice (:mod:`tstd.stuck_advice`):
  before the last round of a job that is still not right, when the agent gives
  up earlier while a check still fails (the advice comes with the next round),
  or before a turn that got stuck ends. A check that only an earlier job left is no reason,
  unless the message goes on with that job.
  Without advice the turn goes as it would have.
- **Compare with the goal.** The reply that ends a job says on a line of its
  own whether the goal is met (:mod:`tstd.goal_end`). "Not met" puts what is
  missing on the list, and the agent carries on; while steps from before the message
  are open, it is first told which those are. A reply without the line, one
  that says "met" and names something as not done, and one that needs the user
  are asked about a fixed number of times. A turn that changed something without
  a list is compared once. One that only answered, while work from before is
  still open, is asked whether its message wants that work: once for the same work,
  and again when the message names a step of it. The steps dropped
  in the turn are named in the comparison, with their reasons. One that changed
  nothing and only said what comes next (:mod:`tstd.promise`) is asked once to do
  it, if its message asks for that. An answer that is only "Goal: met", "Not asked
  for" or "Nothing to do now", or that says nothing new, is withdrawn: the reply
  before it stands. A question that gets no answer, because the replies are empty, the
  call fails or a cap that the person set is reached, is taken back, and the turn ends
  as it would have without it. Only the review of a finished list counts: without an
  answer the job is not checked.

The loop acts only on work that is this turn's: a list the model wrote or
changed this turn, or the open list of a message that says to go on with
it ("continue"). So a later question in the same chat is not sent back to
an old plan, and a new job is asked for its own goal and list. The open
steps from before it stay on the list, and the turn's end names them. Plan
mode, unattended runs and delegate children are left alone: they have
their own ends.

``loop.enforcement`` picks how much of this runs, so one build can compare
them: ``enforce`` (all of the above, the default), ``remind`` (nothing
blocked or pinned; a one-line reminder rides on the next request when work
began with no list or the list went stale), ``off`` (the tool is offered,
nothing more) and ``end_check`` (the list is asked for and pinned, and the
work is checked once, the first time the model ends the turn). The tool's
description is worded for the mode, so none promises what it does not do.

``loop.review`` (TD-5482) picks how the list is written and checked where
a mode asks for one. ``punch_list`` (the default): every concrete thing
the request names, down to a detail or a placement, is its own item with
a check, and the review judges the whole first (TD-5555, TD-5600),
re-reads the request, then checks each item by the kind of work
(close-ups and a measured scene for visual and 3D work,
tests for code, a real run for an app). Only a call that runs the work or
looks at it (:func:`is_check`) counts as a review round's check. A command
that exits non-zero does not (TD-5502), nor does one whose exit code says
nothing about the work (:mod:`tstd.check_commands`). ``basic``
keeps the wording and counting from before, so the two can be compared.

A note that follows a step's tool results is added to the last result
rather than sent as its own message: a steer or the next step can then
follow the results directly, and no chat template sees two user messages
in a row.
"""

from __future__ import annotations

import asyncio
import json
from bisect import bisect
from collections.abc import Callable, Collection, Container, Iterable, Mapping, Sequence
from copy import copy
from dataclasses import astuple, replace
from functools import partial
from hashlib import sha256
from itertools import groupby
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal, NamedTuple

from .asks_note import asks_for_needed, parse_needed, split_needed, waiting_note, without_needed
from .before_files import changed_text
from .branch_log import branch_events
from .clip_text import keep_start
from .compaction import estimate_tokens
from .config import DEFAULT_REVIEW_ROUNDS, LoopEnforcement, LoopReview
from .context.tokens import TokenCounter
from .file_changes import files_of, not_there
from .goal_end import (
    AN_ANSWER,
    ANSWER_ASK,
    COMES_BY_ITSELF,
    IF_DONE_ALREADY,
    MET_BUT_NEVER_MADE,
    MET_BUT_NOT_DONE,
    MET_BUT_NOT_FOUND,
    MET_BUT_SHORT,
    NAMED_NOT_DONE,
    NEEDS_USER_NOTE,
    NEVER_MADE,
    NOT_MET,
    NOT_MET_NO_ROOM,
    STILL_MISSING,
    WHEN_DONE,
    WRITE_WHEN_READY,
    GoalSaid,
    answered_question,
    ask_again,
    ask_user_once,
    asks_for_goal,
    asks_for_the_rest,
    clean_met,
    goal_line,
    left_out_question,
    met_without,
    needs_user_again,
    not_asked_for,
    not_done_part,
    not_found,
    not_met_beside,
    nothing_to_do,
    older_question,
    only_met,
    pinned_dropped,
    pinned_unclear,
    promise_question,
    question,
    read_goal,
    review_part,
    saved_files,
    says_go_on,
    says_nothing_new,
    short_reason,
    short_steps,
    waiting_words,
    without_goal_line,
)
from .held_asks import HELD_CODE
from .job_checks import JobChecks, LeftCheck
from .kept_rules import rules_text
from .last_ending import Asked, LastEnding
from .logging import get_logger
from .plan_mode import PLAN_NOTE
from .plan_review import both_left, close_plan, left_after
from .promise import says_next
from .protocol import (
    AssistantModel,
    AssistantRetract,
    DaemonEvent,
    GoalAnswer,
    GoalCheck,
    HeldAsk,
    PlanReviewed,
    TaskList,
    TaskListItem,
    TodoLoop,
    TodoLoopKind,
)
from .provider import ChatMessage, ToolDefinition, content_as_text
from .result_files import by_person, place_in, result_files, said_in, told_before
from .shell_jobs import JOB_READERS
from .task_list import (
    ITEM_MAX_CHARS,
    LIST_MAX_ITEMS,
    OPEN_STATUSES,
    UNFINISHED,
    MergedList,
    adds_words,
    needs_in,
    next_open,
    note_goal_change,
    only_rules,
    open_items,
    pinned_text,
    pins_list,
    reason_in,
    said_of,
    same_need,
    same_step,
    set_task_list,
    shares_word,
    step_of,
    waiting_text,
    whole_list,
    with_room,
)
from .todo_notes import (
    ADVICE,
    ADVICE_CHECK,
    ADVICE_OPEN,
    ADVICE_OPEN_QUESTION,
    ADVICE_QUESTION,
    ADVICE_RUN,
    CARRY_ON_FROM,
    CHANGED_SINCE_PASS,
    CHECK_NOT_RUN,
    CHECK_SAYS_NOTHING,
    CHECK_STILL_RUNS,
    NONE_SINCE_CHANGE,
    OLDER_STAY,
    PUNCH_CHECKS_UNENDED,
    REMIND_NO_LIST,
    REMIND_STALE,
    REVIEW_TEXTS,
    checks_left_text,
    left_before_text,
    unless_twice,
    with_page_check,
)
from .todo_notes import CHECK_GUIDE as CHECK_GUIDE
from .todo_notes import NOTE_PREFIX as NOTE_PREFIX
from .turn_end import Left, Move, Reply, Turn, left_on, met_closes, next_move
from .turn_owner import follows_its_chat, owns_request
from .turn_owner import has_list as session_has_list
from .turn_retry import calls_of_last_turn, last_turn
from .unmerged import UnmergedFiles
from .work_checks import (
    EDIT_TOOLS,
    GATE_CODE,
    ShellChecks,
    acts_on_screen,
    changes_the_work,
    is_change,
    is_check,
    plainly_checks,
    read_of,
    shown_command,
    shows_the_work,
    took_effect,
)
from .work_points import JobPoints, Ran, ignored_by_git

if TYPE_CHECKING:
    from .check_commands import CheckLine
    from .protocol import ToolCall, TurnNeed
    from .protocol import ToolResult as ToolResultEvent
    from .session import Session
    from .tools.results import ToolResult

    #: A call as it ran.
    Run = tuple[str, Mapping[str, Any], ToolResult]

log = get_logger(__name__)

TodoEnd = Literal["end", "retry", "stuck"]

#: The events that end a review.
REVIEW_ENDS = frozenset({"review_clean", "review_failed", "review_unchecked", "review_limit"})

#: The tool call that asks for a list when no change has come first.
LIST_ASK_AFTER_CALLS = 3

#: How many replies with changes run without a new goal and list in a chat that has had
#: a goal: a small follow-up needs neither, and its end is compared all the same.
FREE_CHANGES = 5

#: Tool calls without a ``task_list`` call after which ``remind`` calls the
#: list stale.
REMIND_STALE_CALLS = 10

#: How often a job that ends without the goal line is asked for it in one round. A
#: turn without a list is asked once: the comparison itself was one question already.
MAX_GOAL_ASKS = 2

#: What a turn that waits for its model server keeps of its loop across a restart.
_PLACE = (
    *("touched", "goes_on", "told_on", "own_goal", "owns_plan", "changed", "tool_calls"),
    *("calls_since_end", "listed", "work_calls", "had_goal", "change_replies", "came_back"),
    *("_had_work_before",),
    *("never_made", "never_made_told", "acted_on_screen", "answer_asked"),
    *("list_asked", "work_began", "calls_since_list", "sent_back", "older_asked"),
    *("review_round", "_rounds_before", "round_calls", "round_shortfall", "round_nudged"),
    *("round_edits", "end_checked", "round_unchecked", "round_found", "advised", "at_limit"),
    *("_over_at",),
    *(
        "compared",
        "goal_answer",
        "goal_reason",
        "goal_asks",
        "goal_said_met",
        "not_done_told",
        "go_ahead_told",
    ),
    *("line_asked", "line_read", "reply_before", "promise_asked", "names_dropped"),
    *("_same_list", "_short_named", "short_told", "older_told", "older_twice", "by_number"),
    *("looks", "change_began", "looked"),
    *(
        "_asks_before",
        "_asks_noted",
        "_asks_noted_at",
        "_awaiting_needed",
        "_held_in_turn",
        "_needed_text",
    ),
)
#: The same, for what it knows of single steps.
_PLACE_MAPS = ("from_before", "reasons", "opened_at", "first_run")
_PLACE_SETS = (
    *("older", "named", "offered", "still_needed", "answered", "asked_about", "let_go"),
    *("had_steps", "paused"),
)
#: What a question at the turn's end changes of all that: it is put back when no answer comes.
_ASKED = (
    *("sent_back", "calls_since_end", "promise_asked", "compared", "line_asked", "line_read"),
    *("review_round", "round_calls", "round_shortfall", "round_nudged", "round_edits"),
    *("round_found", "round_unchecked", "end_checked", "at_limit", "goal_asks", "goal_said_met"),
    *("goal_answer", "goal_reason", "goal_left", "reason_named", "reply_before", "_ended_before"),
    *("not_done_told", "never_made_told", "short_told", "go_ahead_told", "_short_named"),
    *("_asked_about", "_offered", "looks", "looked"),
    *("_asks_noted", "_asks_noted_at", "_awaiting_needed", "_needed_text"),
)


def _by_number(lists: Iterable[Any]) -> bool:
    """Whether a call with one of these lists names an item by its number (TD-5589)."""
    items = [item for items in lists if isinstance(items, list) for item in items]
    return any(isinstance(item, Mapping) and item.get("n") is not None for item in items)


def _result(call: ToolCall, back: ToolResultEvent) -> ToolResult:
    """What came back for *call*, as the log has it."""
    from .tools.results import ToolResult

    return ToolResult(
        tool_call_id=back.tool_call_id,
        name=call.name,
        status=back.status,
        output=back.output,
        error_code=back.error_code,
        check_code=back.check_code,
    )


def _names_goal(events: Sequence[DaemonEvent]) -> bool:
    """Whether the branch the chat is on has had a goal in *events*."""
    return any(isinstance(e, TaskList) and e.goal is not None for e in branch_events(events))


def _sends_list(name: str, arguments: Mapping[str, Any]) -> bool:
    """Whether the call sends a list or a change to it, and not only rules (TD-5597)."""
    return name == "task_list" and not only_rules(arguments)


def _app_asked(messages: Sequence[ChatMessage]) -> bool:
    """Whether the last reply answers a note of the app's, not the person's message."""
    asked = next((m for m in reversed(messages[:-1]) if m.role == "user"), None)
    return asked is not None and asked.check


def _notes(messages: Sequence[ChatMessage]) -> str:
    """What the app wrote since the person's last message, also below a tool's result."""
    found = []
    for message in reversed(messages):
        if message.role == "user" and not message.check:
            break
        if message.role in ("user", "tool"):
            _, sign, note = content_as_text(message.content).partition(NOTE_PREFIX)
            found.append(sign + note)
    return "\n".join(found)


def _advised(note: str, advice: str, closing: str = "") -> str:
    """*note*, what a stronger model said if it was asked, and *closing*, which asks for a
    line: nothing may follow that."""
    return f"{note}\n\n{advice}\n\n{closing.strip()}".strip() if advice else f"{note}{closing}"


def sent_back_text(
    items: Sequence[TaskListItem],
    older: Container[str] = (),
    advice: str = "",
    begun: Mapping[str, str] = MappingProxyType({}),
) -> str:
    """The note that sends the model back to the next open item, none of *older*. One of
    *begun* already did something: see :func:`tstd.task_list.pinned_text`."""
    opened = open_items(items, older)
    numbers = ", ".join(str(n) for n, _ in opened)
    count = len(opened)
    text = (
        f"{NOTE_PREFIX} You ended the turn with {count} todo item{'s' if count != 1 else ''} "
        f"still open ({numbers})."
    )
    found = next_open(items, older)
    carry_on = "Carry on with it."
    if found is not None:
        n, item = found
        text += f" Next: {n}. {item.content}"
        if check := begun.get(item.content, item.check):
            text += f" (check: {check})"
        text += "."
        carry_on = CARRY_ON_FROM if item.content in begun else carry_on
    text += (
        f" {carry_on} If an item cannot be done from here, mark it blocked with the "
        "reason in note; waiting for a go-ahead you already have is not a reason. If it is no "
        "longer wanted, or another item covers it, mark it dropped with the reason in note."
    )
    # The agent never wrote the app's own item, so it may not think of ticking it off.
    own = found is not None and found[1].by_app
    return _advised(text, advice, IF_DONE_ALREADY if own else "")


def _fits(what: str) -> str:
    """*what* as the text of a step on the list."""
    limit = ITEM_MAX_CHARS["content"]
    return what if len(what) <= limit else keep_start(what, limit)


def _with_text(content: Any, text: str) -> Any:
    """*content* with *text* after it, for a plain or a multi-part message."""
    if isinstance(content, list):
        return [*content, {"type": "text", "text": text}]
    if isinstance(content, str) and content:
        return f"{content}\n\n{text}"
    return text


def _tail(messages: list[ChatMessage], text: str) -> list[ChatMessage]:
    """*messages* with *text* at the end, joined to a trailing user message.

    Some chat templates refuse two user messages in a row.
    """
    if messages and messages[-1].role == "user":
        last = messages[-1]
        return [*messages[:-1], replace(last, content=_with_text(last.content, text))]
    return [*messages, ChatMessage(role="user", content=text, steer=True, check=True)]


def _pinned(messages: list[ChatMessage], text: str) -> list[ChatMessage]:
    """*messages* with the pinned *text* at the end, or above the app's own note there: a
    note ends with the line it asks for, and nothing may follow that."""
    last = messages[-1] if messages else None
    if last is None or last.role != "user" or not last.check:
        return _tail(messages, text)
    return [*messages[:-1], replace(last, content=_with_text(text, content_as_text(last.content)))]


def request_messages(session: Session, messages: list[ChatMessage]) -> list[ChatMessage]:
    """*messages* as the next request sends them: the list pinned at the end.

    Built per request and never stored, so a trim, a fold or the next
    step cannot leave an old copy behind. ``remind`` sends a one-line
    reminder instead, and only when it is due; ``off`` sends nothing.
    While plan mode is on, its note comes last, in every mode: the first
    request after it goes off no longer says so.
    """
    if isinstance(session.todo_loop, TurnTodoLoop):
        # The numbers that the reply may use for its steps (TD-5589).
        session.todo_loop.shown = [item.content for item in session.task_list]
    if follows_its_chat(session):
        return messages
    # In every mode of the loop: a rule of the user's is no part of the list (TD-5597).
    messages = with_rules(session, messages)
    router = session.router
    planning = router is not None and router.plan_mode
    messages = _with_list(session, messages, planning=planning)
    return _tail(messages, PLAN_NOTE) if planning else messages


def with_rules(
    session: Session, messages: list[ChatMessage], *, helper: bool = False
) -> list[ChatMessage]:
    """*messages* with the rules of *session* at the end (TD-5597): what the user said once
    and holds for the whole chat. A *helper* works for that chat, so it has them too."""
    rules = rules_text(session, helper=helper)
    return _pinned(messages, rules) if rules else messages


def _with_list(
    session: Session, messages: list[ChatMessage], *, planning: bool
) -> list[ChatMessage]:
    loop = session.todo_loop
    if isinstance(loop, TurnTodoLoop) and not pins_list(session):
        reminder = loop.reminder() if loop.mode == "remind" else None
        return _tail(messages, reminder) if reminder else messages
    items = session.task_list
    steps = session.goal_steps
    pending = steps.pending_line() if steps is not None else None
    if isinstance(loop, TurnTodoLoop) and loop.old_job and not planning:
        text = waiting_text(items)
    elif items:
        review_round = loop.review_round if isinstance(loop, TurnTodoLoop) else 0
        tail = "It is not being worked while plan mode is on." if planning else None
        older = loop.older if isinstance(loop, TurnTodoLoop) else frozenset()
        begun = steps.begun() if steps is not None else {}
        text = pinned_text(
            items, review_round, session.work_goal, tail=tail, older=older, begun=begun
        )
    else:
        text = ""
    left = loop.left_before() if isinstance(loop, TurnTodoLoop) else None
    unclear = dropped = None
    if isinstance(loop, TurnTodoLoop) and not planning:
        missing = loop.unclear if loop.goes_on else None
        unclear = pinned_unclear(missing) if missing is not None else None
        gone = loop.dropped_before()
        dropped = pinned_dropped(gone) if gone else None
    lines = "\n".join(part for part in (text, left, unclear, dropped, pending) if part)
    return _pinned(messages, lines) if lines else messages


def pinned_tokens(session: Session, messages: list[ChatMessage], counter: TokenCounter) -> int:
    """What :func:`request_messages` adds to the estimate of *messages* (TD-5576)."""
    request = request_messages(session, messages)
    if request is messages:
        return 0
    # The list is a message of its own, or joins the last one.
    start = len(messages) - (len(request) == len(messages))
    added, _ = estimate_tokens(request[start:], counter)
    return max(0, added - estimate_tokens(messages[start:], counter)[0])


async def add_note(session: Session, messages: list[ChatMessage], text: str) -> None:
    """Tell the model *text*, after its last tool result or as a user message.

    After a step the note joins the last tool result, so the results stay
    together and a steer can follow them; after a reply it is a user
    message that never shows as a chat bubble. A second note after a reply
    joins the first: some chat templates refuse two user messages in a row.
    """
    if messages and (messages[-1].role == "tool" or messages[-1].check):
        last = messages[-1]
        if session.does_again and text in content_as_text(last.content):
            return  # a restart cut the turn right after it was said (TD-5587)
        messages[-1] = replace(last, content=_with_text(last.content, text))
    else:
        messages.append(ChatMessage(role="user", content=text, steer=True, check=True))
    await session.conversation_changed()


def worded_for(
    definitions: list[ToolDefinition] | None,
    mode: LoopEnforcement,
    review: LoopReview = "punch_list",
) -> list[ToolDefinition] | None:
    """*definitions* with ``task_list`` described for *mode* and *review*."""
    from .tools.task_list import task_list_description, task_list_parameters

    if definitions is None:
        return None
    description, parameters = task_list_description(mode, review), task_list_parameters(mode)
    return [
        replace(d, function=replace(d.function, description=description, parameters=parameters))
        if d.function is not None
        and d.function.name == "task_list"
        and (d.function.description, d.function.parameters) != (description, parameters)
        else d
        for d in definitions
    ]


class _Question(NamedTuple):
    """The end of a turn at which the app asked something."""

    #: The reply that stands, what it says of the goal, and why it was withdrawn if it was.
    reply: str
    said: GoalSaid | None
    alone: str | None
    #: The loop's marks (``_ASKED``) as they were before the question.
    before: dict[str, Any]

    def place(self) -> dict[str, Any]:
        """It as the chat's row holds it."""
        said = list(astuple(self.said)) if self.said is not None else None
        before = {
            name: sorted(value) if isinstance(value, set) else value
            for name, value in self.before.items()
        }
        return {**self._asdict(), "said": said, "before": before}

    @classmethod
    def at(cls, place: Mapping[str, Any]) -> _Question:
        said = GoalSaid(*place["said"]) if place["said"] else None
        sets = {name: set(place["before"].get(name, ())) for name in ("_asked_about", "_offered")}
        before = {**place["before"], **sets}
        return cls(place["reply"], said, place["alone"], before)


class TurnTodoLoop:
    """One interactive turn's todo loop: what it asked, sent back and reviewed."""

    def __init__(
        self,
        session: Session,
        mode: LoopEnforcement = "enforce",
        review: LoopReview = "punch_list",
        review_rounds: int = DEFAULT_REVIEW_ROUNDS,
        *,
        message: str = "",
        retry: bool = False,
        place: Mapping[str, Any] | None = None,
        at_work: Collection[str] = (),
    ) -> None:
        """*message*, *retry* and *place*: see :meth:`_begin`. *at_work*: with *place*, the
        calls that the turn has yet to count: it was in the middle of them (TD-5587)."""
        self.session = session
        self.mode: LoopEnforcement = mode
        self.review: LoopReview = review
        # The most review rounds a turn gets; 0 means no count.
        self.review_rounds = review_rounds
        self.texts = REVIEW_TEXTS[review]
        self._shell_checks = ShellChecks(session)
        # The whole turn's edits and checks: how a round, and the job, end. What the last
        # ending named stays until it is settled (TD-5521).
        self.work = JobChecks(session)
        self.unmerged = UnmergedFiles()
        last = LastEnding(session)
        last.carry_into(self.work)
        # A stronger model was asked for advice, once a turn.
        self.advised = False
        # The app has paused the turn because it did not get on, and a message came.
        self.in_pause = False
        # The steps that the turn's own job had open when a message joined it there.
        self._paused: set[str] = set()
        # The app's question that is open at the turn's end, and whether the end is found
        # without it (:meth:`no_answer`).
        self._question: _Question | None = None
        self._quiet = False
        self._at_work = frozenset(at_work)
        # What a change that came back unrun was to write, while the turn has changed
        # nothing; and whether the agent was told. The last ending named what an earlier
        # turn left, and so does the comparison of a turn that goes on with it.
        self.never_made = last.never_made()
        self.never_made_told = bool(self.never_made)
        self._begin(message, retry=retry, place=place)
        # What was dropped before the turn.
        self._dropped_at_start = {i.content for i in self._at_start if i.status == "dropped"}

    def _begin(
        self, message: str, *, retry: bool = False, place: Mapping[str, Any] | None = None
    ) -> None:
        """Start on *message*, which the person typed: all that is counted from it.

        *retry*: it is a failed turn, tried again; *place*: where the turn stood
        (:meth:`place`) when a restart cut it off.
        """
        session = self.session
        self.tool_calls = 0
        # Those of them that are not ``task_list``: the work.
        self.work_calls = 0
        # It clicked or typed in a program or a web page.
        self.acted_on_screen = False
        self.list_asked = False
        # The model wrote or changed its list this turn (TD-5459), or goes on
        # with the one from before: only then does the loop act on it.
        self.touched = False
        # The model itself sent a list this turn: the app may have put an item on it.
        self.listed = False
        # It named an item by its number, so a call without one changes the list as well
        # (TD-5589); and what each number stands for: the names in the request it answers.
        self.by_number = False
        self.shown: list[str] = []
        # What the end of the turn knows of single steps (turn_end.py): the blocked ones
        # that the person has written since, those the model was asked about by name, those
        # of the app's that nothing waits for any more, and the calls that the turn had made
        # when the app opened one again.
        self._answered: set[str] = set()
        self._asked_about: set[str] = set()
        self._let_go: set[str] = set()
        # And those from before the message that a note left to the model: do them if the
        # message asks for them.
        self._offered: set[str] = set()
        # Those that its goal line names as what it needs the user for, as they were.
        self._still_needed: set[str] = set()
        self._opened_at: dict[str, int] = {}
        # The list as the person's message found it.
        self._at_start = list(session.task_list)
        # It found a goal with no list: the app had written that for an earlier job.
        self._goal_alone = session.work_goal is not None and not self._at_start
        # The chat has had a goal before this turn. Then its first replies with changes
        # need none: this counts them.
        self.had_goal = session.work_goal is not None or _names_goal(session.event_log.all_events)
        self.change_replies = 0
        # A change came back unrun: work that the agent set out to do.
        self.came_back = False
        self._never_made_before = self.never_made, self.never_made_told
        self.never_made, self.never_made_told = [], False
        # The message said to go on with the work the chat has.
        self.goes_on = False
        # Unfinished steps, plan, unclear end or short steps existed before this turn
        # (not only a charter goal seeded with an empty list).
        self._had_work_before = False
        # The list it wrote goes on with the one from before the message.
        self._same_list = False
        # The app wrote this turn's goal while the list is still another job's.
        self.own_goal = False
        # The approved plan is this turn's to carry out.
        self.owns_plan = False
        self.sent_back = False
        self.calls_since_end = 0
        self.review_round = 0
        # Review rounds already started in earlier turns of an unattended run (TD-5604).
        self._rounds_before = session.autonomy_review_rounds if session.autonomy else 0
        # A round has looked at the whole.
        self.looked = self._rounds_before > 0
        # Calls this round that count as checks: any call for ``basic``, only
        # :func:`is_check` calls that passed for ``punch_list``. One that fails
        # after them starts the count over.
        self.round_calls = 0
        # What to say when no check counted; None when none was tried.
        self.round_shortfall: str | None = None
        # How many checks had ended when the round began.
        self._ended_before = self.work.ended
        self.round_nudged = False
        # Above zero once this round changed the work, or tried to: when the list is
        # finished again, another round checks what it did.
        self.round_edits = 0
        # The round in which each command line first ran, 0 before the first.
        self._first_run: dict[str, int] = {}
        # ``remind``: work began (a change or the third call), and calls
        # since the list last changed.
        self.work_began = False
        self.calls_since_list = 0
        # A change ran, or one that came back unrun. Where the end is compared, only that
        # asks for a list: a question that changes nothing gets an answer (TD-5594).
        self.change_began = False
        # ``end_check``: the one check was asked for.
        self.end_checked = False
        # The round that ended the turn had no clear result: the job is not
        # called checked under a line that says so.
        self.round_unchecked = False
        # A call changed something, the shell's included.
        self.changed = False
        # The turn was asked whether its message wants the work from before it.
        self.older_asked = False
        # The question as it was sent, so that it can leave the conversation.
        self._older_note = ""
        # It only said what comes next, or left a command that came back, and was asked.
        self.promise_asked = False
        # The person had read nothing at the end of the job, so the app asked for the answer.
        self.answer_asked = False
        # "Continue" with nothing open: its first request names what the last job dropped.
        self.names_dropped = False
        # The last reply that stands: the app asked something after it. Its goal line
        # counts when one had been asked for by then.
        self.reply_before = ""
        self.line_read = False
        # A note of this turn asked for the goal line. Without one it is not read.
        self.line_asked = False
        # The comparison was asked for, in a round's note or by itself.
        self.compared = False
        # What the reply said of the goal at the last comparison, or None, and what this
        # turn's job leaves missing by that; beside it what other jobs had left.
        self.goal_answer: GoalAnswer | None = None
        self.goal_reason: str | None = None
        # Why the app's last question got no answer, for the person.
        self.no_answer_why = ""
        self.goal_left: str | None = None
        self._left_before = session.left_unclear
        # The model said "not met" in this round, so another round follows.
        self.round_found = False
        # This round's questions about the reply's last line and what it leaves out.
        self.goal_asks = 0
        self.not_done_told = False
        # "Met" came before the round's checks had run.
        self.goal_said_met = False
        # The steps left done though they fell short that this round's comparison named,
        # with the answer that said so, and whether "met" was sent back for one.
        self._short_named: dict[str, int] = {}
        self.short_told = False
        # The ending names by itself what makes the last answer not a clear one.
        self.reason_named = False
        # It was told that the request is its go-ahead.
        self.go_ahead_told = False
        # It said "not met", and was told which steps are from before the message; then it
        # named one of those again, and was told once more.
        self.older_told = self.older_twice = False
        # The turn ended in the last round ``review_rounds`` allows: nobody
        # looks again, so what is left needs the person (TD-5521).
        self.at_limit = False
        # The calls the turn had made when the comparison let it end.
        self._over_at: int | None = None
        # What the work was when a round began, and when a check passed (TD-5594).
        self.points = JobPoints(session)
        # The steps of its own that this job has had on its list.
        self._had_steps: set[str] = set()
        # What waited for the user's yes before this turn, the numbered list last sent in the
        # waiting note, where in the conversation that note stood, whether the next reply may
        # begin with ``Needed:``, and whether a call was held in this turn (TD-5593).
        self._asks_before: list[str] = [a.id for a in session.asks.waiting]
        self._asks_noted: list[str] | None = None
        self._asks_noted_at = 0
        self._awaiting_needed = False
        self._held_in_turn = False
        self._needed_text: str | None = None
        # What the last turn's round left is not this turn's.
        session.quiet_round_open = False
        if retry:
            message = self._go_on_as_before() or message
        # The status each step from before the message had, and those of them
        # that this turn has not taken up.
        self._from_before = {item.content: item.status for item in self._at_start}
        # And the reasons they had then.
        self._reasons = {item.content: said_of(item) for item in self._at_start}
        asked = Asked(message)
        # The message tells it to go on, also when no step is open.
        self.told_on = asked.goes_on
        self._older = {i.content for i in self._at_start if i.status in UNFINISHED}
        # Those of them that the message names: they count in how this turn's job ends, until
        # the agent, told of them, says that the goal is met.
        self._named = {i.content for i in self._at_start if asked.names(i)}
        if self._named and asks_for_the_rest(message):
            self._named |= {i.content for i in self._at_start if i.status in OPEN_STATUSES}
        unclear_before = self.compares and session.left_unclear is not None
        short_before = session.goal_steps is not None and bool(session.goal_steps.lasting())
        self._had_work_before = (
            bool(self._older) or session.plan_open or unclear_before or short_before
        )
        if place:
            self._stand_at(place)
        elif self._has_work_before() and (says_go_on(message) or session.autonomy):
            self._take_up()
        else:
            self.names_dropped = self.compares and says_go_on(message)
            if self.touched:
                self._sent(session.task_list, session.task_list)
        if retry and not place:  # the place has what it did, counted
            self._count_before()

    async def follow_goal(self) -> None:
        """Told to go on with the steps of a job before the last one: its goal is the goal
        again. They were compared with that of the job in between (TD-5580)."""
        session = self.session
        if not (self.goes_on and self.compares) or session.plan_open:
            return
        goal = LastEnding(session).goal_of(self._taken_up())
        if goal is not None and goal != session.work_goal:
            before = session.work_goal
            await set_task_list(session, session.task_list, goal)
            await note_goal_change(session, before, goal, by_app=True)

    async def take_over_conflicts(self) -> None:
        """A merge that the last ending named as still in conflict stays named (TD-5605)."""
        root, found = self._root(), LastEnding(self.session).conflict()
        if root is not None and found is not None and owns_request(self.session):
            text, own = found
            await self.unmerged.carry(text, root, own=own)

    def _go_on_as_before(self) -> str:
        """A failed turn is tried again: take over what it had done, and return its message."""
        events = self.session.event_log.all_events
        turn = last_turn(events)
        if turn is None:
            return ""
        before = [e for e in events if e.seq < turn.seq]
        since = events[len(before) :]
        listed = next((e for e in reversed(before) if isinstance(e, TaskList)), None)
        lists = [e for e in since if isinstance(e, TaskList)]
        if listed is not None or lists:
            self._at_start = list(listed.items) if listed is not None else []
            goal = listed.goal if listed is not None else None
            self._goal_alone = goal is not None and not self._at_start
            self.had_goal = _names_goal(before)
        # A call that was refused changed nothing; the app logs the list with its goal.
        sent = [
            call.arguments["tasks"]
            for call, result in calls_of_last_turn(events)
            if _sends_list(call.name, call.arguments) and result.status == "success"
        ]
        self.listed = bool(sent)
        self.by_number = _by_number(sent)
        loop = [e for e in since if isinstance(e, TodoLoop)]
        self.own_goal = any(e.by_app for e in loop)
        self.advised = any(e.kind == "advice_asked" for e in loop)
        self.list_asked = any(e.kind == "list_asked" for e in loop)
        self.promise_asked = any(e.kind == "promise_asked" for e in loop)
        # The daemon logs an unchanged list again when the log window drops it.
        self.touched = any(self.listed or e.items != self._at_start for e in lists)
        self.owns_plan = self.session.plan_open and any(
            isinstance(e, PlanReviewed) and e.outcome == "approved" for e in since
        )
        return turn.typed or turn.content

    @property
    def looks(self) -> dict[str, Any]:
        """What it knows of its looks at the work, for :data:`_PLACE` and :data:`_ASKED`."""
        return self.points.place()

    @looks.setter
    def looks(self, place: Mapping[str, Any]) -> None:
        self.points.stand_at(place)

    def place(self, *, midway: bool = False) -> dict[str, Any]:
        """Where the turn stands, for the chat's row and ``turn.json``: a restart goes on
        from there. *midway*: the calls of a reply are about to run."""
        steps = self.session.goal_steps
        return {
            **{name: getattr(self, name) for name in _PLACE},
            **{name: dict(getattr(self, f"_{name}")) for name in _PLACE_MAPS},
            **{name: sorted(getattr(self, f"_{name}")) for name in _PLACE_SETS},
            "older_note": bool(self._older_note),
            "ended": self.work.ended - self._ended_before,
            "unmerged": self.unmerged.place(),
            "question": self._question.place() if self._question is not None else None,
            "steps": steps.place(midway=midway) if steps is not None else {},
            # What the numbers of the reply's calls stand for; else the next request says it.
            **({"shown": self.shown} if midway else {}),
        }

    def _stand_at(self, place: Mapping[str, Any]) -> None:
        """Go on from *place*, with the checks as the log has them."""
        for name in _PLACE:
            setattr(self, name, place.get(name, getattr(self, name)))
        for name in _PLACE_MAPS:
            setattr(self, f"_{name}", dict(place.get(name, getattr(self, f"_{name}"))))
        for name in _PLACE_SETS:
            setattr(self, f"_{name}", set(place.get(name, getattr(self, f"_{name}"))))
        self.shown = list(place.get("shown", ()))
        self.unmerged.go_on(place.get("unmerged") or {})
        if place.get("older_note"):
            self._older_note = self._older_question()
        if place.get("question"):
            self._question = _Question.at(place["question"])
        self._ran_before()
        self._ended_before = self.work.ended - int(place.get("ended", 0))
        self._sync_run_rounds()

    def _count_before(self) -> None:
        """Tried again: what the turn did before it failed is its work as much as what comes
        now, so its end is compared and has an outcome (TD-5521)."""
        self._ran_before()
        root, events = self._root(), self.session.event_log.all_events
        replies = [e.seq for e in events if isinstance(e, AssistantModel)]
        ran = calls_of_last_turn(events)
        for _, calls in groupby(ran, key=lambda one: bisect(replies, one[0].seq)):
            reply = [(call.name, call.arguments, _result(call, back)) for call, back in calls]
            for name, arguments, result in reply:
                if result.error_code == GATE_CODE:
                    self.came_back_unrun(name, arguments)
            self._count(reply, root)
        if self.work.edits:
            self.never_made = []

    def _ran_before(self) -> None:
        """Take in the calls that ran in this turn before the restart, or before it failed."""
        from .autonomy.verify import note_tool_result

        session, root = self.session, self._root()
        for call, back in calls_of_last_turn(session.event_log.all_events):
            if call.tool_call_id in self._at_work:
                continue
            if back.error_code == HELD_CODE:
                self._held_in_turn = True
            self.work.track([(call.name, call.arguments, _result(call, back))], root)
            if _sends_list(call.name, call.arguments) and back.status == "success":
                self.work.works_on(self._taken_up())
            note_tool_result(session, call.name, back.status, diff=back.diff, output=back.output)

    # ── Work from before the message ─────────────────────────────────────

    def _has_work_before(self) -> bool:
        """Whether the chat has work that a message can tell the agent to go on with."""
        session = self.session
        if session.autonomy and (session.work_goal is not None or bool(self._at_start)):
            return True
        unclear = self.compares and session.left_unclear is not None
        # A step that is done and fell short is not among the open ones.
        short = session.goal_steps is not None and bool(session.goal_steps.lasting())
        return bool(self._older) or self._goal_alone or session.plan_open or unclear or short

    @property
    def _rounds_used(self) -> int:
        """Review rounds started so far: in this turn, and in earlier turns of a charter run."""
        return self.review_round or self._rounds_before

    def _sync_run_rounds(self) -> None:
        if self.session.autonomy:
            self.session.autonomy_review_rounds = self._rounds_used

    @property
    def unclear(self) -> str | None:
        """What the job that this turn goes on with left without a clear end."""
        goes_on = self.goes_on or self.older_left
        return self.session.left_unclear if goes_on and self.compares else None

    @property
    def older_unclear(self) -> str:
        """What another job left without a clear end, or this one before the message and
        nothing settled since."""
        if not self.compares:
            return ""
        if not self.goes_on:
            return self._left_before or ""
        return "" if self.goal_unsettled else self.session.left_unclear or ""

    @property
    def older(self) -> frozenset[str]:
        """The unfinished steps from before the message that are not this turn's work."""
        return frozenset(self._older)

    @property
    def old_job(self) -> bool:
        """The list and its goal are another job's: this turn has not taken them up.

        So they are not pinned as its own, and new work is asked for a goal and a
        list as the first job of a chat is. The app may write that goal
        (``own_goal``): a list from before is still the other job's.
        """
        found = self._at_start or (self._goal_alone and not self.own_goal)
        if self.touched or self.goes_on or not found:
            return False
        return self.mode in ("enforce", "end_check") and owns_request(self.session)

    @property
    def older_left(self) -> bool:
        """Asked about the work from before, the turn neither did it nor said that the
        message does not ask for it."""
        return self.older_asked and not self.goes_on and bool(self._older_note)

    @property
    def compares(self) -> bool:
        """Whether the end is compared with the goal: the default settings, not the others
        builds are compared with."""
        return self.mode == "enforce" and self.review == "punch_list"

    @property
    def goal_stays(self) -> bool:
        """The work is measured by its goal now: a review adds to how it is checked, and only
        the user's own words make it another one (TD-5600). A charter run's goal comes from
        its signed charter and stays for the whole run (TD-5604)."""
        if self.session.autonomy and self.session.charter is not None:
            return self.review != "basic"
        return self._rounds_used > 0 and self.review != "basic"

    @property
    def open_plan(self) -> str:
        """The approved plan this turn carries out, until a comparison finds the goal met."""
        session = self.session
        return session.pinned_plan if self.owns_plan and session.plan_open else ""

    @property
    def goal_unsettled(self) -> bool:
        """The comparison ended with no clear answer: the job is not called checked."""
        return self.goal_answer in ("unanswered", "not_sure")

    def _take_up(self) -> None:
        """The open steps, and an approved plan that is still open, are this turn's."""
        items = self.session.task_list
        self.goes_on = True
        self.owns_plan = self.session.plan_open
        self.touched = self.touched or bool(items)
        self.opened([item.content for item in items if item.kept_open])
        self._answered |= {i.content for i in items if i.status == "blocked"} & self._older
        self._older = set()
        if not self.work.edits:
            before, self.never_made_told = self._never_made_before
            self.never_made = [*before, *self.never_made]

    def came_back_unrun(self, name: str, arguments: Mapping[str, Any]) -> None:
        """A call came back unrun. A change is work that the agent set out to do, so the turn's
        end is compared, and what was never made is named."""
        root = self._root()
        if not changes_the_work(name, arguments, root):
            return
        self.came_back = True
        if root is not None and not self.work.edits:
            said = shown_command(str(arguments.get("command") or "")) or name
            files = files_of(name, arguments, root) or [said]
            self.never_made += [file for file in files if file not in self.never_made]

    def opened(self, names: Sequence[str]) -> None:
        """The app opened these steps again, or hands them on: calls count for them from
        here on."""
        self._opened_at.update(dict.fromkeys(names, self.work_calls))
        self._asked_about.difference_update(names)
        self._let_go.difference_update(names)

    def wrote(self, texts: Sequence[str]) -> None:
        """The person's messages *texts* joined the turn.

        They may give what a blocked step waits for. Typed into a pause that the app made,
        they are what the turn is about now, as at its start.
        """
        if self.in_pause:
            self._paused = {i.content for i in self.mine()}
            self._begin(next((text for text in texts if says_go_on(text)), texts[-1]))
        else:
            self._answered |= {i.content for i in self._left().waits}
            said = Asked("\n".join(texts))
            named = {i.content for i in self.session.task_list if said.names(i)}
            if named and asks_for_the_rest("\n".join(texts)):
                named |= {i.content for i in self.older_open() if i.status in OPEN_STATUSES}
            self._named |= named
            self._offered -= named
        self.in_pause = False
        self._question = None  # they are what the next reply answers
        if not self.session.asks.waiting:
            self._asks_noted = None
            self._asks_noted_at = 0
            self._awaiting_needed = False
            self._needed_text = None
        if self.session.goal_steps is not None:
            self.session.goal_steps.asked_at_end = False

    def sent(self, items: Sequence[TaskListItem], merged: MergedList) -> bool:
        """Note the *items* a ``task_list`` call sent. Whether the goal so far is its goal too.

        That is so when this turn had a list already or the app wrote its goal, or when
        this one goes on with the old work. A step from before counts as taken up when
        the list holds nothing new, or when its status says that it is being worked: a
        model that writes a new job's list often copies the old steps into it as they are.
        One that was blocked and is sent blocked is not, nor is one that is sent as it was
        beside a step that the message names, nor are those that a note left to the model
        when it sends them all as still to do: that is its answer to the note. A call with
        changes stands for the list with them, without the steps from before it does not name.
        """
        if self.older_left:
            self._take_up()
        had_list, self.touched = self.touched, True
        self.listed = True
        before = {item.content: item for item in self.session.task_list}
        for old, new in merged.reworded:
            before[new] = before[old]
            if old in self._from_before:
                self._from_before[new] = self._from_before.pop(old)
                self._reasons[new] = self._reasons.pop(old, "")
            sets = [self._older, self._named, self._offered, self._answered]
            sets += [self._asked_about, self._paused]
            for names in sets:
                if old in names:
                    names.remove(old)
                    names.add(new)
        says = items
        if merged.named is not None:
            its = {item.content for item in items}
            says = [i for i in merged.items if i.content in its or i.content not in self._older]
        for item in items:
            old_note = before[item.content].note if item.content in before else None
            as_it_was = item.status == "blocked" and item.note == old_note
            # Sent again with another reason, or when it was asked about, it waits again.
            if not as_it_was or item.content in self._asked_about:
                self._answered.discard(item.content)
            self._let_go.discard(item.content)
        for old, new in (*merged.reworded, *merged.closed_reworded):
            self._had_steps.discard(old)
            self.shown = [new if name == old else name for name in self.shown]
            if old in self._short_named:
                self._short_named[new] = self._short_named.pop(old)
            if self.session.goal_steps is not None:
                self.session.goal_steps.renamed(old, new)
        # A finished step from before that is worked again is one of this job.
        was = self._from_before
        self._had_steps |= {i.content for i in merged.items if was.get(i.content) != i.status}
        return self._sent(items, says) or had_list or self.own_goal

    def goes_on_with(self, name: str) -> bool:
        """Whether a finished step from before the message is this turn's work as well:
        it goes on with that list, or keeps the step on its own."""
        if self.goes_on or self._same_list:
            return True
        return self.touched and any(item.content == name for item in self.session.task_list)

    def _sent(self, items: Sequence[TaskListItem], says: Sequence[TaskListItem]) -> bool:
        """*items* are what the call sent, *says* the list it stands for."""
        known = bool(items) and all(item.content in self._from_before for item in says)
        offered = [item.status for item in items if item.content in self._offered & self._older]
        left = bool(offered) and set(offered) <= {"pending", "blocked"}
        # The message names some of them, and no note has offered the rest (TD-5580).
        asked_for = {n for n in self._named if self._from_before.get(n) in UNFINISHED}
        copied = set(self._from_before) - asked_for - self._offered if asked_for else set()

        def works(item: TaskListItem) -> bool:
            was = self._from_before.get(item.content)
            if was == item.status == "blocked":
                return False  # it is told again that the step waits
            if was == item.status and item.content in copied:
                return False
            return (known and not left) or item.status not in ("pending", was)

        taken = {i.content for i in items if i.content in self._older and works(i)}
        self._older -= taken
        self._same_list = self._same_list or known or bool(taken)
        return known or bool(taken)

    def _taken_up(self) -> set[str]:
        """The steps that were unfinished when the message came and are this turn's work now."""
        before = {name for name, status in self._from_before.items() if status in UNFINISHED}
        return before - self._older

    def _left(self) -> Left:
        """The steps that are not done, by kind (turn_end.py)."""
        return left_on(
            self.session.task_list,
            older=self._older,
            answered=self._answered if self.compares else (),
            let_go=self._let_go,
            marks=self.compares,
        )

    def own_open(self) -> list[TaskListItem]:
        """The steps of this turn that are still to do."""
        items = self.session.task_list
        return [item for _, item in open_items(items, self._older | self._let_go)]

    def let_go(self) -> list[TaskListItem]:
        """The app's own open steps that nothing waits for: the goal is met without them."""
        return [item for item in self.session.task_list if item.content in self._let_go]

    def unfinished(self) -> bool:
        """Whether a step of this turn is open or blocked."""
        return any(
            item.status in UNFINISHED and item.content not in self._older
            for item in self.session.task_list
        )

    def mine(self) -> list[TaskListItem]:
        """The steps, open or blocked, that this turn leaves: those of the job it worked at when
        a message joined it in a pause too, though the message was only answered (TD-5612)."""
        return [
            item
            for item in self.session.task_list
            if item.status in UNFINISHED
            and (item.content in self._paused or (self.touched and item.content not in self._older))
        ]

    def older_open(self) -> list[TaskListItem]:
        """The steps from before the message that this turn has not taken up, open or blocked:
        a message may give what a blocked one waits for."""
        return [
            item
            for item in self.session.task_list
            if item.status in UNFINISHED and item.content in self._older
        ]

    def told_steps(self) -> dict[str, TurnNeed]:
        """Those that an ending has named as from before, as it did (last_ending.py), without
        those that the agent said again it needs the user for."""
        told = LastEnding(self.session).told_steps()
        return {name: need for name, need in told.items() if name not in self._still_needed}

    def _offer(self) -> tuple[list[TaskListItem], list[TaskListItem]]:
        """The steps from before the message for a note that leaves them to the model, and
        those of them that the message seems to name."""
        older = self.older_open()
        self._offered |= {item.content for item in older}
        return older, [item for item in older if item.content in self._named]

    def left_named(self) -> list[TaskListItem]:
        """Those of them that the message names and that are still to do: they count in how
        this job ends, until the model was told of them and says that the goal is met."""
        if not self.compares:
            return []
        return [
            item
            for item in self.older_open()
            if item.content in self._named and item.status in OPEN_STATUSES
        ]

    def _root(self) -> Path | None:
        path = self.session.workspace_path
        return Path(path) if path else None

    def active(self) -> bool:
        """False for ``off``, plan mode and delegate children."""
        if self.mode == "off":
            return False
        if not owns_request(self.session):
            return False
        router = self.session.router
        return not (router is not None and router.plan_mode)

    # ── A job of one step ────────────────────────────────────────────────

    def _one_step(self) -> bool:
        """Whether this job may still end without a review: it goes on with nothing that was
        left before the message, and never had two steps of its own on the list."""
        if not self.compares or self.review_round or len(self._had_steps) > 1:
            return False
        return not (self.goes_on or self.open_plan or self._taken_up())

    async def _is_small(self) -> bool:
        """Whether this job was one step, that is done, and the work is as the last check
        that passed saw it. Then its end is compared with the goal, and no review comes."""
        if not (self.listed and self._one_step()):
            return False
        before = set(self._from_before) - self._had_steps
        own = [item for item in self.session.task_list if item.content not in before]
        if len(own) != 1 or own[0].status != "done" or own[0].by_app:
            return False
        if self.work.left or not self.work.passed_as_it_is:
            return False
        edited, checks = self.work.files.edited, not self.change_replies
        return await self.points.as_checked(edited, ran_changes=self.changed, only_checks=checks)

    async def compare_with_tick(self, messages: list[ChatMessage]) -> bool:
        """The tick that finishes a job of one step asks for the comparison with the goal, and
        not about the step: the closing words answer both."""
        if self.compared or not await self._is_small():
            return False
        await self._do("compare", self._left(), messages, "", None)
        return True

    # ── Steps a new list leaves out ──────────────────────────────────────

    def keeps(self, item: TaskListItem) -> bool:
        """A list that leaves *item* out does not take it off.

        Open and blocked steps stay, until they are done or dropped with a reason. A
        list written in plan mode is a draft of what may come, so only steps from
        before the message stay.
        """
        if self.mode in ("off", "remind"):
            return False  # their description says a call replaces the list
        router = self.session.router
        planning = router is not None and router.plan_mode
        if planning and all(before.content != item.content for before in self._at_start):
            return False
        return item.status in UNFINISHED

    def dropped(self) -> list[TaskListItem]:
        """The steps dropped in this turn."""
        return [
            item
            for item in self.session.task_list
            if item.status == "dropped" and item.content not in self._dropped_at_start
        ]

    def dropped_before(self) -> list[TaskListItem]:
        """What the last job dropped, for the first request of a "continue" that finds
        nothing open."""
        if not self.names_dropped or self.tool_calls or self.reply_before:
            return []
        return [item for item in self._at_start if item.status == "dropped"]

    def left_before(self) -> str | None:
        """What the model reads of the last ending's checks, for as long as they stand."""
        return left_before_text(self._not_run(), self.work.from_before)

    def _not_run(self) -> list[LeftCheck]:
        """The checks of this job that an earlier one left, and that did not run since."""
        return [check for check in self.work.left if check.carried]

    async def see_files(self, calls: Sequence[tuple[str, Mapping[str, Any]]]) -> None:
        """Read what the batch is about to change, to know afterwards whether it did."""
        root = self._root()
        if root is not None and owns_request(self.session):
            await self.work.files.before(calls, root, self.never_made)
            await self.unmerged.before(calls, root)
            if self.active():
                listed = self.listed or any(_sends_list(name, args) for name, args in calls)
                one_step = self._one_step()
                await self.points.before(calls, root, one_step=one_step, listed=listed)

    def ran_already(self, calls: Sequence[tuple[str, Mapping[str, Any]]], saved: bool) -> None:
        """Those of the batch that ran before a restart: nobody can see any more what the
        files held before them, so their words say what they changed (TD-5587). *saved*: one
        of them saved the list."""
        self.work.files.forget(calls)
        lists = [args.get("tasks") for name, args in calls if _sends_list(name, args)]
        if saved and lists:
            self.listed = True
            self.by_number = self.by_number or _by_number(lists)

    async def after_batch(
        self,
        messages: list[ChatMessage],
        calls: Sequence[tuple[str, Mapping[str, Any]]],
        results: Sequence[ToolResult],
    ) -> None:
        """Count a batch the dispatcher ran; ask for a list when work began without one."""
        if any(result.error_code == HELD_CODE for result in results):
            self._held_in_turn = True
        if self._awaiting_needed:
            for message in reversed(messages):
                if message.role == "assistant":
                    text = content_as_text(message.content)
                    if split_needed(text) is not None:
                        self._needed_text = text
                    break
        root = self._root()
        ran = [(name, args, result) for (name, args), result in zip(calls, results, strict=True)]
        changes = [is_change(name, arguments, root) for name, arguments in calls]
        await self.work.files.after(
            [
                (name, arguments)
                for change, (name, arguments, result) in zip(changes, ran, strict=True)
                if (change or name in JOB_READERS) and took_effect(result)
            ]
        )
        if root is not None:
            await self.unmerged.after(calls, root)
        edits, ended, new_edits, did = self.work.edits, self.work.ended, 0, []
        for name, arguments, result in ran:
            before = self.work.edits
            self.work.track([(name, arguments, result)], root)
            again = self._ran_in_an_earlier_round(name, arguments)
            if not again:
                new_edits += self.work.edits - before
            did.append(Ran(name, arguments, result, self.work.edits > before, again))
        if self.work.edits > edits:
            self.never_made = []
            self._question = None  # it was answered with work
        listed = any(
            _sends_list(name, arguments) and result.status == "success"
            for (name, arguments), result in zip(calls, results, strict=True)
        )
        if listed:
            self.work.works_on(self._taken_up())
        self.touched = self.touched or listed
        if not self.active() or not calls:
            return
        if self.older_left:
            self._take_up()  # the answer to the question about it is work
        self.calls_since_end += len(calls)
        if self.review_round:
            self._count_checks(calls, results, root)
            # An edit with a tool counts though it failed: the round meant to change the work.
            tried = [n for n, args in calls if n in EDIT_TOOLS and changes_the_work(n, args, root)]
            self.round_edits += len(tried) + new_edits
        for name, arguments, result in ran:
            if name == "shell" and took_effect(result):
                self._first_run.setdefault(str(arguments.get("command")), self.review_round)
        self._count(ran, root)
        if root is not None:
            passed = self.work.ended > ended and self.work.passed_as_it_is
            one_step = self._one_step()
            await self.points.after(did, root, self.work.files, passed=passed, one_step=one_step)
        self.calls_since_list = 0 if listed else self.calls_since_list + len(calls)
        if not session_has_list(self.session):
            return
        has_list = bool(self.session.task_list) and not (self.compares and self.old_job)
        if self.mode == "remind" or has_list or self.list_asked:
            return
        if not (self.change_began if self.compares else self.work_began):
            return
        if self.compares and self.had_goal and self.change_replies <= FREE_CHANGES:
            return
        self.list_asked = True
        ask = with_page_check(self.texts.list_ask, self.session.page_checks)
        await self._note(messages, f"{ask} {OLDER_STAY}" if self.older_open() else ask)
        await self._event("list_asked")

    def _count(self, ran: Sequence[Run], root: Path | None) -> None:
        """Count the calls of one reply as the turn's work."""
        self.tool_calls += len(ran)
        self.work_calls += sum(name != "task_list" for name, _, _ in ran)
        self.acted_on_screen = self.acted_on_screen or any(
            acts_on_screen(name, arguments) and took_effect(result)
            for name, arguments, result in ran
        )
        changes = [run for run in ran if is_change(run[0], run[1], root)]
        self.changed = self.changed or any(took_effect(result) for _, _, result in changes)
        # A command that came back unrun may have been meant only to look.
        began = any(
            result.error_code != GATE_CODE or changes_the_work(name, arguments, root)
            for name, arguments, result in changes
        )
        self.change_began = self.change_began or began
        if began or self.tool_calls >= LIST_ASK_AFTER_CALLS:
            self.work_began = True
        self.change_replies += any(
            not plainly_checks(name, arguments, root) for name, arguments, _ in changes
        )

    def _ran_in_an_earlier_round(self, name: str, arguments: Mapping[str, Any]) -> bool:
        """Whether a command line ran before this round began: it only does the same again,
        and a round has looked at that. The files, compared before and after it, do not
        settle this alone: ``git pull`` names none, and a line that adds to a log changes it
        every time."""
        first = self._first_run.get(str(arguments.get("command"))) if name == "shell" else None
        return first is not None and first < self.review_round

    def runs_free(self, name: str, arguments: Mapping[str, Any]) -> bool:
        """Whether a change runs although this turn's job has no goal yet.

        In a chat that has had one, the first replies with changes do; tests and builds
        are no such change. Where the turn's end is not compared, the goal of the job
        before serves every later one.
        """
        if not self.compares:
            return self.session.work_goal is not None
        if not self.had_goal:
            return False
        return self.change_replies < FREE_CHANGES or plainly_checks(name, arguments, self._root())

    def _count_checks(
        self,
        calls: Sequence[tuple[str, Mapping[str, Any]]],
        results: Sequence[ToolResult],
        root: Path | None,
    ) -> None:
        """Count the batch's calls that are this review round's checks.

        The latest to end counts, as in the goal gate (goal_steps.py).
        """
        if self.review == "basic":
            self.round_calls += len(calls)
            return
        checks = self._shell_checks
        read = {arguments.get("job_id") for name, arguments in calls if name in JOB_READERS}
        ended = [read_of(job) for job in checks.ended(root) if job.job_id not in read]
        calls = [*((name, arguments) for name, arguments, _ in ended), *calls]
        results = [*(result for *_, result in ended), *results]
        counted = False
        for (name, arguments), result in zip(calls, results, strict=True):
            polled = checks.reads(name, arguments)
            line = self.work.line_of(name, arguments)
            if name == "shell":
                counts = line is not None
            else:
                counts = is_check(name, arguments, root) and shows_the_work(name, result)
            if not polled and not counts:
                continue
            counted = True
            state = CHECK_STILL_RUNS
            if polled:
                code = checks.job_exit_code(arguments, result)
            elif result.status != "success":
                code, state = None, CHECK_NOT_RUN
            else:
                code = checks.exit_code(result) if name == "shell" else result.check_code or 0
                if not checks.started(result):
                    state = CHECK_NOT_RUN  # it timed out
            if line is not None:
                line, code = self.work.read_as(name, arguments, code, result.output)
            if code is not None and line is not None:
                code, state = self._told(line, code)
            if code == 0:
                self.round_calls += 1
            elif code is not None:
                self.round_calls = 0
            elif self.round_calls == 0:
                self.round_shortfall = PUNCH_CHECKS_UNENDED.format(state=state)
        if counted and self.work.left:
            # What passed says nothing about these.
            self.round_calls = 0
            self.round_shortfall = checks_left_text(self.work.left)

    def take_ends(self) -> None:
        """Take in the checks that ended in the background and that nobody read: how they
        ended is known all the same (TD-5602)."""
        root = self._root()
        self.work.track([], root)
        if self.review_round:
            self._count_checks([], [], root)

    def _told(self, line: CheckLine, code: int) -> tuple[int | None, str]:
        """The exit code as the checks of *line* have it: 0 when they passed, None
        with the reason when it does not say."""
        found = line.read(code)
        if found.failed:
            return found.failed_with(code), ""
        if found.passed or (found.hidden and self.work.stands(line)):
            return 0, ""
        return None, CHECK_NOT_RUN if found.why else CHECK_SAYS_NOTHING

    def reminder(self) -> str | None:
        """``remind``: the line the next request carries, if one is due."""
        if not self.active() or not session_has_list(self.session) or not self.work_began:
            return None
        if not self.session.task_list:
            return REMIND_NO_LIST
        if self.calls_since_list >= REMIND_STALE_CALLS:
            return REMIND_STALE
        return None

    @property
    def awaits_needed(self) -> bool:
        """Whether the next reply may begin with a ``Needed:`` line for the waiting list."""
        return self._awaiting_needed

    def _waiting_for_person(self) -> list[HeldAsk]:
        """Non-plan entries waiting for the user's answer in this turn (TD-5593)."""
        session = self.session
        if session.autonomy or session.delegate_depth >= 1:
            return []
        router = session.router
        if router is not None and router.plan_mode:
            return []
        waiting = [a for a in session.asks.waiting if a.kind != "plan"]
        if not waiting:
            return []
        if not (
            self._held_in_turn
            or self._asks_noted is not None
            or any(a.id not in self._asks_before for a in waiting)
        ):
            return []
        return waiting

    def _needed_source(self, messages: Sequence[ChatMessage], raw_reply: str) -> str | None:
        """The reply carrying a ``Needed:`` line since the waiting note, if any."""
        if split_needed(raw_reply) is not None:
            return raw_reply
        # Check whether _asks_noted_at still points at the waiting note; if turn_fold or
        # compaction shrank/shifted messages, walk back to the latest waiting note or turn start.
        body = messages[:-1]
        if 0 <= self._asks_noted_at < len(body) and asks_for_needed(
            content_as_text(body[self._asks_noted_at].content)
        ):
            window = body[self._asks_noted_at + 1 :]
        else:
            start = 0
            for idx in range(len(body) - 1, -1, -1):
                msg = body[idx]
                if msg.role == "user" and (
                    asks_for_needed(content_as_text(msg.content))
                    or (not msg.steer and not msg.check)
                ):
                    start = idx + 1
                    break
            window = body[start:]
        for message in reversed(window):
            if message.role == "assistant":
                text = content_as_text(message.content)
                if split_needed(text) is not None:
                    return text
        return self._needed_text

    async def at_held_end(
        self, messages: list[ChatMessage], response_id: str | None = None
    ) -> TodoEnd:
        """End of a turn with no goal (TD-5524): still send the waiting note when calls wait."""
        last = messages[-1] if messages else None
        raw_reply = content_as_text(last.content) if last and last.role == "assistant" else ""
        end, _, _ = await self._at_held_end(messages, response_id, raw_reply)
        return end or "end"

    async def _at_held_end(
        self, messages: list[ChatMessage], response_id: str | None, raw_reply: str
    ) -> tuple[TodoEnd | None, str, bool]:
        """While something waits for the person at the turn's end, send one waiting note instead
        of pushing on open steps, and prune the list from the agent's ``Needed:`` line (TD-5593).

        Returns ``(end, reply, withdrawn)``: *end* is None to continue into normal turn-end work.
        """
        waiting = self._waiting_for_person()
        if not waiting:
            return None, raw_reply, False
        visible = without_needed(raw_reply) if self._asks_noted is not None else raw_reply
        if self._asks_noted is not None:
            noted_set = set(self._asks_noted)
            source = self._needed_source(messages, raw_reply)
            needed = parse_needed(source, len(self._asks_noted)) if source is not None else None
            if needed is not None:
                # Honor Needed: pruning against _asks_noted BEFORE checking whether ask_ahead
                # added new entries, keeping any newly added entries too (W3B-6).
                keep_ids = {self._asks_noted[n - 1] for n in needed} | {
                    a.id for a in waiting if a.id not in noted_set
                }
                await self.session.asks.keep(keep_ids)
                waiting = self._waiting_for_person()
            added = any(a.id not in noted_set for a in waiting)
        else:
            added = False
        if self._asks_noted is None or added:
            if self._asks_noted is not None and not visible.strip() and self.reply_before:
                await self._withdraw(response_id, "nothing_new")
            elif visible.strip():
                self.reply_before = visible
            if self._quiet:
                return "end", self.reply_before or visible, False
            before = {name: copy(getattr(self, name)) for name in _ASKED}
            self._question = _Question(self.reply_before or visible, None, None, before)
            self._asks_noted = [a.id for a in waiting]
            self._asks_noted_at = len(messages)
            self._awaiting_needed = True
            self._needed_text = None
            await add_note(self.session, messages, waiting_note(waiting))
            return "retry", visible, False
        remaining = [a for a in self.session.asks.waiting if a.kind != "plan"]
        if not remaining:
            self._asks_noted = None
            self._asks_noted_at = 0
            self._awaiting_needed = False
            self._needed_text = None
            self._held_in_turn = False
            self._asks_before = []
            self._question = None
            if self.reply_before and not visible.strip():
                await self._withdraw(response_id, "nothing_new")
                await self._drop_question(messages)
                return None, self.reply_before, True
            return None, visible, False
        if self.reply_before and (
            not visible.strip()
            or says_nothing_new(visible, self.reply_before, _notes(messages[:-1]))
        ):
            await self._withdraw(response_id, "nothing_new")
            await self._drop_question(messages)
        elif visible.strip():
            self.reply_before = visible
        self._asks_noted = [a.id for a in remaining]
        self._awaiting_needed = False
        self._needed_text = None
        self._question = None
        self._note_quiet_round()
        return "end", self.reply_before or visible, False

    async def at_turn_end(
        self, messages: list[ChatMessage], response_id: str | None = None
    ) -> TodoEnd:
        """The model ended the turn: send it back, ask, start a review, or end.

        *response_id* is the reply's, to withdraw one that only answers the app.
        """
        self.take_ends()
        self.work.set_gone_aside()
        self.session.quiet_round_open = False
        last = messages[-1] if messages else None
        reply = content_as_text(last.content) if last and last.role == "assistant" else ""
        held_end, reply, withdrawn = await self._at_held_end(messages, response_id, reply)
        if held_end is not None:
            return held_end
        if withdrawn:
            response_id = None
        if not self.active() or self.mode == "remind":
            return "end"
        if self._over_at == self.tool_calls:
            self._note_quiet_round()
            return "end"  # a done-check sent the turn back, and nothing was done since
        asked = self.line_asked
        alone = None if withdrawn else self._only_for_app(messages, reply)
        if self.older_asked and not_asked_for(reply):
            await self._not_wanted(messages, response_id)
            reply, asked = self.reply_before, self.line_read
        elif asked and _app_asked(messages) and needs_user_again(reply, self.reply_before):
            # The comparison and the ending tell the person what it says now, and the model
            # keeps both.
            await self._withdraw(response_id, "nothing_new")
        elif alone is not None:
            await self._withdraw(response_id, alone)
            if alone == "nothing_new":
                self._add_line(reply)
                reply, asked, alone = self.reply_before, self.line_read, None
                await self._drop_question(messages)
        elif reply.strip():
            self.reply_before, self.line_read = reply, asked
        said = await self._read(reply) if self.compares and asked else None
        before = {name: copy(getattr(self, name)) for name in _ASKED}
        self._question = _Question(reply, said, alone, before)
        end = await self._decide(messages, self._question)
        if end != "retry":
            self._question = None
        return end

    async def _read(self, reply: str) -> GoalSaid | None:
        """What *reply* says of the goal. It may say in which file the work is, so the app
        looks: one that is not there, or is empty, makes "met" a thing to ask about. With more
        on the line that is asked about anyway, and half a name may have been read."""
        said, root = read_goal(reply), self._root()
        files = (
            saved_files(reply) if said == GoalSaid("met") and session_has_list(self.session) else []
        )
        if not files or root is None:
            return said
        gone = await asyncio.to_thread(not_there, files, root)
        return met_without(reply, gone) if gone else said

    async def _decide(self, messages: list[ChatMessage], ended: _Question) -> TodoEnd:
        if self._quiet and self._waiting_for_person():
            self._note_quiet_round()
            return "end"
        if self.mode == "end_check":
            end = await self._end_check(messages)
        elif self.compares or (self.touched and self.session.task_list):
            end = await self._follow(messages, ended.reply, ended.said)
        else:
            end = "end"
        if end == "end":
            self._note_quiet_round()
        if end == "end" and self.compares:
            self._over_at = self.tool_calls
            if ended.alone is not None:
                await self._drop_question(messages)
        return end

    async def no_answer(
        self, messages: list[ChatMessage], response_id: str | None = None, *, why: str = ""
    ) -> TodoEnd | None:
        """The reply is empty or broke off, or none will come. Where the turn ends when it was to
        answer a question of the app's; None when it was not.

        The question leaves the conversation, and the end is found without it: what the
        reply before it leads to when the app asks nothing. Only a review of the finished list
        that nobody answered leaves the job "Done, not checked", with *why* there is no
        answer. *response_id* is that of a reply that broke off: the person has seen the
        start of it.
        """
        steps = self.session.goal_steps
        if steps is not None and await steps.no_answer(messages):
            await self._withdraw(response_id, "nothing_new")
            return await self.at_turn_end(messages, steps.ended_by)
        asked, self._question = self._question, None
        # The work was done before the app asked for the answer (:meth:`ask_for_answer`).
        done = self.answer_asked and self._over_at == self.tool_calls
        if not (self.active() or self._asks_noted is not None) or (asked is None and not done):
            return None
        await self._withdraw(response_id, "nothing_new")
        if messages and messages[-1].check:
            messages.pop()
            await self.session.conversation_changed()
        if asked is None:
            return "end"
        for name, value in asked.before.items():
            setattr(self, name, value)
        self._sync_run_rounds()
        self.no_answer_why = why.rstrip(".")
        self._quiet = True
        try:
            end = await self._decide(messages, asked)
            unmade = self.never_made and self.goal_answer is None and self._so_far().works
            if end == "end" and unmade:
                await self._name_never_made()
            elif (
                end == "end"
                and self.compares
                and self.goal_answer is None
                and not session_has_list(self.session)
            ):
                await self._unreviewed(asked.reply)
        finally:
            self._quiet = False
        return end

    def _only_for_app(self, messages: Sequence[ChatMessage], reply: str) -> str | None:
        """Why *reply* is withdrawn when it says nothing to the person, else None: it is only
        a line the app asked for, or repeats the reply before it or the app's own words.

        A reply of this turn stands before it then.
        """
        if not (self.compares and self.reply_before and _app_asked(messages)):
            return None
        if self.older_asked and not_asked_for(reply):
            return None  # it ends more than its own question
        if only_met(reply):
            return "goal_met"
        if self.promise_asked and nothing_to_do(reply):
            return "nothing_to_do"
        same = says_nothing_new(reply, self.reply_before, _notes(messages[:-1]))
        return "nothing_new" if same else None

    def says_again(self, messages: Sequence[ChatMessage], reply: str) -> bool:
        """Whether *reply*, the answer to *messages*, only repeats the one that stands before it
        or the app's own words, so that it will be withdrawn (TD-5607)."""
        return bool(self.compares and self.reply_before) and says_nothing_new(
            reply, self.reply_before, _notes(messages)
        )

    def _add_line(self, repeat: str) -> None:
        """*repeat* was withdrawn, so the reply before it stands. The goal line of this one
        is read, if the app had asked for it: it asked, and got its answer."""
        line = goal_line(repeat) if self.line_asked else ""
        if line and read_goal(repeat) != read_goal(self.reply_before):
            self.reply_before = f"{without_goal_line(self.reply_before)}\n\n{line}"
        self.line_read = self.line_read or bool(line)

    async def _withdraw(self, response_id: str | None, reason: str) -> None:
        """Take back a reply that only answers the app: the person does not see it."""
        if response_id is None:
            return
        await self.session.event_log.add(
            AssistantRetract(
                session_id=self.session.id, response_id=response_id, reason=reason, seq=1
            )
        )

    async def _drop_question(self, messages: list[ChatMessage]) -> None:
        """Take the app's question and the answer to it out of the conversation too.

        Only when nothing came between them: the reply before is the turn's last then,
        for the model as for the person. With calls between them both stay.
        """
        if len(messages) > 2 and messages[-2].check and messages[-3].role == "assistant":
            del messages[-2:]
            await self.session.conversation_changed()

    async def _end_check(self, messages: list[ChatMessage]) -> TodoEnd:
        """``end_check``: the work on the list is checked once."""
        if not (self.touched and self.session.task_list):
            return "end"
        if self._rounds_before >= 1 and not self.end_checked:
            return "end"
        if self.end_checked:
            await self._end_round()
        if self.end_checked:
            return "end"
        if self._quiet:
            return await self._unreviewed("")
        self.end_checked = self.at_limit = True  # there is no other round
        self.review_round = self._rounds_used + 1
        self._sync_run_rounds()
        self._ended_before = self.work.ended
        await self._note(messages, self._review_text(self.texts.end_check))
        await self._event("review_started", result=await self._first_version())
        return "retry"

    async def _follow(
        self, messages: list[ChatMessage], reply: str, said: GoalSaid | None
    ) -> TodoEnd:
        """Do what the table in turn_end.py says, until that ends the turn or sends it on."""
        self.at_limit = self._rounds_used >= self.review_rounds > 0
        if said is not None and (said.state == "needs_user" or self.older_told):
            said = self._of_this_job(said)
        met = said is not None and clean_met(said, reply)
        if met and not self._quiet:
            await self._close_app_steps()
        if met:
            # A note left them to the agent, and it says that nothing is missing.
            self._named -= self._offered
        answer = Reply(
            state=said.state if said is not None else None,
            met=met,
            promises=(
                self.compares
                and session_has_list(self.session)
                and says_next(reply, worked=self._has_work(reply))
            ),
            nothing_now=self.promise_asked and nothing_to_do(reply),
        )
        small = await self._is_small()
        while True:
            left = self._left()
            move = next_move(left, answer, self._so_far(small=small))
            if move == "needs_user" and said is not None:
                await self._put_needs(said)
            elif move == "leave_app":
                self._let_go |= {step.content for step in left.app}
            elif move == "leave_answered":
                self._older |= {step.content for step in left.answered}
            else:
                break
        end = await self._do(move, left, messages, reply, said)
        if small and move == "judge" and end == "end":
            # Big work that was written as one step would show here.
            fields = {
                "session_id": self.session.id,
                "files": self.points.files,
                "replies_with_changes": self.change_replies,
            }
            log.info("a job of one step ends without a review", extra={"extra_fields": fields})
        return end

    def _has_work(self, reply: str) -> bool:
        """Whether "The chart is next." at the end of *reply* can mean work: the turn made a
        call, or a step from before is open. As the answer to a question the reply must also
        have a word of that step."""
        if self.tool_calls > 0:
            return True
        steps = self.older_open()
        asked = bool(steps) and LastEnding(self.session).is_asked()
        return any(not asked or shares_word(reply, step.content) for step in steps)

    def _of_this_job(self, said: GoalSaid) -> GoalSaid:
        """What the reply says that this job lacks, or needs the user for: not the steps from
        before the message, that do not count in it. With nothing else, the goal is met. When
        the agent was told so and says again that one of them is missing, the message may well
        ask for it: the choice is put to it once more (``_not_met``)."""
        others = [step for step in self.older_open() if step.content not in self._named]
        if said.state == "needs_user":
            # That something is still missing is news when the message seems to bring it.
            last = LastEnding(self.session)
            others = [step for step in others if not last.may_bring(step)]
        needs = needs_in(said.what)
        old = {need: step for need in needs for step in others if self._as_it_was(need, step)}
        new = [need for need in needs if need not in old]
        whole = [step for step in others if self._as_it_was(said.what, step)]
        if said.state == "needs_user":
            self._still_needed |= {step.content for step in (*old.values(), *whole)}
        if new and not whole:
            # Beside a new need of the same step the old one is said again: both are told.
            about = [step_of(_fits(need.strip()), others) for need in new]
            new = [need for need in needs if need not in old or old[need] in about]
            return said if len(new) == len(needs) else replace(said, what="; ".join(new), gone="")
        left = self._left()
        if left.own or left.app or left.waits or left.answered:
            return said
        if said.state == "not_met" and self._older_to_do() and self._once("older_twice"):
            self.older_told = False
            return said
        return GoalSaid("met")

    def _older_to_do(self) -> bool:
        """Whether a step from before the message is open that does not only wait."""
        return any(step.status in OPEN_STATUSES for step in self.older_open())

    def _as_it_was(self, need: str, step: TaskListItem) -> bool:
        """Whether *need* is only *step* as the message found it: the same thing, and no
        reason that is new, in the reply or on the list. In doubt it is news: that costs a
        question, or tells the person what they know, and the other way hides a need."""
        need, why = _fits(need.strip()), said_of(step) if step.status == "blocked" else ""
        if not same_need(need, step.content):
            return False
        return not adds_words(f"{need} {why}", step.content, self._reasons.get(step.content))

    def _so_far(self, *, small: bool = False) -> Turn:
        """What the turn did and was asked, as the table reads it."""
        steps = self.session.goal_steps
        with_list = session_has_list(self.session)
        # What came back waits for the answer when the reply asks the person something.
        asks = not self.changed and steps is not None and steps.asks_the_person
        came_back = self.came_back and not asks
        went_on = self.goes_on and not (
            self.session.autonomy and not self.session.task_list and not self._had_work_before
        )
        return Turn(
            listed=with_list and self.touched and bool(self.session.task_list),
            list_of_app=with_list and self.compared and not (self.listed or self.goes_on),
            calls=self.tool_calls,
            since=self.calls_since_end,
            acted=self.changed or self.came_back,
            works=self.changed or came_back or went_on or self.owns_plan,
            began=(
                self.work_began and (came_back or not self.came_back)
                if with_list
                else bool(self.reply_before or self.tool_calls)
            ),
            sent_back=self.sent_back,
            asked_about=frozenset(self._asked_about),
            promise_asked=self.promise_asked,
            compared=self.compared,
            older_new=self._older_new(),
            quiet=self._quiet,
            small=small,
        )

    async def _do(
        self,
        move: Move,
        left: Left,
        messages: list[ChatMessage],
        reply: str,
        said: GoalSaid | None,
    ) -> TodoEnd:
        """One move of the table that ends the turn or sends it on."""
        what = said.what if said is not None else ""
        match move:
            case "send_back":
                await self.send_back(messages)
            case "promise":
                await self.ask_for_work(messages)
            case "stuck":
                return await self._stuck(messages)
            case "not_met":
                return await self._not_met(messages, what)
            case "name_app":
                await self._ask_about(messages, left.app, left_out_question)
            case "name_answered":
                await self._ask_about(messages, left.answered, answered_question)
            case "review":
                return await self._review(messages, reply, said)
            case "compare":
                self.compared = True
                self.calls_since_end = 0
                older, named = self._offer()
                note = question(
                    self.open_plan,
                    older,
                    named=named,
                    unclear=self.unclear,
                    short=self._name_short(),
                    checks=self._not_run(),
                    rules=bool(self.session.rules),
                    sent_on=self.session.report_sent_on,
                    replied=bool(self.reply_before),
                )
                await self._note(messages, note)
                await self._event("compared")
            case "judge":
                if said is not None and said.state == "not_met":
                    if not session_has_list(self.session):
                        await self._record("not_closer", what)
                        return "end"
                    return await self._not_met(messages, what)
                if not await self._settle(messages, reply, said):
                    if self.review_round:
                        await self._end_round()
                    return "end"
            case "ask_older":
                self.older_asked = True
                self.session.asked_about = mark = self._older_mark()
                self._older_note = self._older_question()
                await self._note(messages, self._older_note)
                await self._event("older_asked", steps=self.older_open(), about=mark)
            case _:
                return "end"
        return "retry"

    async def _stuck(self, messages: list[ChatMessage]) -> TodoEnd:
        """The model ended twice with steps open and did nothing in between: a stronger
        model's advice sends it on, or the turn ends and says which steps are open. So does
        the job in the last round allowed."""
        if self.at_limit:
            await self._event("review_limit")
            return "end"
        advice = await self._advice(ADVICE_OPEN, ADVICE_OPEN_QUESTION)
        if not advice:
            if self._stopped():
                return "retry"
            self.session.quiet_round_open = True  # it is mailed, as the pause here was
            return "stuck"
        await self.send_back(messages, advice)
        return "retry"

    async def _ask_about(
        self,
        messages: list[ChatMessage],
        steps: Sequence[TaskListItem],
        words: Callable[[Sequence[tuple[int, TaskListItem]]], str],
    ) -> None:
        """Ask by name about those of *steps* that it was not asked about yet."""
        new = {step.content for step in steps} - self._asked_about
        self._asked_about |= new
        for name in new:
            self._opened_at.setdefault(name, self.work_calls)
        self.sent_back = True
        self.calls_since_end = 0
        items = enumerate(self.session.task_list, 1)
        asked = [(n, item) for n, item in items if item.content in new]
        await self._note(messages, words(asked))
        await self._event("sent_back", steps=[item for _, item in asked])

    async def _review(
        self, messages: list[ChatMessage], reply: str, said: GoalSaid | None
    ) -> TodoEnd:
        """No step of the list is left to work: the review rounds, then the goal."""
        if said is not None and said.state == "not_met":
            if not self._blocked():
                return await self._not_met(messages, said.what)
            said = GoalSaid("needs_user", said.what)
        needs_user = said is not None and said.state == "needs_user"
        await self._look_at_round()
        # What was missing and turned out to need the user is no work to check again.
        changed = bool(self.round_edits or (self.round_found and not needs_user))
        if (self.review_round == 0 and not self.at_limit) or (changed and not self.at_limit):
            if not self._quiet:
                return await self._next_round(messages)
            if self.review_round == 0 or not needs_user:
                return await self._unreviewed(reply)
        if (
            self.review_round == 0
            and self.at_limit
            and self.compares
            and not (self.compared or self._quiet)
        ):
            return await self._do("compare", self._left(), messages, reply, said)
        if (
            self.review_round
            and not (changed or self.round_calls or needs_user)
            and self._once("round_nudged")
        ):
            self.goal_said_met = said is not None and not said.what and not_done_part(reply) is None
            note = self.round_shortfall or self.texts.run_checks
            if self.round_shortfall is None and self.review != "basic" and self.work.left:
                left = checks_left_text(self.work.left).removeprefix(NOTE_PREFIX)
                note = f"{note}\n{left.strip()}"
            await self._note(messages, note)
            return "retry"
        if self.compares:
            if said is None and self.goal_said_met and not changed:
                said = GoalSaid("met")
            if await self._settle(messages, reply, said):
                return "retry"
            if self.own_open():
                return "end"  # what the reply left undone is on the list; no more rounds
        elif not changed and await self._helped(messages):
            return "retry"
        if self.review_round == 0:
            if self.at_limit and (self.changed or self.work.edited):
                await self._event("review_limit")
        elif changed and self.at_limit:
            # By the round's own checks: an edit that never landed proves nothing.
            self.round_unchecked = self._round_end() == "review_unchecked"
            await self._event("review_limit")
        else:
            await self._end_round()
        return "end"

    async def _look_at_round(self) -> None:
        """Whether the round changed the work is read from the files (TD-5594): what was put
        in and taken out again starts no other round. Where nobody can look, its calls count."""
        found = await self.points.round_changed() if self.review_round else None
        if found is None:
            return
        if found:
            self.round_edits = self.round_edits or 1
            return
        if self.round_edits and self.work.last is None:
            if self.points.round_passed:
                self.work.holds_again()
            else:
                # Nothing has passed on it, neither before the round nor since the last edit.
                self.round_calls, self.round_shortfall = 0, NONE_SINCE_CHANGE
        self.round_edits = 0

    async def _unreviewed(self, reply: str) -> TodoEnd:
        """The review that comes next gets no answer, so nobody compared the finished work
        with the request: the job is not called checked, and "continue" goes on with it."""
        if self.compares:
            await self._record("unanswered", not_done_part(reply))
        self.goal_answer = "unanswered"
        return "end"

    async def _next_round(
        self, messages: list[ChatMessage], *, note: str = "", advice: str = ""
    ) -> TodoEnd:
        """Start the next review round.

        *note* starts it with what the model itself said is missing instead of the
        punch list, which comes again once that is worked. *advice* is what a stronger
        model said when the agent gave up.
        """
        self.review_round = self._rounds_used + 1
        self._sync_run_rounds()
        self.round_calls = 0
        self.round_shortfall = None
        self._ended_before = self.work.ended
        self._shell_checks.forget()
        self.round_nudged = False
        passed = self.work.passed_as_it_is and not self.work.left
        await self.points.begin_round(passed=passed, whole=not note)
        self.round_edits = 0
        self.round_found = False
        self.goal_asks = 0
        self.not_done_told = False
        self.goal_said_met = False
        self._short_named = {}
        self.short_told = False
        self.sent_back = False
        self.calls_since_end = 0
        if self.review_round == self.review_rounds and not advice:
            # The last round of a job that is still not right.
            if note or self._failing() or self._blocked():
                advice = await self._advice()
            if self._stopped():
                return "retry"  # the loop sees the stop before the next request
        text = note
        first_look = not note and not self.looked
        if not text:
            look = self.texts.review_again if self.looked else self.texts.review
            self.looked = True
            text = self._review_text(look.format(round=self.review_round))
            if self.review != "basic":
                changed = await changed_text(self.session, self.points)
                text = f"{text}\n{changed}" if changed else text
        closing = WHEN_DONE if note else ""
        if self.compares and not note:
            plan, blocked = self.open_plan, self._blocked()
            older, named = self._offer()
            closing = review_part(
                plan,
                older,
                named=named,
                blocked=blocked,
                unclear=self.unclear,
                short=self._name_short(),
                checks=self._not_run(),
                dropped=self.dropped(),
                rules=bool(self.session.rules),
                sent_on=self.session.report_sent_on,
            )
            # With an approved plan it is told by itself too: an agent that waited for
            # an approval it had read past the words in a longer note.
            self.go_ahead_told = self.go_ahead_told or (blocked and not plan)
        await self._note(messages, _advised(text, advice, closing))
        first = await self._first_version() if first_look else ()
        await self._event("sent_back" if note else "review_started", result=first)
        return "retry"

    async def _first_version(self) -> list[str]:
        """The files a person can open while the first look checks them (TD-5600): named once
        in a job, whatever message or restart goes on with it."""
        session, root = self.session, self._root()
        events, goal = branch_events(session.event_log.all_events), session.work_goal
        turns = [event.seq for event in events if by_person(event)]
        goes_on = self.goes_on or self.told_on or self._same_list
        if root is None or not turns or told_before(events, goal, goes_on=goes_on):
            return []
        now = self.points.round or await self.points.take()
        changed = await self.points.changed_since(turns[0] if goes_on else turns[-1], now)
        edited, steps = list(self.work.files.edited), list(session.task_list)
        ignored = partial(ignored_by_git, folder=str(root))

        def pick() -> list[str]:
            files = [*changed, *(place_in(file, root) for file in edited)]
            reply = said_in(event for event in events if event.seq > turns[-1])
            return result_files(files, root, goal, steps, ignored=ignored, reply=reply)

        return await asyncio.to_thread(pick)

    async def _helped(self, messages: list[ChatMessage]) -> bool:
        """The agent gives up while a check still fails and rounds are left: whether a
        stronger model's advice starts the next round, or the user pressed Stop.

        Only a check that the app saw fail counts (:meth:`_failing`), not what the reply
        says. A blocked step often waits for something that only the user has. A turn that
        changed nothing and has no list only answered: that a check fails may be its answer.
        """
        if self.at_limit or not self._failing() or not (self.touched or self.work.edited):
            return False
        advice = await self._advice()
        if advice:
            await self._next_round(messages, advice=advice)
        return bool(advice) or self._stopped()

    def _failing(self) -> list[LeftCheck]:
        """The failing checks that a stronger model is asked about: not one that only an
        earlier job left and that did not run since, unless the message goes on with that job."""
        goes_on = self.goes_on or self.told_on
        return [check for check in self.work.failing if goes_on or not check.carried]

    def _stopped(self) -> bool:
        return self.session.cancel_requested or self.session.stop_turn_requested

    async def _advice(self, note: str = ADVICE, ask: str = ADVICE_QUESTION) -> str:
        """What a stronger model says of a job that is stuck, as *note* gives it.

        "" when there is no stronger model to ask, or it gave nothing. One call a turn,
        and none when the agent did not answer the app.
        """
        from .stuck_advice import adviser_for, ask_for_advice
        from .tools.results import HandlerRefusal

        adviser = None if self.advised or self._quiet else adviser_for(self.session)
        if adviser is None:
            return ""
        self.advised = True
        await self._event("advice_asked", model=adviser.model)
        try:
            advice = await ask_for_advice(self.session, adviser, self.work, ask)
        except HandlerRefusal as refusal:
            log.warning("no advice", extra={"extra_fields": {"code": refusal.code}})
            advice = ""
        if self._stopped():
            return ""
        if not advice:
            await self._event("advice_failed", model=adviser.model)
            return ""
        await self._event("advice_given", model=adviser.model, advice=advice)
        failing = self._failing()
        again = ADVICE_CHECK
        if failing:
            left = failing[-1]
            again = ADVICE_RUN.format(command=left.command, unless=unless_twice([left]))
        return note.format(model=adviser.model, advice=advice, check=again)

    def _blocked(self) -> bool:
        """Whether a step of this turn is blocked."""
        return any(
            item.status == "blocked" and item.content not in self._older
            for item in self.session.task_list
        )

    # ── The comparison with the goal ─────────────────────────────────────

    def _older_mark(self) -> str | None:
        """A mark of the work that is open from before the message, or None when none is.
        It is another one as soon as something in that work changed."""
        steps = [(item.content, item.status, item.note) for item in self.older_open()]
        parts = [steps, self.older_plan, self.older_unclear]
        return sha256(json.dumps(parts).encode()).hexdigest()[:16] if any(parts) else None

    def _older_new(self) -> bool:
        """Whether older work is open that the model was not asked about, or that this message
        names: then it may be what the message wants, whatever an earlier one was about."""
        mark = self._older_mark()
        if self.older_asked or mark is None:
            return False
        named = any(step.content in self._named for step in self.older_open())
        return named or mark != self.session.asked_about

    def _older_question(self) -> str:
        return older_question(self.older_open(), self.older_plan, unclear=self.older_unclear)

    @property
    def older_plan(self) -> str:
        """The approved plan another turn left open, and this one has not taken up."""
        session = self.session
        return session.pinned_plan if session.plan_open and not self.owns_plan else ""

    async def _not_wanted(self, messages: list[ChatMessage], response_id: str | None) -> None:
        """The message asks for none of the older work: the answer that says so goes.

        The question goes with it when nothing came between them, so the reply before
        it is the turn's last, for the person and for the model.
        """
        await self._withdraw(response_id, "not_asked_for")
        if self.goes_on:  # it had started on it
            self.goes_on = self.owns_plan = self._same_list = False
            self.touched = False
            self._older = {
                item.content
                for item in self.session.task_list
                if self._from_before.get(item.content) == item.status
            }
        elif len(messages) > 1 and messages[-2].content == self._older_note:
            await self._drop_question(messages)
        self._older_note = ""

    async def _settle(self, messages: list[ChatMessage], reply: str, said: GoalSaid | None) -> bool:
        """What the reply says of the goal, once nothing else keeps the turn going.

        True sends the model a question, or a stronger model's advice; False lets the
        turn end.
        """
        also = not_done_part(reply)
        if said is None:
            return await self._no_line(messages, also)
        if said.state == "needs_user":
            return await self._needs_user(messages, said)
        also = said.what or also
        if also and session_has_list(self.session) and self._once("not_done_told"):
            note = MET_BUT_NOT_FOUND if said.gone else MET_BUT_NOT_DONE
            await self._note(messages, note.format(what=also, gone=said.gone))
            return True
        if self.never_made and not also and self._once("never_made_told"):
            await self._note(messages, MET_BUT_NEVER_MADE.format(what=", ".join(self.never_made)))
            return True
        if await self._helped(messages):
            return True
        if also:
            await self._record("not_sure", not_found(said) if said.gone else also)
            return False
        if self.never_made:
            await self._name_never_made()
            return False
        if short := self._name_short():
            if self._once("short_told"):
                await self._note(messages, MET_BUT_SHORT.format(short=short_steps(short)))
                return True
            await self._record("not_sure", short_reason(short), named=True)
            return False
        if self.session.goal_steps is not None:
            self.session.goal_steps.settle()
        await self._close_app_steps()
        if self.open_plan:
            await close_plan(self.session)
        await self._record("closer", None)
        return False

    def _once(self, told: str) -> bool:
        """Whether to send the note that the mark *told* stands for: once, and not when the
        end is found without a question."""
        if self._quiet or getattr(self, told):
            return False
        setattr(self, told, True)
        return True

    async def _name_never_made(self) -> None:
        missing = f"{NEVER_MADE}: {', '.join(self.never_made)}"
        await self._record("not_sure", missing, named=True)

    async def _close_app_steps(self) -> None:
        """The goal is met, so the app's own steps are done (:func:`met_closes`): nobody else
        ticks them off. The reason of a blocked one goes, the person gave what it waited for.
        A step from before the message is for the agent to tick, and for nobody else: whether
        the message asked for it, or gave what it waits for, no word of the message says."""
        session = self.session

        def closes(item: TaskListItem) -> bool:
            if item.status not in UNFINISHED or item.content in self._let_go | self._older:
                return False
            if item.status == "blocked" and item.content in self._from_before:
                return False
            return met_closes(item, self._opened_at, self.work_calls)

        items = [
            item.model_copy(
                update={"status": "done", "ask": None, "waits_for": None}
                | ({"note": None} if item.status == "blocked" else {})
            )
            if closes(item)
            else item
            for item in session.task_list
        ]
        if items != session.task_list:
            await set_task_list(session, items, session.work_goal)

    def _name_short(self) -> dict[str, str]:
        """The finished steps that fell short by an answer this round's comparison does not
        know, with what each lacks; from here on it does.

        One that is open or blocked again is on the list as such.
        """
        steps, items = self.session.goal_steps, self.session.task_list
        waiting = {item.content for item in items if item.status not in ("done", "dropped")}
        found = {
            name: short
            for name, short in (steps.short if steps is not None else {}).items()
            if name not in waiting and self._short_named.get(name) != short.answer
        }
        self._short_named.update({name: short.answer for name, short in found.items()})
        return {name: short.why for name, short in found.items()}

    async def _no_line(self, messages: list[ChatMessage], also: str | None) -> bool:
        """The reply does not say whether the goal is met; *also* is what it names as not done.

        Its other sentences are not read: what they mean is the model's to say.
        """
        if not session_has_list(self.session):
            await self._record("not_closer" if also else "unanswered", also or None)
            return False
        if self.goal_asks < (MAX_GOAL_ASKS if self.review_round else 1) and not self._quiet:
            self.goal_asks += 1
            again = ask_again(self.open_plan, sent_on=self.session.report_sent_on)
            await self._note(messages, again)
            return True
        if also and self._once("not_done_told"):
            await self._note(messages, NAMED_NOT_DONE.format(what=also))
            return True
        if await self._helped(messages):
            return True
        if not also:
            await self._record("unanswered", None)
            return False
        await self._record("not_closer", also)
        await self._put_on_list(also, "pending")
        return False

    async def _needs_user(self, messages: list[ChatMessage], said: GoalSaid) -> bool:
        """The reply says that the goal waits for the user: that is told to them, once the
        model knows that their request is its go-ahead."""
        if not session_has_list(self.session):
            await self._record("needs_user", said.what, waits=said.waits)
            return False
        if self._once("go_ahead_told"):
            await self._note(messages, ask_user_once(said.what, self._offer()[0]))
            return True
        if await self._helped(messages):
            return True
        await self._put_needs(said, more=not self._blocked())
        await self._record("needs_user", said.what, waits=said.waits)
        return False

    async def _not_met(self, messages: list[ChatMessage], what: str) -> TodoEnd:
        """What is missing goes on the list, and the agent carries on.

        While steps from before the message are open it may mean one of those. Whether the
        message asks for them is the agent's to say, so it is told of them first, and once
        more when it names one of them again.

        A second time in one round starts the next, so ``loop.review_rounds`` bounds
        it: a second time in the last round ends the turn with the item open.
        """
        if self._older_to_do() and self._once("older_told"):
            await self._note(messages, not_met_beside(what, self._offer()[0]))
            self._question = None  # the agent has work to do, or says that it has none
            self.calls_since_end = 0
            return "retry"
        again = self.round_found
        await self._record("not_closer", what)
        n, item = await self._put_on_list(what or STILL_MISSING, "pending")
        if again and self.at_limit:
            await self._event("review_limit")
            return "end"
        note = NOT_MET.format(n=n, item=item) if n else NOT_MET_NO_ROOM.format(item=item)
        if again:
            await self._next_round(messages, note=note)
        else:
            await self._note(messages, f"{note}{WHEN_DONE}")
            await self._event("sent_back")
        self._question = None  # the agent has work to do
        self.round_found = True
        self.sent_back = True
        self.calls_since_end = 0
        return "retry"

    async def _put_needs(self, said: GoalSaid, *, more: bool = True) -> None:
        """Put what the goal waits for the user for on the list, as blocked, or what comes
        without them, for which they write again.

        A step that waits for it already, or that is open from before the message, gets no
        second one, but the reason that is new. It takes one need of the reply: another one
        about it goes on the list by itself. *more*: what no step waits for does too.
        """
        what, unsaid = said.what or AN_ANSWER, NEEDS_USER_NOTE
        items = self.session.task_list
        if said.waits:
            # A command that wakes the chat needs nobody to write (TD-5602).
            woken = self.session.shell_jobs.waited_for(f"{waiting_words(None, items)} {what}")
            what, unsaid = said.what or COMES_BY_ITSELF, "" if woken else WRITE_WHEN_READY
        waits = [i for i in items if i.status == "blocked" or i.content in self._older]
        whole = any(same_step(_fits(what), step.content) for step in waits)
        needs = [what] if whole else needs_in(what)
        new: list[str] = []
        taken: dict[str, str] = {}  # the steps that have a need of the reply, and its reason
        for need in needs:
            step = step_of(_fits(need.strip()), items)
            if step is None or step not in waits:
                new += [need] if more else []
                continue
            if step.content in taken:
                told = not adds_words(need, step.content, taken[step.content])
                new += [] if told else [need]
                continue
            why, had = reason_in(need, step.content), self._reasons.get(step.content, "")
            # What the agent wrote on the step in this turn stays.
            if said_of(step) != had or not adds_words(why, step.content, had):
                why = ""
            taken[step.content] = why or said_of(step)
            why = why or step.note or unsaid
            if more or why != step.note or step.content in self._older:
                await self._put_on_list(step.content, "blocked", why)
        if new:
            what = what if len(new) == len(needs) else "; ".join(new)
            await self._put_on_list(what, "blocked", unsaid)

    async def _put_on_list(
        self, what: str, status: Literal["pending", "blocked"], note: str | None = None
    ) -> tuple[int, str]:
        """Add *what* to the list as the app's own item: its number, 0 when the list is full,
        and its text.

        It takes the place of the item the app added in this turn while that one is
        still open. A step the list has already is opened again, unless the model
        blocked it; it stays marked as one the app opened. One that is blocked takes *note*
        when it waits again.
        """
        session = self.session
        content = _fits(what)
        if content != what:
            note = f"{note}: {what}" if note else what
        note = keep_start(note, ITEM_MAX_CHARS["note"], "") if note else None
        items, goal = list(session.task_list), session.work_goal
        if self.old_job:
            # The first item of another job: the finished steps are not its, nor is the
            # goal, unless the app wrote it for this one.
            items = [item for item in items if item.status in UNFINISHED]
            goal = goal if self.own_goal else None
        if status == "pending":
            # An older step about the same thing stands for it, whatever its words (TD-5580).
            older = [i for i in items if i.status in OPEN_STATUSES and i.content in self._older]
            step = step_of(content, older)
            if step is not None and step.content != content:
                content, note = step.content, reason_in(content, step.content) or None
        same = next((item for item in items if item.content == content), None)
        items = [
            item
            for item in items
            if item is same
            or not item.by_app
            or item.status not in OPEN_STATUSES
            or item.content in self._older
        ]
        if same is not None:
            if same.status != "blocked" or status == "blocked":
                kept = same.kept_open if same.status == "blocked" else not same.by_app
                update = {"status": status, "note": note or same.note, "kept_open": kept}
                if update["note"] != same.note:  # what was asked for before is said anew
                    update |= {"ask": None, "waits_for": None}
                items[items.index(same)] = same.model_copy(update=update)
            self._older.discard(content)
            self.opened([content])
        else:
            new = TaskListItem(content=content, status=status, note=note, by_app=True)
            items = [*with_room(items, 1), new]
        self.touched = True
        if len(items) > LIST_MAX_ITEMS:
            return 0, content
        await set_task_list(session, items, goal)
        return next(n for n, item in enumerate(items, 1) if item.content == content), content

    async def _record(
        self, answer: GoalAnswer, reason: str | None, *, named: bool = False, waits: bool = False
    ) -> None:
        """Log the comparison's *answer*. *named*: the ending names each part of *reason*.
        *waits*: *reason* comes without the user."""
        self.goal_answer, self.goal_reason, self.reason_named = answer, reason or None, named
        # A note named what the job this turn goes on with left; it says nothing of others'.
        mine = self.unclear is not None
        before = self.unclear if self.goal_left is None else self.goal_left
        self.goal_left = left_after(answer, reason, before)
        left = self.goal_left if mine else both_left(self._left_before, self.goal_left)
        self.session.left_unclear = left
        await self.session.event_log.add(
            GoalCheck(
                session_id=self.session.id,
                scope="goal",
                answer=answer,
                reason=reason or None,
                left=left,
                waits=waits,
                seq=1,
            )
        )

    def _review_text(self, text: str) -> str:
        """*text*, with the checks and notes that the pinned list leaves out, and the files
        that no check has passed on since they changed."""
        changed = self.work.changed_since_pass
        files = CHANGED_SINCE_PASS.format(files=changed) if changed else ""
        return "\n".join(p for p in (text, whole_list(self.session.task_list), files) if p)

    async def _end_round(self) -> None:
        found = self._round_end()
        self.round_unchecked = found == "review_unchecked"
        await self._event(found)

    def _note_quiet_round(self) -> None:
        """Keep for the alert that a round changed nothing and is not clean (TD-5521)."""
        quiet = self.review_round > 0 and self.round_edits == 0
        self.session.quiet_round_open = quiet and self._round_end() != "review_clean"

    def _round_end(self) -> TodoLoopKind:
        """What the round that ends the turn found (TD-5520).

        It is clean only when its last check passed and none is left that
        failed: a round that ran no check to its end, or whose failed check
        never passed again, never reads as nothing to fix.
        """
        if self.work.failing:
            return "review_failed"
        if self.work.unsettled:
            return "review_unchecked"
        if self.work.ended == self._ended_before:
            # ``basic`` counts any call as the round's check.
            basic = self.review == "basic" and self.round_calls > 0
            return "review_clean" if basic else "review_unchecked"
        return "review_clean" if self.work.last == "passed" else "review_unchecked"

    async def send_back(self, messages: list[ChatMessage], advice: str = "") -> None:
        """Point the model at the next open item, with *advice* if any; the turn goes on."""
        self.sent_back = True
        self.calls_since_end = 0
        older = self._older | self._let_go
        steps = self.session.goal_steps
        begun = steps.begun() if steps is not None else {}
        await self._note(messages, sent_back_text(self.session.task_list, older, advice, begun))
        await self._event("sent_back")
        self._question = None  # the agent has work to do

    async def _note(self, messages: list[ChatMessage], text: str) -> None:
        self.line_asked = self.line_asked or asks_for_goal(text)
        await add_note(self.session, messages, text)

    async def ask_for_answer(self, messages: list[ChatMessage]) -> bool:
        """The job is done, and the person has read nothing of it: whether the agent is asked
        for the answer now. It is asked once, and for nothing else (TD-5612)."""
        if not self.active() or not self._once("answer_asked"):
            return False
        # The end is found: what comes next is the answer, unless the work goes on.
        self._over_at = self.tool_calls
        await self._note(messages, ANSWER_ASK)
        return True

    async def ask_for_work(self, messages: list[ChatMessage], *, unrun: str = "") -> None:
        """Ask about words without work: they only say what comes next, or the *unrun*
        commands came back for want of a goal. It is one question, and a turn gets it once."""
        self.promise_asked = True
        running = [job.job_id for job in self.session.shell_jobs.list() if job.status == "running"]
        await self._note(messages, promise_question(unrun, running))
        await self.asked_for_work()

    async def asked_for_work(self) -> None:
        """The agent was asked about words that it had for work."""
        await self._event("promise_asked")

    async def _event(
        self,
        kind: TodoLoopKind,
        *,
        steps: Sequence[TaskListItem] | None = None,
        about: str | None = None,
        model: str | None = None,
        advice: str | None = None,
        result: Sequence[str] = (),
    ) -> None:
        """Log what the loop did, with the *steps* it is about: this turn's open ones, when
        no others are given."""
        session = self.session
        items = session.task_list
        steps = self.own_open() if steps is None else steps
        found = next_open(steps) or next(enumerate(steps), None)
        ended = kind in REVIEW_ENDS
        # The check a round could not call passed, when one failed.
        failed = self.work.failing or self.work.unsettled
        names_it = failed and kind in ("review_failed", "review_unchecked")
        shown_round = self._rounds_used if kind == "review_limit" else self.review_round
        await session.event_log.add(
            TodoLoop(
                session_id=session.id,
                kind=kind,
                round=shown_round,
                round_limit=1 if self.mode == "end_check" else self.review_rounds,
                open_items=len(steps),
                next_item=found[1].content if found is not None else None,
                blocked_items=[i.content for i in items if i.status == "blocked"] if ended else [],
                check=failed[-1].command if names_it else None,
                about=about,
                asks_goal=self.line_asked,
                model=model,
                advice=advice,
                result=list(result),
                seq=1,
            )
        )
        log.info(
            "todo loop",
            extra={
                "extra_fields": {
                    "session_id": session.id,
                    "kind": kind,
                    "round": self.review_round,
                    "items": len(items),
                    "open": len(steps),
                    "tool_calls": self.tool_calls,
                }
            },
        )
