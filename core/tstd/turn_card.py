"""The card that ends a turn: one title, and at most one plain sentence (TD-5607).

The turn's end lists what is left with every reason, which is what the loop and an older
window need. Nobody wants to read that: the card says in one sentence what the person has to
know, and the rest stands in the panel. :func:`make_card` is the whole rule, and the only
place that decides it. The window, a notice, an alert, a mail, the schedule's row, the list
of chats and the command line show what it made; none of them has words of its own.

No sentence names a step, repeats the goal, or gives a reason of the app's own. The agent's
own words stand there when it asks for something, says what it waits for, or says what is
missing; the rest are the app's. The first ending that fits wins, in the order of ``TITLES``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from pathlib import PurePath
from typing import Any

from .call_words import call_words
from .card_words import one_sentence
from .clip_text import one_line
from .goal_end import NEVER_MADE, NO_ANSWER, WRITE_WHEN_READY
from .late import late_re as re
from .named_secrets import without_named_secrets
from .protocol import (
    CardState,
    DaemonEvent,
    GoalCheck,
    HeldAsk,
    TaskList,
    TaskListItem,
    TodoLoop,
    TurnCard,
    TurnComplete,
    TurnNeed,
    TurnRetried,
    UserTurn,
)
from .reveal import reveal
from .unmerged import UNMERGED

TITLES: dict[CardState, str] = {
    "needs_you": "Needs you",
    "not_finished": "Not finished",
    "waiting": "Waiting",
    "unchecked": "Done, not checked",
    "done": "Done",
}
#: The state of an ending from before the card, which had three.
_STATES: dict[str, CardState] = {
    "needs_you": "needs_you",
    "unchecked": "unchecked",
    "checked": "done",
}

NO_GOAL = "What should be ready at the end?"
#: What the chat held for the end (TD-5593), which its list shows whole.
MAY_IT = "May the agent {do}?"
PLAN_READY = "The plan is ready for you to look at."
_MAY_IT_CHARS = 200
CHECK_FAILED = "A test still fails, so it may not work."
OLDER_CHECK_FAILED = "An older test still fails."
CONFLICT = "{file} exists in two versions that must become one."
CONFLICTS = "Some files exist in two versions that must become one."
NEVER_WRITTEN = "{file} was never written."
STEPS_LEFT = 'Some of it is left. Write "continue" to go on.'
BLOCKED = "One part could not be done here."
CHANGED = "{file} was changed after the last test."
CHANGED_MORE = "Files were changed after the last test."
NO_RESULT = "The last test did not say whether it is right."
NO_WORD = "Something may be missing, so please look it over."
NO_TEST = "No test shows yet that it is right."
NO_REPLY = "The agent wrote no answer."
DROPPED = "One part was left out."
DROPPED_MORE = "Some parts were left out."

#: How the reason of a check begins that ran to its end and failed.
FAILED = "exited with"


# ── The sentence ─────────────────────────────────────────────────────────


def held_question(ask: HeldAsk) -> str:
    """What was held for the end, asked of the person: the agent's own question, or the first
    words of the call, which the list shows whole."""
    return _held_questions(ask)[0]


def _held_questions(ask: HeldAsk) -> list[str]:
    """The same, with each of several questions: the person has to answer them all."""
    if ask.kind == "plan":
        return [PLAN_READY]
    if ask.kind == "question" and (
        asked := [said for one in ask.questions if (said := one_sentence(one.question))]
    ):
        return asked
    words = without_named_secrets(call_words(ask.summary))
    do = one_line(words.replace("`", ""), _MAY_IT_CHARS)
    return [MAY_IT.format(do=do[:1].lower() + do[1:])]


# ── The rule ─────────────────────────────────────────────────────────────


def make_card(
    outcome: str | None,
    needs: Sequence[TurnNeed],
    before: Sequence[TurnNeed],
    goal: GoalCheck | None = None,
    items: Iterable[TaskListItem] = (),
    held: Sequence[HeldAsk] = (),
    *,
    wakes: bool = False,
    answered: bool = True,
) -> TurnCard | None:
    """The card of an ending; None for a turn that was no job and leaves nothing to say.

    *goal* is the turn's last answer to how the goal stands. *items* is the task list, whose
    blocked steps have the agent's sentence to the person. *held* is what the chat asks of
    them at the end: the card then counts what they can press on that list and nothing else.
    Most blocked steps wait for that same yes, and nothing tells for certain which don't
    (W2C-3). They stand in the Plan pane, and what is still asked then is on the next card.
    *wakes*: a turn begins by itself once what the chat waits for is over (TD-5602). Without
    it the card has a button for the person to say that it is.
    *answered*: the person has read a reply of the agent's in this turn.
    """
    if held:
        first, *more = [said for ask in held for said in _held_questions(ask)]
        return TurnCard(state="needs_you", line=first, more=len(more))

    def of(*kinds: str) -> list[TurnNeed]:
        return [need for need in needs if need.kind in kinds]

    steps = {item.content: item for item in items if item.status == "blocked"}
    blocked = [steps.get(need.text) for need in of("blocked")]
    # Several steps that need the same thing ask for one.
    asks = [*dict.fromkeys(s for step in blocked if step and (s := one_sentence(step.ask)))]
    worded = [step for step in blocked if step and one_sentence(step.ask or step.waits_for)]
    waits = [
        said
        for step in blocked
        if step and not one_sentence(step.ask) and (said := one_sentence(step.waits_for))
    ]
    wordless = len(blocked) > len(worded)
    answer, words = (goal.answer, one_sentence(goal.reason)) if goal is not None else ("", "")
    if answer == "needs_user":
        # The goal line's words stand for the steps that have none of their own; "" is a wait
        # for something that nobody named.
        if goal is not None and goal.waits:
            waits, wordless = waits or [words], wordless and bool(waits)
        elif words and not asks:
            asks, wordless = [words], False
    if of("goal"):
        asks.append(NO_GOAL)

    why = _why_not_finished(needs, before, words if answer == "not_closer" else "")
    if wordless:
        why.append(BLOCKED)
    if not (outcome or needs or why) and any(map(_failed, before)):
        why.append(OLDER_CHECK_FAILED)  # "Continue", and it only ran the check again

    if asks:
        return TurnCard(state="needs_you", line=asks[0], more=len(asks) - 1 + bool(why))
    if why:
        return TurnCard(state="not_finished", line=why[0])
    if waits:
        line = waits[0] or (None if wakes else WRITE_WHEN_READY)
        return TurnCard(state="waiting", line=line, more=len(waits) - 1, wakes=wakes)
    if not outcome:
        return None
    if outcome != "checked":
        line = _why_not_checked(needs) if answered else NO_REPLY
        return TurnCard(state="unchecked", line=line)
    if not answered:
        return TurnCard(state="done", line=NO_REPLY)
    if any(map(_failed, before)):
        return TurnCard(state="done", line=OLDER_CHECK_FAILED)
    dropped = of("dropped")
    left_out = DROPPED if len(dropped) == 1 else DROPPED_MORE
    return TurnCard(state="done", line=left_out if dropped else None)


def _failed(need: TurnNeed) -> bool:
    """A check that ran to its end and failed; one without a result did neither."""
    return need.kind in ("check", "unsettled") and (need.reason or "").startswith(FAILED)


def _why_not_finished(
    needs: Sequence[TurnNeed], before: Sequence[TurnNeed], not_met: str
) -> list[str]:
    """What says that the work is not finished, the plainest first."""
    why = [not_met] if not_met else []
    why += [
        said
        for need in needs
        if need.kind == "unclear"
        and need.text != NO_ANSWER
        and (said := one_sentence(need.reason or need.text))
    ]
    # Among this job's needs a "check" has always failed: the done-check says so in its own words.
    if any(need.kind == "check" or _failed(need) for need in needs):
        why.append(CHECK_FAILED)
    left = [need for need in needs if need.kind in ("open", "left", "short")]
    conflicts = [n for n in (*left, *before) if n.kind == "left" and n.reason == UNMERGED]
    if conflicts:
        one = len(conflicts) == 1 and _is_one(conflicts[0].text)
        why.append(
            CONFLICT.format(file=without_named_secrets(conflicts[0].text)) if one else CONFLICTS
        )
    unmade = [need for need in left if need.kind == "left" and need.reason == NEVER_MADE]
    if unmade:
        why.append(NEVER_WRITTEN.format(file=without_named_secrets(unmade[0].text)))
    if any(need not in conflicts and need not in unmade for need in left):
        why.append(STEPS_LEFT)
    return why


def _why_not_checked(needs: Sequence[TurnNeed]) -> str:
    kinds = {need.kind: need.text for need in needs}
    if "unsettled" in kinds:
        return NO_RESULT
    if "changed" in kinds:
        files = kinds["changed"]
        # "the project folder" and "the work of a helper" are no names.
        named = f"T{files[1:]}" if files.startswith("the ") else files
        return CHANGED.format(file=without_named_secrets(named)) if _is_one(files) else CHANGED_MORE
    return NO_WORD if "unclear" in kinds else NO_TEST


def _is_one(files: str) -> bool:
    """Whether *files*, as ``work_checks.named_files`` writes them, is one name."""
    return ", " not in files and re.search(r" and \d+ more$", files) is None


# ── From a turn's events ─────────────────────────────────────────────────


def _begins(event: DaemonEvent) -> bool:
    return isinstance(event, TurnRetried) or (isinstance(event, UserTurn) and event.steer is None)


def goal_answer(events: Sequence[DaemonEvent]) -> GoalCheck | None:
    """The last answer to how the goal stands in the turn that *events* end with."""
    for event in reversed(events):
        if isinstance(event, GoalCheck) and event.scope == "goal":
            return event
        if _begins(event) or isinstance(event, TurnComplete):
            return None
    return None


def with_cards(events: list[DaemonEvent]) -> list[DaemonEvent]:
    """*events* with a card on each ending that an older version logged without one."""
    ends = [
        at
        for at, event in enumerate(events)
        if isinstance(event, TurnComplete) and "card" not in event.model_fields_set
    ]
    if not ends:
        return events
    out = list(events)
    goal: GoalCheck | None = None
    items: list[TaskListItem] = []
    for at, event in enumerate(events):
        if isinstance(event, TaskList):
            items = event.items
        elif isinstance(event, GoalCheck) and event.scope == "goal":
            goal = event
        elif isinstance(event, TurnComplete):
            # A failed turn has a card only if its job ended, as it has one today.
            ended = event.outcome is not None or not event.failed
            if "card" not in event.model_fields_set and ended:
                made = make_card(event.outcome, event.needs, event.before, goal, items)
                out[at] = event.model_copy(update={"card": made})
            goal = None
        elif _begins(event):
            goal = None
    return out


# ── In words, where there is no card to draw ─────────────────────────────


def title_of(event: Mapping[str, Any]) -> str | None:
    """The title of a ``turn_complete`` as JSON has it, None without a card. An older engine
    sends its *outcome* alone for one."""
    card = event.get("card")
    state = card.get("state") if card else None
    if "card" not in event:
        state = _STATES.get(event.get("outcome") or "")
    return TITLES.get(state) if state else None


def _below(event: Mapping[str, Any]) -> str:
    card = event.get("card") or {}
    more = card.get("more") or 0
    raw = card.get("line")
    line = without_named_secrets(raw) if isinstance(raw, str) else raw
    return " ".join(filter(None, (line, f"{more_things(more)}." if more else "")))


def more_things(more: int) -> str:
    """What else is asked of the person, as the card counts it."""
    return "1 more thing" if more == 1 else f"{more} more things"


def card_line(event: Mapping[str, Any]) -> str | None:
    """The ending on one line for the command line: the card, and what never ran for want of a
    goal (TD-5579). A terminal has no Plan pane, where the window has that. None for a turn
    that has neither."""
    line = _on_one_line(event)
    raw_not_run = event.get("not_run")
    not_run = without_named_secrets(raw_not_run) if isinstance(raw_not_run, str) else raw_not_run
    return f"{line.rstrip('.')}. {not_run}" if line and not_run else line or not_run


def _on_one_line(event: Mapping[str, Any]) -> str | None:
    title, below = title_of(event), _below(event)
    return f"{title}: {below}" if title and below else title


def _as_json(event: TurnComplete) -> dict[str, Any]:
    return {"card": event.card.model_dump() if event.card is not None else None}


def card_line_of(event: TurnComplete) -> str | None:
    """The card on one line for a message: nothing else of the ending stands in one."""
    return _on_one_line(_as_json(event))


def below_title(event: TurnComplete) -> str:
    """What stands below the title, for a place that has the title already."""
    return _below(_as_json(event))


# ── "A first version is ready" ───────────────────────────────────────────

FIRST_VERSION = "A first version is ready"


def file_name(path: str) -> str:
    """The name of a result on one line, with every sign that hides or turns text visible."""
    return " ".join(reveal(PurePath(path).name).split())


def first_version(event: TodoLoop) -> str | None:
    """What an alert says below that title: "index.html. It is still being checked." None for
    any other step of the loop. It comes once a job, so whoever sends it has nothing to
    remember."""
    if event.kind != "review_started" or not event.result:
        return None
    return f"{without_named_secrets(file_name(event.result[0]))}. It is still being checked."
