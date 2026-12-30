"""The goal the app writes when the model does not (TD-5524).

A goal is never skipped. A model that was told to write one, was then offered
nothing but ``task_list``, and still wrote none gets the person's own words as
the goal's request, and the work goes on. No model is called for it and nothing
about the task is made up: ``quality`` and ``check`` are one fixed line each.

The request quotes everything the person wrote since the last job ended, oldest
first, with the files sent along by name. Which of it is the task is not for the
app to guess: a question asked in passing and a "yes" are quoted with the rest.
When all of it is a go-ahead or too short to say what to do, what the last goal
quoted stands before it. When it says a job of its own and the last job ended with
work left, the beginning of the last goal follows it: "Yes please, keep at it until
it works" has the words of a job and means the last one. None when no message says
what to do.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from .attachments import IMAGE_NOTE_OPENING
from .autonomy.runner import CONTINUE_PREFIX
from .branch_log import branch_events, jobs
from .chat_history_rows import typed_text
from .clip_text import keep_end, keep_start
from .goal_end import NO_ANSWER
from .held_asks import GO_ON, is_answer
from .protocol import (
    DaemonEvent,
    LineCommentAnchor,
    TodoLoop,
    TurnComplete,
    TurnNeed,
    UserTurn,
    WorkGoal,
)
from .provider import ChatMessage
from .session_goal import goal_directive, parse_goal_command
from .todo_notes import NOTE_PREFIX
from .turn_wait import is_job_note
from .worker_jobs import is_worker_note

if TYPE_CHECKING:
    from .autonomy.charter import Charter

APP_QUALITY = "Everything the request names is there and works."
APP_CHECK = (
    "Open the result, or run it if that does nothing twice, and compare it with the request, "
    "point by point."
)
#: As it was up to 0.5.20 (TD-5609): a chat from then still has it.
_CHECK_BEFORE = "Run or open the result and compare it with the request, point by point."

#: What the model is told of the goal the app wrote for it.
APP_WROTE = (
    NOTE_PREFIX + " You wrote no goal, so the app wrote it from the user's message. Goal: "
    "{goal.request} Top quality means: {goal.quality} Check: {goal.check} You may rewrite it "
    "with task_list. Every tool is back: go on with the work, or say what you need from the user."
)

#: As long as the request the model may write (``WorkGoal``).
REQUEST_MAX_CHARS = 600
_WROTE = re.compile(
    "(.{1,600}?)".join(
        re.escape(part)
        for part in APP_WROTE.format(
            goal=WorkGoal(request="\0", quality=APP_QUALITY, check=APP_CHECK)
        ).split("\0")
    ).replace(re.escape(APP_CHECK), f"(?:{re.escape(APP_CHECK)}|{re.escape(_CHECK_BEFORE)})")
)
#: Stands for the middle of a request that is longer.
_CUT = " … "
#: Shorter than this, the cut words of an older message say nothing.
_LEAST_CHARS = 40
#: Follows the words of a job when the one before it left work.
_LEFT = "(The job before it ended with work left: {})"
_LEFT_CHARS = 200
_LEFT_BEFORE = re.compile(r"\s*\(The job before it ended with work left: .*\)\Z", re.DOTALL)

#: A file or picture sent along: from here on the text is not the person's.
_ATTACHED = re.compile(r"(?:^|\n\n)(?:--- attached file: |" + re.escape(IMAGE_NOTE_OPENING) + ")")
_FILE = re.compile(r"^--- attached file: (.+) \([^()]*\) ---$", re.MULTILINE)
_IMAGES = re.compile(re.escape(IMAGE_NOTE_OPENING) + r"(.*)\]\s*\Z")
_PICTURE = re.compile(r"(.+?) \(\d+ bytes\)(?:, |$)")
_DIRECTIVE_OPENING, _DIRECTIVE_CLOSING = goal_directive("\0").split("\0")
#: What an unattended run is told first: the person's words are its objective.
_RUN = re.compile(r"Autonomous run\. .*?\n\nObjective:\n(.*?)\n\nDefinition of done:\n", re.DOTALL)

_WORD = re.compile(r"[^\W\d_]+")
#: The words go-aheads are made of, in English and Spanish. A message with any
#: other word in it says something to do.
_GO_AHEAD_WORDS = """
absolutely again agree agreed ahead all alright and approve approved begin carry continue
cool correct course definitely do exactly fine finish for go going good great it just keep
lets lgtm looks next nice no nope now of ok okay on perfect please pls proceed rest resume
retry right run so sounds start sure thank thanks that the them then these this those try us
we yeah yep yes you yup
acuerdo adelante bien bueno claro continua continuar continúa correcto dale de eso esto favor
gracias haz hazlo listo otra perfecto por procede prosigue seguir si sigue siguiente sí todo
va vale vamos vez ya
"""
_GO_AHEAD = frozenset(_GO_AHEAD_WORDS.split())


#: Fewer words than this do not name a job of their own.
_JOB_WORDS = 5
#: Chinese and Japanese put no space between words: each sign counts as one.
_COUNTED = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]|[^\W_]+")


def says_what_to_do(text: str) -> bool:
    """False for a bare go-ahead, a number, a sign, or nothing at all."""
    words = _WORD.findall(text.casefold())
    return any(len(word) > 1 and word not in _GO_AHEAD for word in words)


def says_a_job(texts: Iterable[str]) -> bool:
    """Whether *texts* name a job by themselves, without what was asked before them.

    A go-ahead among them adds nothing to what the others say.
    """
    return sum(len(_COUNTED.findall(t)) for t in texts if says_what_to_do(t)) >= _JOB_WORDS


def noted_goal(text: str) -> WorkGoal | None:
    """The goal that *text*, the app's note to the model, says the app wrote."""
    wrote = _WROTE.search(text)
    if wrote is None:
        return None
    return WorkGoal(request=wrote.group(1), quality=APP_QUALITY, check=APP_CHECK)


