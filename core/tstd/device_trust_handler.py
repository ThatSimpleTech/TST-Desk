"""The daemon's answer to ``set_device_trust`` (TD-5441).

Only the computer's window or CLI sends it. The verb is in
``peer_policy.GRANTING_VERBS``, refused there for every device, full trust
included; this handler checks again, so a change to the policy table alone
does not open it. (A device with full trust can still run a program here
that does what the window does; that is what full trust means.)

The grant and the revoke are logged by the store (``device_trust``), with
the device named. The device's own connections are sent a fresh
``setup_state`` at once, so its pages open or close what it may change,
and so are the computer's other windows.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from .device_trust import READ_ONLY_REVOKE, DeviceTrustStore, ReadOnlyFolder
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
    newest: Callable[[], str],
) -> str:
    """Give or remove full trust; acked with ``setup_state``."""
    if ws.peer_is_remote(connection) or ws.peer_view(connection).machine:
        return build_error(
            "loopback_only", "Only the computer itself can do that.", in_reply_to=msg.type
        )
    saved = True
    try:
        if msg.full_trust:
            trust.grant(msg.device_id)
        else:
            _, saved = trust.revoke(msg.device_id)
    except (NewerFile, ReadOnlyFolder) as e:
        # Both are ValueErrors: caught first, or they would read as a bad ask.
        return build_error("device_trust_failed", str(e), in_reply_to=msg.type)
    except ValueError as e:
        return build_error("bad_request", str(e), in_reply_to=msg.type)
    except OSError as e:
        return build_error(
            "device_trust_failed",
            f"Couldn't save the device trust file: {e.strerror or e}",
            in_reply_to=msg.type,
        )
    if not saved:
        # The reply still follows: the revoke applies, it only does not last.
        name = next((d.name for d in ws.devices.summaries() if d.id == msg.device_id), "The device")
        warning = build_error(
            "device_trust_not_saved", READ_ONLY_REVOKE.format(name=name), in_reply_to=msg.type
        )
        await ws.send_to(connection, warning)
    await setup_state()
    # Each send yields, and another window's change may go out meanwhile: what
    # follows it is never older (TD-5569).
    await ws.send_to_device(msg.device_id, lambda conn: scrub_wire_json(hub.finish(newest(), conn)))
    await ws.broadcast(newest(), loopback_only=True, exclude=connection)
    return newest()
