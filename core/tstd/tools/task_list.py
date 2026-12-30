"""The ``task_list`` tool: the model keeps a task list for the user (TD-5122).

The first call sends the whole list. After that a call sends only what changed, each
item by its number on the list, and the rest stays as it is (``change_list``, TD-5589).
A call without a number is a whole list, for an agent that sends it each time: a step it
leaves out before it is finished stays on the list (``merge_left_out``). Beside it stand
the rules: what the user said once and holds for the whole chat, in their own words
(``kept_rules``, TD-5597). A call that sends only those leaves the list as it is. The list
lives on the session, not in the workspace: the classifier's
``task-list`` rule puts the call in Class A, so no approval card appears
in any mode.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from .registry import Tool, ToolRegistry
from .results import HandlerRefusal

if TYPE_CHECKING:
    from ..protocol import TaskListItem
    from ..task_list import MergedList

TASK_LIST_MAX_ITEMS = 50
GOAL_PART_MAX_CHARS = 600

#: ``off``: the description as it was before TD-5459, so that mode is today's app.
_PLAIN = (
    "Keep a task list for work with three or more steps. The user sees it as your plan. "
    "Call it when you start, then each time a step starts or finishes. Send the whole list "
    "every time; it replaces the last one. Keep one item in_progress at a time and mark it "
    "done as soon as it is finished. Send an empty list to clear it. The list stays in view "
    "when older turns are summarized."
)

_GOAL_AND_LIST = (
    "Your goal and your todo list; TST Desk shows both at the end of every request. The user sees "
    "them in a panel, so your replies tell neither of steps nor of the goal. Use it for "
    "work with three or more steps, before you start. "
)

_FIRST_CALL = (
    "First call: goal, and tasks with every item the user's message names, then your own steps. "
)

#: ``loop.review: punch_list`` (TD-5482): each concrete thing the request
#: names is its own item.
_PUNCH_FIRST_CALL = (
    "First call: goal, and tasks with every concrete thing the user names as its own item (each "
    'deliverable, detail and placement, such as "the sign hangs above the door"), then your own '
    "steps. What one check proves is one step. "
)

_THEN = (
    "Without a goal, changes come back unrun. After that send only the items that changed or are "
    "new, in the same reply as the next step's calls, not alone; the rest stay as they are. Keep "
    "one item in_progress. Close each one: done, blocked (cannot be done from here; a go-ahead "
    "you already have is no reason) or dropped (no longer wanted, or another item covers it), "
    "the last two with the reason in note. A blocked one also has ask (what the user must decide, "
    "give or do) or waits_for (what else it waits for): one plain sentence to the user, shown "
    "under your reply. For something you started, or a time you know, use wait_for instead. "
)

_CHECKS = (
    "check is the real check that shows the item works: tests or a build for code, using it for "
    "an app, screenshots for anything visual, a run on real data for R&D, a re-read for writing, "
    "a look at what arrived for anything sent, paid or deployed. "
)

_PUNCH_CHECKS = (
    "check is the real check that shows the item works: tests or a build for code, using it for "
    "an app, screenshots and close-ups of each named part for anything visual, measured gaps and "
    "contacts for 3D, a run on real data for R&D, a re-read for writing, a look at what arrived "
    "for anything sent, paid or deployed. "
)

#: TD-5597. A chat needs no list for it: "and never touch the css folder" can come with a
#: job of one step.
_RULES_TOO = (
    "What the user says holds from now on goes in rules, also when the work needs no list. "
)

#: The tool's description for each ``loop.enforcement`` (TD-5459): none
#: promises what its mode does not do. This is ``loop.review: basic``.
TASK_LIST_DESCRIPTIONS: dict[str, str] = {
    "off": _PLAIN,
    "remind": _PLAIN
    + " TST Desk reminds you when a task with several steps has no list, or the list goes "
    "stale.",
    "enforce": _GOAL_AND_LIST
    + _FIRST_CALL
    + _THEN
    + _RULES_TOO
    + _CHECKS
    + "The turn cannot end with items open. When all are closed, review rounds check the work "
    "again until one finds nothing.",
    "end_check": _GOAL_AND_LIST
    + _FIRST_CALL
    + _THEN
    + _RULES_TOO
    + _CHECKS
    + "When you first end the turn, you are asked once to check the work against the request.",
}

#: ``loop.review: punch_list`` for the modes that ask for a list (TD-5482);
#: ``off`` and ``remind`` read the same under either review.
PUNCH_LIST_DESCRIPTIONS: dict[str, str] = {
    "enforce": _GOAL_AND_LIST
    + _PUNCH_FIRST_CALL
    + _THEN
    + _RULES_TOO
    + _PUNCH_CHECKS
    + "No turn ends with items open. Once all are closed, reviews follow until one finds "
    "nothing; a lone item whose check passed has none.",
    "end_check": _GOAL_AND_LIST
    + _PUNCH_FIRST_CALL
    + _THEN
    + _RULES_TOO
    + _PUNCH_CHECKS
    + "When you first end the turn, you are asked once to check each item against the request.",
}


def task_list_description(mode: str, review: str) -> str:
    """The tool's description for ``loop.enforcement`` *mode* and ``loop.review`` *review*."""
    if review == "punch_list" and mode in PUNCH_LIST_DESCRIPTIONS:
        return PUNCH_LIST_DESCRIPTIONS[mode]
    return TASK_LIST_DESCRIPTIONS[mode]


