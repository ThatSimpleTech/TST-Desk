"""What a chat that asks once, at the end, tells the agent of a command that does not run now
(TD-5593): of a line only some parts of which ask, and of a later step that the agent asks the
person about ahead, so that one answer is enough for both.

``shell`` with ``ask_ahead`` never runs. It puts the command on the list, and only where the call
itself would ask. What a rule, plan mode or a hook refuses is refused as the call itself is.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator, Sequence
from contextvars import ContextVar
from dataclasses import dataclass

#: The argument of ``shell`` that asks and doesn't run.
ASK_AHEAD = "ask_ahead"

#: How much of a command its name in a sentence has.
_NAME_CHARS = 80

NO_YES_NEEDED = (
    f"Nothing ran, and nobody is asked: this needs no yes. Call it without `{ASK_AHEAD}` when its "
    "turn comes."
)
ASKS_AT_ONCE = (
    f"Nothing ran: this chat asks at once, so `{ASK_AHEAD}` isn't needed here. Call it without "
    "that when its turn comes; the user is asked then."
)
ALLOWED_ALREADY = (
    f"Nothing ran: the user allowed this already. Call it without `{ASK_AHEAD}` when the steps "
    "before it are really done."
)
ONE_BY_ONE = (
    "Nothing ran: no part of this line needs a yes, but only in calls of their own. Run them one "
    "by one."
)


@dataclass
class NotNow:
    """The call that is asked about does not run now, whatever the person said of it."""

    #: The agent called it only to have it asked about.
    ahead: bool = False
    #: The id of its entry on the list, once a part of it is there. The others join that one.
    entry: str = ""


_not_now: ContextVar[NotNow | None] = ContextVar("not_now", default=None)


def not_now() -> NotNow | None:
    """Whether the call that asks right now would not run on a yes. The yes stays then."""
    return _not_now.get()


@contextlib.contextmanager
def asking_not_now(ahead: bool) -> Iterator[None]:
    """Around the question, or the questions about the parts of one line."""
    token = _not_now.set(NotNow(ahead))
    try:
        yield
    finally:
        _not_now.reset(token)


def named(parts: Sequence[str]) -> str:
    """The commands *parts* in a sentence, each by its beginning."""
    names = [f"`{_beginning(part)}`" for part in parts]
    return " and ".join([", ".join(names[:-1]), names[-1]] if names[1:] else names)


def _beginning(text: str) -> str:
    line = " ".join(text.replace("\\\n", " ").split())
    return line if len(line) <= _NAME_CHARS else line[: _NAME_CHARS - 1] + "…"


def asked_ahead(parts: Sequence[str] = (), others: bool = False) -> str:
    """What the agent reads of a call with ``ask_ahead`` that is on the list now. *parts*: those
    of the line that are. *others*: the rest of it needs no yes."""
    which = named(parts) if parts else "this call"
    rest = " The rest of the line needs no yes." if others else ""
    it = "each of them by itself" if parts[1:] else "it"
    return (
        f"Nothing ran: the user is asked about {which} at the end of this turn.{rest} After the "
        f"yes, call {it} without `{ASK_AHEAD}` once the steps before it are really done, and not "
        "again in this turn. Go on with the other steps."
    )


def allowed_alone(parts: Sequence[str]) -> str:
    """The person allowed *parts* of a line, not the line."""
    each, them = ("each by itself", "them") if parts[1:] else ("alone", "it")
    return (
        f"Nothing ran: the user's yes is for {named(parts)} {each}, not for the whole line. Call "
        f"{them} so, and of the others only what hasn't run yet."
    )


def refused_part(part: str) -> str:
    """The person said no to one part of a line."""
    return (
        f"Nothing ran: the user said no to {named([part])}. Leave it, and don't do the same step "
        "in another way. Run the others in separate calls."
    )
