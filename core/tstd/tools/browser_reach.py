"""What the agent's browser reaches: a server in the chat's space, and nothing with the net off."""

from __future__ import annotations

from ..browser.address import LOCAL_SERVER, own_port, with_port
from ..session import Session

_MOVED = (
    "Port {inside} is taken on this computer, so the browser reaches the server in the "
    "closed-off space at port {here}."
)


async def reached(session: object, url: str) -> tuple[str, str]:
    """*url* as this computer reaches it, and what the agent has to know of it: a server that
    a command started in the chat's closed-off space has a port here (TD-5592), the same one
    when it was free."""
    whole = f"http://{url.strip()}" if LOCAL_SERVER.match(url.strip()) else url
    port = own_port(whole)
    if port is None or not isinstance(session, Session):
        return url, ""
    at = await session.way_to(port)
    if at is None or at == port:
        return url, ""
    return with_port(whole, at), _MOVED.format(inside=port, here=at)


def net_is_off(session: object) -> bool:
    """Whether it is an unattended run whose charter keeps the network off."""
    if not isinstance(session, Session):
        return False
    return session.contained and not session.boundary_config.allowed_hosts


__all__ = ["net_is_off", "reached"]
