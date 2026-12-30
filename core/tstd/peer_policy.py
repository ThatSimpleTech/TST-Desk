"""Who a connection is, and which verbs it may send (TD-5015).

Three kinds of peer matter once computers pair with each other:

- A **viewer** opted in with ``hello.features: ["machines"]`` and is
  either loopback (this computer's own window) or a phone-kind device.
  Its session lists carry every paired computer's rows, and it may act
  on them by their bridged ids (the hub forwards).
- A **machine peer** is another computer's hub: a device whose record
  says ``kind: machine``, or any connection whose hello carries
  ``"bridge"``. It is deny-by-default: only ``MACHINE_PEER_VERBS``, own
  sessions only, never a bridged id, never a broadcast. It is never a
  viewer, so bridging stays one hop (A<->B and self-pairing cannot loop).
- Everything else (the CLI, the legacy remote token, an old client) sees
  exactly what it saw before TD-5015: own rows, no ``machine_list``.

A paired phone-kind device the computer gave full trust (TD-5441) is
checked with ``full_trust=True``: as the window is, but for
``GRANTING_VERBS``. The caller looks that up per message; this stays pure.

Pure: no I/O, no daemon imports. A test walks ``_KNOWN_CLIENT_TYPES`` so
a new verb starts refused for machine peers until it is classified here.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal
from urllib.parse import urlsplit

from .phone_permissions import LABELS
from .phone_verbs import PHONE_OPEN, PHONE_OPT_IN, never_from_a_phone, required_capabilities
from .protocol import (
    ClientMessage,
    DaemonEvent,
    ModelFallback,
    TierState,
    TurnComplete,
    build_error,
)

DeviceKind = Literal["phone", "machine"]

VIEWER_FEATURE = "machines"
BRIDGE_FEATURE = "bridge"
# A window that rebuilds chats: attach sends it ``conversation_history``
# (TD-5201). Orthogonal to the peer kind; a hub's lanes ask for it too.
HISTORY_FEATURE = "history"
# TD-5401: a client that shows the folder trust card and keeps its own text
# in memory only: the window. A CLI or a script never asks for it.
LOCAL_CARD_FEATURE = "local_card"
# TD-5411: a window that announces finished replies wants ``replay_done``
# after an attach's replay; a CLI or a script never asks for it.
REPLAY_DONE_FEATURE = "replay_done"
# TD-5578: a client that reads a replay in ``replay_events``, many events to a
# message. The window asks; an older one, a CLI or a hub gets them one by one.
REPLAY_EVENTS_FEATURE = "replay_events"
# TD-5599: a paired phone's connection for its alerts alone. It carries no broadcast
# and no other push, so a phone that lies asleep is woken for nothing else.
ALERTS_FEATURE = "alerts"
# With it: the phone's alerts were off until now. Only the phone knows that. It asks for
# this until it has the first list.
ALERTS_BEGIN_FEATURE = "alerts_begin"
# A client that applies Code feed deltas (TD-5442): its pushes carry only what changed.
CODE_FEED_DELTA_FEATURE = "code_feed_delta"

# What another computer's hub may ask of this one. Each was checked for a
# way to turn approvals off (DECISIONS TD-5015): presets carry only tier
# configs, set_plan only locks the brain tier and refuses writes (TD-5123),
# always_allow needs a pending approval and writes the narrowest rule (never
# class C). The approval
# switches themselves (set_skip_all_approvals, set_grok_mode,
# approve_grok_plan, start_autonomy, and TD-5586's set_permissions and
# always_allow_tool, the switch for one chat and for one tool) are not here.
MACHINE_PEER_VERBS: frozenset[str] = frozenset(
    {
        "list_sessions",
        "attach",
        "detach",
        "user_message",
        # TD-5155: a held message is a user_message the person already
        # wrote; sending or dropping it is the same act.
        "send_queued",
        "remove_queued",
        # TD-5597: a rule under "You asked for" is the person's own word to that
        # chat's agent, like a message. It grants nothing and blocks nothing.
        "edit_rule",
        "remove_rule",
        # TD-5597: older messages of a chat that an attach already shows the
        # newest of. It reads that chat and changes nothing.
        "load_history",
        "stop_turn",
        "cancel",
        "resume",
        "approve",
        "deny",
        "always_allow",
        # TD-5121: the person's answer to an ask_user question. Weaker than
        # approve: it only hands the model words, and changes no setting.
        "answer_question",
        # TD-5593: approve, deny, answer_question and review_plan for what a chat
        # held for the end. Each yes is for one call, once, as approve's is.
        "answer_held_asks",
        # TD-5123: approving or rejecting the agent's plan. Approving only
        # turns plan mode off (which set_plan already may), so normal
        # approvals apply again; it approves no tool call.
        "review_plan",
        "run_verify",
        "deny_verify",
        "new_session",
        "fork_from",
        # TD-5530: the failed last turn again, as it stands.
        "retry_turn",
        # TD-5602: the agent goes on without what it waits for.
        "end_wait",
        "set_branch",
        # TD-5154: /compact, "Summarize from here" and the gauge's button.
        # Like fork_from it rewrites only that session's model context.
        "compact_context",
        # TD-5125: "Restore files to here" and its preview. It writes only
        # files that session's agent changed, back to how they were, and
        # leaves a file changed by hand alone unless the person ticks it.
        "preview_restore_files",
        "restore_files",
        # TD-5601: the end of a job shows its result. The one opens a file that
        # this chat's own log names as a result, and no other; the other reads
        # which files a turn changed, as the preview above does.
        "open_result",
        "show_turn_changes",
        "set_tier",
        "set_plan",
        "set_effort",
        "set_fast",
        # TD-5195: the Ultracode switch, a per-session setting like set_fast.
        "set_ultracode",
        "set_session_preset",
        "rename_session",
        "set_session_star",
        "archive_session",
        "delete_session",
        "end_session",
        "get_instruction_stack",
        "memory_accept",
        "memory_edit",
        "memory_reject",
        # TD-5143: bytes of a file the agent sent, by id only. It reads
        # nothing else and changes nothing, so a viewer of a bridged
        # session can download what that session's agent sent.
        "read_artifact_chunk",
        # TD-5131: the chip count for a staged PDF, DOCX or XLSX. It reads
        # only the bytes it is handed, stores nothing and starts no turn.
        "extract_attachment",
        # TD-5440: the Code feed. It only reads this computer's feed folder;
        # a hub shows it to its own windows under this computer's name.
        "get_code_feed",
        # Only for its own device id; the existing pairing gate checks that.
        "remove_remote_device",
    }
)

# What a hub forwards for a bridged id: the same list less the self-removal
# and the Code feed, which names no session (the hub asks for it itself).
# ``list_sessions`` is answered from the hub's cache, never forwarded per
# call; it is listed so the UI's copy of this set matches the spec.
FORWARDED_VERBS: frozenset[str] = MACHINE_PEER_VERBS - {"remove_remote_device", "get_code_feed"}

# Approvals are never queued while a lane connects (A.8): a late approve
# could land after the person stopped expecting it. An answer to a question
# (TD-5121) and a plan review (TD-5123) are the same kind of decision.
APPROVAL_VERBS: frozenset[str] = frozenset(
    {"approve", "deny", "always_allow", "answer_question", "answer_held_asks", "review_plan"}
)

# The four machine verbs. ``list_machines`` is also open to viewers.
MACHINE_VERBS: frozenset[str] = frozenset(
    {"add_machine", "remove_machine", "list_machines", "reconnect_machine"}
)
VIEWER_MACHINE_VERBS: frozenset[str] = frozenset({"list_machines"})

# Verbs only this computer may send, from any peer kind. ``drain`` holds
# every local turn for a restart; a phone or another computer asking for
# that is not the person at the keyboard deploying (TD-5023).
# ``trust_workspace_config`` lets a repo's own settings loosen the wall
# (TD-5113); it is decided where the files can be read, at the computer.
# Accepting an agent-proposed steering edit writes the instructions every
# later turn follows (TD-5140), so it is decided there too; rejecting is
# open to a phone, and neither is a machine-peer verb.
# ``scan_local_servers`` (TD-5180) probes this computer's own model ports,
# a network call the person at the computer starts.
# Settings → Configuration (TD-5203) reaches every key of config.yaml: the
# commands this computer runs (hooks, language and MCP servers, the engine),
# where keys and tokens are sent, and the phone listener. The narrower pages
# a phone may use stay open to it; this one, reading included, is the
# computer's own.
# ``delete_preset`` (TD-5237) removes a model from the catalog. Copying or
# relabelling one from a phone is as narrow as ``add_model``; taking one
# away is done at the computer whose config it is.
# ``set_phone_permission`` (TD-5279) decides what a phone may change, so a
# phone never sends it: it could otherwise grant itself. It is the one
# phone permission with no setting.
# ``set_device_trust`` (TD-5441) gives or removes a device's full trust. A
# device with full trust may send the verbs here but those in
# ``GRANTING_VERBS``. (It can still run a program here that sends them as the
# window does: full trust is the window.)
LOOPBACK_VERBS: frozenset[str] = frozenset(
    {
        "set_phone_permission",
        "set_device_trust",
        # TD-5399: carrying on with a newer version's data is this computer's call.
        "plan_data_backup",
        "continue_with_backup",
        # TD-5585: room on this computer's disk. It takes the way back of every chat with it.
        "get_undo_size",
        "free_up_undo",
        "delete_preset",
        "drain",
        "trust_workspace_config",
        "steering_accept",
        "steering_edit",
        "scan_local_servers",
        "get_config_editor",
        "set_config_value",
        "reset_config_value",
        # TD-5592: what commands may reach on this computer, and that they no longer ask.
        "set_closed_space",
        "reach_server",
        # SETMODEL-04: putting config.yaml's last copy back is the computer's call.
        "restore_last_good_config",
        # SECUX2-01: what a folder's own files may tell the agent is the
        # computer's call, as for its config (trust_workspace_config).
        "decide_folder_trust",
        "revoke_folder_trust",
        # TD-5421: the audit log says what was done on this computer, by
        # whom; it is read and exported there, never from a phone or
        # another computer.
        "get_audit_rows",
        "export_audit",
        # TD-5425: a support bundle holds this computer's Doctor report,
        # settings and logs; it is planned and saved there, as the audit export.
        "plan_support_bundle",
        "save_support_bundle",
        # TD-5472: saved browser logins are this computer's keychain, and an
        # import reads (and its clean-up deletes) a file on this computer.
        "browser_logins_list",
        "browser_logins_import",
        "browser_login_remove",
        "browser_import_file_delete",
    }
)


# TD-5441: the messages that hand out access: giving or taking full trust,
# switching phone permissions, pairing another computer, and minting a
# pairing code for a new device. They are refused from every device, a
# device with full trust included, here and again where each is handled
# (``start_pairing`` by its own handler, ``add_machine`` by the hub's). That
# is not a wall around a full-trust device: it can run anything on this
# computer, and a program it runs can do what the window does.
GRANTING_VERBS: frozenset[str] = frozenset(
    {"set_device_trust", "set_phone_permission", "add_machine", "start_pairing"}
)
FULL_TRUST_REFUSAL = (
    "This gives access (full trust, phone permissions, pairing a device or another "
    "computer), so only the computer itself can send it."
)


@dataclass(frozen=True)
class PeerView:
    """One connection as the policy sees it."""

    remote: bool
    machine: bool
    viewer: bool
    history: bool = False
    # A paired phone: remote, with a device record of ``kind: phone``. Not
    # the legacy remote token, which is no device, and never a machine.
    phone: bool = False
    # This computer's window, which asked for the card's own text (TD-5401).
    local_card: bool = False
    # It asked for the card's own text, on either listener. Only the window,
    # or a device given full trust (TD-5441), is sent it.
    local_card_asked: bool = False
    # A client that wants ``replay_done`` after each attach's replay (TD-5411).
    replay_done: bool = False
    # A client that reads a replay in ``replay_events`` (TD-5578).
    replay_events: bool = False
    # A viewer that applies Code feed deltas (TD-5442).
    feed_delta: bool = False
    # A paired phone's connection for its alerts alone (TD-5599).
    alerts: bool = False
    # Those alerts were switched on just now.
    alerts_begin: bool = False

    @property
    def loopback(self) -> bool:
        return not self.remote


LOOPBACK_PLAIN = PeerView(remote=False, machine=False, viewer=False)


def classify(remote: bool, device_kind: DeviceKind | None, features: Iterable[str]) -> PeerView:
    """The peer kind for one handshaken connection.

    *device_kind* is None for the loopback token and the legacy remote
    token: neither is a device. ``"bridge"`` only ever narrows.
    """
    wanted = set(features)
    machine = device_kind == "machine" or BRIDGE_FEATURE in wanted
    phone = remote and not machine and device_kind == "phone"
    alerts = phone and ALERTS_FEATURE in wanted
    viewer = not (machine or alerts) and VIEWER_FEATURE in wanted and (not remote or phone)
    history = HISTORY_FEATURE in wanted
    local_card = LOCAL_CARD_FEATURE in wanted and not remote and not machine
    local_card_asked = LOCAL_CARD_FEATURE in wanted and not machine
    return PeerView(
        remote=remote,
        machine=machine,
        viewer=viewer,
        history=history,
        phone=phone,
        local_card=local_card,
        local_card_asked=local_card_asked,
        replay_done=REPLAY_DONE_FEATURE in wanted,
        replay_events=REPLAY_EVENTS_FEATURE in wanted and not machine,
        feed_delta=CODE_FEED_DELTA_FEATURE in wanted,
        alerts=alerts,
        alerts_begin=alerts and ALERTS_BEGIN_FEATURE in wanted,
    )


def placed_for_a_phone(kind: str) -> bool:
    """Whether a verb has been given a place in the phone inventory."""
    return kind in PHONE_OPEN or kind in PHONE_OPT_IN or kind in MACHINE_VERBS


# Loopback names say nothing about where a service lives.
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0"})
# What a machine peer reads where a service host was.
HOST_PLACEHOLDER = "model-service"


def service_hosts(config_dump: object) -> frozenset[str]:
    """Every non-loopback host a ``*base_url`` names in a dumped config (TD-5169).

    Tiers, their fallbacks and named keys all carry ``base_url``; each
    yields ``host:port`` and the bare host, so either spelling in a
    message can be replaced.
    """
    found: set[str] = set()

    def add(url: str) -> None:
        parts = urlsplit(url if "//" in url else f"//{url}")
        host = parts.hostname
        if not host or host in _LOOPBACK_HOSTS:
            return
        found.add(parts.netloc.rsplit("@", 1)[-1])
        found.add(host)

    def walk(node: object) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                named = isinstance(key, str) and key.endswith(("base_url", "base_urls"))
                if named and isinstance(value, str):
                    if value:
                        add(value)
                elif named and isinstance(value, list | tuple):
                    # A tier's ``fallback_base_urls``: hosts it fails over to.
                    for url in value:
                        if isinstance(url, str) and url:
                            add(url)
                else:
                    walk(value)
        elif isinstance(node, list | tuple):
            for item in node:
                walk(item)

    walk(config_dump)
    return frozenset(found)


def outbound_event(event: DaemonEvent, peer: PeerView, hosts: Collection[str] = ()) -> DaemonEvent:
    """*event* as *peer* may see it: another computer never learns service hosts (TD-5169).

    The title bar's ``hosts``, a fallback's ``from_host``/``to_host`` and a
    failure's ``host`` say where this computer's models live. A phone keeps them (it edits
    Services); a machine peer gets the slugs without the hosts, and a hub
    relays a bridged session to its own clients with them already gone.
    *hosts* (from ``service_hosts``) are also replaced anywhere in the
    event's text, such as a turn's "Failed to connect to <url>" error.
    A later reply that lists a service's models (``service_models``) is
    never a machine-peer verb, so it never reaches one either.
    """
    if not peer.machine:
        return event
    if isinstance(event, TierState) and event.hosts:
        event = event.model_copy(update={"hosts": {}})
    elif isinstance(event, ModelFallback) and (event.from_host or event.to_host):
        event = event.model_copy(update={"from_host": "", "to_host": ""})
    elif isinstance(event, TurnComplete) and event.failure is not None:
        # TD-5530: the key's name goes too. A key is stored on the computer
        # that uses it, so a window over there has nothing to do with it.
        failure = event.failure.model_copy(update={"host": "", "credential": ""})
        event = event.model_copy(update={"failure": failure})
    if not hosts:
        return event
    pattern = _host_pattern(frozenset(hosts))
    changed = False

    def scrub(node: object) -> object:
        # String values only: a key, or the JSON around a value, is never
        # touched, so the event always parses back.
        nonlocal changed
        if isinstance(node, str):
            out = pattern.sub(HOST_PLACEHOLDER, node)
            changed = changed or out != node
            return out
        if isinstance(node, dict):
            return {key: scrub(value) for key, value in node.items()}
        if isinstance(node, list):
            return [scrub(item) for item in node]
        return node

    scrubbed = scrub(event.model_dump(mode="json"))
    if not changed:
        return event
    return type(event).model_validate(scrubbed)


@lru_cache(maxsize=8)
def _host_pattern(hosts: frozenset[str]) -> re.Pattern[str]:
    """Each host as a whole name: not ``10.0.0.5`` inside ``10.0.0.50``.

    Longest first, so ``host:port`` goes before the bare host inside it.
    """
    names = "|".join(re.escape(h) for h in sorted(hosts, key=len, reverse=True))
    return re.compile(rf"(?<![\w.-])(?:{names})(?![\w-]|\.\w)", re.IGNORECASE)


def message_session_id(msg: ClientMessage) -> str | None:
    """The message's ``session_id`` when it has one."""
    value = getattr(msg, "session_id", None)
    return value if isinstance(value, str) else None


