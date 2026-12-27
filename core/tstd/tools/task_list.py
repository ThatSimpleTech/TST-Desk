"""The ``task_list`` tool: the model keeps a task list for the user (TD-5122).

Each call sends the whole list, so creating, adding, reordering and ticking an
item are all the same call. A step the call leaves out before it is finished
stays on the list (``merge_left_out``). The list
lives on the session, not in the workspace: the classifier's
``task-list`` rule puts the call in Class A, so no approval card appears
in any mode.
"""

from __future__ import annotations

from .registry import Tool, ToolRegistry
from .results import HandlerRefusal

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

_GOAL_FIRST = (
    "Head the list with your goal (request, quality, check): until there is one, a write, an "
    "edit, a shell command that is not a read, or a delegate comes back unrun. Leave goal out "
    "to keep it; a change to it is shown to the user. "
)

_LEFT_OUT = (
    "An unfinished item you leave out stays on the list, so close it: done, dropped if it is no "
    "longer wanted or another item covers it, or blocked if it cannot be done from here. "
    "Waiting for a go-ahead you already have is not a reason. "
)

_PLAN_FIRST = (
    "Keep a todo list for work with three or more steps; TST Desk keeps it at the end of every "
    "request. Write it before you start: first every item the user's message names, then your "
    "own steps. Send the whole list each time; keep one item in_progress and mark it done when "
    "finished. " + _LEFT_OUT
)

_CHECKS = (
    "Give each item a check: the real check that shows it works (tests or a build for code, "
    "using it for an app, screenshots for anything visual, a run on real data for R&D, a "
    "re-read for writing). Note what you did or found; a blocked or dropped item needs its reason. "
)

#: ``loop.review: punch_list`` (TD-5482): each concrete thing the request
#: names is its own item.
_PUNCH_PLAN_FIRST = (
    "Keep a todo list for work with three or more steps; TST Desk keeps it at the end of every "
    "request. Write it before you start: first every concrete thing the user's message names, "
    'each its own item (each deliverable, detail and placement, such as "the sign hangs above '
    'the door"), then your own steps. Send the whole list each time; keep one item in_progress '
    "and mark it done when finished. " + _LEFT_OUT
)

_PUNCH_CHECKS = (
    "Give each item a check: the real check that shows it works (tests or a build for code, "
    "using it for an app, screenshots and close-ups of each named part for anything visual, "
    "measured gaps and contacts for 3D, a run on real data for R&D, a re-read for writing). "
    "Note what you did or found; a blocked or dropped item needs its reason. "
)

_STEP_ANSWER = (
    "After a change, answer on your next reply's first line whether it brought the project "
    "closer to the goal: closer, not closer or not sure, and why. "
)

#: The tool's description for each ``loop.enforcement`` (TD-5459): none
#: promises what its mode does not do. This is ``loop.review: basic``.
TASK_LIST_DESCRIPTIONS: dict[str, str] = {
    "off": _PLAIN,
    "remind": _PLAIN
    + " TST Desk reminds you when a task with several steps has no list, or the list goes "
    "stale.",
    "enforce": _GOAL_FIRST
    + _PLAN_FIRST
    + _CHECKS
    + _STEP_ANSWER
    + "You cannot end the turn with items open; when all are done, review rounds re-run the "
    "checks until one finds nothing.",
    "end_check": _GOAL_FIRST
    + _PLAN_FIRST
    + _CHECKS
    + "When you first end the turn, you are asked once to check the work against the request.",
}

#: ``loop.review: punch_list`` for the modes that ask for a list (TD-5482);
#: ``off`` and ``remind`` read the same under either review.
PUNCH_LIST_DESCRIPTIONS: dict[str, str] = {
    "enforce": _GOAL_FIRST
    + _PUNCH_PLAN_FIRST
    + _PUNCH_CHECKS
    + _STEP_ANSWER
    + "You cannot end the turn with items open; when all are done, review rounds judge the "
    "whole of visual work, then check every item against the request, until one finds nothing.",
    "end_check": _GOAL_FIRST
    + _PUNCH_PLAN_FIRST
    + _PUNCH_CHECKS
    + "When you first end the turn, you are asked once to check each item against the request.",
}


