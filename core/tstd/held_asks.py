"""What a chat that asks once, at the end, has for the person to answer (TD-5593).

With "Ask me once, at the end" no card stops the work. A call that would ask is refused
for now, the agent does what it can without it, and the end of the turn lists what was
held: each command or file with the reason, each question, a plan. The person allows or
refuses each and says "Go on" once; that starts a turn, or joins the running one.

Of a shell line the parts that ask are one thing, answered together (``HeldAsk.parts``).
Here each is a call of its own: an entry is all calls with the same id.

A yes is for one call: the same tool with the same arguments, in the same folder and on
the same site or window (:mod:`tstd.asked_about`), once, and only until the turn that
reads the answer has ended. Any other call asks again. A write is done only on the file
that the person was shown. A no holds for the same turn, whatever the chat allows by
itself: the call is refused there without being asked about once more.

Each thing that waits has an id that the app made, for this one time: an answer that
comes late, or twice, is never one to something else.

``sessions/<id>/asks.json`` keeps it, since it outlives the turn (``turn.json`` does not)
and the event log is redacted and capped. The file has each call's fingerprint
(:class:`CallKey`) and what the card shows of it; text typed into a page is masked, as in
the saved conversation. Damaged or unknown: nothing waits, and the agent asks again.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import time
import uuid
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal, NamedTuple

from pydantic import ValidationError

from .approval_record import APPROVER_KINDS, Approver, decision_for
from .ask_ahead import ASK_AHEAD, named, not_now
from .call_words import call_words
from .clip_text import keep_start
from .logging import get_logger
from .policy_shell import host_dialects, split_command
from .policy_shell_parts import cut_line, past_start
from .policy_shell_scan import Scanner
from .policy_shell_words import _REDIRECT, Incomplete, deny_readings, run_strings, unquote
from .protocol import (
    AnswerHeldAsks,
    ApprovalSandbox,
    AsksWaiting,
    ConversationReset,
    HeldAsk,
    Question,
    QuestionAnswer,
    TurnNeed,
    UserTurn,
    build_error,
)
from .questions import QuestionReply, check_answers, format_reply

if TYPE_CHECKING:
    from .session import QueuedUserMessage, Session

log = get_logger(__name__)

VERSION = 2
#: The ``error_code`` of a call that waits for the end, and of a question and a plan.
HELD_CODE = "ask_held"


def held(parts: Sequence[str] = (), others: bool = True) -> str:
    """What the agent reads of a call that waits, a helper as well. *parts*: those of a shell
    line that ask. *others*: the line has some that don't."""
    first = "Nothing ran: this call waits for the user's yes, asked at the end of this turn."
    if parts:
        wait, them = ("wait", "them") if parts[1:] else ("waits", "it")
        first = (
            f"Nothing ran: {named(parts)} {wait} for the user's yes, asked at the end of this turn."
        )
        if others:
            first += f" Run the others now without {them}."
    return (
        f"{first} Only this waits: other commands and tools still run. Don't try it again in this "
        "turn, nor under another name. Go on with what doesn't rest on it; send, publish or "
        "delete nothing that does."
    )


HELD = held()
QUESTION_HELD = (
    "The user answers this at the end of this turn, not now. Go on with the answer you think "
    "likeliest, and name it in your reply."
)
PLAN_HELD = (
    "The user reviews the plan at the end of this turn, and plan mode stays on until then. "
    "End your turn now."
)
IMPORT_HELD = "Not read for now: the user is asked at the end of this turn."
REFUSED = "The user said no to this call. Leave it, and don't do the same step in another way."

