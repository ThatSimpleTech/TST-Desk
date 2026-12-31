"""What the end of a turn is asked, and how the answer is read.

A turn could end with its list ticked off while its own last reply said the
work was not done: the loop read the list and never the reply. So the reply
that ends a job says, on a line the app can read, whether the goal is met:

- ``Goal: met``: the turn may end;
- ``Goal: not met, <what>``: what is missing goes on the todo list and the
  agent carries on. While steps from before the message are open it is first told
  of them: to do what the message asks for, and to leave what it does not. It is told
  once more when it names one of them again;
- ``Goal: needs the user, <what>``: it is told once that the request, and a
  plan the user approved, is the go-ahead already, and which steps from before
  the message do not count. Said again, the turn ends and the need is on the list
  as blocked.

A turn that only answered while older work is still open in the chat is asked
whether the message wants that work: a tool call says yes, ``Not asked for``
says no. One that changed nothing and ends with what the agent will do next
(:mod:`tstd.promise`) is asked to do it now, or to say ``Nothing to do now``.

The line counts only in a reply to a note of the turn that asked for it, and only
at its end: a report may have a goal line of its own. Every question asks for only
"Goal: met" when nothing is missing, and ends with the lines it asks for, so that
nothing else in it can be taken for the reply. An answer that is only that line is
for the app: it is withdrawn, and the question with it, so the reply before it stands
and nobody gets a report twice. One that repeats that reply, or holds only the app's
own words, is withdrawn too.

The working model answers; nobody else judges it. **Nothing is read out of
loose wording**: only these lines, and a part headed "Not done". Any other
sentence costs one short question at most, and never becomes work. The review
round asks for the goal line in the reply that ends it anyway, so a job that
answers costs no extra model call. ``todo_loop.py`` decides what happens; this
module holds the words and how the answer is read.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from .clip_text import keep_start
from .held_asks import is_answer
from .late import late_re as re
from .protocol import GoalCheck, TaskListItem
from .todo_notes import MADE_UP, NOTE_PREFIX, unless_twice
from .verdict import SIGNS

if TYPE_CHECKING:
    from .job_checks import LeftCheck

GoalState = Literal["met", "not_met", "needs_user"]

#: How many items a note names before it counts the rest.
_NAMED = 5


@dataclass(frozen=True)
class GoalSaid:
    """What a reply says about the goal, and what else its line says."""

    state: GoalState
    what: str = ""
    #: The files that a "met" names and that are not there, or are empty (TD-5557).
    gone: str = ""
    #: "Goal: waiting" (TD-5607): what is missing comes by itself. For the loop that is the
    #: same as a need of the user's: nothing is left that the agent could do now.
    waits: bool = False


# ── What the model is asked ──────────────────────────────────────────────

#: The two lines for what the agent cannot do now. What follows the comma is for the user.
_FORMS_FOR_THEM = (
    "Goal: needs the user, <one sentence to the user, in their language: the question they "
    "answer, or what they do>\n"
    "Goal: waiting, <one sentence to the user: for what that comes without them, and until when>"
)
FORMS = (
    "Goal: met\n"
    "Goal: not met, <what the user does not have yet, in one plain sentence>\n"
    f"{_FORMS_FOR_THEM}"
)

#: What to say of a change: the user reads the chat, or only the report that is sent on.
_IN_THE_CHAT = (
    "If you changed something since, or your last reply was wrong or does not name "
    f'{MADE_UP}, write the line "New reply:", in English whatever language you write in, and below '
    "it what the user should read instead of it."
)
_SENT_ON = (
    f'If you correct something, or it does not name {MADE_UP}, write the line "New reply:", below '
    "it the whole report as it should be read, and then the last line."
)


#: The same where no reply stands: the tick of a job of one step asks (TD-5594).
_NO_REPLY_YET = (
    "The user has had no reply yet. So your next one begins with what they should read, unless you "
    f"said it beside your last call: what you made or found, {MADE_UP}, and what does not work or "
    "is missing."
)


#: To a job that is done and of which the person has read nothing: only the answer is missing.
ANSWER_ASK = (
    f"{NOTE_PREFIX} The work is done, but the user has had no reply yet. Write it now, and nothing "
    "else: what you made or found, and what does not work or is missing."
)


def _answer(sent_on: bool, *, replied: bool = True) -> str:
    """How each question wants its answer. A model may send back what follows the colon, so
    nothing but the lines themselves stands there, here and in every note below."""
    stands, whole = _NO_REPLY_YET, ""
    if replied:
        stands = "Your reply before this note stands, and the user has it already. "
        stands += _SENT_ON if sent_on else _IN_THE_CHAT
        whole = ", and with nothing changed that line is your whole reply"
    return (
        f"{stands} Weigh the goal and the steps in your thinking, not in your reply. How the goal "
        "stands goes on a line of its own, at the end, in English, which only TST Desk reads. When "
        f"nothing is missing it is the first line below{whole}. What is still missing goes on the "
        "second. What the user must decide, give or do goes on the third, also when something "
        "cannot be done from here. What only waits for something that comes by itself goes on the "
        "fourth. Above one of these three goes what the user needs to know for it, so what you "
        "found, what works already and what each choice means. End your reply with one of these "
        f"lines:\n{FORMS}"
    )


_GO_AHEAD = (
    "Do everything you can do yourself before you end. The user's request, and a plan they "
    "approved, is your go-ahead: do not ask for it again."
)

_PLAN = (
    "The plan the user approved. Unless a later message from them asks for something else, the "
    "job is to carry out every step of it, not only to check it:\n"
)

ASK_USER_ONCE = (
    f"{NOTE_PREFIX} You ended with something missing: {{what}}. The user's request, and a plan "
    "they approved, is their go-ahead already. If a go-ahead is all that is missing, or you can "
    "do it yourself, carry on with the work now. If it cannot be done from here (a login, "
    "access, a decision that is theirs, something that is gone), end again with one of these "
    f"lines:\n{_FORMS_FOR_THEM}"
)

#: The same while steps from before the user's message are open: they may be all it means.
_ASK_BESIDE_OLDER = (
    f"{NOTE_PREFIX} You ended with something missing: {{what}}. Steps from before the user's "
    "latest message are still on the list: {older}. What that message does not ask for does not "
    "count for this answer: leave it on the list as it is, and if nothing else is missing, end "
    "with the first line below. For what the message does ask for, the user's request is their "
    "go-ahead already: if you can do it yourself, carry on with the work now. If something it "
    "asks for cannot be done from here (a login, access, a decision that is theirs, something "
    "that is gone), end with the second; if it only waits for something that comes by itself, with "
    f"the third. End your reply with one of these lines:\nGoal: met\n{_FORMS_FOR_THEM}"
)

NOT_MET = (
    f"{NOTE_PREFIX} The goal is not met yet, so what you said is missing is on your todo list: "
    "{n}. {item}. Carry on with it now. If it cannot be done from here, mark it blocked with the "
    "reason in note, and ask or waits_for; waiting for a go-ahead you already have is not a reason."
)

#: The first answer of that kind while steps from before the user's message are open.
NOT_MET_BESIDE_OLDER = (
    f"{NOTE_PREFIX} You said what is still missing: {{what}}. Steps from before the user's latest "
    "message are still on the list: {older}. Read that message again to its end. What any part of "
    'it asks for, do now with tools and finish it before you end, a step from before too ("and '
    'then finish the rest", "continue"), and mark that step done in your list. A step from before '
    "that no part of it asks for is not missing from this job: leave it on the list as it is. When "
    "nothing that the message asks for is missing, end your reply with this line:\nGoal: met"
)

NOT_MET_NO_ROOM = (
    f"{NOTE_PREFIX} The goal is not met yet. Still missing: {{item}}. The todo list is full, so it "
    "is not on it. Carry on with it now."
)

#: How either of the two ends.
WHEN_DONE = " When it is done, end your reply with this line:\nGoal: met"

#: What follows the note that sends the agent back to an item the app added.
IF_DONE_ALREADY = " If it is done already, reply with only this line:\nGoal: met"

_DO_OR_SAY_MET = (
    "If the user's request, or a plan they approved, asks for something that is not done, do it "
    "now. If nothing they asked for is missing, reply with only this line:\nGoal: met"
)
MET_BUT_NOT_DONE = (
    f'{NOTE_PREFIX} Your reply says the goal is met and also says: "{{what}}". {_DO_OR_SAY_MET}'
)
#: What the app says of a file that the reply names and that does not hold the work.
NOT_FOUND = "Not found from the project folder, or empty"
MET_BUT_NOT_FOUND = (
    f'{NOTE_PREFIX} Your reply says the goal is met and also says: "{{what}}". {NOT_FOUND}: '
    f"{{gone}}. {_DO_OR_SAY_MET}"
)
MET_BUT_SHORT = (
    f"{NOTE_PREFIX} Your reply says the goal is met, and these steps are marked done though your "
    f"last answer about them was not a yes that a check backs:\n{{short}}\n{_DO_OR_SAY_MET}"
)
MET_BUT_NEVER_MADE = (
    f"{NOTE_PREFIX} Your reply says the goal is met, but this change came back unrun and was not "
    f"made after that: {{what}}. {_DO_OR_SAY_MET}"
)
NAMED_NOT_DONE = f'{NOTE_PREFIX} Your reply says: "{{what}}". {_DO_OR_SAY_MET}'

_BLOCKED = (
    " Blocked is only for what cannot be done from here: set an item that waits for a go-ahead "
    "you already have back to in_progress and do it."
)

#: The reason on an item the app adds for a need the list did not hold.
NEEDS_USER_NOTE = "The agent said it needs you for this"
#: The same for what comes without the user (TD-5607), when nothing in the app wakes the agent.
WRITE_WHEN_READY = "Write to me when it is finished."
#: Why the ending names a file that a change was to write.
NEVER_MADE = "This change came back unrun and was never made"
#: What the ending names when no reply said how the goal stands.
NO_ANSWER = "The agent did not say whether the goal is met"
#: What goes on the list when the reply does not say what is missing.
STILL_MISSING = "Finish what is still missing from the goal"
AN_ANSWER = "An answer from the user"
#: And one that says only that it waits.
COMES_BY_ITSELF = "Something that comes by itself"

#: What the model says of older work that the user's message does not ask for.
NOT_ASKED_FOR = "Not asked for"
#: What it says when the reply only sounded like work that is still to come.
NOTHING_NOW = "Nothing to do now"
#: Why a reply is withdrawn that says nothing to the person: the one before it stands.
FOR_THE_APP = frozenset({"not_asked_for", "goal_met", "nothing_to_do", "nothing_new"})


def _plan_part(plan: str) -> str:
    return f"\n\n{_PLAN}{plan.strip()}\n" if plan else ""


def _against(plan: str, where: str = "below") -> str:
    if not plan:
        return "the user's request and your goal"
    return f"the user's request, the plan they approved ({where}, step by step) and your goal"


def _name(item: TaskListItem) -> str:
    words = {"blocked": "blocked", "dropped": "reason"}.get(item.status)
    why = f" ({words}: {item.note or 'no reason given'})" if words else ""
    return f'"{item.content}"{why}'


def _names(items: Sequence[TaskListItem]) -> str:
    names = "; ".join(_name(item) for item in items[:_NAMED])
    return names + (f"; and {len(items) - _NAMED} more" if len(items) > _NAMED else "")


def ask_user_once(what: str, older: Sequence[TaskListItem]) -> str:
    """The question after the first "Goal: needs the user, *what*" of a turn. *older* are the
    unfinished steps from before the user's message that are not this job's."""
    note = _ASK_BESIDE_OLDER if older else ASK_USER_ONCE
    return note.format(what=what or "you did not say what", older=_names(older))


def not_met_beside(what: str, older: Sequence[TaskListItem]) -> str:
    """The question after the first "Goal: not met, *what*" while *older* are open."""
    return NOT_MET_BESIDE_OLDER.format(what=what or "you did not say what", older=_names(older))


def waiting_words(goal: GoalCheck | None, items: Iterable[TaskListItem]) -> str:
    """All that the agent says it waits for."""
    steps = [item.waits_for or "" for item in items if item.status == "blocked"]
    return " ".join([*steps, goal.reason or "" if goal is not None and goal.waits else ""])


def _gives(older: Sequence[TaskListItem]) -> str:
    waits = any(item.status == "blocked" for item in older)
    return ", or gives what a blocked step waits for" if waits else ""


def _older_part(older: Sequence[TaskListItem], named: Sequence[TaskListItem]) -> str:
    """The steps from before the message, those that it seems to name (*named*) first. Whether
    it asks for them is for the agent to say: the words of a step are also in "not yet"."""
    if not older:
        return ""
    names = "; ".join(f'"{item.content}"' for item in named[:_NAMED])
    seems = f" That message seems to name {names}." if named else ""
    steps = [*named, *(item for item in older if item not in named)]
    return (
        f"\nStill open from before the user's message: {_names(steps)}.{seems} Read that message "
        f"again to its end. If any part of it asks for this work too{_gives(older)} "
        '("and then finish the rest", "continue"), it belongs to this job: start on it now with '
        "tools and finish it before you end, and mark it done in your list, also when it is done "
        "already. If no part of it does, if it says to leave this or to wait, or if it means "
        "something else by those words, leave the steps on the list as they are: steps from before "
        "the message that are still open or wait do not count for this answer."
    )


def unclear_text(missing: str) -> str:
    """How the job that this one goes on with ended; *missing* is what it left, or ""."""
    left = (
        f'Its last reply said that this was missing: "{missing}"'
        if missing
        else ("Its last reply did not say whether the goal is met")
    )
    return f'The job this goes on with ended without a clear "Goal: met". {left}.'


def short_steps(short: Mapping[str, str]) -> str:
    """Every step that stayed done though it fell short, with its reason, one to a line."""
    return "\n".join(f'- "{name}": {why}' for name, why in short.items())


def short_reason(short: Mapping[str, str]) -> str:
    """The same on one line, as the record of an answer takes it."""
    said = "; ".join(f'"{name}": {why}' for name, why in short.items())
    return keep_start(said, _WHAT_CHARS, "")


def _short_part(short: Mapping[str, str] | None) -> str:
    if not short:
        return ""
    return (
        "\nMarked done, though your last answer about it was not a yes that a check backs:\n"
        f"{short_steps(short)}\nTake each into the comparison: if what fell short is still "
        "missing from what was asked for, the goal is not met."
    )


def pinned_unclear(missing: str) -> str:
    """The line each request of a turn that goes on with such a job ends with."""
    return (
        f"{NOTE_PREFIX} {unclear_text(missing)} The user's message goes on with that job: compare "
        "the work with what they asked for, and do now what is still missing."
    )


def _unclear_part(missing: str | None) -> str:
    return "" if missing is None else f"\n{unclear_text(missing)} That belongs to this job too."


def _checks_part(checks: Sequence[LeftCheck]) -> str:
    if not checks:
        return ""
    names = "; ".join(f"`{check.command}` ({check.reason})" for check in checks)
    return (
        f"\nNot passed when the last job ended, and not run since: {names}. Run each now so that "
        f"its own exit code shows{unless_twice(checks)}. If one still fails and the user's message "
        "means that work too, fix what it finds; if not, tell the user in one line what does not "
        "work."
    )


def _dropped_part(dropped: Sequence[TaskListItem]) -> str:
    if not dropped:
        return ""
    return (
        f"\nDropped in this turn: {_names(dropped)}. If the user's request asks for any of it, do "
        "it now with tools and tick it off. What another step covers, or nobody asked for, stays "
        "dropped."
    )


def pinned_dropped(dropped: Sequence[TaskListItem]) -> str:
    """The line the first request ends with when "continue" finds only dropped steps."""
    return (
        f"{NOTE_PREFIX} Nothing is open in this chat. The last job dropped: {_names(dropped)}. "
        "Whether the user's message means any of it is yours to decide."
    )


def _rules_part(rules: bool) -> str:
    """The rules stand in the same message, above the note (``todo_loop.with_rules``)."""
    if not rules:
        return ""
    return " The user's rules above count too: where the work breaks one, put that right first."


def review_part(
    plan: str,
    older: Sequence[TaskListItem] = (),
    *,
    named: Sequence[TaskListItem] = (),
    blocked: bool = False,
    unclear: str | None = None,
    short: Mapping[str, str] | None = None,
    checks: Sequence[LeftCheck] = (),
    dropped: Sequence[TaskListItem] = (),
    rules: bool = False,
    sent_on: bool = False,
) -> str:
    """What a review round's note ends with: the comparison that ends the round.

    *plan* is the approved plan this turn carries out, *older* the unfinished steps from
    before the user's message that are not this job's, *named* those of them that the
    message seems to name, *unclear* what the job it goes on with left without a clear end, *short*
    the steps that stayed done though they fell short, *checks* the ones the last job left and this
    one did not run, *dropped* the steps this turn took off, *rules* whether the chat has
    rules of the user's (TD-5597). *sent_on*: the turn's report goes to
    somebody outside the chat (``turn_report.py``).
    """
    return (
        f"{_older_part(older, named)}{_unclear_part(unclear)}{_short_part(short)}"
        f"{_checks_part(checks)}{_dropped_part(dropped)}\n"
        f"Before you end the turn, compare the work as it is now with {_against(plan)}. "
        f"{_GO_AHEAD}{_BLOCKED if blocked else ''}{_rules_part(rules)}{_plan_part(plan)}\n"
        f"{_answer(sent_on)}"
    )


def ask_again(plan: str, *, sent_on: bool = False) -> str:
    """The note after a reply that does not say whether the goal is met."""
    return (
        f"{NOTE_PREFIX} Your reply does not say whether the goal is met. Compare the work as it "
        f"is now with {_against(plan, 'above')}.\n{_answer(sent_on)}"
    )


def question(
    plan: str,
    older: Sequence[TaskListItem] = (),
    *,
    named: Sequence[TaskListItem] = (),
    unclear: str | None = None,
    short: Mapping[str, str] | None = None,
    checks: Sequence[LeftCheck] = (),
    rules: bool = False,
    sent_on: bool = False,
    replied: bool = True,
) -> str:
    """The comparison for a turn that worked and never touched the list, and for a job of one
    step. *replied*: a reply of the turn stands before it."""
    also = " and with the plan they approved (below), step by step" if plan else ""
    return (
        f"{NOTE_PREFIX} Before you end, compare the work as it is now with what the user's latest "
        f"message asks for{also}. {_GO_AHEAD}{_older_part(older, named)}{_unclear_part(unclear)}"
        f"{_short_part(short)}{_checks_part(checks)}{_rules_part(rules)}{_plan_part(plan)}\n"
        f"{_answer(sent_on, replied=replied)}"
    )


def older_question(older: Sequence[TaskListItem], plan: str, *, unclear: str | None = None) -> str:
    """Whether the user's message asks for the work that is open from before it."""
    names = [_names(older)] if older else []
    if unclear:
        names.append(f'"{unclear}" (missing when an earlier job ended)')
    if plan:
        names.append("the plan they approved (below)")
    shown = f"\n\nThe plan they approved:\n{plan.strip()}\n\n" if plan else " "
    return (
        f"{NOTE_PREFIX} This chat still has open work from before the user's latest message: "
        f"{' and '.join(names)}.{shown}If that message asks for any of it{_gives(older)}, start "
        "on it now with tools: "
        "a reply that only says what you will do next does not do it. Mark a step that is done "
        "already as done in your list first. If the message asks for none of it, reply with only "
        f"this line:\n{NOT_ASKED_FOR}"
    )