def task_list_description(mode: str, review: str) -> str:
    """The tool's description for ``loop.enforcement`` *mode* and ``loop.review`` *review*."""
    if review == "punch_list" and mode in PUNCH_LIST_DESCRIPTIONS:
        return PUNCH_LIST_DESCRIPTIONS[mode]
    return TASK_LIST_DESCRIPTIONS[mode]


TASK_LIST_DESCRIPTION = task_list_description("enforce", "punch_list")

TASK_LIST_TOOL = Tool(
    name="task_list",
    description=TASK_LIST_DESCRIPTION,
    parameters={
        "type": "object",
        "properties": {
            "goal": {
                "type": "object",
                "description": "Your goal. Leave it out to keep the current one.",
                "properties": {
                    "request": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": GOAL_PART_MAX_CHARS,
                        "description": "The user's request, in your words.",
                    },
                    "quality": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": GOAL_PART_MAX_CHARS,
                        "description": "What top quality means here.",
                    },
                    "check": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": GOAL_PART_MAX_CHARS,
                        "description": "How it will be checked.",
                    },
                },
                "required": ["request", "quality", "check"],
                "additionalProperties": False,
            },
            "tasks": {
                "type": "array",
                "maxItems": TASK_LIST_MAX_ITEMS,
                "description": "The whole list, in order.",
                # A text's length is in its description, not a maxLength: the
                # check of the arguments would refuse the whole call, and the
                # status changes in it (TD-5498). item_from_call cuts it.
                "items": {
                    "type": "object",
                    "properties": {
                        "content": {
                            "type": "string",
                            "minLength": 1,
                            "description": "One short step, up to 200 characters.",
                        },
                        "status": {
                            "type": "string",
                            "enum": ["pending", "in_progress", "done", "blocked", "dropped"],
                        },
                        "check": {
                            "type": "string",
                            "description": "The real check for this item, up to 300 characters.",
                        },
                        "note": {
                            "type": "string",
                            "description": "What was done or found; for a blocked or dropped "
                            "item, why. Up to 500 characters.",
                        },
                    },
                    "required": ["content", "status"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["tasks"],
        "additionalProperties": False,
    },
    side_effect_class="auto",
    parallel_safe=False,
    mutates=False,
)

_UNAVAILABLE = "A task list is not available in this session."


def register_task_list_tool(registry: ToolRegistry) -> None:
    """Register the builtin ``task_list`` tool. Call from ``create_registry``."""
    registry.register(TASK_LIST_TOOL)


async def task_list(
    *,
    session: object,
    tool_call_id: str = "",
    tasks: list[dict[str, object]],
    goal: dict[str, object] | None = None,
) -> str:
    """Save *tasks* as the session's task list and log it.

    A step it leaves out before it is finished stays on the list, and the reply
    names it. *goal* replaces the goal (TD-5466); left out, the current one stays,
    unless this list starts a job of its own: the goal of the one before it is not its
    goal. A list that ends up empty clears both. An item's text that is too long is
    saved cut, and the reply says which.
    """
    # Imported here: session -> tools would cycle.
    from ..session import Session
    from ..task_list import (
        UNFINISHED,
        ListRefused,
        cut_text,
        marked,
        merge_left_out,
        merged_text,
        note_goal_change,
        read_call,
        saved_text,
        set_task_list,
    )

    if not isinstance(session, Session):
        raise HandlerRefusal("task_list_unavailable", _UNAVAILABLE)
    try:
        items, sent_goal = read_call(tasks, goal)
    except ListRefused as refused:
        raise HandlerRefusal("task_list_invalid", str(refused)) from None
    loop = session.todo_loop
    keeps = loop.keeps if loop is not None else (lambda item: item.status in UNFINISHED)
    merged = merge_left_out(session.task_list, items, keeps)
    goes_on = loop.sent(items, merged) if loop is not None else True
    older = loop.older if loop is not None else frozenset()
    items = marked(merged, older)
    previous = session.work_goal
    new_goal = sent_goal or (previous if goes_on else None)
    if not items:
        new_goal = None
    await set_task_list(session, items, new_goal)
    await note_goal_change(session, previous, new_goal)
    changed = new_goal is not None and new_goal != previous
    saved = saved_text(items, new_goal, changed=changed, older=older)
    return "\n".join(text for text in (saved, merged_text(merged, older), cut_text(tasks)) if text)