#: Begins what only the agent reads of an answer; the chat shows the lines before it.
ANSWER_NOTE_PREFIX = "[TST Desk: what the user answered]"
#: The first line of the message that an answer sends, and how each further one begins.
GO_ON = "Go on."
_ALLOWED, _REFUSED, _ANSWER = "Allowed: ", "Not allowed: ", 'Answer to "'
_LEFT_OPEN, _PLAN = "No answer: ", "Plan: "
_LINES = (_ALLOWED, _REFUSED, _ANSWER, _LEFT_OPEN, _PLAN)
#: How long the arguments of an allowed call may be to be written out for the agent.
_ARGUMENT_CHARS = 4000
#: What a need of the turn's end shows at most.
_NEED_CHARS = 200

#: Writes ``asks.json`` for the chat, or removes it on None.
Save = Callable[[dict[str, Any] | None], Awaitable[None]]


def is_answer(message: str) -> bool:
    """Whether *message* is what an answer sent: the person told the agent to go on."""
    first, *others = message.partition(f"\n\n{ANSWER_NOTE_PREFIX}")[0].splitlines() or [""]
    return first == GO_ON and all(line.startswith(_LINES) for line in others)


def answers_in(message: str) -> list[str] | None:
    """What the person answered to the questions in *message*, None when no answer sent it. The
    rest of its lines, also when a summary cut them, are the agent's words. An answer with a
    quote and a colon in it counts from there on."""
    first, *others = message.partition(f"\n\n{ANSWER_NOTE_PREFIX}")[0].splitlines() or [""]
    if first != GO_ON or (others and not others[0].startswith(_LINES)):
        return None
    said = (line.rpartition('": ') for line in others if line.startswith(_ANSWER))
    return [words for _, mark, words in said if mark]


class CallKey(NamedTuple):
    """The fingerprint of a call: equal only for the same tool with the same arguments
    (``call``), on the same site or window, in the same folder. ``in_copy``: by a helper that
    works in a copy of the project, which is another one each time."""

    call: str
    place: str = ""
    folder: str = ""
    in_copy: bool = False

    @property
    def anywhere(self) -> CallKey:
        """What a no is for: whoever makes the call, and in which folder."""
        return CallKey(self.call, self.place)


def call_key(
    tool: str,
    arguments: Mapping[str, Any],
    *,
    server: str = "",
    place: str = "",
    folder: str = "",
    in_copy: bool = False,
) -> CallKey:
    if tool == "shell":
        arguments = _what_runs(arguments, "" if in_copy else folder)
    said = json.dumps([tool, arguments, server], sort_keys=True, ensure_ascii=False, default=str)
    call = hashlib.sha256(said.encode("utf-8", "surrogatepass")).hexdigest()
    return CallKey(call, place, folder, in_copy)


def _text(key: CallKey) -> str:
    return json.dumps(key, ensure_ascii=False)


def _key(text: object) -> CallKey:
    call, place, folder, in_copy = json.loads(str(text))
    return CallKey(str(call), str(place), str(folder), bool(in_copy))


@dataclass(frozen=True)
class _Held:
    """One thing that waits. ``files``: those it writes, as they were when the change was
    made visible. ``turn``: the message it waits since, None when there was none."""

    ask: HeldAsk
    files: Mapping[str, str] = field(default_factory=dict)
    turn: str | None = None


@dataclass(frozen=True)
class _Yes:
    by: Approver
    files: Mapping[str, str]


def _what_runs(arguments: Mapping[str, Any], start: str) -> dict[str, Any]:
    """The arguments of a shell call that say what it does. How long it may take isn't one, nor
    is a ``cd`` to *start*, where the shell starts: a part of a line is the same command when the
    agent calls it by itself."""
    usual = {"background": False, "on_timeout": "background", "outside": False}
    said = {k: v for k, v in arguments.items() if k not in ("timeout_secs", ASK_AHEAD)}
    if isinstance(command := said.get("command"), str):
        said["command"] = (past_start(command, start) if start else command).strip()
    return {k: v for k, v in said.items() if k not in usual or v != usual[k]}


