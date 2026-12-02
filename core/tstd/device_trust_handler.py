"""The daemon's answer to ``set_device_trust`` (TD-5441).

Only the computer gives or removes a device's full trust. The verb is in
``peer_policy.LOOPBACK_VERBS``, refused there before full trust is looked
at; this handler checks again, so a later change to the policy table alone
cannot let a device give itself or another device full trust.

The grant and the revoke are logged by the store (``device_trust``), with
the device named. The device's own connections are sent a fresh
``setup_state`` at once, so its pages open or close what it may change,
and so are the computer's other windows.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from .device_trust import DeviceTrustStore
from .hub import Hub
from .phone_permissions import NewerFile
from .protocol import SetDeviceTrust, SetupState, build_error, scrub_wire_json
from .ws import WebSocketServer


async def handle_set_device_trust(
    msg: SetDeviceTrust,
    connection: Any,
    *,
    ws: WebSocketServer,
    hub: Hub,
    trust: DeviceTrustStore,
    setup_state: Callable[[], Awaitable[SetupState]],
) -> str:
    """Give or remove full trust; acked with ``setup_state``."""
    if ws.peer_is_remote(connection) or ws.peer_view(connection).machine:
        return build_error(
            "loopback_only", "Only the computer itself can do that.", in_reply_to=msg.type
        )
    try:
        if msg.full_trust:
            trust.grant(msg.device_id)
        else:
            trust.revoke(msg.device_id)
    except ValueError as e:
        return build_error("bad_request", str(e), in_reply_to=msg.type)
    except NewerFile as e:
        return build_error("device_trust_failed", str(e), in_reply_to=msg.type)
    except OSError as e:
        return build_error(
            "device_trust_failed",
            f"Couldn't save the device trust file: {e.strerror or e}",
            in_reply_to=msg.type,
        )
    state = scrub_wire_json((await setup_state()).model_dump_json())
    await ws.send_to_device(msg.device_id, lambda conn: scrub_wire_json(hub.finish(state, conn)))
    await ws.broadcast(state, loopback_only=True, exclude=connection)
    return state
