"""What the model is told about read-only plan mode (TD-5123).

Plan mode lives on the router (TD-4603) and is judged by the classifier's
``plan-mode`` rule. This module only holds the words: the note at the
end of every request while planning (``todo_loop.request_messages``), and the
refusal a call gets when plan mode stops it.
Kept free of session and daemon imports so the dispatcher
can use it.
"""

from __future__ import annotations

import re
from dataclasses import replace

from .autonomy.classifier import DecisionRequest
from .provider import ChatMessage

#: ``ToolResult.error_code`` of a call plan mode refused.
PLAN_MODE_REFUSED = "plan_mode"

PLAN_NOTE = (
    "[Plan mode is on. You are planning, not changing anything: writes, edits, "
    "shell commands outside the read-only list (ls, cat, grep, git status/log/diff "
    "and the like), delegate with kind worker, and tools not marked read-only are "
    "refused. Read, search and research what you need (delegate with kind research "
    "is fine), then call exit_plan_mode with your plan. The user approves, edits or "
    "rejects it; once approved, plan mode ends and you carry the plan out.]"
)

_NEXT = (
    "Read and research what you need, then call exit_plan_mode with your plan; once "
    "the user approves it, plan mode ends and you can make changes."
)


# The note as earlier versions stored it with the person's message.
_STORED_NOTE = re.compile(r"(?:\A|\n\n)\[Plan mode is on\. You are planning[^\]]*\]")


def drop_stored_notes(messages: list[ChatMessage]) -> bool:
    """Take the note out of a chat an earlier version saved; True when one was there.

    That version kept the note with the message, so the model went on reading
    that it must not change anything after the plan was approved.
    """
    changed = False
    for at, message in enumerate(messages):
        content = message.content
        if message.role != "user" or not content:
            continue
        if isinstance(content, str):
            kept: str | list[dict[str, object]] = _STORED_NOTE.sub("", content)
        else:
            kept = [
                part
                for part in content
                if part.get("type") != "text" or not _STORED_NOTE.fullmatch(str(part.get("text")))
            ]
        if kept and kept != content:
            messages[at] = replace(message, content=kept)
            changed = True
    return changed


def _why(request: DecisionRequest) -> str:
    name = request.tool_name
    provenance = request.provenance or ""
    if provenance.startswith("mcp:"):
        server = provenance.removeprefix("mcp:")
        return (
            f"`{name}` is an MCP tool its server's config does not list as read-only "
            f"(mcp.servers.{server}.read_only_tools), so it could change something."
        )
    if provenance:
        return f"`{name}` comes from a plugin, and nothing marks it read-only."
    if name == "shell":
        return "`shell` runs only commands on the read-only list while planning."
    if name == "delegate":
        return "`delegate` with kind worker writes; use kind research while planning."
    if name == "workflow":
        return "A `workflow` task with kind worker writes; use kind research while planning."
    if name == "propose_steering_edit":
        return "A steering edit is a change, even as a proposal."
    return f"`{name}` could change something."


def planning_refusal(request: DecisionRequest) -> str:
    """The tool result for a call plan mode refused: it tells the model it is planning."""
    return "Refused: plan mode is on, so you are planning, not changing anything. " + (
        f"{_why(request)} {_NEXT}"
    )
