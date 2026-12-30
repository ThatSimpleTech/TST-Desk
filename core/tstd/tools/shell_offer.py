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
    " Commands run in this chat's closed-off space{unasked}: they write in the project and in "
    "/tmp (its own, kept between commands), {network}. Keys and sign-ins can't be read there, "
    "nor git's settings and hooks changed. A server there answers the browser tools at its "
    "localhost address."
)
_WEBSITES = "and reach a list of websites, package registries among them"
_NO_NETWORK = "with no network"
_LEAVING = (
    " outside: true runs one on the computer instead, and the user may be asked: for another "
    "folder or website, docker, ssh, sudo, git config, a global install. git push always does."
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
