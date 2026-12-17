"""The ``task_list`` tool: the model keeps a task list for the user (TD-5122).

Each call sends the whole list and replaces the last one, so creating,
adding, reordering and ticking an item are all the same call. The list
lives on the session, not in the workspace: the classifier's
``task-list`` rule puts the call in Class A, so no approval card appears
in any mode.
"""

from __future__ import annotations

from pydantic import ValidationError

from .registry import Tool, ToolRegistry
from .results import HandlerRefusal

TASK_LIST_MAX_ITEMS = 50
TASK_CONTENT_MAX_CHARS = 200
TASK_CHECK_MAX_CHARS = 300
TASK_NOTE_MAX_CHARS = 500

#: ``off``: the description as it was before TD-5459, so that mode is today's app.
_PLAIN = (
    "Keep a task list for work with three or more steps. The user sees it as your plan. "
    "Call it when you start, then each time a step starts or finishes. Send the whole list "
    "every time; it replaces the last one. Keep one item in_progress at a time and mark it "
    "done as soon as it is finished. Send an empty list to clear it. The list stays in view "
    "when older turns are summarized."
)

_PLAN_FIRST = (
    "Keep a todo list for work with three or more steps; TST Desk keeps it at the end of every "
    "request. Write it before you start: first every item the user's message names, then your "
    "own steps. Send the whole list each time; keep one item in_progress and mark it done when "
    "finished. "
)

_CHECKS = (
    "Give each item a check: the real check that shows it works (tests or a build for code, "
    "using it for an app, screenshots for anything visual, a run on real data for R&D, a "
    "re-read for writing). Note what you did or found; a blocked item needs its reason. "
)

#: The tool's description for each ``loop.enforcement`` (TD-5459): none
#: promises what its mode does not do.
TASK_LIST_DESCRIPTIONS: dict[str, str] = {
    "off": _PLAIN,
    "remind": _PLAIN
    + " TST Desk reminds you when a task with several steps has no list, or the list goes "
    "stale.",
    "enforce": _PLAN_FIRST
    + _CHECKS
    + "You cannot end the turn with items open; when all are done, review rounds re-run the "
    "checks until one finds nothing.",
    "end_check": _PLAN_FIRST
    + _CHECKS
    + "When you first end the turn, you are asked once to check the work against the request.",
}

TASK_LIST_DESCRIPTION = TASK_LIST_DESCRIPTIONS["enforce"]

TASK_LIST_TOOL = Tool(
    name="task_list",
    description=TASK_LIST_DESCRIPTION,
    parameters={
        "type": "object",
        "properties": {
            "tasks": {
                "type": "array",
                "maxItems": TASK_LIST_MAX_ITEMS,
                "description": "The whole list, in order.",
                "items": {
                    "type": "object",
                    "properties": {
                        "content": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": TASK_CONTENT_MAX_CHARS,
                            "description": "One short step.",
                        },
                        "status": {
                            "type": "string",
                            "enum": ["pending", "in_progress", "done", "blocked"],
                        },
                        "check": {
                            "type": "string",
                            "maxLength": TASK_CHECK_MAX_CHARS,
                            "description": "The real check for this item.",
                        },
                        "note": {
                            "type": "string",
                            "maxLength": TASK_NOTE_MAX_CHARS,
                            "description": "What was done or found; for a blocked item, why.",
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
    *, session: object, tool_call_id: str = "", tasks: list[dict[str, object]]
) -> str:
    """Replace the session's task list with *tasks* and log it."""
    # Imported here: session -> tools would cycle.
    from ..session import Session
    from ..task_list import item_from_call, saved_text, set_task_list

    if not isinstance(session, Session):
        raise HandlerRefusal("task_list_unavailable", _UNAVAILABLE)
    try:
        items = [item_from_call(task) for task in tasks]
    except (ValidationError, KeyError, TypeError):
        raise HandlerRefusal(
            "task_list_invalid", "Every task needs some text. Nothing was saved."
        ) from None
    unexplained = [
        n for n, item in enumerate(items, start=1) if item.status == "blocked" and not item.note
    ]
    if unexplained:
        numbers = ", ".join(str(n) for n in unexplained)
        raise HandlerRefusal(
            "task_list_invalid",
            f"A blocked item needs the reason in note (item {numbers}). Nothing was saved.",
        )
    await set_task_list(session, items)
    return saved_text(items)