def promise_question(unrun: str = "", running: Sequence[str] = ()) -> str:
    """After a turn that changed nothing and only said what comes next, or whose *unrun*
    commands came back for want of a goal. *running* are the background commands that go on
    after the turn (TD-5602)."""
    if unrun:
        return (
            f"{NOTE_PREFIX} Not run, because no goal is written: {unrun}. If the user's message "
            "asks for what this does, write the goal with task_list and run it. If your answer "
            "stands without it, say so in one line."
        )
    after = "Nothing runs after a turn ends."
    if running:
        after = f"If it has to wait for {' or '.join(running)}, call wait_for now."
    return (
        f"{NOTE_PREFIX} You ended the turn by saying what you will do next, and nothing changed in "
        f"it. {after} If the user's message asks for that work, do it now "
        "with tools. If it asked only for an answer, an explanation or a plan, or said not to "
        f"change anything, reply with only this line:\n{NOTHING_NOW}"
    )


def _numbered(steps: Sequence[tuple[int, TaskListItem]]) -> str:
    """The steps with their numbers on the list."""
    return "; ".join(f"{n}. {_name(item)}" for n, item in steps)


def left_out_question(steps: Sequence[tuple[int, TaskListItem]]) -> str:
    """About the open steps that are the app's: it opened them again, or kept them when a
    later list of the agent's left them out."""
    return (
        f"{NOTE_PREFIX} You ended the turn while steps are open that the app opened again, or that "
        f"your last list left out: {_numbered(steps)}. Tick each one off with task_list. "
        "If a finished step covers it, mark it done and name that step in note. If it is no longer "
        "wanted, mark it dropped with the reason in note. If it is still to do, do it now. If "
        "nothing the user asked for is missing, they can also stay open as they are, and you reply "
        "with only this line:\nGoal: met"
    )