def _command_key(
    command: str,
    *,
    server: str = "",
    place: str = "",
    folder: str = "",
    in_copy: bool = False,
) -> CallKey:
    """Mode-independent refusal fingerprint for a shell command."""
    return call_key(
        "shell", {"command": command}, server=server, place=place, folder=folder, in_copy=in_copy
    ).anywhere


def _strip_redirects(words: Sequence[str]) -> list[str]:
    """Raw shell words without redirection operators (``>/dev/null``, ``2>&1``)."""
    out: list[str] = []
    i = 0
    while i < len(words):
        redirect = _REDIRECT.match(words[i])
        if redirect is not None:
            i += 1 if redirect.group(1) else 2
            continue
        out.append(words[i])
        i += 1
    return out


def _refused_command_keys(
    command: str, *, place: str = "", folder: str = "", in_copy: bool = False
) -> list[CallKey]:
    """Mode- and spacing-independent refusal fingerprints for a refused shell command."""
    keys = [_command_key(command, place=place, folder=folder, in_copy=in_copy)]
    start = "" if in_copy else folder
    rest = past_start(command, start) if start else command
    split = split_command(rest)
    if len(split.commands) == 1 and not split.given and not split.inline:
        for text in split.commands[0].deny:
            key = _command_key(text, place=place, folder=folder, in_copy=in_copy)
            if key not in keys:
                keys.append(key)
    return keys


def _shell_parts(command: str, start: str) -> list[str]:
    """Sub-commands and unwrapped forms inside *command* to check against a user's No."""
    rest = past_start(command, start) if start else command
    parts: list[str] = []
    seen: set[str] = set()

    def add(text: str) -> None:
        stripped = text.strip()
        if stripped and stripped not in seen:
            seen.add(stripped)
            parts.append(stripped)

    for chain in cut_line(rest):
        for part in chain:
            add(part.text)
            add(part.onward)
    for text in split_command(rest).ruled_texts:
        add(text)
    for dialect in host_dialects():
        scanner = Scanner(rest, dialect, 0)
        scanner.run()
        posix = dialect == "posix"
        for seg in scanner.segs:
            add(seg.text)
            raw = seg.raw_words()
            words = [unquote(w, posix) for w in raw]
            no_redir = [unquote(w, posix) for w in _strip_redirects(raw)]
            if no_redir and no_redir != words:
                for text in deny_readings(no_redir):
                    add(text)
            with contextlib.suppress(Incomplete):
                for script, _ in run_strings(words, posix):
                    add(script)
                    for chain in cut_line(script):
                        for part in chain:
                            add(part.text)
                            add(part.onward)
    return parts


@dataclass
class _Answered:
    """What the person said, for the turn that reads it."""

    #: The message that brings it. The answer lapses at the end of the turn that took it.
    message: str
    allowed: dict[CallKey, _Yes] = field(default_factory=dict)
    refused: set[CallKey] = field(default_factory=set)


