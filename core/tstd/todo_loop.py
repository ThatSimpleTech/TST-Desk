"""The todo loop: the model's task list drives a long turn (TD-5459).

The ``task_list`` tool (TD-5122) only showed the user a plan. In one
9.5-hour turn the model never wrote one, and the work stayed wherever it
was looking. This module makes the list steer the turn:

- **Ask for it.** On an interactive turn with no list, the first call that
  changes something (a write, an edit, a shell command off the read-only
  list, a delegate) or the third tool call asks the model for its list,
  starting with every item the user's message names. Once per turn.
- **Pin it.** Every request ends with the current list and the next open
  item (:func:`request_messages`). It is added to the request only, after
  any trim, so it never goes stale in the conversation.
- **Send it back.** A turn that ends with items pending or in progress
  goes on, pointed at the next open item. Ending twice in a row with no
  tool call in between pauses the turn for the user instead.
- **Review rounds.** Once every item is done or blocked, a review round
  asks the model to run each item's check on the work as it is now,
  compare it with the request, and add an item for each problem. A round
  that changed the work (a file write or edit outside the scratch folder,
  a delegate or a workflow) is followed by another once the list is
  finished again. A round that changed nothing ends the turn, whatever it
  did to the list or its scratch folder: a model may add an item for the
  review itself, and write a new check script, every round. After
  ``loop.review_rounds`` rounds (5 by default; 0 means no count) the turn
  ends even when the last round changed the work: some models keep making
  small edits round after round. The user's Stop, or the pause above, ends
  it sooner.

The loop acts only on a list the model wrote or changed this turn, so a
later question in the same chat is not sent back to an old plan. Plan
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
a check, and the review re-reads the request, then checks each item by
the kind of work (close-ups and a measured scene for visual and 3D work,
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

from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from .config import DEFAULT_REVIEW_ROUNDS, LoopEnforcement, LoopReview
from .job_checks import JobChecks
from .last_ending import LastEnding
from .logging import get_logger
from .protocol import TaskListItem, TodoLoop, TodoLoopKind
from .provider import ChatMessage, ToolDefinition
from .task_list import next_open, open_items, pinned_text
from .todo_notes import (
    CHANGED_SINCE_PASS,
    CHECK_NOT_RUN,
    CHECK_SAYS_NOTHING,
    CHECK_STILL_RUNS,
    PAUSE_REASON,
    PUNCH_CHECKS_UNENDED,
    REMIND_NO_LIST,
    REMIND_STALE,
    REVIEW_TEXTS,
    checks_left_text,
    left_before_text,
)
from .todo_notes import CHECK_GUIDE as CHECK_GUIDE
from .todo_notes import NOTE_PREFIX as NOTE_PREFIX
from .work_checks import ShellChecks, changes_the_work, is_change, is_check, took_effect

if TYPE_CHECKING:
    from .check_commands import CheckLine
    from .session import Session
    from .tools.results import ToolResult

log = get_logger(__name__)

TodoEnd = Literal["end", "retry", "pause"]

#: The events that end a review.
REVIEW_ENDS = frozenset({"review_clean", "review_failed", "review_unchecked", "review_limit"})

#: The tool call that asks for a list when no change has come first.
LIST_ASK_AFTER_CALLS = 3

#: Tool calls without a ``task_list`` call after which ``remind`` calls the
#: list stale.
REMIND_STALE_CALLS = 10


def sent_back_text(items: Sequence[TaskListItem]) -> str:
    """The note that sends the model back to the next open item."""
    opened = open_items(items)
    numbers = ", ".join(str(n) for n, _ in opened)
    count = len(opened)
    text = (
        f"{NOTE_PREFIX} You ended the turn with {count} todo item{'s' if count != 1 else ''} "
        f"still open ({numbers})."
    )
    found = next_open(items)
    if found is not None:
        n, item = found
        text += f" Next: {n}. {item.content}"
        if item.check:
            text += f" (check: {item.check})"
        text += "."
    return (
        text + " Carry on with it. If an item cannot be done, mark it blocked with the reason "
        "in note."
    )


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


def request_messages(session: Session, messages: list[ChatMessage]) -> list[ChatMessage]:
    """*messages* as the next request sends them: the list pinned at the end.

    Built per request and never stored, so a trim, a fold or the next
    step cannot leave an old copy behind. ``remind`` sends a one-line
    reminder instead, and only when it is due; ``off`` sends nothing.
    """
    if session.delegate_depth >= 1:
        return messages
    loop = session.todo_loop
    mode = loop.mode if isinstance(loop, TurnTodoLoop) else "enforce"
    if mode == "off":
        return messages
    if mode == "remind":
        reminder = loop.reminder() if isinstance(loop, TurnTodoLoop) else None
        return _tail(messages, reminder) if reminder else messages
    items = session.task_list
    steps = session.goal_steps
    pending = steps.pending_line() if steps is not None else None
    review_round = loop.review_round if isinstance(loop, TurnTodoLoop) else 0
    pinned = pinned_text(items, review_round, session.work_goal) if items else None
    left = loop.left_before() if isinstance(loop, TurnTodoLoop) else None
    text = "\n".join(part for part in (pinned, left, pending) if part)
    return _tail(messages, text) if text else messages


async def add_note(session: Session, messages: list[ChatMessage], text: str) -> None:
    """Tell the model *text*, after its last tool result or as a user message.

    After a step the note joins the last tool result, so the results stay
    together and a steer can follow them; after a reply it is a user
    message that never shows as a chat bubble. A second note after a reply
    joins the first: some chat templates refuse two user messages in a row.
    """
    if messages and (messages[-1].role == "tool" or messages[-1].check):
        last = messages[-1]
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
    from .tools.task_list import task_list_description

    if definitions is None:
        return None
    description = task_list_description(mode, review)
    return [
        replace(d, function=replace(d.function, description=description))
        if d.function is not None
        and d.function.name == "task_list"
        and d.function.description != description
        else d
        for d in definitions
    ]


class TurnTodoLoop:
    """One interactive turn's todo loop: what it asked, sent back and reviewed."""

    def __init__(
        self,
        session: Session,
        mode: LoopEnforcement = "enforce",
        review: LoopReview = "punch_list",
        review_rounds: int = DEFAULT_REVIEW_ROUNDS,
    ) -> None:
        self.session = session
        self.mode: LoopEnforcement = mode
        self.review: LoopReview = review
        # The most review rounds a turn gets; 0 means no count.
        self.review_rounds = review_rounds
        self.texts = REVIEW_TEXTS[review]
        self.tool_calls = 0
        self.list_asked = False
        # The model wrote or changed its list this turn (TD-5459): only then
        # does the loop act on it.
        self.touched = False
        self.sent_back = False
        self.calls_since_end = 0
        self.review_round = 0
        # Calls this round that count as checks: any call for ``basic``, only
        # :func:`is_check` calls that passed for ``punch_list``. One that fails
        # after them starts the count over.
        self.round_calls = 0
        # What to say when no check counted; None when none was tried.
        self.round_shortfall: str | None = None
        self._shell_checks = ShellChecks(session)
        # The whole turn's edits and checks: how a round, and the job, end.
        self.work = JobChecks(session)
        # How many checks had ended when the round began.
        self._ended_before = 0
        self.round_nudged = False
        # Calls this round that changed the work (:func:`changes_the_work`):
        # once the list is finished again, another round checks what they did.
        self.round_edits = 0
        # The round in which each command line first ran, 0 before the first.
        self._first_run: dict[str, int] = {}
        # ``remind``: work began (a change or the third call), and calls
        # since the list last changed.
        self.work_began = False
        self.calls_since_list = 0
        # ``end_check``: the one check was asked for.
        self.end_checked = False
        # The round that ended the turn had no clear result: the job is not
        # called checked under a line that says so.
        self.round_unchecked = False
        # The last ending named steps of the list, blocked or open: until a new
        # goal is written, every ending names those that are left (TD-5521).
        self.steps_named = False
        # The turn ended in the last round ``review_rounds`` allows: nobody
        # looks again, so what is left needs the person (TD-5521).
        self.at_limit = False
        # What the last turn's round left is not this turn's.
        session.quiet_round_open = False

    def active(self) -> bool:
        """False for ``off``, plan mode, unattended runs and delegate children."""
        if self.mode == "off":
            return False
        session = self.session
        if session.autonomy or session.delegate_depth >= 1:
            return False
        router = session.router
        return not (router is not None and router.plan_mode)

    def carry_over(self) -> None:
        """Start from what the last ending named: it stays until it is settled (TD-5521)."""
        last = LastEnding(self.session)
        last.carry_into(self.work)
        self.steps_named = last.named_steps and not last.over()

    def left_before(self) -> str | None:
        """What the model reads of the last ending's checks, for as long as they stand."""
        carried = [check for check in self.work.left if check.carried]
        return left_before_text(carried, self.work.from_before)

    def goal_written(self) -> None:
        """A goal was written: the steps the last ending named may be another job's."""
        if self.steps_named and LastEnding(self.session).over():
            self.steps_named = False

    async def after_batch(
        self,
        messages: list[ChatMessage],
        calls: Sequence[tuple[str, Mapping[str, Any]]],
        results: Sequence[ToolResult],
    ) -> None:
        """Count a batch the dispatcher ran; ask for a list when work began without one."""
        root = Path(self.session.workspace_path) if self.session.workspace_path else None
        self.work.track(
            [(name, args, result) for (name, args), result in zip(calls, results, strict=True)],
            root,
        )
        listed = any(name == "task_list" for name, _ in calls)
        if listed:
            self.work.works_on(self.session.task_list)
        self.touched = self.touched or listed
        if not self.active() or not calls:
            return
        self.tool_calls += len(calls)
        self.calls_since_end += len(calls)
        if self.review_round:
            self._count_checks(calls, results, root)
            self.round_edits += sum(self._is_new_work(name, args, root) for name, args in calls)
        for (name, arguments), result in zip(calls, results, strict=True):
            if name == "shell" and took_effect(result):
                self._first_run.setdefault(str(arguments.get("command")), self.review_round)
        self.calls_since_list += len(calls)
        if listed:
            self.calls_since_list = 0
        changed = any(is_change(name, arguments, root) for name, arguments in calls)
        if changed or self.tool_calls >= LIST_ASK_AFTER_CALLS:
            self.work_began = True
        if self.mode == "remind" or self.session.task_list or self.list_asked:
            return
        if not self.work_began:
            return
        self.list_asked = True
        await self._note(messages, self.texts.list_ask)
        await self._event("list_asked")

    def _is_new_work(self, name: str, arguments: Mapping[str, Any], root: Path | None) -> bool:
        """Whether the call changed the work in a way that no round has looked at: a
        command line that ran in an earlier round only does the same again."""
        first = self._first_run.get(str(arguments.get("command"))) if name == "shell" else None
        again = first is not None and first < self.review_round
        return not again and changes_the_work(name, arguments, root)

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
        counted = False
        for (name, arguments), result in zip(calls, results, strict=True):
            polled = checks.reads(name, arguments)
            line = self.work.line_of(name, arguments)
            counts = line is not None if name == "shell" else is_check(name, arguments, root)
            if not polled and not counts:
                continue
            counted = True
            state = CHECK_STILL_RUNS
            if polled:
                code = checks.job_exit_code(arguments, result)
            elif result.status != "success":
                code, state = None, CHECK_NOT_RUN
            else:
                code = checks.exit_code(result) if name == "shell" else 0
                if not checks.started(result):
                    state = CHECK_NOT_RUN  # it timed out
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

    def _told(self, line: CheckLine, code: int) -> tuple[int | None, str]:
        """The exit code as the checks of *line* have it: 0 when they passed, None
        with the reason when it does not say."""
        found = line.read(code)
        if found.failed:
            return code, ""
        if found.passed or (found.hidden and self.work.stands(line)):
            return 0, ""
        return None, CHECK_NOT_RUN if found.why else CHECK_SAYS_NOTHING

    def reminder(self) -> str | None:
        """``remind``: the line the next request carries, if one is due."""
        if not self.active() or not self.work_began:
            return None
        if not self.session.task_list:
            return REMIND_NO_LIST
        if self.calls_since_list >= REMIND_STALE_CALLS:
            return REMIND_STALE
        return None

    async def at_turn_end(self, messages: list[ChatMessage]) -> TodoEnd:
        """The model ended the turn: send it back, start a review, pause, or end.

        Two stops in a row with items open pause the turn, except in the last
        round allowed: there the job ends, and says that it needs the person.
        """
        self.work.set_gone_aside()
        items = self.session.task_list
        self.session.quiet_round_open = False
        if not self.active() or self.mode == "remind" or not self.touched:
            return "end"
        if self.mode != "end_check":
            self.at_limit = self.review_round >= self.review_rounds > 0
        if not items and not (self.at_limit and self.round_edits):
            self._note_quiet_round()
            return "end"
        if self.mode == "end_check":
            if self.end_checked:
                await self._end_round()
                return "end"
            self.end_checked = True
            self.review_round = 1
            self._ended_before = self.work.ended
            await self._note(messages, self._review_text(self.texts.end_check))
            await self._event("review_started")
            return "retry"
        if open_items(items):
            if self.sent_back and self.calls_since_end == 0:
                if not self.at_limit:
                    return "pause"
                await self._event("review_limit")
                return "end"
            await self.send_back(messages)
            return "retry"
        if self.at_limit and self.round_edits:
            # By the round's own checks: an edit that never landed proves nothing.
            self.round_unchecked = self._round_end() == "review_unchecked"
            await self._event("review_limit")
            return "end"
        if self.review_round == 0 or self.round_edits:
            self.review_round += 1
            self.round_calls = 0
            self.round_shortfall = None
            self._ended_before = self.work.ended
            self._shell_checks.forget()
            self.round_nudged = False
            self.round_edits = 0
            self.sent_back = False
            self.calls_since_end = 0
            text = self.texts.review.format(round=self.review_round)
            await self._note(messages, self._review_text(text))
            await self._event("review_started")
            return "retry"
        if self.round_calls == 0 and not self.round_nudged:
            self.round_nudged = True
            note = self.round_shortfall or self.texts.run_checks
            if self.round_shortfall is None and self.review != "basic" and self.work.left:
                left = checks_left_text(self.work.left).removeprefix(NOTE_PREFIX)
                note = f"{note}\n{left.strip()}"
            await self._note(messages, note)
            return "retry"
        await self._end_round()
        return "end"

    def _review_text(self, text: str) -> str:
        """*text*, with the files that no check has passed on since they changed."""
        changed = self.work.changed_since_pass
        return f"{text}\n{CHANGED_SINCE_PASS.format(files=changed)}" if changed else text

    async def _end_round(self) -> None:
        found = self._round_end()
        self.round_unchecked = found == "review_unchecked"
        self._note_quiet_round()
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

    def pause_reason(self) -> str:
        count = len(open_items(self.session.task_list))
        return PAUSE_REASON.format(open=count, s="s" if count != 1 else "")

    async def send_back(self, messages: list[ChatMessage]) -> None:
        """Point the model at the next open item; the turn goes on."""
        self.sent_back = True
        self.calls_since_end = 0
        await self._note(messages, sent_back_text(self.session.task_list))
        await self._event("sent_back")

    async def on_pause(self) -> None:
        await self._event("paused")

    async def _note(self, messages: list[ChatMessage], text: str) -> None:
        await add_note(self.session, messages, text)

    async def _event(self, kind: TodoLoopKind) -> None:
        session = self.session
        items = session.task_list
        found = next_open(items)
        ended = kind in REVIEW_ENDS
        # The check a round could not call passed, when one failed.
        failed = self.work.failing or self.work.unsettled
        names_it = failed and kind in ("review_failed", "review_unchecked")
        await session.event_log.add(
            TodoLoop(
                session_id=session.id,
                kind=kind,
                round=self.review_round,
                round_limit=1 if self.mode == "end_check" else self.review_rounds,
                open_items=len(open_items(items)),
                next_item=found[1].content if found is not None else None,
                blocked_items=[i.content for i in items if i.status == "blocked"] if ended else [],
                check=failed[-1].command if names_it else None,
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
                    "open": len(open_items(items)),
                    "tool_calls": self.tool_calls,
                }
            },
        )