def answered_question(steps: Sequence[tuple[int, TaskListItem]]) -> str:
    """About blocked steps, when the person has written since they were blocked."""
    return (
        f"{NOTE_PREFIX} These steps are blocked, and the user has written since: "
        f"{_numbered(steps)}. Read the user's messages again. If they give what a step waits for, "
        "do what is left of it. Mark each step that is done as done with task_list first, also one "
        "that was done already. If a step still waits for something, send it blocked again and say "
        "in note what it still waits for. Once each of them is marked done or still waits, and "
        "nothing else the user asks for now is missing, reply with only this line:\n"
        "Goal: met"
    )


# ── Reading the answer ───────────────────────────────────────────────────

_MARK = rf"[\s>*_`#\"'\u2018\u2019\u201c\u201d\u2022{SIGNS}\-\u2013\u2014]"
#: Marks before a line's first word, on that line.
_START = rf"^(?:(?!\n){_MARK}){{0,20}}"
#: Between a label and its word, on one line.
_GAP = rf"[*_`]*:(?:(?!\n){_MARK}){{0,20}}"
_SAID = re.compile(
    # It begins a line, or stands behind another sentence: "The site is ready. Goal: met".
    rf"(?:{_START}|(?<=[.!?:;)\u2026])[ \t]+[*_`]{{0,3}})"
    rf"(?:goal{_GAP}(?:(?P<not_met>(?:not|partially)\s+met)"
    r"|(?P<needs_user>needs\s+the\s+user)|(?P<waiting>waiting)|(?P<met>met))\b"
    # Other words for "Goal: met", with nothing beside them.
    r"|(?P<same>goal\s+met|the\s+goal\s+is\s+met"
    rf"|goal{_GAP}(?:achieved|completed|done)|objetivo{_GAP}cumplido"
    rf"|ziel{_GAP}erreicht)(?=[^\w\n?]*$))"
    r"(?P<rest>[^\n]*)",
    re.IGNORECASE | re.MULTILINE,
)
#: Words that take something away from the whole, or from what is done.
_NOT_ALL = (
    r"(?:not|never|no|only|but|except|without|almost|nearly|mostly|half|part|parts|rest|main|"
    r"basic|first|last|next|other|others|most|some|will|would|should|could|can|may|might|must|be|"
    r"to|needs?|gets?|still|until)"
)
#: "It", "all of it", "the whole page": what is said to be done.
_ALL = (
    r"(?:it|this|that|they|everything(?:\s+you\s+asked\s+for)?"
    r"|(?:all|both|the)(?:\s+of\s+(?:it|them|the))?"
    rf"(?:\s+(?!{_NOT_ALL}\b)[\w./-]+){{0,3}})"
)
_IS = r"(?:\s+(?:is|are|was|were|has\s+been|have\s+been))"
_DONE = (
    r"(?:(?:done|finished|completed?|ready|there|in\s+place|built|written|made|fixed|saved|tested|"
    r"checked|verified|working|live)"
    r"(?:\s+(?:now|as\s+(?:you\s+)?(?:asked|requested|planned)|and\s+(?:tested|checked|works)))?)"
)
#: What may stand beside "met" and adds nothing to it: that nothing is missing, that the
#: checks passed, that the work is done.
_CLAUSE = re.compile(
    r"(?:there\s+(?:is|was)\s+)?nothing(?:\s+else)?"
    r"(?:(?:\s+(?:is|was))?(?:\s+still)?\s+"
    r"(?:missing|open|left(?:\s+(?:to\s+do|open))?|to\s+do|asked\s+for))?"
    r"|(?:(?:all|the|every)\s+)*(?:\d+\s+)?(?:tests?|checks?|builds?)(?:\s+(?:are|is|have|has))?"
    r"(?:\s+all)?\s+(?:pass(?:es|ed|ing)?|green)"
    r"|(?:everything|all)\s+(?:is\s+)?pass(?:es|ed)|(?:it|everything)\s+works"
    rf"|(?:{_ALL}{_IS}?\s+)?(?:now\s+|all\s+)?{_DONE}",
    re.IGNORECASE,
)
#: Between two of them.
_BETWEEN = re.compile(r"[^\w\s'\u2019/-]+|\n|\s-\s|\band\b", re.IGNORECASE)
#: The name of a file or folder, without the full stop after it: "in progress." has none. Nor
#: is one what begins with two slashes: Windows asks another computer for it.
_PATH = r"[`'\"]?(?![/\\]{2})(?=\S*\w)(?=[\w~-]*(?:[/\\]|\.+[\w~/\\-]))(?:\.*[\w~/\\-])+[`'\"]?"
#: Where a file was saved. Longer work goes there and the reply names it (TD-5557), so on
#: the line about the goal it is not a part that is still to do.
_SAVED_AT = re.compile(
    r"\b(?:(?P<is>(?:it|everything|files?|pages?|documents?|reports?)\s+(?:is|are))"
    r"|saved|written|stored)\s+(?:in|into|to|as|at|under)\s+"
    r"(?:the\s+(?:project|workspace)"
    rf"(?:\s+(?:in|as|at|under)\s+(?P<below>{_PATH}))?|(?P<file>{_PATH}))",
    re.IGNORECASE,
)
#: Marks before what is missing. One that begins a name is part of it: ``.env``,
#: ``--dry-run``, ``*.css``, ``_index.html``.
_LEAD = re.compile(r"^(?:[\s:,;\u2013\u2014]|[.-]+(?=\s|$)|\*+(?!\.\w|[/*])|_(?=[^_]*_(?:\W|$)))+")
#: The forms sent back as they were given state nothing. Such a one stands in < > as a whole
#: and has more than one word: "<title>" is a tag.
_UNFILLED = re.compile(r"\W*<[^<>\n]*\s[^<>\n]*>\W*")
_UNFILLED_OLD = re.compile(r"<\s*what\b", re.IGNORECASE)
_WHAT_CHARS = 500