class HeldAsks:
    """What waits in one chat, and what the person allowed of it."""

    def __init__(self, session: Session) -> None:
        self._session = session
        self.save: Save | None = None
        #: By fingerprint, in the order they came. The parts of one line have the same id.
        self._waiting: dict[CallKey, _Held] = {}
        #: What waits in versions of the chat that aren't the one on screen. Two of them may
        #: wait for the same call: each has an entry of its own.
        self._elsewhere: list[tuple[CallKey, _Held]] = []
        self._answered: _Answered | None = None

    @property
    def waiting(self) -> list[HeldAsk]:
        """What the person has yet to answer, one entry for each line the agent sent."""
        entries: dict[str, list[HeldAsk]] = {}
        for held in self._waiting.values():
            entries.setdefault(held.ask.id, []).append(held.ask)
        return [_entry(asks) for asks in entries.values()]

    # ── While the turn runs ──────────────────────────────────────────────

    async def hold(
        self, ask: HeldAsk, key: CallKey, files: Mapping[str, str] | None = None
    ) -> None:
        """Keep *ask* for the end. One that waits already is not listed twice (also when it is a
        part of another line: two answers to it could say two things) and keeps its id, under
        which the window has what the person chose. One whose *files* changed since is another
        question: it shows another change, and a yes to the first is none to it."""
        files = dict(files or {})
        before = self._waiting.get(key)
        if before is not None and before.files == files:
            return
        if ask.kind == "plan":  # the newest plan is the one to review
            self._waiting = {k: h for k, h in self._waiting.items() if h.ask.kind != "plan"}
        line = not_now()
        ident = line.entry if line is not None and line.entry else str(uuid.uuid4())
        ask = ask.model_copy(update={"id": ident})
        if line is not None:
            line.entry = ask.id
        turns = (e for e in reversed(self._session.event_log.all_events) if isinstance(e, UserTurn))
        self._waiting[key] = _Held(ask, files, next((e.turn_id for e in turns), None))
        await self._write()

    async def said(
        self, key: CallKey, files: Mapping[str, str] | None = None
    ) -> Approver | Literal["no", "changed"] | None:
        """Who allowed the call with *key*, None when nobody said anything. A yes is used up
        by this, also when its *files* are others by now, but not by a call that would not run
        now."""
        if self._answered is None:
            return None
        if key not in self._answered.allowed and self.refuses(key):
            return "no"
        if not_now() is not None:
            yes = self._answered.allowed.get(key)
            if yes is None:
                return None
            return yes.by if yes.files == (files or {}) else "changed"
        yes = self._answered.allowed.pop(key, None)
        if yes is None:
            return None
        await self._write()  # before the call runs: a restart must not allow it again
        return yes.by if yes.files == (files or {}) else "changed"

    def refuses(self, key: CallKey) -> bool:
        """Whether the person said no to this call, in the answer that the turn reads."""
        return self._answered is not None and key.anywhere in self._answered.refused

    def refuses_call(
        self,
        tool: str,
        arguments: Mapping[str, Any],
        *,
        server: str = "",
        place: str = "",
        folder: str = "",
        in_copy: bool = False,
    ) -> bool:
        """Whether the person said no to *tool*/*arguments*, including shell variants."""
        if self._answered is None or not self._answered.refused:
            return False
        exact = call_key(
            tool, arguments, server=server, place=place, folder=folder, in_copy=in_copy
        )
        if exact in self._answered.allowed:
            return False
        if self.refuses(exact):
            return True
        if tool != "shell" or not isinstance(command := arguments.get("command"), str):
            return False
        start = "" if in_copy else folder
        if (
            _command_key(command, server=server, place=place, folder=folder, in_copy=in_copy)
            in self._answered.refused
        ):
            return True
        return any(
            _command_key(part, server=server, place=place, folder=folder, in_copy=in_copy)
            in self._answered.refused
            for part in _shell_parts(command, start)
        )

    @property
    def has_refused(self) -> bool:
        return self._answered is not None and bool(self._answered.refused)

    def allowed_at(self, key: CallKey) -> str | None:
        """Where else the same call may be made once."""
        allowed = self._answered.allowed if self._answered is not None else {}
        return next((k.place for k in allowed if k.call == key.call and k.place), None)

    async def wrote(
        self, used: CallKey, before: Mapping[str, str], after: Mapping[str, str]
    ) -> None:
        """The call that *used* its yes changed its files. The person allowed the others of the
        same list beside it: those were shown for the file as it was before all of them."""
        if self._answered is None or before == after:
            return
        changed = False
        for key, yes in self._answered.allowed.items():
            now = {
                name: after.get(name, mark) if before.get(name) == mark else mark
                for name, mark in yes.files.items()
            }
            if key[2:] == used[2:] and now != yes.files:  # the folder, and whether it is a copy
                self._answered.allowed[key] = replace(yes, files=now)
                changed = True
        if changed:
            await self._write()

    async def turn_ended(self) -> None:
        """The answer lapses with the turn that read it; what waits now goes into the chat."""
        answered, session = self._answered, self._session
        if answered is not None and not session.message_queued(answered.message):
            self._answered = None
            await self._write()
        await self.tell()

    def need(self) -> TurnNeed | None:
        """What waits, as one thing that the turn leaves for the person."""
        waiting = self.waiting
        if not waiting:
            return None
        more = f" and {len(waiting) - 1} more" if len(waiting) > 1 else ""
        first = keep_start(call_words(waiting[0].summary), _NEED_CHARS - len(more))
        return TurnNeed(kind="ask", text=f"{first}{more}")

    async def tell(self) -> None:
        """Log the list when it is another than the newest one in the chat."""
        shown: list[HeldAsk] = []
        for event in reversed(self._session.event_log.all_events):
            if isinstance(event, AsksWaiting):
                shown = event.asks
                break
        if [ask.id for ask in shown] != [ask.id for ask in self.waiting]:
            await self._session.event_log.add(
                AsksWaiting(session_id=self._session.id, asks=self.waiting, seq=1)
            )

    def waiting_calls(self) -> list[HeldAsk]:
        """Each waiting call as held (each asking part of a line on its own)."""
        return [held.ask for held in self._waiting.values()]

    def has_waiting_key(self, key: CallKey) -> bool:
        """Whether a call with fingerprint *key* already waits."""
        return key in self._waiting

    def is_answered(self, key: CallKey) -> bool:
        """Whether the person already answered a call with fingerprint *key* for this turn."""
        if self._answered is None:
            return False
        return key in self._answered.allowed or self.refuses(key)

    async def keep(self, ids: Collection[str]) -> bool:
        """Keep waiting entries with id in *ids* (and any plan); drop the rest (TD-5593)."""
        kept = {k: h for k, h in self._waiting.items() if h.ask.kind == "plan" or h.ask.id in ids}
        if len(kept) == len(self._waiting):
            return False
        self._waiting = kept
        await self._write()
        return True

    # ── The answer ───────────────────────────────────────────────────────

    def answer(self, msg: AnswerHeldAsks, by: Approver) -> str | tuple[HeldAsks, Told]:
        """An error frame, or the list as it is after *msg* and what the chat and the agent
        are told. Nothing changes until :meth:`take`."""
        by_id: dict[str, list[CallKey]] = {}
        for key, held in self._waiting.items():
            by_id.setdefault(held.ask.id, []).append(key)
        named = [*msg.allow, *msg.deny, *msg.answers]
        unknown = next((i for i in named if i not in by_id), None)
        if unknown is not None:
            return self._refuse("no_held_ask", f"Nothing waits under {unknown!r} in this chat.")
        if not named or len(set(named)) != len(named):
            return self._refuse("bad_answer", "Answer each thing that waits once.")
        told = Told()
        after = HeldAsks(self._session)
        after.save = self.save
        after._waiting = {k: h for k, h in self._waiting.items() if h.ask.id not in named}
        after._elsewhere = self._elsewhere
        earlier = self._answered
        answered = _Answered(
            told.message,
            dict(earlier.allowed) if earlier is not None else {},
            set(earlier.refused) if earlier is not None else set(),
        )
        after._answered = answered
        for key in (key for each in named for key in by_id[each]):
            held = self._waiting[key]
            ask = held.ask
            ident = ask.id
            yes = ident in msg.allow
            if ask.kind == "question":
                if yes:
                    return self._refuse("bad_answer", "A question needs an answer, not a yes.")
                said = list(msg.answers.get(ident, []))
                wrong = check_answers(ask.questions, said) if ident in msg.answers else None
                if wrong is not None:
                    return self._refuse("bad_answer", wrong)
                told.question(ask, said)
                continue
            if ident in msg.answers:
                return self._refuse("bad_answer", "Only a question takes an answer.")
            if ask.kind == "plan":
                told.plan(ask, yes)
                continue
            if yes:
                answered.allowed[key] = _Yes(by, held.files)
                answered.refused.discard(key.anywhere)
            else:
                answered.refused.add(key.anywhere)
                if ask.tool_name == "shell" and isinstance(
                    cmd := ask.arguments.get("command"), str
                ):
                    answered.refused.update(
                        _refused_command_keys(
                            cmd, place=key.place, folder=key.folder, in_copy=key.in_copy
                        )
                    )
                answered.allowed.pop(key, None)
            told.call(ask, yes)
        return after, told

    async def take(self, after: HeldAsks) -> None:
        """The list and the answers become those of *after*."""
        self._waiting, self._answered = after._waiting, after._answered
        await self._write()

    def copy(self) -> HeldAsks:
        """The list as it is, for :meth:`take` when the answer could not be sent."""
        kept = HeldAsks(self._session)
        kept._waiting, kept._answered = dict(self._waiting), self._answered
        kept._elsewhere = self._elsewhere
        return kept

    async def follow_branch(self, reset: ConversationReset) -> None:
        """The person edited a message, or went to another version of it: what waits since a
        message that isn't in the chat now is off the list, until they go back to it."""
        from .branch_log import branch_events

        events = self._session.event_log.all_events
        here = {e.turn_id for e in branch_events([*events, reset]) if isinstance(e, UserTurn)}
        gone = {e.turn_id for e in events if isinstance(e, UserTurn)} - here
        everything = [*self._elsewhere, *self._waiting.items()]
        self._waiting = {k: h for k, h in everything if h.turn not in gone}
        self._elsewhere = [(k, h) for k, h in everything if h.turn in gone]
        if self._answered is not None and not self._session.message_queued(self._answered.message):
            self._answered = None
        await self._write()
        await self.tell()

    def _refuse(self, code: str, why: str) -> str:
        return build_error(code, why, session_id=self._session.id, in_reply_to="answer_held_asks")

    # ── The file ─────────────────────────────────────────────────────────

    async def _write(self) -> None:
        if self.save is None:
            return
        answered = self._answered
        row: dict[str, Any] | None = None
        if self._waiting or self._elsewhere or answered is not None:
            row = {
                "v": VERSION,
                "waiting": _rows(self._waiting.items()),
                "elsewhere": _rows(self._elsewhere),
            }
            if answered is not None:
                row["answered"] = {
                    "message": answered.message,
                    "allowed": {
                        _text(k): [yes.by.kind, yes.by.name, yes.files]
                        for k, yes in answered.allowed.items()
                    },
                    "refused": sorted(map(_text, answered.refused)),
                }
        try:
            await self.save(row)
        except OSError as e:
            log.warning(
                "what waits for the end could not be saved",
                extra={"extra_fields": {"session_id": self._session.id, "error": str(e)}},
            )

    def restore(self, row: object) -> None:
        """Take over what the file holds after a restart."""
        if not isinstance(row, dict) or row.get("v") != VERSION:
            return
        try:
            waiting, elsewhere = dict(_held(row["waiting"])), _held(row["elsewhere"])
            answered = None
            if (said := row.get("answered")) is not None:
                allowed = {
                    _key(key): _Yes(Approver(kind, name), dict(files))
                    for key, (kind, name, files) in said["allowed"].items()
                    if kind in APPROVER_KINDS
                }
                answered = _Answered(str(said["message"]), allowed, {*map(_key, said["refused"])})
        except (AttributeError, KeyError, TypeError, ValueError, ValidationError) as e:
            log.warning(
                "what waited for the end is unreadable",
                extra={"extra_fields": {"session_id": self._session.id, "error": str(e)}},
            )
            return
        self._waiting, self._elsewhere, self._answered = waiting, elsewhere, answered


