"""The steps that hold a turn to its request, by the moment at which they come (TD-5604).

========================  ====================================================================
When                      What happens
========================  ====================================================================
The turn begins           it takes up the goal and the conflicts of the work it goes on with
A reply with calls        it answers the last question; a call that has to wait comes back unrun
Its calls have run        what they changed and checked is counted; a list, or whether a finished
                          step does its part, is asked for
A reply in words          it answers the last question
It ends the turn          what is open goes first; then the review rounds, each when the one
                          before it changed the work; then the comparison with the goal
The turn is over          how the job came out
========================  ====================================================================

The steps themselves are the todo loop's (:mod:`tstd.todo_loop`, with the table of what an end
leads to in :mod:`tstd.turn_end`) and those of the goal (:mod:`tstd.goal_steps`). ``agent_loop``
takes them for every turn it runs, and they ask ``owns_request`` where it matters: chats and
unattended charter runs own their requests. A helper's loop (``tools/delegate.py``) takes them
only when the request is the helper's own.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from .app_goal import charter_goal
from .config import LoopConfig
from .goal_steps import GATE_CODE, TurnGoalSteps, sets_goal
from .provider import ChatMessage
from .stop_check import TurnStopCheck
from .task_list import note_goal_change, set_task_list
from .todo_loop import TodoEnd, TurnTodoLoop
from .tools.results import ToolResult
from .turn_outcome import TurnEnding, turn_ending
from .turn_owner import owns_request

if TYPE_CHECKING:
    from .session import Session
    from .tools.dispatch import ToolDispatcher

#: A call's tool and arguments.
Call = tuple[str, Mapping[str, Any]]


def unrun(call_id: str, name: str, why: str) -> ToolResult:
    """What a call that has to wait comes back with: it never reaches the dispatcher (TD-5466)."""
    return ToolResult(
        tool_call_id=call_id, name=name, status="error", output=why, error_code=GATE_CODE
    )


class TurnRules:
    """What one turn is held to: its list, its goal and its done-check."""

    def __init__(
        self,
        session: Session,
        loop: LoopConfig,
        turn_id: str,
        *,
        message: str,
        asked: str,
        dispatcher: ToolDispatcher | None = None,
        ask_worker: Callable[[str], Awaitable[str]] | None = None,
        retry: bool = False,
        place: Mapping[str, Any] | None = None,
        at_work: Collection[str] = (),
        unattended: bool = False,
    ) -> None:
        """*message* is what the turn goes by, *asked* what its goal is made of when the agent
        writes none. *dispatcher* and *ask_worker* are the done-check's. *retry*, *place* and
        *at_work*: see :class:`TurnTodoLoop`. *unattended*: nobody can answer the turn."""
        self.session = session
        # TD-5124: the done-check when the model ends this turn.
        self.stop_check = TurnStopCheck(session, dispatcher, ask_worker)
        # TD-5459: the todo list drives the turn: asked for, pinned to each
        # request, sent back to when the model stops early, then reviewed.
        self.todo = TurnTodoLoop(
            session,
            loop.enforcement,
            loop.review,
            loop.review_rounds,
            message=message,
            retry=retry,
            place=place,
            at_work=at_work,
        )
        session.todo_loop = self.todo
        # TD-5466: the goal comes first, and the work is compared with it,
        # once per item or after every change (TD-5481).
        self.steps = TurnGoalSteps(
            session,
            turn_id,
            loop.enforcement,
            loop.goal_check,
            review=loop.review,
            asked=asked,
            retry=retry,
            place=place,
            unattended=unattended,
        )
        self._goes_on = place is not None

    async def begin(self) -> None:
        """The turn begins. One that a restart cut has begun already."""
        if not self._goes_on:
            await self.todo.follow_goal()
            await self.todo.take_over_conflicts()
            await self._seed_charter_goal()

    async def _seed_charter_goal(self) -> None:
        """Write the signed charter as the goal at the start of an unattended run (TD-5604)."""
        session = self.session
        if not (session.autonomy and session.charter is not None and self.steps.active()):
            return
        if session.work_goal is not None:
            if not session.task_list and not self.todo.goes_on:
                self.todo.own_goal = True
            return
        goal = charter_goal(session.charter)
        await set_task_list(session, session.task_list, goal)
        await note_goal_change(session, None, goal, by_app=True)
        self.todo.own_goal = True
        self.steps.note_app_goal(goal)

    async def before_calls(
        self,
        content: str,
        messages: list[ChatMessage],
        ids: Sequence[str],
        calls: Sequence[Call],
    ) -> dict[str, str]:
        """The reply *content* has *calls*, which are about to run. Those of them that come back
        unrun, by their id, and why."""
        # TD-5466: the reply's first line answers the last step's
        # question; then the gate decides which calls run.
        await self.steps.on_reply(content, messages, calls)
        goal_in_batch = sets_goal(calls, self.session)
        refused: dict[str, str] = {}
        for ident, (name, arguments) in zip(ids, calls, strict=True):
            why = self.steps.refusal(name, arguments, goal_in_batch=goal_in_batch)
            if why is not None:
                refused[ident] = why
        await self.todo.see_files(calls)
        self.steps.before_batch()
        return refused

    async def go_on_with_calls(
        self, calls: Sequence[Call], ran: Sequence[Call], *, saved_list: bool
    ) -> None:
        """A restart cut the turn in *calls*, whose reply was read before it (TD-5587). *ran*:
        those that had ended by then; *saved_list*: one of them saved the list."""
        await self.todo.see_files(calls)
        self.todo.ran_already(ran, saved_list)

    async def after_calls(
        self, messages: list[ChatMessage], calls: Sequence[Call], results: Sequence[ToolResult]
    ) -> None:
        """*calls* came back with *results*, which are in *messages*."""
        ran = [
            (call, result)
            for call, result in zip(calls, results, strict=False)
            if result.error_code != GATE_CODE
        ]
        await self.todo.after_batch(
            messages, [call for call, _ in ran], [result for _, result in ran]
        )
        await self.steps.after_batch(messages, calls, results)

    async def on_words(self, content: str, messages: list[ChatMessage]) -> None:
        """The reply *content* has no calls."""
        await self.steps.on_reply(content, messages)

    async def at_turn_end(
        self, messages: list[ChatMessage], response_id: str | None = None
    ) -> TodoEnd | None:
        """The last of *messages* would end the turn. How it ends, ``retry`` when it goes on, or
        None when a question about the goal or a step goes before all that."""
        # TD-5466: an unanswered step question is asked again; an
        # answer the loop acted on (an undo, a reopened item) goes on.
        if await self.steps.at_turn_end(messages, response_id) == "retry":
            return None
        # TD-5459: open items send the model back; a finished list
        # starts a review round; a round that changed nothing, or the last
        # one loop.review_rounds allows, ends it, once the reply says how
        # the work compares with the goal.
        if self.steps.gave_up_on_goal:
            return await self.todo.at_held_end(messages, response_id)
        return await self.todo.at_turn_end(messages, response_id)

    def ending(self) -> TurnEnding | None:
        """How the job came out, or None when the turn was no job."""
        return turn_ending(self.todo, self.steps, self.stop_check)


async def rules_of_helper(
    child: Session, loop: LoopConfig, run_id: str, task: str
) -> TurnRules | None:
    """What the helper *child* is held to while it works on *task*, or None: then what it works
    on is its chat's request, and only the chat's turn is compared with a goal."""
    if not owns_request(child):
        return None
    rules = TurnRules(child, loop, run_id, message=task, asked=task, unattended=True)
    await rules.begin()
    return rules


__all__ = ["TurnRules", "rules_of_helper", "unrun"]
