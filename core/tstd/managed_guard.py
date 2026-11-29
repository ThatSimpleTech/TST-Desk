"""What a machine policy refuses, and how the window and Doctor hear of it (TD-5419).

Every refusal names the policy file, so the person knows the setting is
their organisation's, not a fault. Checks run at the point of use (a
server connecting, a model call, a chat starting in a folder) as well as
where a setting is saved, so nothing reaches a refused host or folder by a
path the Settings page does not show.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from .keychain import KeychainError
from .managed_policy import ManagedPolicy, expand_home
from .protocol import DiagnosticCheck, ManagedAllow, ManagedState

if TYPE_CHECKING:
    from .config import McpServerConfig, ModelConfig

MANAGED = "Managed by your organisation"


class PolicyRefusal(KeychainError):
    """A model call the machine policy refuses.

    A KeychainError, so every caller that already turns a missing key into
    a clear failure of that one call does the same for this.
    """


def remote_off(config: ModelConfig) -> bool:
    """The policy pins ``remote.bind`` to "": remote attach stays off."""
    policy = config.managed
    return policy.active and policy.lock.get("remote.bind") == ""


def pinned_bind(config: ModelConfig) -> str | None:
    """The address the policy pins remote attach to; it beats the remembered one."""
    policy = config.managed
    value = policy.lock.get("remote.bind") if policy.active else None
    if not isinstance(value, str):
        return None
    return value.strip() or None


def note(policy: ManagedPolicy) -> str:
    return f"{MANAGED} ({policy.path})."


def locked_refusal(config: ModelConfig, keys: Iterable[str]) -> str | None:
    """Why a write to *keys* (dotted, a section or a leaf) is refused, or None."""
    from .config import STRICT_SECTIONS

    policy = config.managed
    for key in keys:
        if policy.broken and key.split(".", 1)[0] in STRICT_SECTIONS:
            return (
                f"This setting is held at its most restrictive: your organisation's "
                f"policy file ({policy.path}) could not be read."
            )
        if policy.active and (
            policy.locks(key) or any(k.startswith(key + ".") for k in policy.lock)
        ):
            return note(policy)
    return None


def managed_paths(config: ModelConfig) -> list[list[str | int]]:
    """The config keys the policy pins, as editor paths; the strict sections when broken."""
    from .config import STRICT_SECTIONS

    policy = config.managed
    if policy.broken:
        return [[s] for s in sorted(STRICT_SECTIONS) if s != "policy"]
    if not policy.active:
        return []
    from .managed_policy import SPECIAL_LOCKS

    return [list(k.split(".")) for k in sorted(policy.lock) if k not in SPECIAL_LOCKS]


def editor_note(config: ModelConfig) -> str:
    """What the config editor says under a key in :func:`managed_paths`."""
    policy = config.managed
    if policy.broken:
        return locked_refusal(config, ["shell"]) or ""
    return note(policy) if policy.active else ""


def host_refusal(policy: ManagedPolicy, base_url: str) -> str | None:
    """Why a model call to *base_url* is refused, or None."""
    allowed = policy.effective_allow().model_hosts
    if allowed is None:
        return None
    host = (urlsplit(base_url).hostname or "").lower().rstrip(".")
    if host and host in allowed:
        return None
    return (
        f"{host or base_url} is not a model host your organisation allows "
        f"(policy file {policy.path})."
    )


def mcp_refusal(policy: ManagedPolicy, server_id: str, spec: McpServerConfig) -> str | None:
    """Why MCP server *server_id* may not run, or None. Matched by id, command or URL."""
    allowed = policy.effective_allow().mcp_servers
    if allowed is None:
        return None
    names = {server_id}
    if spec.command:
        names |= {spec.command[0], " ".join(spec.command)}
    if spec.url:
        names.add(spec.url)
    if names & set(allowed):
        return None
    return (
        f"MCP server {server_id} is not one your organisation allows (policy file {policy.path})."
    )


def _inside(folder: Path, roots: list[str]) -> bool:
    target = folder.expanduser().resolve()
    for root in roots:
        base = Path(expand_home(root)).resolve()
        if target == base or base in target.parents:
            return True
    return False


async def folder_refusal(policy: ManagedPolicy, folder: Path | str) -> str | None:
    """Why a chat may not run in *folder*, or None. Links are followed first."""
    roots = policy.effective_allow().workspace_roots
    if roots is None:
        return None
    if await asyncio.to_thread(_inside, Path(folder), roots):
        return None
    return f"{folder} is outside the folders your organisation allows (policy file {policy.path})."


def managed_state(config: ModelConfig) -> ManagedState | None:
    """setup_state's ``managed``: None when there is no policy file."""
    policy = config.managed
    if policy.state == "none":
        return None
    allow = policy.effective_allow()
    updates = policy.effective_updates()
    return ManagedState(
        path=str(policy.path),
        state=policy.state,
        reason=policy.reason,
        line=policy.line,
        locked_keys=sorted(policy.lock) if policy.active else [],
        overridden=config.managed_overrides,
        allow=ManagedAllow(
            mcp_servers=allow.mcp_servers,
            model_hosts=allow.model_hosts,
            workspace_roots=allow.workspace_roots,
        ),
        automatic_updates=updates.automatic,
        channel_pin=updates.channel_pin,
        closed=config.managed_closed,
        remote_attach_off=policy.broken or remote_off(config),
    )


def doctor_row(config: ModelConfig) -> DiagnosticCheck:
    """Doctor's ``policy`` row: what the file pins and allows, or why it is not used."""
    policy = config.managed
    where = str(policy.path)
    if policy.state == "none":
        return DiagnosticCheck(name="policy", status="skip", detail=f"No managed policy ({where}).")
    if policy.state == "ignored":
        return DiagnosticCheck(
            name="policy",
            status="warn",
            detail=(
                f"{where} is ignored: {policy.reason}. A managed policy must be owned by "
                "root (SYSTEM or Administrators on Windows) and not changeable by this user."
            ),
        )
    if policy.broken:
        at = f", line {policy.line}" if policy.line else ""
        return DiagnosticCheck(
            name="policy",
            status="fail",
            detail=f"{where} could not be read{at}: {policy.reason}. "
            + " ".join(config.managed_closed),
            fix=f"Ask your administrator to correct {where}. Your chats stay readable.",
        )
    return DiagnosticCheck(name="policy", status="ok", detail=_active_detail(config))


def _active_detail(config: ModelConfig) -> str:
    policy = config.managed
    parts = [f"Managed by {policy.path}"]
    if policy.lock:
        parts.append("locks " + ", ".join(sorted(policy.lock)))
    if config.managed_overrides:
        parts.append("overrides your " + ", ".join(config.managed_overrides))
    allow = policy.allow
    for label, values in (
        ("MCP servers", allow.mcp_servers),
        ("model hosts", allow.model_hosts),
        ("workspace folders", allow.workspace_roots),
    ):
        if values is not None:
            parts.append(f"allows {label}: " + (", ".join(values) if values else "none"))
    if policy.updates.automatic is not None:
        parts.append(f"automatic updates {'on' if policy.updates.automatic else 'off'}")
    if policy.updates.channel_pin:
        parts.append(f"stays on {policy.updates.channel_pin}.x")
    return "; ".join(parts) + "."