def _rows(asks: Iterable[tuple[CallKey, _Held]]) -> list[dict[str, Any]]:
    return [
        {"key": _text(key), "ask": held.ask.model_dump(), "files": held.files, "turn": held.turn}
        for key, held in asks
    ]


def _held(rows: list[dict[str, Any]]) -> list[tuple[CallKey, _Held]]:
    return [
        (
            _key(row["key"]),
            _Held(HeldAsk.model_validate(row["ask"]), dict(row["files"]), row["turn"]),
        )
        for row in rows
    ]


def _entry(asks: Sequence[HeldAsk]) -> HeldAsk:
    """What one answer is for: a call, or the parts of a line below each other, and of what is
    said about each the gravest. It has the name of the first: a number of parts would read as
    so many more questions."""
    first, *more = asks
    if not more:
        return first
    parts = [str(ask.arguments["command"]) for ask in asks]
    boxes = [ask.sandbox for ask in asks if ask.sandbox is not None]
    return first.model_copy(
        update={
            "reason": "; ".join(dict.fromkeys(ask.reason for ask in asks if ask.reason)),
            "decision_class": max(ask.decision_class for ask in asks),
            "arguments": {**first.arguments, "command": "\n".join(parts)},
            "parts": parts,
            "sandbox": min(boxes, key=_how_closed, default=None),
        }
    )


