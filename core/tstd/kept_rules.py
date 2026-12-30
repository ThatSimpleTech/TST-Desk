"""What the user said once and holds for the whole chat (TD-5597).

"Never touch the css folder" stands in one message. Many steps later that message is
part of a summary, and what a summary says of it are the words of a model. So the
agent files such a sentence with ``task_list`` (``rules``), and every request ends with it
from then on, whole: in every mode of the to-do loop, for a helper too, before and after
any number of summaries. A rule is never shortened.

A rule is saved only when its words stand in something the user wrote in this chat, and then
as the user wrote them, with the whole sentence they stand in. A piece that leaves out the
sentence's "never" is refused (:mod:`tstd.rule_sentence`).

The Plan pane shows the rules under "You asked for". There the user
edits and removes them: what they write there needs no message. What they took back stays taken
back: an older message does not make a rule of it again, only a newer one. The agent takes a
rule back only with words of the user as well, from a message that is newer than the rule.

A rule blocks nothing. It is said to the agent, and to who compares the work at its end.

The newest ``task_list`` event is the copy on disk, as for the list and the goal.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import TYPE_CHECKING

from .app_goal import own_text, sent_by_app, words_of
from .branch_log import branch_events
from .chat_history_rows import typed_text
from .compaction import is_window_turn
from .compaction_text import is_summary, user_words
from .held_asks import answers_in
from .protocol import (
    DaemonEvent,
    LiftedRule,
    PlanReviewed,
    QuestionAnswered,
    TaskList,
    TodoLoop,
    TurnComplete,
    UserTurn,
)
from .provider import content_as_text
from .rule_sentence import find_piece, key_of, one_line

if TYPE_CHECKING:
    from .provider import ChatMessage
    from .session import Session

#: What heads the rules at the end of a request.
RULES_HEADER = "[Rules from the user, kept in view by TST Desk]"
_HOLD = (
    "They hold for everything done in this chat, and count before an older message that says "
    "otherwise."
)
_LIFT = (
    " When the user takes one back, send it as lifted with task_list, with their words for that."
)
_TAKEN_BACK = "The user took these back, so they hold no longer, whatever an older message says: "


def same_rule(one: str, other: str) -> bool:
    """Whether two texts are the same rule, whatever case, quotes and full stop they have."""
    return bool(key_of(one)) and key_of(one) == key_of(other)


def in_their_words(rule: str, said: Iterable[str]) -> str | None:
    """The place in *said*, what the user wrote, that *rule* repeats, as they wrote it and in
    whole words; None when its words stand nowhere."""
    piece = find_piece(rule, said)
    return piece.words if piece is not None else None


def _in_events(events: Sequence[DaemonEvent]) -> Iterator[str]:
    """What the user wrote in *events*, newest first: messages, answers to a question, also to
    one that the chat held for the end (TD-5593), and what they said to a plan."""
    for event in reversed(events):
        if isinstance(event, UserTurn):
            if event.from_app:  # the app began that turn (TD-5602)
                continue
            answers = answers_in(event.content)
            yield from words_of([event], lines=True) if answers is None else answers
        elif isinstance(event, QuestionAnswered):
            for answer in event.answers:  # an option they picked is their word too
                yield from filter(None, (answer.text, *answer.selected))
        elif isinstance(event, PlanReviewed) and event.feedback:
            yield event.feedback


def _in_messages(conversation: Sequence[ChatMessage]) -> Iterator[str]:
    """The same of the *conversation*, which may reach further back than the log."""
    for message in reversed(conversation):
        if is_summary(message):
            for said in user_words(content_as_text(message.content)).said:
                answers = answers_in(said.text)
                yield from [said.text] if answers is None else answers
        elif is_window_turn(message) and not sent_by_app(text := typed_text(message.content)):
            answers = answers_in(text)
            yield from [own_text(text)] if answers is None else answers


def wrote_since_goal(session: Session) -> bool:
    """Whether the user wrote something after the goal was written or changed last."""
    events = branch_events(session.event_log.all_events)
    for at in range(len(events) - 1, -1, -1):
        event = events[at]
        if isinstance(event, TodoLoop) and event.goal is not None:
            return any(_in_events(events[at + 1 :]))
    return True  # nobody knows when it was written


def said_by_user(session: Session, branch: Sequence[DaemonEvent] | None = None) -> list[str]:
    """Everything the user wrote on the *branch* the chat is on, as far as the chat has it."""
    events = branch_events(session.event_log.all_events) if branch is None else branch
    return [*_in_events(events), *_in_messages(session.conversation)]


# ── What a request ends with ─────────────────────────────────────────────


def rules_text(session: Session, *, helper: bool = False) -> str:
    """The rules of *session* as every request ends with them; empty when it has none.

    *helper*: for an agent that works for this one and has no ``task_list``.
    """
    gone = [f'"{r.text}"' for r in session.lifted_rules if not r.by_agent and r.now is None]
    if not session.rules and not gone:
        return ""
    lines = [RULES_HEADER, *(f"- {rule}" for rule in session.rules)]
    if session.rules:
        lines.append(_HOLD if helper else _HOLD + _LIFT)
    if gone:
        lines.append(f"{_TAKEN_BACK}{'; '.join(gone)}.")
    return "\n".join(lines)


def judged_rules(rules: Sequence[str]) -> str:
    """The user's rules (TD-5597) for who judges an item in words: work that broke one did
    not do what was asked."""
    if not rules:
        return ""
    return "\nRules of the user that hold for it: " + "; ".join(f'"{rule}"' for rule in rules)


# ── What the agent files ─────────────────────────────────────────────────


def _named(rules: Sequence[str]) -> str:
    return "; ".join(f'"{rule}"' for rule in rules)


def _taken_back(session: Session, rule: str) -> bool:
    """Whether the user removed or reworded *rule*, or a longer or a shorter piece of it, and
    has not written it again since."""
    key = key_of(rule)
    theirs = [r for r in session.lifted_rules if not r.by_agent]
    gone = next((r for r in theirs if key in key_of(r.text) or key_of(r.text) in key), None)
    if gone is None:
        return False
    since = [e for e in branch_events(session.event_log.all_events) if e.seq > gone.at]
    return in_their_words(rule, _in_events(since)) is None


def _find(rules: Sequence[str], text: str) -> str | None:
    """The one of *rules* that *text* names: the same, or the only one that holds it."""
    same = next((rule for rule in rules if same_rule(rule, text)), None)
    if same is not None:
        return same
    key = key_of(text)
    holding = [rule for rule in rules if key and key in key_of(rule)]
    return holding[0] if len(holding) == 1 else None


def _said_at(session: Session, rule: str, branch: Sequence[DaemonEvent]) -> int:
    """Where in the *branch* the user said *rule*: the newest message that had its words when
    the agent filed it, or where they worded it so in the Plan pane; 0 for before the log."""
    worded = next((r.at for r in session.lifted_rules if r.now and same_rule(r.now, rule)), None)
    if worded is not None:
        return worded
    filed: int | None = None
    held = False
    for event in branch:
        if isinstance(event, TaskList):
            holds = any(same_rule(r, rule) for r in event.rules or ())
            filed = event.seq if holds and not held else filed
            held = holds
    for event in reversed(branch):
        early = filed is None or event.seq < filed
        if early and in_their_words(rule, _in_events([event])) is not None:
            return event.seq
    return 0


def _words_since(session: Session, rule: str, words: str) -> bool:
    """Whether *words* stand in something the user wrote after they said *rule*, with the
    "not" of their sentence, and they have not said the rule again after that."""
    branch = branch_events(session.event_log.all_events)
    begun = _said_at(session, rule, branch)
    for event in reversed(branch):
        if event.seq <= begun:
            break
        said = list(_in_events([event]))
        if (piece := find_piece(words, said)) is not None:
            return not piece.turned
        if in_their_words(rule, said) is not None:
            break
    return False


def _text_of(lifted: Mapping[str, object], name: str) -> str:
    text = lifted.get(name)
    return text if isinstance(text, str) else ""


def file_rules(
    session: Session, rules: Sequence[str], lifted: Sequence[Mapping[str, object]]
) -> str:
    """Take in the *rules* and the *lifted* ones of a ``task_list`` call, and say what came
    of them. The caller logs them with the list (``set_task_list``). A lifted one is a
    ``rule`` and what the user ``said`` to take it back."""
    kept: list[str] = []
    unknown: list[str] = []
    refused: list[str] = []
    turned: list[str] = []
    gone: list[str] = []
    missing: list[str] = []
    stays: list[str] = []
    for one in lifted:
        text = _text_of(one, "rule")
        rule = _find(session.rules, text)
        if rule is None:
            missing.append(one_line(text))
            continue
        if not _words_since(session, rule, _text_of(one, "said")):
            stays.append(rule)
            continue
        session.rules = [r for r in session.rules if r != rule]
        _lift(session, LiftedRule(text=rule, at=session.event_log.last_seq, by_agent=True))
        gone.append(rule)
    said: list[str] | None = None
    for text in rules:
        if not text.strip():
            continue
        there = next((rule for rule in session.rules if same_rule(rule, text)), None)
        if there is not None:
            kept.append(there)
            continue
        if _taken_back(session, text):
            refused.append(one_line(text))
            continue
        said = said_by_user(session) if said is None else said
        piece = find_piece(text, said)
        if piece is None:
            unknown.append(one_line(text))
            continue
        if piece.turned:
            turned.append(piece.sentence)
            continue
        words = piece.sentence
        there = next((rule for rule in session.rules if same_rule(rule, words)), None)
        if there is not None:
            kept.append(there)
            continue
        if _taken_back(session, words):
            refused.append(words)
            continue
        for gone_before in list(session.lifted_rules):
            if key_of(gone_before.text) in key_of(words):  # they said it again since
                _back(session, gone_before.text)
        session.rules = [*session.rules, words]
        session.rule_pieces[words] = piece.words
        kept.append(words)
    lines = []
    if kept:
        lines.append(f"Kept as rules of the user: {_named(kept)}.")
    if gone:
        lines.append(f"No longer a rule: {_named(gone)}.")
    if stays:
        lines.append(
            f"Still a rule: {_named(stays)}. Only the user takes a rule back. Send with it, as "
            "said, a whole sentence they wrote after it, copied word for word. If they wrote "
            "nothing of the kind, the rule holds."
        )
    if unknown:
        lines.append(
            f"Not kept, because the user wrote no such words in this chat: {_named(unknown)}. "
            "A rule is a sentence of one of their messages, copied word for word."
        )
    if turned:
        lines.append(
            "Not kept, because without the rest of its sentence it says something else. If it "
            f"is a rule, send the whole sentence: {_named(turned)}."
        )
    if refused:
        lines.append(
            f"Not kept, because the user took it back in the Plan pane: {_named(refused)}."
        )
    if missing:
        lines.append(
            f"There is no such rule to lift: {_named(missing)}. "
            + (f"The rules are: {_named(session.rules)}." if session.rules else "There are none.")
        )
    return "\n".join(lines)


def _lift(session: Session, gone: LiftedRule) -> None:
    others = [r for r in session.lifted_rules if not same_rule(r.text, gone.text)]
    session.lifted_rules = [*others, gone]


def _back(session: Session, rule: str) -> None:
    """*rule* holds again."""
    session.lifted_rules = [r for r in session.lifted_rules if not same_rule(r.text, rule)]


# ── What the user does in the Plan pane ──────────────────────────────────


def change_rule(session: Session, text: str, new: str | None) -> bool:
    """The user removes the rule *text*, or words it as *new*; False when there is none.

    What they write needs no message of theirs, and is kept as it is, on one line. The caller
    logs it (``set_task_list``).
    """
    if text not in session.rules:
        return False
    now = one_line(new) if new is not None else None
    if now == text:
        return True
    others = [rule for rule in session.rules if rule != text]
    if now is None or any(same_rule(rule, now) for rule in others):
        session.rules = others
    else:
        session.rules = [now if rule == text else rule for rule in session.rules]
    if now is not None:
        _back(session, now)
    if now is None or not same_rule(text, now):
        _lift(session, LiftedRule(text=text, at=session.event_log.last_seq, now=now))
    return True


# ── Another branch of the chat ───────────────────────────────────────────


def follow_rules(session: Session, branch: Sequence[DaemonEvent], message: str) -> bool:
    """After an edited message or another version of it: the rules of the *branch* the chat is
    on now, and of the *message* that was edited, as it is there. Whether they changed.

    A rule stays when the user wrote it on this branch, whenever the agent filed it. When only
    the rest of its sentence is another one there, it stays with that. What the user did in the
    Plan pane stays done on every branch: no message says it.
    """
    logged = _logged(branch)
    theirs = [r for r in session.lifted_rules if not r.by_agent]
    by_agent = [r for r in (logged.lifted or [] if logged is not None else []) if r.by_agent]
    said = [own_text(typed_text(message)), *said_by_user(session, branch)]
    written = {r.now for r in theirs if r.now is not None}
    rules: list[str] = []
    for rule in (*(logged.rules or [] if logged is not None else []), *session.rules):
        now = _as_worded(rule, theirs)
        if now is None or any(same_rule(now, r) for r in rules):
            continue
        if any(same_rule(now, r.text) for r in by_agent):
            continue
        if now in written or in_their_words(now, said) is not None:
            rules.append(now)
            continue
        piece = find_piece(session.rule_pieces.get(now, ""), said)
        if piece and not piece.turned and not any(same_rule(piece.sentence, r) for r in rules):
            session.rule_pieces[piece.sentence] = piece.words
            rules.append(piece.sentence)
    lifted = [*theirs, *by_agent]
    if (rules, lifted) == (session.rules, session.lifted_rules):
        return False
    session.rules, session.lifted_rules = rules, lifted
    return True


def _logged(branch: Sequence[DaemonEvent]) -> TaskList | None:
    """The newest list of the branch. One logged after a turn's end was set for the branch the
    user went to from there (``branch_goal.logged_plan``)."""
    newest: TaskList | None = None
    ended = False
    for event in branch:
        if isinstance(event, UserTurn | TurnComplete):
            ended = isinstance(event, TurnComplete)
        elif isinstance(event, TaskList) and not ended:
            newest = event
    return newest


def _as_worded(rule: str, theirs: Sequence[LiftedRule]) -> str | None:
    """*rule* as the user worded it since in the Plan pane; None when they removed it."""
    seen: set[str] = set()
    now: str | None = rule
    while now is not None and key_of(now) not in seen:
        seen.add(key_of(now))
        gone = next((r for r in theirs if same_rule(r.text, now or "")), None)
        if gone is None:
            break
        now = gone.now
    return now
