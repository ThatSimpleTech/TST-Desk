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
looks at it (:func:`is_check`) counts as a review round's check, and a
command that exits non-zero does not (TD-5498). ``basic``
keeps the wording and counting from before, so the two can be compared.

A note that follows a step's tool results is added to the last result
rather than sent as its own message: a steer or the next step can then
follow the results directly, and no chat template sees two user messages
in a row.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from .autonomy.dod import shell_exit_code
from .config import DEFAULT_REVIEW_ROUNDS, LoopEnforcement, LoopReview
from .logging import get_logger
from .protocol import TaskListItem, TodoLoop, TodoLoopKind
from .provider import ChatMessage, ToolDefinition
from .scratch import SCRATCH_PARTS
from .shell_read_only import READ_ONLY_ENTRIES
from .shell_read_only import match as read_only_match
from .task_list import next_open, open_items, pinned_text
from .todo_notes import CHECK_GUIDE as CHECK_GUIDE
from .todo_notes import (
    CHECK_NOT_RUN,
    CHECK_STILL_RUNS,
    PAUSE_REASON,
    PUNCH_CHECKS_FAILED,
    PUNCH_CHECKS_UNENDED,
    REMIND_NO_LIST,
    REMIND_STALE,
    REVIEW_TEXTS,
)
from .todo_notes import NOTE_PREFIX as NOTE_PREFIX

if TYPE_CHECKING:
    from .session import Session
    from .tools.results import ToolResult

log = get_logger(__name__)

TodoEnd = Literal["end", "retry", "pause"]

#: The tool call that asks for a list when no change has come first.
LIST_ASK_AFTER_CALLS = 3

#: Tool calls without a ``task_list`` call after which ``remind`` calls the
#: list stale.
REMIND_STALE_CALLS = 10

#: Tools whose call changes the work. ``shell`` is a change unless the
#: fixed read-only list (TD-5103) covers the whole command line.
CHANGING_TOOLS = frozenset({"fs_write", "fs_edit", "delegate", "workflow"})

#: The fixed read-only list as the matcher takes it.
_READ_ONLY = frozenset(READ_ONLY_ENTRIES)


def is_change(name: str, arguments: Mapping[str, Any], root: Path | None) -> bool:
    """True when the call changes the work: a write, an edit, a delegate, or a shell
    command the read-only list does not cover."""
    if name in CHANGING_TOOLS:
        return True
    if name != "shell":
        return False
    command = arguments.get("command")
    if not isinstance(command, str) or not command.strip():
        return True
    return not read_only_match(command, _READ_ONLY, root)


def changes_the_work(name: str, arguments: Mapping[str, Any], root: Path | None) -> bool:
    """True for a call whose change a review round must check again: a file write or
    edit outside the chat's scratch folder, a delegate or a workflow.

    A check script the model writes to its scratch folder is how it checks,
    not a change to the work. The shell is left out: a test run is a check.
    """
    if name not in CHANGING_TOOLS:
        return False
    path = arguments.get("path")
    if name not in ("fs_write", "fs_edit") or root is None or not isinstance(path, str):
        return True
    target = os.path.normpath(os.path.join(root, path))
    scratch = os.path.normpath(os.path.join(root, *SCRATCH_PARTS))
    try:
        return os.path.commonpath([target, scratch]) != scratch
    except ValueError:  # another drive
        return True


def is_check(name: str, arguments: Mapping[str, Any], root: Path | None) -> bool:
    """True when the call runs the work or looks at it (TD-5481, TD-5482): a shell
    command the read-only list does not cover (tests, a build, a script), or a
    browser or desktop tool.

    File reads, searches, edits, the todo list, web tools, MCP tools,
    delegate and consult are not checks: they show what was written, not
    what it does.
    """
    if name.startswith(("browser_", "desktop_")):
        return True
    return name == "shell" and is_change(name, arguments, root)


#: The job a shell result says it started, or moved the command to (TD-5137).
_JOB_STARTED = re.compile(r"\bbackground job (job-\d+)\b")


