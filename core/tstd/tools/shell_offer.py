"""What the agent is told of ``shell`` where commands run in a closed-off space (TD-5592).

``outside`` is offered only while the space is on, and not where the computer's settings
require it for every command. The words change only with the setting, so that the beginning of
a request stays the same for the provider's cache.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from .. import shell_sandbox

if TYPE_CHECKING:
    from ..provider import ToolDefinition
    from ..session import Session

OUTSIDE = "outside"

_IN_THE_SPACE = (
    " Commands run in a closed-off space of this chat{unasked}: they may write in the "
    "project and in /tmp (its own, kept between commands; caches and downloads belong there), "
    "{network}. The home folder can be read, but not its keys and sign-ins, and git's "
    "settings and hooks can't be changed. A server you start there answers the browser tools "
    "at its usual localhost address."
)
_WEBSITES = "and reach a list of websites with package registries on it"
_NO_NETWORK = "but have no network"
_LEAVING = (
    " Set outside: true for a command that needs more, for example another folder, another "
    "website, docker, ssh, sudo, git config or a global install. That one runs on the "
    "computer, and the user may be asked. git push always does."
)


def shell_offered(
    definitions: list[ToolDefinition] | None, session: Session
) -> list[ToolDefinition] | None:
    """*definitions* with ``shell`` described as it works in this chat now."""
    if definitions is None:
        return None
    section = session.boundary_config.sandbox
    inside = bool(section.enabled) and not session.contained
    may_leave = inside and shell_sandbox.may_leave(section, session.sandbox_defaults)
    found = []
    for each in definitions:
        shell = each.function
        if shell is None or shell.name != "shell":
            found.append(each)
            continue
        words, parameters = shell.description, shell.parameters
        if inside:
            network = _WEBSITES if shell_sandbox.network_allowed(section) else _NO_NETWORK
            unasked = ", without asking" if section.auto_allow else ""
            words += _IN_THE_SPACE.format(network=network, unasked=unasked)
        if may_leave:
            words += _LEAVING
        else:
            given = {k: v for k, v in parameters.get("properties", {}).items() if k != OUTSIDE}
            parameters = {**parameters, "properties": given}
        found.append(
            replace(each, function=replace(shell, description=words, parameters=parameters))
        )
    return found


__all__ = ["OUTSIDE", "shell_offered"]