def _clean(text: str) -> str:
    """*text* on one line, without the marks around it and its last full stop."""
    line = " ".join(_LEAD.sub("", text).split()).rstrip(" .*_")
    # A code mark without its partner goes: "`npm test` fails" keeps both.
    return keep_start(line.strip("`") if line.count("`") % 2 else line, _WHAT_CHARS, "")


def _adds_nothing(text: str) -> bool:
    """Whether *text* says no more than "met": that nothing is missing, that it is done, and
    in which file."""
    said = _SAVED_AT.sub(lambda at: f"{at['is']} there" if at["is"] else "saved", text)
    parts = (part.strip() for part in _BETWEEN.split(said))
    return all(_CLAUSE.fullmatch(part) for part in parts if re.search(r"\w", part))


def _is_empty(text: str) -> bool:
    """Whether *text*, said of what is not done, names nothing: "none", "nothing is missing".
    An item that names a file is something: "The report is saved as report.pdf" (TD-5557)."""
    if _SAVED_AT.search(text):
        return False
    return _NONE.fullmatch(text) is not None or _adds_nothing(text)


def _names_nothing(line: str) -> bool:
    """Whether *line* is an empty "Not done" part, or a line of one: "Not done: none"."""
    part = _EMPTY_PART.match(line)
    return _is_empty(part["rest"] if part else _BULLET.sub("", line))