#: The same words in every mode (TD-5597): a rule holds whatever the to-do loop does.
_RULES = (
    'What the user says holds for the whole chat ("never touch the css folder"), each a '
    "whole sentence of theirs. Send only new ones: the app keeps them. Without tasks the list "
    "stays."
)
_LIFTED = "Rules the user took back; said: their words, copied."
_LIFTED_ITEM: dict[str, Any] = {
    "type": "object",
    "properties": {
        "rule": {"type": "string"},
        "said": {"type": "string"},
    },
    # Without ``said`` the call goes through and says why the rule stays: a refusal of the
    # whole call would lose the list in it.
    "required": ["rule"],
}


def _parameters(*, by_number: bool) -> dict[str, Any]:
    """The tool's arguments. Without *by_number* as they are described to a model whose
    ``loop.enforcement`` has it send the whole list each time."""
    part = {"type": "string", "minLength": 1, "maxLength": GOAL_PART_MAX_CHARS}
    waiting = {
        name: {"type": "string", "description": "Of a blocked item, up to 300 characters."}
        for name in ("ask", "waits_for")
    }
    number = {
        "type": "integer",
        "minimum": 0,
        "description": "The item's number on the list; 0 for a new item.",
    }
    return {
        "type": "object",
        "properties": {
            "goal": {
                "type": "object",
                "description": "Only when new or changed; the user sees a change."
                if by_number
                else "Your goal. Leave it out to keep the current one.",
                "properties": {
                    "request": {**part, "description": "The user's request, in your words."},
                    "quality": {**part, "description": "What top quality means here."},
                    "check": {**part, "description": "How it will be checked."},
                },
                "required": ["request", "quality", "check"],
                "additionalProperties": False,
            },
            "tasks": {
                "type": "array",
                "maxItems": TASK_LIST_MAX_ITEMS,
                "description": "First call: the whole list, in order. Later: only what changed, "
                "each item with its number n and the fields that change."
                if by_number
                else "The whole list, in order.",
                # A text's length is in its description, not a maxLength: the
                # check of the arguments would refuse the whole call, and the
                # status changes in it (TD-5498). item_from_call cuts it.
                "items": {
                    "type": "object",
                    "properties": {
                        **({"n": number} if by_number else {}),
                        "content": {
                            "type": "string",
                            # Of a change it may be empty: the item keeps its text.
                            **({} if by_number else {"minLength": 1}),
                            "description": "One short step, up to 200 characters.",
                        },
                        "status": {
                            "type": "string",
                            "enum": ["pending", "in_progress", "done", "blocked", "dropped"],
                        },
                        "check": {
                            "type": "string",
                            "description": "Up to 300 characters."
                            if by_number
                            else "The real check for this item, up to 300 characters.",
                        },
                        "note": {
                            "type": "string",
                            "description": "What was done or found, or why; up to 500 characters."
                            if by_number
                            else "What was done or found; for a blocked or dropped "
                            "item, why. Up to 500 characters.",
                        },
                        **(waiting if by_number else {}),
                    },
                    # A change leaves out what stays; ``read_call`` asks a list for both.
                    **({} if by_number else {"required": ["content", "status"]}),
                    "additionalProperties": False,
                },
            },
            "rules": {"type": "array", "items": {"type": "string"}, "description": _RULES},
            "lifted": {"type": "array", "items": _LIFTED_ITEM, "description": _LIFTED},
        },
        # Only rules, or the list: ``task_list`` asks for one of them.
        "additionalProperties": False,
    }


TASK_LIST_TOOL = Tool(
    name="task_list",
    description=task_list_description("enforce", "punch_list"),
    parameters=_parameters(by_number=True),
    side_effect_class="auto",
    parallel_safe=False,
    mutates=False,
)

_WHOLE_LIST_PARAMETERS = _parameters(by_number=False)


def task_list_parameters(mode: str) -> dict[str, Any]:
    """The arguments as the model reads them under ``loop.enforcement`` *mode*: they ask for
    what the description does. The tool takes a number and a whole list in each."""
    return _WHOLE_LIST_PARAMETERS if mode in ("off", "remind") else TASK_LIST_TOOL.parameters


