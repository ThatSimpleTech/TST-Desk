"""Whether one chat asks before it acts (TD-5586).

The computer-wide switch (skip-all, TD-804) is all or nothing: a person who
wants one chat to work without asking had to stop every chat from asking.
This is the same thing for one chat, or for one scheduled job's runs. The third
choice asks once, when the turn has ended (:mod:`tstd.held_asks`).

Two things it is not. It is not a setting of the project: a ``.tst`` value
would come with a cloned folder, so the choice is kept in the chat's own
row and the project's last choice in the app's data. And it is not the
computer-wide switch: a limit the person typed holds in a chat that works
freely, where that switch lifts it, so the two are read apart.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, get_args

from .policy import change_approvals, load_approvals
from .protocol import ChatPermissions, ChatPermissionsChanged, build_error
from .workspace_trust import workspace_key

if TYPE_CHECKING:
    from .config import ModelConfig
    from .session import Session

ASK: ChatPermissions = "ask"

#: Why a chat on the Grok engine can't ask at the end (TD-5593): Grok waits for each
#: answer and does nothing else meanwhile.
NOT_FOR_GROK = "A chat on the Grok engine can't ask at the end: Grok stops at each question."

#: The key in ``approvals.yaml`` for each project's last choice. A project
#: that asks has no entry, so the file holds only what the person changed.
_LAST = "last_permissions"


def read_permissions(value: object) -> ChatPermissions:
    """A stored choice; anything this build does not know asks, the safe read."""
    return value if value in get_args(ChatPermissions) else ASK  # type: ignore[return-value]


def may_work_freely(config: ModelConfig) -> bool:
    """False while something above the chat's own choice keeps it asking.

    A newer version's policy key closes it as it closes skip-all (TD-5399),
    and so does a machine policy that pins ``policy.skip_all`` to off (TD-5419):
    one chat at a time would be the way around that pin.
    """
    pinned, value = config.managed.pinned("policy.skip_all")
    return not config.policy_closed and not (pinned and value is not True)


def works_freely(session: Session, config: ModelConfig) -> bool:
    """Whether *session* runs a call without asking, by the person's choice for it.

    A job the agent proposed keeps the computer-wide switch away
    (``ignores_skip_all``, TD-5263), not this: only the person chooses it,
    for that job or in that chat.
    """
    return session.permissions == "free" and may_work_freely(config)


def refusal(session: Session, chosen: ChatPermissions, config: ModelConfig) -> str | None:
    """The error frame when *session* cannot be set to *chosen* now, else None."""
    if chosen == "at_end" and session.engine == "grok":
        code, why = "engine_mismatch", NOT_FOR_GROK
    elif chosen == "free" and not may_work_freely(config):
        code, why = (
            "closed_by_newer_data",
            (
                "Every chat asks for now: a setting of this computer that this version "
                "of TST Desk can't read holds it so."
            ),
        )
    elif session.router is None:
        code, why = (
            "session_not_live",
            (f"Session {session.id!r} has no live agent loop; its permissions cannot be changed"),
        )
    else:
        return None
    return build_error(code, why, session_id=session.id, in_reply_to="set_permissions")


async def keep_permissions_visible(session: Session) -> None:
    """Log the choice again when the log window no longer has it, as the goal's is.

    Called as a window attaches: one that finds nothing shows "Ask me", which a
    long chat that works freely would then say of itself.
    """
    if session.permissions == ASK:
        return
    if any(isinstance(e, ChatPermissionsChanged) for e in session.event_log.all_events):
        return
    await session.event_log.add(
        ChatPermissionsChanged(session_id=session.id, permissions=session.permissions, seq=1)
    )


def last_choice(data_dir: Path, project: str) -> ChatPermissions:
    """What a new chat in *project* starts with: the last choice made there."""
    kept = load_approvals(data_dir).get(_LAST)
    return read_permissions(kept.get(workspace_key(project))) if isinstance(kept, Mapping) else ASK


def keep_last_choice(data_dir: Path, project: str, chosen: ChatPermissions) -> None:
    """Remember *chosen* for the next new chat in *project*."""

    def change(held: dict[str, Any]) -> None:
        kept = held.pop(_LAST, None)
        last = dict(kept) if isinstance(kept, Mapping) else {}
        last.pop(workspace_key(project), None)
        if chosen != ASK:
            last[workspace_key(project)] = chosen
        if last:
            held[_LAST] = last

    change_approvals(data_dir, change)