def _leaves_nothing(below: Sequence[str]) -> bool:
    """Whether the lines below "Goal: met" name nothing as not done. A sentence there may say
    in which file the work is, but not under a heading, "Still open:"."""
    headed = any(map(_EMPTY_PART.match, below))
    return all(_names_nothing(line) or (not headed and _adds_nothing(line)) for line in below)


def is_form(rest: str) -> bool:
    """Whether *rest* is the form as the agent was given it, with nothing filled in."""
    said = rest.lstrip(" ,")
    return _UNFILLED.fullmatch(said) is not None or _UNFILLED_OLD.search(said) is not None


def _goal_line(reply: str) -> re.Match[str] | None:
    """The line about the goal that ends *reply*: its last line with a word on it, or one
    that says only "not met", "needs the user" or "waiting" and has what is missing below it.
    Below "met" may stand that nothing is missing: "Done.", "Not done: nothing"."""
    line = next(reversed(list(_SAID.finditer(reply))), None)
    if line is None:
        return None
    before = reply[reply.rfind("\n", 0, line.start("rest")) + 1 : line.start()]
    if re.search(r"\w", before) and re.match(r"[*_`]*\s+\w", line["rest"]):
        return None  # "See the notes. Goal: met the team on Monday"
    below = [text for text in reply[line.end() :].split("\n") if text.strip()]
    if not any(re.search(r"\w", text) for text in below):
        return line
    if (line["met"] or line["same"]) and _leaves_nothing(below):
        return line
    needs = line["not_met"] or line["needs_user"] or line["waiting"]
    bare = needs and not re.search(r"\w", line["rest"])
    whole = _entries(reply[line.end() :].split("\n"), begun=False) == below
    return line if bare and whole else None


def read_goal(reply: str) -> GoalSaid | None:
    """What the last line of *reply* says about the goal, or None.

    Only the fixed forms count, in any case and with or without markdown: "Goal: finish
    the checkout page" says nothing about how far the work is, and a goal line further up
    is part of what the reply is about. "Met" with more on its line carries that text,
    unless it says that nothing is missing.
    """
    line = _goal_line(reply)
    if line is None or is_form(line["rest"]):
        return None
    rest = line["rest"]
    if line["not_met"] or line["needs_user"] or line["waiting"]:
        what = _clean(rest) or _clean(reply[line.end() :])
        state: GoalState = "not_met" if line["not_met"] else "needs_user"
        return GoalSaid(state, what, waits=line["waiting"] is not None)
    if rest.strip() == "?":
        return None
    return GoalSaid("met", "" if _adds_nothing(rest) else _clean(rest))


_FENCE = re.compile(r"^[ \t]*(?:`{3,}|~{3,})[^\n]*$", re.MULTILINE)
_RULE = re.compile(r"\s*(?:[-*_]\s*){3,}")
#: A line that begins as the goal line does and was cut off: "Goal: not m".
_PARTIAL = re.compile(
    rf"(?:{_START}goal\b|(?<=[.!?:;)\u2026])[ \t]+[*_`]{{0,3}}goal{_GAP})[^\n]*\Z",
    re.IGNORECASE | re.MULTILINE,
)


def _belongs(line: str) -> bool:
    """Whether *line*, which stands directly above a goal line, belongs to it: a rule or an
    empty line does, and so does an older answer, "Goal: not met, the photo"."""
    if not re.search(r"[\w`~|]", line):
        return True
    said = _SAID.match(line)
    return said is not None and (not said["met"] or _adds_nothing(said["rest"]))


def _with_lines_above(reply: str, start: int) -> int:
    """Where the goal line at *start* begins with all that belongs to it above it."""
    while start:
        end = len(reply[:start].rstrip())
        above = reply.rfind("\n", 0, end) + 1
        if not end or reply.find("\n", end, start) < 0:
            return start if end else 0
        if not _belongs(reply[above:end]):
            return start
        start = above
    return start