def _how_closed(box: ApprovalSandbox) -> tuple[bool, int]:
    return not box.outside, ("none", "partial", "full").index(box.level)


class Told:
    """The message that an answer sends: its lines in the chat, and what the agent reads."""

    def __init__(self) -> None:
        from .session import QueuedUserMessage

        self._queued = QueuedUserMessage.plain(GO_ON)
        self._allowed: list[HeldAsk] = []
        self.refused: list[HeldAsk] = []
        self._questions: list[tuple[HeldAsk, list[QuestionAnswer]]] = []
        #: The plan that waited, and whether it is approved.
        self.reviewed: tuple[HeldAsk, bool] | None = None

    @property
    def message(self) -> str:
        """The message's id."""
        return self._queued.id

    def call(self, ask: HeldAsk, yes: bool) -> None:
        (self._allowed if yes else self.refused).append(ask)

    def question(self, ask: HeldAsk, said: list[QuestionAnswer]) -> None:
        self._questions.append((ask, said))

    def plan(self, ask: HeldAsk, yes: bool) -> None:
        self.reviewed = (ask, yes)

    def queued(self) -> QueuedUserMessage:
        """It as the loop takes it."""
        shown = "\n".join([GO_ON, *self._lines()])
        return replace(self._queued, display=shown, provider=f"{shown}\n\n{self._note()}")

    def _lines(self) -> list[str]:
        lines = []
        if self._allowed:
            lines.append(_ALLOWED + _named(self._allowed))
        if self.refused:
            lines.append(_REFUSED + _named(self.refused))
        for ask, said in self._questions:
            for question, answer in zip(ask.questions, said, strict=False):
                words = ", ".join([*answer.selected, *([answer.text] if answer.text else [])])
                lines.append(_one_line(f'{_ANSWER}{question.question}": {words}'))
            if not said:
                lines.append(_one_line(_LEFT_OPEN + "; ".join(q.question for q in ask.questions)))
        if self.reviewed is not None:
            lines.append(_PLAN + ("approved" if self.reviewed[1] else "not approved"))
        return lines

    def _note(self) -> str:
        parts = [ANSWER_NOTE_PREFIX]
        if now := [ask for ask in self._allowed if not ask.ahead]:
            parts.append(
                "Each of these calls may be made once now, exactly as it stands here. "
                "With other arguments it asks again.\n"
                + "\n".join(f"- {_as_called(ask)}" for ask in now)
            )
        if later := [ask for ask in self._allowed if ask.ahead]:
            parts.append(
                "The user allowed these ahead. Each may be made once in this turn, exactly as it "
                "stands here, but only when what it rests on is really done, not before.\n"
                + "\n".join(f"- {_as_called(ask)}" for ask in later)
            )
        if self.refused:
            parts.append(
                "The user said no to these. Leave them, and don't do the same in another way.\n"
                + "\n".join(f"- {_as_called(ask)}" for ask in self.refused)
            )
        for ask, said in self._questions:
            if said:
                parts.append(format_reply(ask.questions, QuestionReply("answered", tuple(said))))
            else:
                asked = "; ".join(question.question for question in ask.questions)
                parts.append(f"The user left this to you: {asked} What you assumed stands.")
        if self.reviewed is not None:
            parts.append(
                "The user approved your plan and plan mode is off. Carry it out now."
                if self.reviewed[1]
                else "The user did not approve the plan. Plan mode stays on."
            )
        parts.append("Then go on with what waited for this.")
        return "\n\n".join(parts)


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _named(asks: Sequence[HeldAsk]) -> str:
    return "; ".join(_one_line(ask.summary) for ask in asks)