class ShellChecks:
    """How shell checks ended, also those that run as background jobs (TD-5498).

    The dispatcher calls a command that exits with 1 a success: it ran. What it
    says of the work is in its exit code, which a job only has later.
    """

    def __init__(self, session: Session) -> None:
        self._session = session
        self._jobs: set[str] = set()

    def forget(self) -> None:
        """Checks started so far no longer count: the work has changed since."""
        self._jobs.clear()

    def exit_code(self, result: ToolResult) -> int | None:
        """The check's exit code, or None with its background job kept to read later."""
        job = self.started(result)
        if job is not None:
            self._jobs.add(job)
        return shell_exit_code(result.output)

    @staticmethod
    def started(result: ToolResult) -> str | None:
        """The background job the command became, or None."""
        if shell_exit_code(result.output) is not None:
            return None
        started = _JOB_STARTED.search(result.output)
        return started.group(1) if started is not None else None

    def reads(self, name: str, arguments: Mapping[str, Any]) -> bool:
        """Whether the call reads the output of a check that went to the background."""
        return name == "shell_job_output" and arguments.get("job_id") in self._jobs

    def job_exit_code(self, arguments: Mapping[str, Any]) -> int | None:
        """The exit code of the job :meth:`reads` found, or None while it runs."""
        job = self._session.shell_jobs.get(str(arguments["job_id"]))
        return job.exit_code if job is not None else None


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
    if not items:
        return _tail(messages, pending) if pending else messages
    review_round = loop.review_round if isinstance(loop, TurnTodoLoop) else 0
    text = pinned_text(items, review_round, session.work_goal)
    return _tail(messages, f"{text}\n{pending}" if pending else text)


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
        self.round_nudged = False
        # Calls this round that changed the work (:func:`changes_the_work`):
        # once the list is finished again, another round checks what they did.
        self.round_edits = 0
        # ``remind``: work began (a change or the third call), and calls
        # since the list last changed.
        self.work_began = False
        self.calls_since_list = 0
        # ``end_check``: the one check was asked for.
        self.end_checked = False

    def active(self) -> bool:
        """False for ``off``, plan mode, unattended runs and delegate children."""
        if self.mode == "off":
            return False
        session = self.session
        if session.autonomy or session.delegate_depth >= 1:
            return False
        router = session.router
        return not (router is not None and router.plan_mode)

    async def after_batch(
        self,
        messages: list[ChatMessage],
        calls: Sequence[tuple[str, Mapping[str, Any]]],
        results: Sequence[ToolResult],
    ) -> None:
        """Count a batch the dispatcher ran; ask for a list when work began without one."""
        if not self.active() or not calls:
            return
        root = Path(self.session.workspace_path) if self.session.workspace_path else None
        self.tool_calls += len(calls)
        self.calls_since_end += len(calls)
        if self.review_round:
            self._count_checks(calls, results, root)
            self.round_edits += sum(
                1 for name, arguments in calls if changes_the_work(name, arguments, root)
            )
        self.calls_since_list += len(calls)
        if any(name == "task_list" for name, _ in calls):
            self.touched = True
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
        for (name, arguments), result in zip(calls, results, strict=True):
            polled = checks.reads(name, arguments)
            if not polled and not is_check(name, arguments, root):
                continue
            state = CHECK_STILL_RUNS
            if polled:
                code = checks.job_exit_code(arguments)
            elif result.status != "success":
                code, state = None, CHECK_NOT_RUN
            else:
                code = checks.exit_code(result) if name == "shell" else 0
                if not checks.started(result):
                    state = CHECK_NOT_RUN  # it timed out
            if code is not None and code < 0:
                code, state = None, CHECK_NOT_RUN  # killed, by its time limit say
            if code == 0:
                self.round_calls += 1
            elif code is not None:
                self.round_calls = 0
                self.round_shortfall = PUNCH_CHECKS_FAILED.format(code=code)
            elif self.round_calls == 0:
                self.round_shortfall = PUNCH_CHECKS_UNENDED.format(state=state)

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
        """The model ended the turn: send it back, start a review, pause, or end."""
        items = self.session.task_list
        if not self.active() or self.mode == "remind" or not self.touched or not items:
            return "end"
        if self.mode == "end_check":
            if self.end_checked:
                await self._event("review_clean")
                return "end"
            self.end_checked = True
            self.review_round = 1
            await self._note(messages, self.texts.end_check)
            await self._event("review_started")
            return "retry"
        if open_items(items):
            if self.sent_back and self.calls_since_end == 0:
                return "pause"
            await self.send_back(messages)
            return "retry"
        if self.review_round and self.round_edits and self.review_round >= self.review_rounds > 0:
            await self._event("review_limit")
            return "end"
        if self.review_round == 0 or self.round_edits:
            self.review_round += 1
            self.round_calls = 0
            self.round_shortfall = None
            self._shell_checks.forget()
            self.round_nudged = False
            self.round_edits = 0
            self.sent_back = False
            self.calls_since_end = 0
            await self._note(messages, self.texts.review.format(round=self.review_round))
            await self._event("review_started")
            return "retry"
        if self.round_calls == 0 and not self.round_nudged:
            self.round_nudged = True
            await self._note(messages, self.round_shortfall or self.texts.run_checks)
            return "retry"
        await self._event("review_clean")
        return "end"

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
        await session.event_log.add(
            TodoLoop(
                session_id=session.id,
                kind=kind,
                round=self.review_round,
                open_items=len(open_items(items)),
                next_item=found[1].content if found is not None else None,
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
