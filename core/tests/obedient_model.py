"""A scripted model that does what the app's notes ask, for counting its calls.

A fixed list of replies cannot show what a note costs: the reply that a shorter
way leaves out is still in the list. This one works through a job and answers
each note in the way it asks for.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from tests.test_shell_tools import _python
from tstd.mock import MockProvider, Script
from tstd.provider import ChatCompletionRequest, content_as_text

GOAL = {"request": "What the user asked for", "quality": "It works", "check": "Open it"}

#: What the app asks about a step that was marked done.
STEP_ASKED = "do its own part of the goal"

#: One tool call: its name and its arguments.
Call = tuple[str, dict[str, Any]]


def write(path: str = "page.html", content: str = "x") -> Call:
    return "fs_write", {"path": path, "content": content}


def shell(command: str) -> Call:
    return "shell", {"command": command}


#: A check that passes, as the app reads it.
CHECK = shell(_python("import sys; sys.exit(0)"))


def say(text: str) -> Script:
    return Script(kind="text", content=text)


def batch(*calls: Call) -> Script:
    return Script(kind="tool_call", tool_batch=tuple((n, json.dumps(a)) for n, a in calls))


@dataclass
class Job:
    """What the model does with one message of the person's."""

    #: The steps it puts on its list when it is asked for one.
    items: Sequence[str] = ()
    #: One reply each.
    work: list[Call] = field(default_factory=list)
    final: str = "Done."
    listed: bool = False
    checked: bool = False
    marked: bool = False
    in_round: bool = False
    last: Call | None = None


class ObedientModel(MockProvider):
    """Works through :attr:`job`; :attr:`did` names each of its calls."""

    def __init__(self) -> None:
        super().__init__()
        self.job = Job()
        self.did: list[str] = []

    def _script_for(self, model: str) -> Script:
        if model != "test-brain":
            return say("ok")
        what, script = self._next(self.calls[-1])
        self.did.append(what)
        return script

    def _next(self, request: ChatCompletionRequest) -> tuple[str, Script]:
        job, note = self.job, _since_last_reply(request)
        if "still has open work from before" in note:
            return "not asked for", say("Not asked for")
        if "Not run: write the goal first" in note and job.last is not None:
            job.listed = True
            return "list and work", batch(self._list("in_progress"), job.last)
        if "has no todo list yet" in note and job.work and not job.listed:
            job.listed, job.last = True, job.work.pop(0)
            return "list and work", batch(self._list("in_progress"), job.last)
        if "Before you end, compare" in note:
            return "compare", say("Goal: met")
        if STEP_ASKED in note:
            return "yes", say(f"Yes, I ran the check and it passed.\n\n{job.final}")
        if "Review round" in note:
            job.in_round = True
            return "round check", batch(CHECK)
        if job.in_round:
            return "met", say("Goal: met")
        if job.work:
            job.last = job.work.pop(0)
            return "work", batch(job.last)
        if job.listed and not job.checked:
            job.checked = True
            return "check", batch(CHECK)
        if job.listed and not job.marked:
            job.marked = True
            return "mark done", batch(self._list("done"))
        return "final", say(job.final)

    def _list(self, status: str) -> Call:
        tasks = [{"content": item, "status": status, "check": "Open it"} for item in self.job.items]
        return "task_list", {"tasks": tasks, "goal": GOAL}


def _since_last_reply(request: ChatCompletionRequest) -> str:
    found: list[str] = []
    for message in reversed(request.messages):
        if message.role == "assistant":
            break
        found.append(content_as_text(message.content))
    return "\n".join(reversed(found))