def _as_called(ask: HeldAsk) -> str:
    who = f" (on {ask.place}, and only there)" if ask.place else ""
    if ask.worker is not None:
        who += " (by a worker in its own copy)" if ask.worker.worktree_branch else " (by a worker)"
    said = json.dumps(ask.arguments, ensure_ascii=False)
    if len(said) > _ARGUMENT_CHARS:
        return f"{ask.tool_name}: {ask.summary} (the same arguments as in the call){who}"
    return f"{ask.tool_name} {said}{who}"


async def hold_question(session: Session, tool_call_id: str, questions: Sequence[Question]) -> None:
    """Keep the questions of an ``ask_user`` call for the end."""
    first, more = questions[0].question, len(questions) - 1
    ask = HeldAsk(
        id=tool_call_id,
        tool_call_id=tool_call_id,
        kind="question",
        tool_name="ask_user",
        summary=f"{first} (+{more} more)" if more else first,
        questions=list(questions),
    )
    asked = {"questions": [question.model_dump() for question in questions]}
    await session.asks.hold(ask, call_key("ask_user", asked))


async def hold_plan(session: Session, tool_call_id: str, plan: str) -> None:
    """Keep the plan of an ``exit_plan_mode`` call for the end."""
    ask = HeldAsk(
        id=tool_call_id,
        tool_call_id=tool_call_id,
        kind="plan",
        tool_name="exit_plan_mode",
        summary="Review the plan",
        plan=plan,
    )
    await session.asks.hold(ask, call_key("exit_plan_mode", {"plan": plan}))