def goal_span(reply: str) -> tuple[int, int, str] | None:
    """What of *reply* is the line that :func:`read_goal` reads (TD-5607): where it begins and
    ends, with the marks and the older answers above it that belong to it, and the words
    behind "met" that are for the person: "Goal: met, but the form sends no mail yet".

    The app asks for a line of its own. One behind a sentence, or in a code block, belongs to
    the text it stands in (TD-5612)."""
    line = _goal_line(reply)
    if line is None or not _alone(reply, line.start()):
        return None
    words = ""
    if line["met"] and not _adds_nothing(line["rest"]) and not is_form(line["rest"]):
        if re.match(r"[*_`]*\s*\w", line["rest"]):
            return None  # "Goal: met by Ana in minute 80" is a line of the report
        words = _LEAD.sub("", line["rest"]).strip()
        words = words[:1].upper() + words[1:]
    return _with_lines_above(reply, line.start()), len(reply), words


def _alone(reply: str, at: int) -> bool:
    """Whether what begins at *at* begins a line of *reply* itself, not of a code block."""
    if re.search(r"\w", reply[reply.rfind("\n", 0, at) + 1 : at]):
        return False
    return len(_FENCE.findall(reply[:at])) % 2 == 0


def is_goal_alone(line: str) -> bool:
    """Whether *line* is an answer such as "Goal: met" and nothing else, whatever its marks.
    What is missing, "Goal: not met, the photo", is for the person."""
    said = _goal_line(line)
    return said is not None and not re.search(r"\w", line[: said.start()] + said["rest"])


def report_below_goal(reply: str) -> int | None:
    """Where the report begins in a *reply* whose first line is the answer about the goal and
    nothing else (TD-5607), or None when there is no such line or no report below it. The app
    reads the end of a reply only, so this line is for nobody."""
    lines = reply.split("\n")
    first = next((n for n, line in enumerate(lines) if line.strip()), len(lines))
    if first == len(lines) or not is_goal_alone(lines[first].strip()):
        return None
    ends = _goal_line(reply)  # "Goal: not met" and below it what is missing: one answer
    if ends is not None and ends.start() < sum(len(line) + 1 for line in lines[: first + 1]):
        return None
    begins = first + 1
    while not lines[begins].strip() or _RULE.fullmatch(lines[begins]):
        begins += 1
    return sum(len(line) + 1 for line in lines[:begins])


def goal_line_begins(reply: str) -> int | None:
    """Where the line about the goal that ends *reply* begins, or None."""
    line = _goal_line(reply)
    return line.start() if line is not None else None


def partial_goal_line(reply: str) -> int | None:
    """Where the goal line begins that the end of *reply* cut off, or None."""
    line = _PARTIAL.search(reply)
    if line is None or "?" in line.group() or not _alone(reply, line.start()):
        return None
    return _with_lines_above(reply, line.start())


def saved_files(reply: str) -> list[str]:
    """The files that *reply* says the work is in, from its line about the goal on."""
    found = (at["file"] or at["below"] or "" for at in _SAVED_AT.finditer(goal_line(reply)))
    return list(dict.fromkeys(name for at in found if (name := at.strip("`'\""))))


def met_without(reply: str, gone: Sequence[str]) -> GoalSaid:
    """The "met" of *reply* when the files *gone* that it names are not there: then what it
    says of them counts."""
    line = _goal_line(reply)
    words = _clean(reply[line.start("rest") :]) if line is not None else ""
    return GoalSaid("met", words, keep_start(", ".join(gone[:_NAMED]), _WHAT_CHARS, ""))


def not_found(said: GoalSaid) -> str:
    """Why such a job is not called checked, as the record of an answer takes it."""
    return keep_start(f'{NOT_FOUND}: {said.gone} ("{said.what}")', _WHAT_CHARS, "")


def clean_met(said: GoalSaid, reply: str) -> bool:
    """Whether *said*, read from *reply*, is "Goal: met" with nothing named as not done."""
    return said.state == "met" and not said.what and not_done_part(reply) is None


def _only(reply: str, line: str) -> bool:
    """Whether *reply* is *line* and nothing else, whatever its case, marks or full stop."""
    return re.sub(r"[\W_]+", " ", reply).strip().casefold() == line.casefold()


def only_met(reply: str) -> bool:
    """Whether *reply* says that the goal is met, and beside that at most that nothing is
    not done: it is for the app. Where a file was saved is for the person."""
    if _SAVED_AT.search(reply):
        return False
    line = _goal_line(reply)
    above = reply[: line.start()].split("\n") if line is not None else []
    if any(re.search(r"\w", text) and not _EMPTY_PART.match(text) for text in above):
        return False
    return read_goal(reply) == GoalSaid("met") and not_done_part(reply) is None


def goal_line(reply: str) -> str:
    """The part of *reply* that :func:`read_goal` reads."""
    line = _goal_line(reply)
    return reply[line.start() :] if line is not None else ""


def asks_for_goal(note: str) -> bool:
    """Whether *note*, one of the app's, asks for the goal line: it ends with it."""
    return note.rpartition("\n")[2].startswith("Goal: ")


def without_goal_line(reply: str) -> str:
    """*reply* for somebody outside the chat: without the line the app asked for.

    More words on a "met" line are about the work, so they stay.
    """
    line = _goal_line(reply)
    if line is None:
        return reply.strip()
    rest = _LEAD.sub("", line["rest"]) if line["met"] else ""
    rest = rest if re.search(r"\w", rest) else ""
    kept = f"{reply[: line.start()]}{rest}{reply[line.end() :]}"
    return re.sub(r"\n{3,}", "\n\n", kept).strip()


def _sentences(text: str) -> list[str]:
    """The sentences and lines of *text*, without case, marks or full stops."""
    found = (" ".join(re.findall(r"\w+", part)) for part in re.split(r"[.!?:;\n]", text))
    return [part.casefold() for part in found if part]


def needs_user_again(reply: str, before: str) -> bool:
    """Whether *reply* is only "Goal: needs the user, X", and *before* ended with one too."""
    said, was = read_goal(reply), read_goal(before)
    if said is None or was is None or not said.state == was.state == "needs_user":
        return False
    return not without_goal_line(reply)


def says_nothing_new(reply: str, before: str, notes: str) -> bool:
    """Whether the person has read all of *reply* already, a goal line at its end aside.

    It says the same as *before*, the reply that stands before it, or holds nothing but
    sentences of *notes*, what the app wrote since. A line that is only for the app is an
    answer, however often it comes.
    """
    said = _sentences(without_goal_line(reply))
    if not said:
        return False
    return said == _sentences(without_goal_line(before)) or set(said) <= set(_sentences(notes))


