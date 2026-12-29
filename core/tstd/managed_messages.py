"""Which Settings messages a machine policy refuses, checked once at dispatch (TD-5419).

Each message that writes config.yaml (or the data folder's skip-all and
remote-attach switches) names the keys it writes; a pinned key refuses it
with the policy's note, before any handler runs. Messages that name a
model host or an MCP server are checked against the allow-lists too, so
Settings cannot add what the policy would refuse at use. The generic
config editor checks its own path (``set_config_value``), where its
refusal has a reply of its own.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from . import protocol as p
from .managed_guard import MANAGED, grok_refusal, host_refusal, locked_refusal
from .managed_guard import remote_off as remote_pinned_off

if TYPE_CHECKING:
    from .config import ModelConfig


def _keys(msg: p.ClientMessage) -> list[str]:
    """The config keys *msg* writes, dotted; [] for none."""
    if isinstance(msg, p.SetApiKey | p.SetCredential | p.DeleteCredential):
        return [f"credentials.{msg.credential}" if msg.credential else "credentials"]
    if isinstance(msg, p.SetPreset | p.AddModel):
        # Adding a model makes it the active one (review of TD-5419).
        return ["active_preset"]
    if isinstance(msg, p.SetBrainEveryMessage):
        return [f"presets.{msg.preset}.brain_every_message"]
    if isinstance(msg, p.SwitchPreset) and msg.make_default:
        return ["active_preset"]
    if isinstance(msg, p.SetPresetLabel):
        # A rename touches only these; the pinned default can be renamed.
        return [f"presets.{msg.name}.label", f"presets.{msg.name}.description"]
    if isinstance(msg, p.DeletePreset):
        return [f"presets.{msg.name}"]
    if isinstance(
        msg,
        p.SetTierSlug
        | p.SplitSharedRole
        | p.SetTierCredential
        | p.RefreshModelCards
        | p.SetTierContextWindow
        | p.SetPromptCache,
    ):
        tier = getattr(msg, "tier", None)
        return [f"presets.{msg.preset}.{tier}" if tier else f"presets.{msg.preset}"]
    if isinstance(msg, p.SetEngine):
        return ["engine.kind"]
    if isinstance(msg, p.SetJudgments):
        return ["judgments"]
    if isinstance(msg, p.SetMcpServer | p.DeleteMcpServer):
        return [f"mcp.servers.{msg.id}"]
    if isinstance(msg, p.SetMcpSecret | p.DeleteMcpSecret):
        return [f"mcp.servers.{msg.server_id}"]
    if isinstance(msg, p.ImportMcpServers):
        return ["mcp.servers"]
    if isinstance(msg, p.SetEmailNotify):
        return ["notify.email"]
    if isinstance(msg, p.SetSkipAllApprovals):
        return ["policy.skip_all"]
    if isinstance(msg, p.SetPermissions | p.SaveJob) and msg.permissions == "free":
        # One chat or one job at a time would be the way around the pin (TD-5586).
        return ["policy.skip_all"]
    return []


def message_refusal(config: ModelConfig, msg: p.ClientMessage) -> str | None:
    """Why the machine policy refuses *msg*, or None."""
    policy = config.managed
    if policy.state not in ("active", "broken"):
        return None
    keys = _keys(msg)
    if keys and (reason := locked_refusal(config, keys)) is not None:
        return reason
    pinned_active, active = policy.pinned("active_preset")
    if isinstance(msg, p.DeletePreset) and pinned_active and msg.name == active:
        return locked_refusal(config, ["active_preset"])
    remote_off = policy.broken or remote_pinned_off(config)
    if isinstance(msg, p.SetRemoteAttach) and msg.enabled and remote_off:
        return locked_refusal(config, ["remote.bind"]) or f"{MANAGED}: remote attach is off."
    wants_grok = isinstance(msg, p.AddGrokPreset) or (
        isinstance(msg, p.SetEngine) and msg.kind == "grok"
    )
    if wants_grok and (no_grok := grok_refusal(policy)) is not None:
        return no_grok
    base_url = getattr(msg, "base_url", None)
    if (
        isinstance(msg, p.AddModel | p.ListEndpointModels | p.SetApiKey | p.SetCredential)
        and isinstance(base_url, str)
        and base_url
    ):
        return host_refusal(policy, base_url)
    if isinstance(msg, p.SetMcpServer):
        return _new_server_refusal(config, msg)
    return None


def _new_server_refusal(config: ModelConfig, msg: p.SetMcpServer) -> str | None:
    from .config import McpServerConfig
    from .managed_guard import mcp_refusal

    spec = McpServerConfig.model_construct(command=list(msg.command or []), url=msg.url or "")
    return mcp_refusal(config.managed, msg.id, spec)