def check(
    msg: ClientMessage,
    peer: PeerView,
    *,
    bridged: bool,
    grants: Collection[str] = (),
    full_trust: bool = False,
) -> str | None:
    """A ready error frame when *peer* may not send *msg*, else None.

    *bridged* says the message's ``session_id`` is in the bridged grammar.
    Forwarding itself is the daemon's call; this only refuses. *grants* are
    the phone permissions switched on right now (TD-5279); a caller that
    passes none refuses every opt-in verb from a phone. *full_trust* says
    the paired phone-kind device sending it holds full trust (TD-5441): it
    is checked as this computer's window is, needing no grant, held to no
    never-list and sending the computer's own verbs, except
    ``GRANTING_VERBS``. It means nothing for any other peer.
    """
    sid = message_session_id(msg)
    trusted = full_trust and (peer.phone or peer.machine)
    if trusted and msg.type in GRANTING_VERBS:
        return build_error("loopback_only", FULL_TRUST_REFUSAL, in_reply_to=msg.type)
    if msg.type in LOOPBACK_VERBS and (peer.remote or peer.machine) and not trusted:
        return build_error(
            "loopback_only", "Only the computer itself can do that.", in_reply_to=msg.type
        )
    # TD-5297: some acts are the computer's whatever a phone was granted,
    # unless the computer gave that device full trust (TD-5441).
    if peer.remote and not peer.machine and not trusted and never_from_a_phone(msg):
        return build_error(
            "loopback_only", "Only the computer itself can do that.", in_reply_to=msg.type
        )
    # TD-5279: only a paired phone can use a grant. The legacy remote token
    # is no device, so nothing switches these on for it; another computer
    # is refused below as it always was. A device with full trust needs none.
    held = grants if peer.phone else ()
    missing = [c for c in required_capabilities(msg) if c not in held]
    if missing and peer.remote and not peer.machine and not trusted:
        return build_error(
            "phone_permission_off",
            f"Turn on '{LABELS[missing[0]]}' under Settings, Phones and devices "
            "on the computer to do this from a phone.",
            in_reply_to=msg.type,
        )
    # TD-5284: a verb nobody has placed for a phone is not open to one. A
    # device with full trust also sends the computer's own verbs (TD-5441).
    placed = placed_for_a_phone(msg.type) or (trusted and msg.type in LOOPBACK_VERBS)
    if peer.remote and not peer.machine and not placed:
        return build_error(
            "loopback_only", "Only the computer itself can do that.", in_reply_to=msg.type
        )
    # TD-5118: a turn's own allow rules switch approvals off for it, so they
    # come only from ``tst run`` on this computer, for its own sessions; a
    # phone or another computer still approves call by call. A device with
    # full trust may set them as the computer does (TD-5441).
    if getattr(msg, "run_permissions", None) is not None and (
        (peer.remote and not trusted) or peer.machine or bridged
    ):
        return build_error(
            "loopback_only",
            "Only tst run on this computer can set a turn's permissions, and only for "
            "this computer's own sessions.",
            session_id=sid,
            in_reply_to=msg.type,
        )
    if peer.machine:
        if msg.type not in MACHINE_PEER_VERBS:
            return build_error(
                "not_allowed",
                "Another computer can't do that here. Use this computer itself.",
                session_id=sid,
                in_reply_to=msg.type,
            )
        if bridged:
            return build_error(
                "bridged_session",
                "That session is on another computer. Open it from the computer it runs on.",
                session_id=sid,
                in_reply_to=msg.type,
            )
        return None
    if msg.type in MACHINE_VERBS:
        # Full trust reaches every machine verb but pairing one (GRANTING_VERBS).
        if peer.loopback or trusted or (peer.viewer and msg.type in VIEWER_MACHINE_VERBS):
            return None
        return build_error(
            "loopback_only",
            "Only the computer itself can add or remove computers.",
            in_reply_to=msg.type,
        )
    if bridged and peer.viewer and msg.type not in FORWARDED_VERBS:
        return build_error(
            "not_on_remote",
            "That doesn't work for a session on another computer yet.",
            session_id=sid,
            in_reply_to=msg.type,
        )
    return None
