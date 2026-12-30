"""Whose request a turn works on (TD-5604).

A chat works on what its person asked for, and an unattended run works to its signed charter.
Each has a goal, a list and review rounds of its own, and its end says how the job came out:
the steps in :mod:`tstd.turn_rules`. A helper works on what its chat gave it, and those steps
leave it alone until helpers own their request too.

Other questions have another answer and are asked where they come up: whether somebody is there to
answer (``ask_user``, ``exit_plan``, a job the agent proposes), whether the app may begin a turn by
itself (``turn_wait``), and what a run may use. An unattended run has a request of its own and
still has nobody beside it.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from .session import Session

#: A scheduled job and ``tst run`` are chats here: a person wrote what they are to do.
TurnOwner = Literal["chat", "grok", "charter_run", "helper"]

#: Whether a turn of each works on a request of its own. The one place that says so.
OWNS_REQUEST: Mapping[TurnOwner, bool] = MappingProxyType(
    {
        "chat": True,
        # Its request is the person's too, but ``grok_loop`` has none of those steps.
        "grok": True,
        "charter_run": True,
        "helper": False,
    }
)


def turn_owner(session: Session) -> TurnOwner:
    """What kind of work a turn of *session* is. A helper of an unattended run is a helper."""
    if session.delegate_depth >= 1:
        return "helper"
    if session.autonomy:
        return "charter_run"
    return "grok" if session.engine == "grok" else "chat"


def owns_request(session: Session) -> bool:
    """Whether a turn of *session* works on a request of its own, with a goal, a list, review
    rounds and an outcome."""
    return OWNS_REQUEST[turn_owner(session)]


def follows_its_chat(session: Session) -> bool:
    """Whether *session* is a helper whose goal and list are those of its chat. An unattended
    run is none: it has a list, though nothing holds it to that."""
    return turn_owner(session) == "helper" and not owns_request(session)


__all__ = ["OWNS_REQUEST", "TurnOwner", "follows_its_chat", "owns_request", "turn_owner"]