def charter_goal(charter: Charter) -> WorkGoal:
    """The goal the app writes from a signed charter (TD-5604): its objective as the request,
    and its definition of done as how it will be checked."""
    request = _cut(" ".join(charter.objective.split()), REQUEST_MAX_CHARS)
    done = "; ".join(" ".join(item.split()) for item in charter.definition_of_done if item.strip())
    check = _cut(done, REQUEST_MAX_CHARS) if done else APP_CHECK
    return WorkGoal(request=request, quality=APP_QUALITY, check=check)


def app_goal(
    start: str, messages: Sequence[ChatMessage], events: Sequence[DaemonEvent]
) -> WorkGoal | None:
    """The goal in the person's words, or None when no message says what to do.

    *start* is the message the turn began with. The words are read from
    *events*, the chat's log, which keeps what a compaction folded away. A long
    chat's log drops its oldest events: what is missing there comes from the
    last goal the app wrote, or else from *messages*, the conversation.
    """
    *earlier, now = jobs(branch_events(events))
    said = words_of(now)
    # Not among them: a turn tried again, or one whose message the log dropped.
    if not any(isinstance(event, UserTurn) and event.content == start for event in now):
        said = [*([] if sent_by_app(start) else [own_words(start)]), *said]
    room = REQUEST_MAX_CHARS - len(_joined(said[_newest(said) :]))
    left = _left_by(earlier, room) if says_a_job(said) else ""
    for job in reversed(earlier):
        if says_a_job(said):
            break
        said = [*words_of(job), *said]
    if not says_a_job(said) and (not events or events[0].seq != 1):
        said = [*_quoted_last(events, messages, said), *said]
    if not any(map(says_what_to_do, said)):
        return None
    request = _fitted(said, REQUEST_MAX_CHARS - len(left))
    return WorkGoal(request=request + left, quality=APP_QUALITY, check=APP_CHECK)


def _left_by(earlier: Sequence[Sequence[DaemonEvent]], room: int) -> str:
    """What stands after the words of a job when the one before it left work.

    It gets the *room* the newest message leaves it, and is left out when that is
    too little to say anything.
    """
    last = earlier[-1][-1] if earlier else None
    if not isinstance(last, TurnComplete) or not any(map(_is_work, last.needs)):
        return ""
    goals = [e.goal for job in earlier for e in job if isinstance(e, TodoLoop) and e.goal]
    asked = goals[-1].request if goals else _joined(words_of(earlier[-1]))
    chars = min(_LEFT_CHARS, room - len(" " + _LEFT.format("")))
    if not asked or chars < min(len(asked), _LEAST_CHARS):
        return ""
    return " " + _LEFT.format(keep_start(asked, chars, "").rstrip())


def _is_work(need: TurnNeed) -> bool:
    """Whether what an ending names is work that its job left. What the agent took off the
    job, and that no reply said how the goal stands, are not."""
    return need.kind not in ("changed", "dropped") and need.text != NO_ANSWER


