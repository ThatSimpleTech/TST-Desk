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
  that adds items is followed by another once they are done. A round
  that adds nothing ends the turn. No count ends the loop: the user's Stop
  does, or the pause above.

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

from .config import LoopEnforcement
from .logging import get_logger
from .protocol import TaskListItem, TodoLoop, TodoLoopKind
from .provider import ChatMessage, ToolDefinition
from .shell_read_only import READ_ONLY_ENTRIES
from .shell_read_only import match as read_only_match
from .task_list import next_open, open_items, pinned_text

if TYPE_CHECKING:
    from .session import Session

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

#: Every note this module adds starts so, so the model can tell it from the user.
NOTE_PREFIX = "[TST Desk]"

#: How to check each kind of work, sent once rather than on every request.
CHECK_GUIDE = (
    "Give each item the real check that shows it works. Code, library or service: the tests, "
    "build, type-check or lint that cover it, with a failing test first where it fits. App "
    "(desktop, mobile, CLI or server): launch it, use the changed flow, read its output and "
    "logs. Website, UI, visual or 3D: render it, take screenshots at the sizes that matter, "
    "and look at each item. R&D, experiment or data: run it on the real data and compare the "
    "result with the question and any baseline, recording the numbers. Docs or writing: "
    "re-read it against the request, point by point."
)

LIST_ASK = (
    f"{NOTE_PREFIX} This turn is doing real work and has no todo list yet. Before the next "
    "step, write it with task_list: first every deliverable or requirement the user's message "
    "names, so nothing named is dropped, then your own steps. " + CHECK_GUIDE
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

RUN_CHECKS = (
    f"{NOTE_PREFIX} This review round ran no checks. Run each item's check now on the work as it "
    "is, rather than recalling earlier results. Then add an item for any problem, or give your "
    "final reply."
)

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

PAUSE_REASON = (
    "The model stopped twice with {open} todo item{s} still open and did nothing in between. "
    "Resume to send it back to the next item, or Stop to end the turn."
)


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
    message that never shows as a chat bubble.
    """
    if messages and messages[-1].role == "tool":
        last = messages[-1]
        messages[-1] = replace(last, content=_with_text(last.content, text))
    else:
        messages.append(ChatMessage(role="user", content=text, steer=True, check=True))
    await session.conversation_changed()


def worded_for(
    definitions: list[ToolDefinition] | None, mode: LoopEnforcement
) -> list[ToolDefinition] | None:
    """*definitions* with ``task_list`` described for *mode*."""
    from .tools.task_list import TASK_LIST_DESCRIPTIONS

    if definitions is None:
        return None
    description = TASK_LIST_DESCRIPTIONS[mode]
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

    def __init__(self, session: Session, mode: LoopEnforcement = "enforce") -> None:
        self.session = session
        self.mode: LoopEnforcement = mode
        self.tool_calls = 0
        self.list_asked = False
        # The model wrote or changed its list this turn (TD-5459): only then
        # does the loop act on it.
        self.touched = False
        self.sent_back = False
        self.calls_since_end = 0
        self.review_round = 0
        self.round_items: tuple[str, ...] = ()
        self.round_calls = 0
        self.round_nudged = False
        # An item opened during the round, new or reopened: once the list
        # is finished again, another round follows.
        self.round_dirty = False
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
        self, messages: list[ChatMessage], calls: Sequence[tuple[str, Mapping[str, Any]]]
    ) -> None:
        """Count a batch the dispatcher ran; ask for a list when work began without one."""
        if not self.active() or not calls:
            return
        self.tool_calls += len(calls)
        self.calls_since_end += len(calls)
        if self.review_round:
            self.round_calls += len(calls)
        self.calls_since_list += len(calls)
        if any(name == "task_list" for name, _ in calls):
            self.touched = True
            self.calls_since_list = 0
            if self.review_round and open_items(self.session.task_list):
                self.round_dirty = True
        root = Path(self.session.workspace_path) if self.session.workspace_path else None
        changed = any(is_change(name, arguments, root) for name, arguments in calls)
        if changed or self.tool_calls >= LIST_ASK_AFTER_CALLS:
            self.work_began = True
        if self.mode == "remind" or self.session.task_list or self.list_asked:
            return
        if not self.work_began:
            return
        self.list_asked = True
        await self._note(messages, LIST_ASK)
        await self._event("list_asked")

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
            await self._note(messages, END_CHECK)
            await self._event("review_started")
            return "retry"
        if open_items(items):
            if self.review_round:
                self.round_dirty = True
            if self.sent_back and self.calls_since_end == 0:
                return "pause"
            await self.send_back(messages)
            return "retry"
        current = tuple(item.content for item in items)
        if self.review_round == 0 or self.round_dirty or current != self.round_items:
            self.review_round += 1
            self.round_items = current
            self.round_calls = 0
            self.round_nudged = False
            self.round_dirty = False
            self.sent_back = False
            self.calls_since_end = 0
            await self._note(messages, REVIEW.format(round=self.review_round))
            await self._event("review_started")
            return "retry"
        if self.round_calls == 0 and not self.round_nudged:
            self.round_nudged = True
            await self._note(messages, RUN_CHECKS)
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
