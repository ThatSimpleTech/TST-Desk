"""A chat of several turns on the real agent loop, each turn with its own script.

A message sent with :meth:`Chat.send` plays the replies given with it; replies it
did not use are dropped, and once they run out the model says that the goal is met.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from tests.test_dispatch import make_config, start_loop
from tests.test_shell_tools import make_shell_dispatcher
from tstd.config import DEFAULT_REVIEW_ROUNDS, LoopConfig, LoopEnforcement
from tstd.mock import MockProvider, Script
from tstd.protocol import SessionState as SessionStateEvent
from tstd.protocol import TodoLoop, TurnComplete, UserTurn
from tstd.provider import ChatMessage, content_as_text
from tstd.router import TierRouter
from tstd.session import QueuedUserMessage, Session, SessionRunner
from tstd.todo_notes import NOTE_PREFIX

GOAL = {
    "request": "Add up the invoice.",
    "quality": "The total includes the tax.",
    "check": "Run the tests.",
}


def call(name: str, **arguments: Any) -> Script:
    return Script(kind="tool_call", tool_name=name, tool_arguments=json.dumps(arguments))


def shell(command: str) -> Script:
    return call("shell", command=command)


def write(content: str = "x", path: str = "notes.py") -> Script:
    return call("fs_write", path=path, content=content)


def say(text: str) -> Script:
    return Script(kind="text", content=text)


def met(text: str, times: int) -> list[Script]:
    """Replies that say the goal is met, none of them a repeat of the one before."""
    return [say(f"{text} Look {n}.\n\nGoal: met") for n in range(1, times + 1)]


def listed(*items: tuple[str, str] | tuple[str, str, str], goal: Any = None) -> Script:
    """A ``task_list`` call: each item its text, its status and, if blocked, why."""
    keys = ("content", "status", "note")
    tasks = [dict(zip(keys, item, strict=False)) for item in items]
    return call("task_list", tasks=tasks, **({"goal": goal} if goal else {}))


class Chat:
    """One chat in *root*; ``session`` is what the tests read."""

    def __init__(
        self,
        root: Path,
        *,
        mode: LoopEnforcement = "enforce",
        review_rounds: int = DEFAULT_REVIEW_ROUNDS,
    ) -> None:
        self.root = root
        self.loop = LoopConfig(enforcement=mode, review_rounds=review_rounds)
        self.session = Session(str(root))
        self.mock = MockProvider(default=say("Goal: met"))
        #: The model calls of the turns before this one.
        self.calls_before = 0
        self._runner: SessionRunner | None = None

    async def _start(self) -> None:
        dispatcher = make_shell_dispatcher(self.root)
        config = make_config().model_copy(update={"loop": self.loop})
        self._runner = await start_loop(
            self.session,
            TierRouter(lead_turns=500),
            self.mock,
            config,
            dispatcher.registry,
            dispatcher,
        )

    def _ends(self) -> list[TurnComplete]:
        return [e for e in self.session.event_log.all_events if isinstance(e, TurnComplete)]

    def _play(self, script: list[Script]) -> None:
        self.mock._sequences["test-brain"] = script
        self.mock._seq_pos["test-brain"] = 0
        self.calls_before += len(self.mock.calls)
        self.mock.calls.clear()

    def pauses(self) -> int:
        """How often the chat has paused so far."""
        events = self.session.event_log.all_events
        return sum(isinstance(e, SessionStateEvent) and e.state == "paused" for e in events)

    async def _turn(self, before: int, paused: int | None = None) -> TurnComplete:
        paused = self.pauses() if paused is None else paused
        for _ in range(1000):
            if len(self._ends()) > before and not self.session.turn_in_flight:
                return self._ends()[-1]
            assert self.pauses() == paused, "the turn paused"
            await asyncio.sleep(0.02)
        raise TimeoutError("the turn did not end")

    async def _send(self, message: str, script: list[Script], sent: dict[str, Any]) -> None:
        if self._runner is None:
            await self._start()
        self._play(script)
        queued = QueuedUserMessage(message, message, **sent)
        await self.session.add_user_message(queued if sent else message)

    async def send(self, message: str, *script: Script, **sent: Any) -> TurnComplete:
        """The end of the turn *message* starts, or of the paused one it goes on with;
        *sent* is what else came with it. The turn must not pause."""
        before, paused = len(self._ends()), self.pauses()
        await self._send(message, list(script), sent)
        return await self._turn(before, paused)

    async def pause(self, message: str, *script: Script) -> None:
        """The person sends *message*, and the turn pauses."""
        before, paused = len(self._ends()), self.pauses()
        await self._send(message, list(script), {})
        for _ in range(1000):
            if self.pauses() > paused:
                return
            assert len(self._ends()) == before, "the turn ended"
            await asyncio.sleep(0.02)
        raise TimeoutError("the turn did not pause")

    async def edit(self, turn: int, message: str, *script: Script) -> TurnComplete:
        """The person edits their message *turn* (from 0), as the daemon does it."""
        self._play(list(script))
        before = len(self._ends())
        reset = await self.session.fork_from(turn, message)
        assert not isinstance(reset, str), reset
        await self.session.event_log.add(reset)
        return await self._turn(before)

    async def branch(self, turn: int, sibling: int) -> None:
        """The person goes to another version of their message *turn*."""
        reset = await self.session.set_branch(turn, sibling)
        assert not isinstance(reset, str), reset
        await self.session.event_log.add(reset)

    async def restart(self) -> None:
        """The app starts again: what is left is the log and the conversation."""
        from tstd.plan_review import restore_pinned_plan
        from tstd.task_list import restore_task_list

        await self.close()
        old, self.session = self.session, Session(str(self.root))
        self.session.event_log.replace(list(old.event_log.all_events))
        self.session.conversation[:] = old.conversation
        restore_task_list(self.session, old.event_log.all_events)
        restore_pinned_plan(self.session, old.event_log.all_events)

    async def close(self) -> None:
        if self._runner is not None:
            await self._runner.cancel()
            self._runner = None

    def goals(self) -> list[tuple[str, bool]]:
        """The goals the chat announced: the request, and whether the app wrote it."""
        return [
            (e.goal.request, e.by_app)
            for e in self.session.event_log.all_events
            if isinstance(e, TodoLoop) and e.kind.startswith("goal_") and e.goal is not None
        ]

    def goal(self) -> str | None:
        goal = self.session.work_goal
        return goal.request if goal is not None else None

    def kinds(self) -> list[str]:
        """What the todo loop did in the chat's last turn, or since the last pause."""
        events = self.session.event_log.all_events
        start = max(
            (n for n, e in enumerate(events) if isinstance(e, UserTurn)),
            default=0,
        )
        return [e.kind for e in events[start:] if isinstance(e, TodoLoop)]

    def steps(self) -> list[tuple[str, str]]:
        """The list: each step's text and status."""
        return [(item.content, item.status) for item in self.session.task_list]

    def asked(self) -> list[str]:
        """What the app wrote below each reply since the last message, without the list
        that is pinned above it."""
        found: list[str] = []
        for request in self.mock.calls:
            *_, before, last = request.messages
            if last.role == "user" and last.check and before.role == "assistant":
                text = content_as_text(last.content)
                found.append(text[text.rindex(NOTE_PREFIX) :])
        return found

    def said(self) -> str:
        """All the model was sent last: its messages, pinned notes included."""
        messages: list[ChatMessage] = self.mock.calls[-1].messages
        return "\n".join(content_as_text(m.content) for m in messages)


def named(ended: TurnComplete) -> list[tuple[str, str]]:
    return [(need.kind, need.text) for need in ended.needs]


def left_before(ended: TurnComplete) -> list[tuple[str, str]]:
    """What the ending names as left by an earlier job."""
    return [(need.kind, need.text) for need in ended.before]