def words_of(events: Iterable[DaemonEvent], *, lines: bool = False) -> list[str]:
    """The person's messages in *events*, oldest first, also those sent while a turn
    ran. What the app sends as a user message is left out. Each on one line, or with the
    *lines* it was written in."""
    own = own_text if lines else own_words
    return [
        _comments(event.line_comments)
        if event.line_comments
        else own(event.typed or event.content, [file.name for file in event.attachments or []])
        for event in events
        if isinstance(event, UserTurn) and not event.from_app and not sent_by_app(event.content)
    ]


def _comments(comments: Iterable[LineCommentAnchor]) -> str:
    """What the person wrote about lines of the files, without the code it is about."""
    return _joined(
        f"{Path(c.path).name}, line {c.start_line}: {' '.join(c.body.split())}" for c in comments
    )


def sent_by_app(text: str) -> bool:
    """Whether the app sent *text*: a note about a background worker or a command, or the
    next step of an unattended run."""
    return is_worker_note(text) or is_job_note(text) or text.startswith(CONTINUE_PREFIX)


def _quoted_last(
    events: Sequence[DaemonEvent], messages: Sequence[ChatMessage], said: Sequence[str]
) -> list[str]:
    """What was asked for before *said*, when the log no longer has it."""
    goals = [e for e in branch_events(events) if isinstance(e, TodoLoop) and e.goal is not None]
    if goals and goals[-1].by_app and goals[-1].goal is not None:
        request = goals[-1].goal.request
        own = _LEFT_BEFORE.sub("", request)
        for end in range(len(said), 0, -1):
            again = _joined(said[:end])
            if again and f" {own}".endswith(f" {again}"):
                return [own.removesuffix(again).rstrip()]
        return [request]
    before: list[str] = []
    for message in reversed(messages):
        # The engine's own notes carry ``check``.
        if message.role != "user" or message.check:
            continue
        words = own_words(typed_text(message.content))
        if sent_by_app(words) or words in said or not says_what_to_do(words):
            continue
        before.insert(0, words)
        if says_a_job([*before, *said]):
            break
    return before


def own_words(text: str, files: Sequence[str] = ()) -> str:
    """*text* as the person wrote it, on one line: files sent along by name, without what is
    in them, and without the wording of ``/goal`` or of an unattended run."""
    own = own_text(text, files)
    # An answer to what the chat held for the end (TD-5593) is a go-ahead.
    return GO_ON if is_answer(own) else " ".join(own.split())


def own_text(text: str, files: Sequence[str] = ()) -> str:
    """:func:`own_words` with the line breaks that the person wrote."""
    attached = _ATTACHED.search(text)
    if attached is not None:
        files = files or _file_names(text[attached.start() :])
        text = text[: attached.start()]
    if (run := _RUN.match(text)) is not None:
        text = run.group(1)
    elif text.startswith(_DIRECTIVE_OPENING):
        text = text.removeprefix(_DIRECTIVE_OPENING).partition(_DIRECTIVE_CLOSING)[0]
    elif (command := parse_goal_command(text)) is not None:
        text = command.text
    names = ", ".join(files)
    text = text.strip()
    return f"{text} ({names})" if text and names else text or names


def _file_names(folded: str) -> list[str]:
    """The files and pictures a message lists where its own words end."""
    images = _IMAGES.search(folded)
    pictures = _PICTURE.findall(images.group(1)) if images is not None else []
    return [*_FILE.findall(folded), *pictures]


def _joined(texts: Iterable[str]) -> str:
    """*texts* one after the other, each its own sentence."""
    line = ""
    for text in filter(None, texts):
        stop = "" if not line or not line[-1].isalnum() else "."
        line = f"{line}{stop} {text}" if line else text
    return line


def _fitted(texts: Sequence[str], room: int) -> str:
    """*texts* as the goal holds them: too long, the older ones are cut first.

    The newest that says what to do is kept whole as far as it fits, with what
    came after it.
    """
    line = _joined(texts)
    if len(line) <= room:
        return line
    newest = _newest(texts)
    whole = _joined(texts[newest:])
    left = room - len(whole) - len(". ")
    if left < _LEAST_CHARS:
        return _cut(whole, room)
    return _joined([_cut(_joined(texts[:newest]), left), whole])


def _newest(texts: Sequence[str]) -> int:
    """The place of the newest of *texts* that says what to do."""
    return max((at for at, text in enumerate(texts) if says_what_to_do(text)), default=0)


def _cut(line: str, room: int) -> str:
    """*line* with its beginning and its end when it is too long."""
    if len(line) <= room:
        return line
    half = (room - len(_CUT)) // 2
    return f"{keep_start(line, half, '').rstrip()}{_CUT}{keep_end(line, half).lstrip()}"