_UNAVAILABLE = "A task list is not available in this session."
_NOTHING_SENT = "Send tasks, or rules or lifted. Nothing was saved."


def register_task_list_tool(registry: ToolRegistry) -> None:
    """Register the builtin ``task_list`` tool. Call from ``create_registry``."""
    registry.register(TASK_LIST_TOOL)


async def task_list(
    *,
    session: object,
    tool_call_id: str = "",
    tasks: list[dict[str, object]] | None = None,
    goal: dict[str, object] | None = None,
    rules: list[str] | None = None,
    lifted: list[dict[str, object]] | None = None,
) -> str:
    """Save *tasks* as the session's task list, or as changes to it, and log the list.

    A step that a whole list leaves out before it is finished stays on it, and the reply
    names it. *goal* replaces the goal (TD-5466); left out, the current one stays,
    unless this list starts a job of its own: the goal of the one before it is not its
    goal. A list that ends up empty clears both. An item's text that is too long is
    saved cut, and the reply says which. The reply has the whole list only where the
    requests do not end with it (TD-5589), or when a number in the call names no item.
    *rules* and *lifted* change the rules (TD-5597); alone, or with an empty list and no
    goal, they leave the list and the goal as they are. In a review a goal only adds to the
    check of the one there is, unless the user wrote something since (TD-5600).
    """
    # Imported here: session -> tools would cycle.
    from ..kept_rules import file_rules, wrote_since_goal
    from ..session import Session
    from ..task_list import (
        GOAL_STAYS,
        UNFINISHED,
        ListRefused,
        change_list,
        cut_text,
        grown_goal,
        log_task_list,
        marked,
        merge_left_out,
        merged_text,
        note_goal_change,
        only_rules,
        pins_list,
        read_call,
        read_changes,
        render_tasks,
        saved_text,
        sends_changes,
        set_task_list,
    )

    if not isinstance(session, Session):
        raise HandlerRefusal("task_list_unavailable", _UNAVAILABLE)
    if only_rules({"tasks": tasks, "goal": goal, "rules": rules, "lifted": lifted}):
        about_rules = file_rules(session, rules or (), lifted or ())
        await log_task_list(session)
        return about_rules
    if tasks is None:
        raise HandlerRefusal("invalid_arguments", _NOTHING_SENT)
    loop, before = session.todo_loop, session.task_list
    keeps = loop.keeps if loop is not None else (lambda item: item.status in UNFINISHED)
    changes = sends_changes(session, tasks, goal)
    merged: MergedList | None = None
    items: Sequence[TaskListItem] = ()
    try:
        if changes:
            sent, sent_goal = read_changes(tasks, goal)
            shown = loop.shown if loop is not None else ()
            other_job = loop is not None and loop.old_job
            merged = change_list(before, sent, shown, other_job=other_job, keeps=keeps)
            if merged is None:  # a new job's list, each item with a number of its own
                changes = False
                new = [{"status": "pending", **{k: v for k, v in t.items() if v}} for t in tasks]
                items, sent_goal = read_call(new, goal)
        else:
            items, sent_goal = read_call(tasks, goal)
    except ListRefused as refused:
        raise HandlerRefusal("task_list_invalid", str(refused)) from None
    if merged is None:
        merged = merge_left_out(before, items, keeps)
    elif merged.unknown and not merged.named and sent_goal is None:
        why = f"{merged_text(merged)} The list is:\n{render_tasks(before)}"
        raise HandlerRefusal("task_list_invalid", why)
    else:
        items = merged.named or ()
    goes_on = loop.sent(items, merged) if loop is not None else True
    older = loop.older if loop is not None else frozenset()
    if loop is not None and any(task.get("n") is not None for task in tasks):
        loop.by_number = True
    items = marked(merged, older)
    previous = session.work_goal
    new_goal, about_goal = sent_goal or (previous if goes_on else None), ""
    stays = (
        loop is not None
        and loop.goal_stays
        and goes_on
        and (session.autonomy or not wrote_since_goal(session))
    )
    if stays and previous:
        if sent_goal:
            new_goal, about_goal = grown_goal(previous, sent_goal)
        elif not items:
            about_goal = GOAL_STAYS
    elif not items:
        new_goal = None
    about_rules = file_rules(session, rules or (), lifted or ())
    await set_task_list(session, items, new_goal)
    await note_goal_change(session, previous, new_goal)
    saved = saved_text(
        items,
        new_goal,
        changed=new_goal is not None and new_goal != previous,
        older=older,
        changes=changes,
        pinned=pins_list(session) and not merged.unknown,
    )
    notes = about_goal, merged_text(merged, older), cut_text(tasks, changes=changes), about_rules
    return "\n".join(text for text in (saved, *notes) if text)