#: A part of a reply that says what was not done: a heading, or words before a colon.
_NOT_DONE = re.compile(
    rf"{_START}not\s+(?:yet\s+)?done(?:\s+yet)?(?:\s*/\s*\w+)?"
    r"(?:[ \t]*[*_`]*[ \t]*:(?P<rest>[^\n]*)|[ \t*_`#]*$)",
    re.IGNORECASE | re.MULTILINE,
)
_NONE = re.compile(r"\W*(?:none|no|n/?a)?\W*", re.IGNORECASE)
#: The heading of such a part, when nothing stands under it: "Still open: none".
_EMPTY_PART = re.compile(
    rf"{_START}(?:(?:what\s+is\s+)?(?:not|still)\s+(?:yet\s+)?)?"
    r"(?:done|open|missing|left(?:\s+to\s+do)?|to\s+do|remaining)(?:\s+yet)?"
    r"[ \t]*[*_`]*[ \t]*:(?P<rest>[^\n]*)$",
    re.IGNORECASE,
)
_BULLET = re.compile(r"^\s*(?:[-*\u2022]|\d+[.)])\s+")
_HEADING = re.compile(r"^\s*(?:#{1,6}\s|\*\*[^*\n]+(?:\*\*\W*$|:\*\*|\*\*:))")


#: Plain words for work that is still to do: "The export is not implemented yet." Of what is
#: not there only words for making it: "is not ready yet" may say how the page behaves.
_MADE = r"(?:implemented|built|written|coded|programmed)"
_NOT_MADE = re.compile(
    r"(?<!that\s)(?<!which\s)\b(?:"
    rf"(?:is|are|has|have)(?:n['\u2019]t|\s+not)\s+(?:been\s+)?{_MADE}\s+yet"
    rf"|(?:is|are|has|have)\s+(?:still\s+not|not\s+yet)\s+(?:been\s+)?{_MADE}"
    rf"|still\s+(?:needs?|has|have)\s+to\s+be\s+{_MADE}"
    r"|(?:a[u\u00fa]n|todav[i\u00ed]a)\s+no\s+(?:est[a\u00e1]n?|se\s+han?|han?\s+sido)\s+"
    r"(?:implementad|constru[i\u00ed]d|escrit|programad)[ao]s?"
    r"|faltan?\s+(?:por\s+)?(?:implementar|programar|escribir)"
    # Or it is there and not right: "The total is still wrong." Not "It still fails": as a
    # step on the list that says nothing.
    r"|(?<!\bit\s)(?<!\bthis\s)(?<!\bthey\s)(?:(?:is|are)\s+still\s+"
    r"(?:wrong|incorrect|broken|failing)"
    r"|still\s+(?:fails?|do(?:es)?(?:n['\u2019]t|\s+not)\s+(?:work|pass)))"
    r"|siguen?\s+(?:mal|fallando|rot[ao]s?|sin\s+funcionar)"
    r"|(?:a[u\u00fa]n|todav[i\u00ed]a)\s+(?:fallan?|no\s+funcionan?|est[a\u00e1]n?\s+mal))\b",
    re.IGNORECASE,
)
#: The same without "yet", where the reply names a next step.
_UNMADE = re.compile(rf"\b(?:is|are)(?:n['\u2019]t|\s+not)\s+{_MADE}\b", re.IGNORECASE)
_NEXT_STEP = re.compile(r"\bnext\s+steps?\b", re.IGNORECASE)
#: With one of these a sentence says when something happens, or why it did.
_TELLS = re.compile(
    r"\b(?:if|when|while|until|unless|because|whether|si|cuando|mientras|hasta|porque)\b",
    re.IGNORECASE,
)
#: What stands in front of such words when they tell of an old fault, or of what a text
#: says: "I fixed the bug where the total", "The README says that payments" (TD-5605).
_TELLS_OF = re.compile(
    r"\b(?:(?:fix|repair|correct|solv|resolv|clos|mend|remov)(?:ed|es|s)"
    r"|arregl[\u00e9o]|corr[ie]g[i\u00ed\u00f3]\w*|solucion[\u00e9o]|resolv[i\u00ed]\w*|repar[\u00e9o])\b"
    r"[^,;]*\b(?:where|that|which|whose|donde|que)\b(?:(?!\bbut\b|\bpero\b)[^,;])*$"
    r"|\b(?:readme|docs?|documentation|changelog|comments?|notes?|\S+\.(?:md|txt|rst))\s+(?:now\s+|ahora\s+)?"
    r"(?:says?|states?|notes|mentions?|explains?|tells?|dicen?|explican?|menciona)\b"
    r"(?:(?!\bbut\b|\bpero\b)[^,;])*$",
    re.IGNORECASE,
)
#: And behind them, when it is as the person wanted it, or another's fault.
_AS_WANTED = re.compile(
    r"^(?:\s+\w+)?,?\s+(?:as\s+(?:you\s+)?(?:asked|said|wanted|requested|agreed)"
    r"|on\s+purpose|by\s+design|at\s+your\s+request|so\s+(?:i|we)\s+work(?:ed)?\s+around"
    r"|como\s+(?:me\s+)?(?:pediste|dijiste|quer[i\u00ed]as|ped[i\u00ed]as|acordamos)|a\s+prop[o\u00f3]sito)\b",
    re.IGNORECASE,
)
_FENCED = re.compile(r"^[ \t]*(`{3,}|~{3,}).*?(?:^[ \t]*\1|\Z)", re.MULTILINE | re.DOTALL)
_QUOTED = re.compile(r"^\s*>.*|`[^`]+`|\"[^\"]+\"|\u201c[^\u201d]+\u201d|\u00ab[^\u00bb]+\u00bb")


def _not_made(reply: str) -> str | None:
    """The first sentence of *reply* that says something is still to be made or put right."""
    text = _FENCED.sub("", reply)
    goes_on = _NEXT_STEP.search(text) is not None
    for sentence in re.split(r"(?<=[.!?])\s+|\n", text):
        said = _QUOTED.sub("it", sentence)
        if _TELLS.search(said):
            continue
        found = [*_NOT_MADE.finditer(said), *(_UNMADE.finditer(said) if goes_on else ())]
        for words in found:
            before, behind = said[max(0, words.start() - 200) : words.start()], said[words.end() :]
            if not (_TELLS_OF.search(before) or _AS_WANTED.match(behind[:80])):
                return _clean(_BULLET.sub("", sentence))
    return None