async def deliver(session: Session, after: HeldAsks, told: Told, by: Approver) -> None:
    """Make an answer hold and send the message that brings it.

    It holds before the message is there to be read, so the agent never reads of a yes
    that does not. OSError when the message can't be saved: nothing changed then.
    """
    from .plan_review import end_plan_mode, pin_plan

    before, pinned = session.asks.copy(), (session.pinned_plan, session.plan_open)
    approved = told.reviewed[0].plan if told.reviewed and told.reviewed[1] else None
    planned = session.router is not None and session.router.plan_mode
    await session.asks.take(after)
    if approved is not None:
        session.pinned_plan, session.plan_open = approved, True
        if session.router is not None:
            session.router.set_plan(False)
    try:
        await session.add_user_message(told.queued(), refuse_unsaved=True, steer=True)
    except BaseException:
        await session.asks.take(before)
        session.pinned_plan, session.plan_open = pinned
        if session.router is not None:
            session.router.set_plan(planned)
        raise
    if approved is not None:  # and now the windows hear of it
        await end_plan_mode(session)
        await pin_plan(session, approved)
    if session.approval_recorder is not None:  # a yes goes in when its call runs
        for ask in told.refused:
            said = decision_for(ask.tool_call_id, ("denied", by), False, None, False, time.time())
            session.approval_recorder(said)
    await session.asks.tell()
