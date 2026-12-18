"""The goal comes first, and each step that changed the work is compared with it (TD-5466).

The owner: "the harness needs to enforce the goal write and a step
comparison to the goal": does the work just completed bring the project
closer to the stated goal, at top quality? On top of the todo loop
(TD-5459):

- **The goal comes first.** A call that changes the work (``todo_loop.
  is_change``) comes back unrun until the session holds a goal: the
  user's request in the model's words, what top quality means, and how it
  will be checked. The model writes it with ``task_list``; it heads the
  list and rides with it at the end of every request.
- **Each changing step is asked.** After a batch in which a change ran
  and its result came back, a note asks: closer, not closer or not sure,
  and why, resting on something seen after the change. The model answers
  on the first line of its next reply, so no extra model call is made.
  A reply that does not answer gets its calls back unrun with the
  question, twice at most; then the step goes through as ``unanswered``.
- **The answer is acted on.** ``closer``: carry on. ``not closer``: the
  step is undone from its checkpoints (TD-705, TD-5125), or outside git
  from the copies its file writes kept (TD-5478, :mod:`tstd.step_undo`),
  unless the model says why it stays ("not closer, keep: ..."), and the
  open item's note records what did not work. ``not sure``: edits wait
  until a check runs.
- **Finishing an item is asked too.** Marking items done asks whether
  each, as it stands, meets the goal's bar with its check run: yes, no or
  not sure. No, or not sure, reopens it.

Reads and searches are never asked: they complete no work. Each answer
logs a ``goal_check`` event, the turn's record of how its steps went.
Plan mode, unattended runs and delegate children are left alone.

``loop.enforcement`` (TD-5459) decides how much runs: ``enforce`` has all
of it; ``end_check`` keeps the goal gate but asks no step or item
question; ``remind`` and ``off`` have neither.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from .after_write import WRITE_TOOLS
from .config import LoopEnforcement
from .file_rewind import apply_rewind, plan_rewind
from .logging import get_logger
from .protocol import GoalAnswer, GoalCheck, TaskListItem, WorkGoal
from .provider import ChatMessage
from .step_undo import StepPreimages
from .task_list import next_open, set_task_list
from .todo_loop import CHECK_GUIDE, NOTE_PREFIX, add_note, is_change

if TYPE_CHECKING:
    from .session import Session
    from .tools.results import ToolResult

log = get_logger(__name__)

Scope = Literal["step", "item"]

#: The error code of a call the gate sent back unrun.
GATE_CODE = "goal_gate"

#: How many times a reply that does not answer is asked again.
MAX_ASKS = 2

#: The longest ``undo_note`` a ``goal_check`` event carries.
_UNDO_NOTE_CHARS = 300

#: Calls that wait while a "not sure" step is checked. Shell can run the check.
EDIT_TOOLS = frozenset({"fs_write", "fs_edit", "delegate", "workflow"})

_NOTE_CHARS = 500
_REASON_CHARS = 500

NO_GOAL = (
    f"{NOTE_PREFIX} Not run: write the goal first. Call task_list with goal (request: the "
    "user's request in your words; quality: what top quality means for this task; check: how "
    "it will be checked) and your todo list, starting with every item the user's message "
    "names. " + CHECK_GUIDE + " Then make this call again."
)

UNDONE = (
    f"{NOTE_PREFIX} Not run: the last step was just undone because you answered not closer. "
    "Look at the files as they are now, then try a different approach."
)

CHECK_FIRST = (
    NOTE_PREFIX + " Not run: you answered not sure, so run the check first{check}, before any "
    "more edits."
)


def goal_line(goal: WorkGoal | None) -> str:
    if goal is None:
        return "Goal: none written yet."
    return f"Goal: {goal.request} Top quality means: {goal.quality}"


def step_question(goal: WorkGoal | None) -> str:
    """The note after a step that changed the work."""
    return (
        f"{NOTE_PREFIX} {goal_line(goal)} Does the work you just did bring the project closer "
        "to it, at top quality? Answer on the first line of your next reply: closer, not "
        "closer, or not sure, and why. Rest it on something you saw after the change: a test "
        "result, a fresh screenshot compared with the one before, a number. If you have not "
        "checked yet, the answer is not sure. A step that is not closer is undone; to keep it, "
        'write "not closer, keep: <why>".'
    )


def item_question(goal: WorkGoal | None, items: Sequence[str]) -> str:
    """The note after the model marked items done."""
    names = "; ".join(f'"{name}"' for name in items)
    return (
        f"{NOTE_PREFIX} You marked {names} done. {goal_line(goal)} Does it, as it stands, meet "
        "the goal's quality bar, with its check run? Answer on the first line of your next "
        "reply: yes, no, or not sure, and why. An item that falls short, or that you are not "
        "sure of, is reopened."
    )


#: Dashes a model may put after a label or a word: hyphen, en and em dash.
_DASHES = "\\-\u2013\u2014"
_LEAD = re.compile(
    r"^[\s>*_`#\u2022" + _DASHES + r"]*(?:(?:answer|step|item)\s*[:" + _DASHES + r"]\s*)?[\s*_`]*",
    re.IGNORECASE,
)
_WORD = re.compile(
    r"^(not\s+closer|closer|not\s+sure|unsure|yes|no)\b[\s*_`]*[:,.;!" + _DASHES + r"]*\s*(.*)$",
    re.IGNORECASE | re.DOTALL,
)
_KEEP = re.compile(r"^keep\b\s*[:" + _DASHES + r"]?\s*(.*)$", re.IGNORECASE | re.DOTALL)

_STEP_WORDS: dict[str, GoalAnswer] = {
    "closer": "closer",
    "not closer": "not_closer",
    "not sure": "not_sure",
    "unsure": "not_sure",
}
_ITEM_WORDS: dict[str, GoalAnswer] = {
    "yes": "closer",
    "no": "not_closer",
    "not sure": "not_sure",
    "unsure": "not_sure",
    # A model may answer an item in the step's words; they mean the same.
    "closer": "closer",
    "not closer": "not_closer",
}


def read_answer(text: str, scope: Scope) -> tuple[GoalAnswer, str, bool] | None:
    """``(answer, reason, kept)`` from the reply's first line, or None.

    Markdown marks and an ``Answer:`` label before the word are skipped.
    ``kept`` is a "not closer, keep: <why>" for a step.
    """
    first = next((line for line in text.splitlines() if line.strip()), "")
    match = _WORD.match(_LEAD.sub("", first, count=1))
    if match is None:
        return None
    word = " ".join(match.group(1).lower().split())
    answer = (_STEP_WORDS if scope == "step" else _ITEM_WORDS).get(word)
    if answer is None:
        return None
    reason = match.group(2).strip()
    kept = False
    if answer == "not_closer" and scope == "step":
        keep = _KEEP.match(reason)
        if keep is not None:
            kept = True
            reason = keep.group(1).strip()
    return answer, reason[:_REASON_CHARS], kept


def _with_note(item: TaskListItem, text: str) -> TaskListItem:
    """*item* with *text* after its note, the newest kept when it is too long."""
    note = f"{item.note} | {text}" if item.note else text
    return item.model_copy(update={"note": note[-_NOTE_CHARS:]})


def sets_goal(calls: Sequence[tuple[str, Mapping[str, Any]]]) -> bool:
    """True when the batch writes a goal: its changes may run with it."""
    return any(name == "task_list" and arguments.get("goal") for name, arguments in calls)


class TurnGoalSteps:
    """One interactive turn's goal gate and step comparisons."""

    def __init__(self, session: Session, turn_id: str, mode: LoopEnforcement = "enforce") -> None:
        self.session = session
        self.turn_id = turn_id
        self.gate = mode in ("enforce", "end_check")
        self.asks_steps = mode == "enforce"
        self.pending: Scope | None = None
        self.pending_items: list[str] = []
        self.deferred_items: list[str] = []
        self.asks = 0
        self.unanswered = False
        self.acted = False
        self.undone_this_reply = False
        self.needs_check = False
        self.step_seq: int | None = None
        self._batch_seq: int | None = None
        self._before: list[TaskListItem] = []
        # Notes made while reading a reply wait until its tool results are
        # in: a message between a call and its result breaks the request.
        self._held: list[str] = []
        # TD-5478: outside git, the step's own copies of the files it wrote.
        self.preimages = StepPreimages(session, lambda: self.active() and self.asks_steps)
        session.goal_steps = self

    def active(self) -> bool:
        """False for plan mode, unattended runs, delegate children and modes without a goal."""
        if not self.gate:
            return False
        session = self.session
        if session.autonomy or session.delegate_depth >= 1:
            return False
        router = session.router
        return not (router is not None and router.plan_mode)

    def _root(self) -> Path | None:
        path = self.session.workspace_path
        return Path(path) if path else None

    # ── The reply ────────────────────────────────────────────────────────

    async def on_reply(
        self,
        text: str,
        messages: list[ChatMessage],
        calls: Sequence[tuple[str, Mapping[str, Any]]] = (),
    ) -> None:
        """Read the answer to the pending question from the reply, and act on it.

        A reply with no answer that only reads (or searches) is the model
        checking before it answers: its calls run and it is not counted.
        One that tries a change, or ends the turn, is asked again, at most
        :data:`MAX_ASKS` times.
        """
        self.unanswered = False
        self.acted = False
        self.undone_this_reply = False
        if not self.active() or not self.asks_steps or self.pending is None:
            return
        scope = self.pending
        found = read_answer(text, scope)
        if found is None:
            root = self._root()
            changes = any(is_change(name, arguments, root) for name, arguments in calls)
            if calls and not changes:
                self.unanswered = True
                return
            self.asks += 1
            if self.asks <= MAX_ASKS:
                self.unanswered = True
                return
            await self._record(scope, "unanswered", None)
            await self._clear()
            return
        answer, reason, kept = found
        if scope == "step":
            await self._act_on_step(answer, reason, kept, messages)
        else:
            await self._act_on_items(answer, reason, messages)
        await self._clear()

    def pending_line(self) -> str | None:
        """The open question as one line for the pinned block, or None."""
        if not self.active() or not self.asks_steps or self.pending is None:
            return None
        if self.pending == "item":
            return (
                f"{NOTE_PREFIX} Still to answer, on the first line of your reply: do the items "
                "you marked done meet the goal's bar? yes, no, or not sure, and why."
            )
        return (
            f"{NOTE_PREFIX} Still to answer, on the first line of your reply: did your last "
            "change bring the project closer to the goal? closer, not closer, or not sure, and "
            "why."
        )

    def question(self) -> str:
        """The pending question, worded for its scope."""
        goal = self.session.work_goal
        if self.pending == "item":
            return item_question(goal, self.pending_items)
        return step_question(goal)

    def refusal(
        self, name: str, arguments: Mapping[str, Any], *, goal_in_batch: bool
    ) -> str | None:
        """Why this call must come back unrun, or None to run it."""
        if not self.active():
            return None
        if not is_change(name, arguments, self._root()):
            # Reads and searches run, also before an answer: they are how
            # the model checks its work.
            return None
        if self.unanswered:
            return f"Not run: answer the question first.\n{self.question()}"
        if self.session.work_goal is None and not goal_in_batch:
            return NO_GOAL
        if self.undone_this_reply:
            return UNDONE
        if self.needs_check and name in EDIT_TOOLS:
            return CHECK_FIRST.format(check=self._check_hint())
        return None

    def before_batch(self) -> None:
        """Mark where the batch starts in the log, and the list before it."""
        # A checkpoint records the log's seq when it commits, which can be
        # this one: the rewind takes commits after its seq, so start one back.
        # The previous step's commits all sit at or before it.
        self._batch_seq = max(0, self.session.event_log.last_seq - 1)
        self._before = list(self.session.task_list)

    async def after_batch(
        self,
        messages: list[ChatMessage],
        calls: Sequence[tuple[str, Mapping[str, Any]]],
        results: Sequence[ToolResult],
    ) -> None:
        """Ask about the step when a change ran, or about items newly marked done."""
        if not self.active() or not self.asks_steps:
            await self.preimages.end_batch(None)
            return
        await self._flush(messages)
        ran = [
            (name, arguments, result)
            for (name, arguments), result in zip(calls, results, strict=False)
            if result.error_code != GATE_CODE
        ]
        if self.needs_check and any(name not in EDIT_TOOLS for name, _, _ in ran):
            self.needs_check = False
        root = self._root()
        changed = any(
            result.status == "success" and is_change(name, arguments, root)
            for name, arguments, result in ran
        )
        done_before = {item.content for item in self._before if item.status == "done"}
        newly_done = [
            item.content
            for item in self.session.task_list
            if item.status == "done" and item.content not in done_before
        ]
        await self.preimages.end_batch(
            [
                name
                for name, arguments, result in ran
                if result.status == "success"
                and name not in WRITE_TOOLS
                and is_change(name, arguments, root)
            ]
            if changed
            else None
        )
        if changed:
            self.pending = "step"
            self.step_seq = self._batch_seq
            self.deferred_items.extend(newly_done)
        elif newly_done or self.deferred_items:
            self.pending = "item"
            self.pending_items = [*self.deferred_items, *newly_done]
            self.deferred_items = []
        else:
            return
        self.asks = 0
        await self._note(messages, self.question())

    async def at_turn_end(self, messages: list[ChatMessage]) -> Literal["end", "retry"]:
        """The reply that ended the turn: ask again, or go on after acting on its answer."""
        if not self.active():
            await self.preimages.clear()
            return "end"
        await self._flush(messages)
        if self.unanswered:
            await self._note(messages, self.question())
            return "retry"
        if self.acted:
            return "retry"
        await self.preimages.clear()
        return "end"

    # ── Acting on an answer ──────────────────────────────────────────────

    async def _act_on_step(
        self, answer: GoalAnswer, reason: str, kept: bool, messages: list[ChatMessage]
    ) -> None:
        if answer == "closer":
            await self._record("step", answer, reason)
            return
        if answer == "not_sure":
            self.needs_check = True
            self.acted = True
            await self._record("step", answer, reason)
            self._held.append(
                f"{NOTE_PREFIX} Run the check now{self._check_hint()}, before any more edits."
            )
            return
        if kept:
            await self._record("step", answer, reason, kept=True)
            return
        undone, why = await self._undo()
        await self._note_on_open_item(f"Did not work: {reason}" if reason else "Did not work")
        await self._record("step", answer, reason, undone=undone, undo_note=why)
        # Calls planned on the undone files come back unrun; with nothing
        # undone, the files are as the model left them, so its calls run.
        self.undone_this_reply = bool(undone)
        self.acted = True
        if undone:
            text = (
                f"{NOTE_PREFIX} Undone: {', '.join(undone)} "
                f"{'is' if len(undone) == 1 else 'are'} back as before that step."
            )
            if why:
                text += f" {why}"
        else:
            text = f"{NOTE_PREFIX} Nothing was undone ({why}): revert that step by hand."
        self._held.append(
            text + " The open item's note records what did not work, so try something else."
        )

    async def _act_on_items(
        self, answer: GoalAnswer, reason: str, messages: list[ChatMessage]
    ) -> None:
        names = list(self.pending_items)
        await self._record("item", answer, reason, item="; ".join(names)[:200])
        if answer == "closer":
            return
        label = "Fell short" if answer == "not_closer" else "Not sure it meets the bar"
        note = f"{label}: {reason}" if reason else label
        reopened = [
            _with_note(item.model_copy(update={"status": "in_progress"}), note)
            if item.content in names and item.status == "done"
            else item
            for item in self.session.task_list
        ]
        await set_task_list(self.session, reopened, self.session.work_goal)
        if answer == "not_sure":
            self.needs_check = True
        self.acted = True
        self._held.append(
            f"{NOTE_PREFIX} Reopened: {'; '.join(names)}. Run its check, then finish it."
        )

    async def _undo(self) -> tuple[list[str], str | None]:
        """Put back the files the step changed: from its copies, or from the session branch.

        ``(undone, why)``: *why* says why nothing was undone, or, from the
        copies, also what was not when something was.
        """
        if self.preimages.holds_step():
            done = await self.preimages.undo()
            return done.undone, done.why()
        if self.step_seq is None:
            return [], "the step's start was not recorded"
        workspace = Path(self.session.workspace_path)
        try:
            plan = await plan_rewind(workspace, self.session.id, self.step_seq)
            if not plan.files:
                return [], "the step changed no checkpointed file"
            result = await apply_rewind(
                workspace,
                self.session.id,
                self.step_seq,
                turn_id=self.turn_id,
                plan_id=plan.plan_id,
                include_hand_edited=[],
                log_seq=self.session.event_log.last_seq,
            )
        except Exception as e:
            log.warning(
                "goal step undo failed",
                extra={"extra_fields": {"session_id": self.session.id, "error": str(e)}},
            )
            return [], "checkpoints are off here"
        undone = [*result.restored, *result.removed]
        if not undone and result.left_alone:
            return [], "the files were also edited by hand, so they were left alone"
        return undone, None

    async def _note_on_open_item(self, text: str) -> None:
        items = self.session.task_list
        found = next_open(items)
        if found is None:
            return
        index = found[0] - 1
        updated = [*items[:index], _with_note(items[index], text), *items[index + 1 :]]
        await set_task_list(self.session, updated, self.session.work_goal)

    def _check_hint(self) -> str:
        found = next_open(self.session.task_list)
        if found is not None and found[1].check:
            return f" ({found[1].check})"
        goal = self.session.work_goal
        return f" ({goal.check})" if goal is not None else ""

    async def _clear(self) -> None:
        self.pending = None
        self.pending_items = []
        self.asks = 0
        # The question is answered: the step can no longer be undone.
        await self.preimages.clear()

    async def _record(
        self,
        scope: Scope,
        answer: GoalAnswer,
        reason: str | None,
        *,
        item: str | None = None,
        kept: bool = False,
        undone: Sequence[str] = (),
        undo_note: str | None = None,
    ) -> None:
        session = self.session
        if item is None and scope == "step":
            found = next_open(session.task_list)
            item = found[1].content if found is not None else None
        await session.event_log.add(
            GoalCheck(
                session_id=session.id,
                scope=scope,
                answer=answer,
                reason=reason or None,
                item=item,
                kept=kept,
                undone=list(undone)[:200],
                undo_note=undo_note[:_UNDO_NOTE_CHARS] if undo_note else None,
                seq=1,
            )
        )
        log.info(
            "goal check",
            extra={
                "extra_fields": {
                    "session_id": session.id,
                    "scope": scope,
                    "answer": answer,
                    "kept": kept,
                    "undone": len(undone),
                }
            },
        )

    async def _flush(self, messages: list[ChatMessage]) -> None:
        held, self._held = self._held, []
        for text in held:
            await self._note(messages, text)

    async def _note(self, messages: list[ChatMessage], text: str) -> None:
        await add_note(self.session, messages, text)