def _entries(lines: Sequence[str], *, begun: bool) -> list[str]:
    """The lines of one part: its paragraph, or its list with or without gaps.

    *begun*: the part has text beside its heading, so a gap may end it.
    """
    found: list[str] = []
    gap = False
    for line in lines:
        if not line.strip():
            gap = begun or bool(found)
            continue
        if (gap and not _BULLET.match(line)) or _HEADING.match(line) or _SAID.match(line):
            break
        gap = False
        found.append(line)
    return found


def not_done_part(reply: str) -> str | None:
    """What *reply* names under "Not done", or says is not made or not right yet, or None.

    "None of the steps was carried out" is something; a line that says no more than
    "none", "no", "n/a" or that nothing is missing is not.
    """
    for match in _NOT_DONE.finditer(reply):
        beside = match["rest"] or ""
        below = _entries(reply[match.end() :].split("\n")[1:], begun=bool(_clean(beside)))
        lines = [_BULLET.sub("", line) for line in [beside, *below]]
        named = [_clean(line) for line in lines if not _is_empty(line)]
        if named:
            return keep_start("; ".join(named), _WHAT_CHARS, "")
    return _not_made(reply)


def not_asked_for(reply: str) -> bool:
    """Whether *reply* is the line that says the older work is not wanted, and only that."""
    return _only(reply, NOT_ASKED_FOR)


def nothing_to_do(reply: str) -> bool:
    """Whether *reply* is the line that says there is nothing to do now, and only that."""
    return _only(reply, NOTHING_NOW)


#: A whole message that plainly says to go on with the work the chat has. "ok", "yes"
#: and "do it" may answer something else, also in front of "continue", so they are not
#: here: the agent is asked. Nor is "adelante" alone, which is "go ahead". "It's finished.
#: Continue." is what the button of the card "Waiting" sends (TD-5602).
_WORK = r"(?:it|this|that|(?:the|your)\s+(?:plan|work|rest|job|task|list|(?:next\s+)?steps?))"
_GO_ON = re.compile(
    r"\W*(?:it(?:['\u2019]s|\s+is)\s+finished\W+)?"
    r"(?:(?:yes|please|and|now|just|then|thanks|thank\s+you)\W+)*"
    r"(?:(?:continue|go\s+on|keep\s+going|carry\s+on|resume|proceed)"
    rf"(?:\s+with\s+{_WORK}|\s+{_WORK}|\s+(?:from\s+)?where\s+you\s+(?:left\s+off|stopped))?"
    r"|go\s+ahead\s+with\s+(?:the|your)\s+(?:plan|work|rest|job|task|list|(?:next\s+)?steps?)"
    r"|finish\s+it|finish\s+(?:the|your)\s+(?:rest|list|remaining\s+(?:work|steps?|items?|tasks?)))"
    r"(?:\W+(?:please|then|now|thanks|thank\s+you))*\W*",
    re.IGNORECASE,
)


_TRABAJO = (
    r"(?:ell[oa]|es[oa]|est[oa]|l[oa]\s+dem[a\u00e1]s|lo\s+que\s+(?:falta|queda)|"
    r"(?:el|la|los|las|tu|tus)\s+"
    r"(?:plan|trabajo|resto|tarea|lista|(?:siguientes?\s+)?pasos?(?:\s+siguientes?)?))"
)
#: The same in Spanish (TD-5580).
_SIGUE = re.compile(
    r"\W*(?:(?:s[i\u00ed]|por\s+favor|y|ahora|entonces|(?:muchas\s+)?gracias)\W+)*"
    r"(?:(?:sig[au]e?|contin[u\u00fa][ae]|pros[i\u00ed]g(?:ue|a)|reanuda)(?:\s+adelante)?"
    rf"(?:\s+(?:con|en)\s+{_TRABAJO}|\s+(?:por\s+|desde\s+)?donde\s+"
    r"(?:lo\s+dejaste|te\s+quedaste|ibas|paraste))?"
    rf"|adelante\s+con\s+{_TRABAJO}"
    r"|(?:termina|acaba)\s+(?:el\s+resto|la\s+lista|lo\s+que\s+(?:falta|queda))"
    r"|term[i\u00ed]nal[oa]|ac[a\u00e1]bal[oa])"
    r"(?:\W+(?:por\s+favor|ahora|entonces|(?:muchas\s+)?gracias))*\W*",
    re.IGNORECASE,
)


_REST = re.compile(
    r"\b(?<!not\s)(?<!n't\s)(?<!n\u2019t\s)(?<!never\s)(?<!\bno\s)(?:finish|do|complete|make|build|write|fix|and|then|plus|also|"
    r"(?:continue|go\s+on|carry\s+on|work)\s+(?:with|on|through)|"
    r"termina|acaba|haz|completa|sigue\s+con|contin[u\u00fa]a\s+con|y|luego|despu[e\u00e9]s)\W+"
    r"(?:(?:then|also|finally|finish|do|complete|with|all(?:\s+of)?|luego|despu[e\u00e9]s|"
    r"tambi[e\u00e9]n|haz|termina|acaba|todos?|todas?)\W+)*"
    r"(?:the\s+rest(?!\s+of\b)|(?:the\s+)?rest\s+of\s+(?:the|your|my)\s+(?:list|steps?|plan|items?|tasks?|"
    r"work|job)|everything\s+else|(?:the\s+)?(?:other|remaining)\s+(?:\w+\s+)?(?:steps|items|"
    r"tasks|points|parts|ones)|(?:the\s+)?others(?!['\u2019])|whatever\s+is\s+(?:left|missing)|"
    r"what(?:'s|\u2019s|\s+is)\s+(?:left|missing)|el\s+resto|l[oa]s?\s+dem[a\u00e1]s|"
    r"lo\s+que\s+(?:falt[ae]|qued[ae])|l[oa]s\s+otr[oa]s(?:\s+pasos)?)\b"
    r"(?!\W+(?:\w+\s+)?(?:stays?|remains?|can|should|must|may|is|are|was|were|later|as\s+(?:it|they)|"
    r"tomorrow|se\s+queda|puede|est[a\u00e1]|son|ma\u00f1ana|m[a\u00e1]s\s+tarde)\b)",
    re.IGNORECASE,
)


def asks_for_the_rest(message: str) -> bool:
    """Whether *message*, beside what it names, asks for all the other open steps too:
    "Write the header and then finish the rest." (TD-5605)"""
    return _REST.search(message) is not None


def says_go_on(message: str) -> bool:
    """Whether the whole of *message* tells the agent to go on with the open work."""
    if is_answer(message):  # to what the chat held for the end (TD-5593)
        return True
    return any(words.fullmatch(message) is not None for words in (_GO_ON, _SIGUE))
