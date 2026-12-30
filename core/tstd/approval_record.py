"""Who decided a pending approval, and how, as the audit log records it (TD-5421).

Every pending approval (a tool call's card, an external import, a Grok
permission request) is decided in :meth:`tstd.session.Session._await_approval_resolution`,
and each decision is one ``approvals`` row: the outcome, the approver's
device kind, the device's name where the kind does not say it all, a deny
reason, and the time.

The kinds are the ones the daemon can tell apart from the connection the
decision came on (:func:`approver_of`). A paired device's kind is its
authenticated device record's (review round 2), never a hello feature: a
client that says ``bridge`` is not thereby a paired computer.

- ``window``: this computer's own window (loopback, the window's features);
- ``os_notification``: an Approve or Deny button on the OS notification,
  which the main window sends with ``via: "os_notification"`` (TD-5320);
- ``cli``: any other loopback client (``tst run``, ``tst attach``, a script);
- ``phone``: a paired phone, named by its device record;
- ``paired_computer``: another computer's hub, named by its device record;
- ``remote_token``: the legacy remote token, which is no device;
- ``telegram``: a button under an alert in the person's Telegram chat (TD-5599);
- ``tst_desk``: no person: the approval timed out, a Stop came with no
  connection to name, or the worker asking was stopped by ``delegate_stop``
  or its turn's end (TD-5423).

Never a token, a key, a pairing secret or an address: a device is its
display name, or its public id when the record is gone, and the store
scrubs that text as it scrubs every other.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from .peer_policy import PeerView
    from .remote_devices import DeviceKind

ApproverKind = Literal[
    "window",
    "os_notification",
    "cli",
    "phone",
    "paired_computer",
    "remote_token",
    "tst_desk",
    "telegram",
]
APPROVER_KINDS: tuple[ApproverKind, ...] = (
    "window",
    "os_notification",
    "cli",
    "phone",
    "paired_computer",
    "remote_token",
    "tst_desk",
    "telegram",
)

#: approved / denied: Approve or Deny. always_allowed: Always allow saved a
#: rule and let the call run. skip_all: the "skip all approvals" switch
#: released it. stopped: Stop answered it, or the worker asking was stopped at
#: it (TD-5423). timed_out: approval_timeout_seconds.
ApprovalResult = Literal["approved", "denied", "always_allowed", "skip_all", "stopped", "timed_out"]
APPROVAL_RESULTS: tuple[ApprovalResult, ...] = (
    "approved",
    "denied",
    "always_allowed",
    "skip_all",
    "stopped",
    "timed_out",
)

#: What a window may say about where its Approve or Deny came from.
Via = Literal["card", "os_notification"]


@dataclass(frozen=True)
class Approver:
    """A device kind, and the device's name or id where the kind does not say it all."""

    kind: ApproverKind
    name: str | None = None


#: No person decided: a timeout, or a Stop with no connection to name.
TST_DESK = Approver("tst_desk")


@dataclass(frozen=True)
class ApprovalDecision:
    """One decided approval, as the audit writer records it."""

    tool_call_id: str
    outcome: ApprovalResult
    approver: Approver
    reason: str | None
    ts: float


def approver_of(
    peer: PeerView | None,
    device_id: str | None = None,
    device_kind: DeviceKind | None = None,
    device_name: str | None = None,
    via: Via | None = None,
) -> Approver:
    """Who a connection is, as an approver. ``peer`` None: no connection (TST Desk itself).

    ``device_id`` and ``device_kind`` are the device record the connection
    authenticated with (None for the loopback and legacy remote tokens): a
    paired device is what its record says, a phone or a paired computer. A
    peer's ``machine`` and ``phone`` are not read: a hello's ``bridge``
    feature sets ``machine``, and a modified client may send it (review
    round 2). ``via`` is believed only from this computer's window, the one
    place the OS notification's buttons are answered from (TD-5320).
    """
    if peer is None:
        return TST_DESK
    if device_id is not None:
        named = device_name or device_id
        return Approver("paired_computer" if device_kind == "machine" else "phone", named)
    if peer.remote:
        return Approver("remote_token")
    if peer.local_card:
        return Approver("os_notification" if via == "os_notification" else "window")
    return Approver("cli")


def decision_for(
    tool_call_id: str,
    decided: tuple[ApprovalResult, Approver] | None,
    approved: bool,
    detail: str | None,
    timed_out: bool,
    now: float,
) -> ApprovalDecision:
    """The row for one resolved approval.

    ``decided`` is what the resolver said (the outcome and who); a timeout
    is TST Desk's. A deny reason is kept; a Stop's or a timeout's is the
    outcome itself.
    """
    outcome: ApprovalResult
    if timed_out:
        outcome, by = "timed_out", TST_DESK
    elif decided is not None:
        outcome, by = decided
    else:
        outcome, by = ("approved" if approved else "denied"), TST_DESK
    reason = detail if outcome == "denied" else None
    return ApprovalDecision(tool_call_id, outcome, by, reason, now)
