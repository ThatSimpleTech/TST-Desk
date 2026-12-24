"""The goal the app writes when the model does not (TD-5524).

A goal is never skipped. A model that was told to write one, was then offered
nothing but ``task_list``, and still wrote none gets the person's own words as
the goal's request, and the work goes on. No model is called for it and nothing
about the task is made up: ``quality`` and ``check`` are one fixed line each.

A bare go-ahead ("continue", "yes", "do it") says nothing to do, so the message
before it is taken instead, as far back as it takes. None when no message says.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence

from .attachments import IMAGE_NOTE_OPENING
from .chat_history import blocked_turns
from .chat_history_rows import typed_text
from .protocol import ConversationReset, DaemonEvent, UserTurn, WorkGoal
from .provider import ChatMessage
from .session_goal import goal_directive, parse_goal_command

APP_QUALITY = "Everything the request names is there and works."
APP_CHECK = "Run or open the result and compare it with the request, point by point."

#: As long as the request the model may write (``WorkGoal``).
REQUEST_MAX_CHARS = 600

#: A file or picture sent along: from here on the text is not the person's.
_ATTACHED = re.compile(r"(?:^|\n\n)(?:--- attached file: |" + re.escape(IMAGE_NOTE_OPENING) + ")")
_DIRECTIVE_OPENING, _DIRECTIVE_CLOSING = goal_directive("\0").split("\0")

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


def says_what_to_do(text: str) -> bool:
    """False for a bare go-ahead, a number, a sign, or nothing at all."""
    words = _WORD.findall(text.casefold())
    return any(len(word) > 1 and word not in _GO_AHEAD for word in words)


def app_goal(
    start: str, messages: Sequence[ChatMessage], events: Sequence[DaemonEvent]
) -> WorkGoal | None:
    """The goal in the person's words, or None when no message says what to do.

    *start* is the message that started the job. When it says nothing, the
    newest of *messages* that does is taken, then of the log's *events*: a
    compaction folds old messages into a summary, and the log keeps them.
    """
    for text in _said(start, messages, events):
        if says_what_to_do(text):
            return WorkGoal(request=_one_line(text), quality=APP_QUALITY, check=APP_CHECK)
    return None


def _said(
    start: str, messages: Sequence[ChatMessage], events: Sequence[DaemonEvent]
) -> Iterator[str]:
    """The person's messages, the one that started the job first, then newest first."""
    yield _own_words(start)
    for message in reversed(messages):
        # A steer is the person's; the engine's own notes carry ``check``.
        if message.role == "user" and not message.check:
            yield _own_words(typed_text(message.content))
    for text in reversed(_logged(events)):
        yield _own_words(text)


def _logged(events: Sequence[DaemonEvent]) -> list[str]:
    """What the person wrote on the branch the chat is on, oldest first."""
    blocked = blocked_turns(events)
    turns: list[str] = []
    for at, event in enumerate(events):
        if isinstance(event, UserTurn) and at not in blocked:
            turns.append(event.typed or event.content)
        elif isinstance(event, ConversationReset):
            del turns[max(event.user_index, 0) :]
            # An edited message is logged again as its own turn; a branch that
            # was chosen is not, and the turns after it are not named here.
            if event.user_turns is not None:
                turns.append(event.content)
                turns.extend([""] * (event.user_turns - len(turns)))
    return turns


def _own_words(text: str) -> str:
    """*text* without the files sent along and without ``/goal``'s wording."""
    attached = _ATTACHED.search(text)
    if attached is not None:
        text = text[: attached.start()]
    if text.startswith(_DIRECTIVE_OPENING):
        return text.removeprefix(_DIRECTIVE_OPENING).partition(_DIRECTIVE_CLOSING)[0]
    command = parse_goal_command(text)
    return text if command is None else command.text


def _one_line(text: str) -> str:
    line = " ".join(text.split())
    if len(line) <= REQUEST_MAX_CHARS:
        return line
    return f"{line[: REQUEST_MAX_CHARS - 1].rstrip()}…"
