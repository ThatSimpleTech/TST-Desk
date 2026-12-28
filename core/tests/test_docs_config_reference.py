"""The configuration reference is checked against the loaders (TD-1503).

A configuration reference whose examples do not parse is worse than none —
it teaches a shape the product rejects, and the reader trusts it.  So every
YAML block in ``docs/configuration.md`` carries an HTML comment naming how
it should be checked, and this module runs each one through the real
loaders rather than an imitation of them.

Three kinds of rot are caught here beyond "does it parse":

* **A key that stopped existing.**  Both config models ignore unknown keys
  (pydantic's default), so a stale key in an example validates cleanly and
  documents nothing.  Every mapping in a valid example is checked against
  the model's own field names.
* **A key that never got documented.**  Each field of every config model
  must appear in the prose, so adding one to a schema fails this test until
  the reference catches up.
* **A slug copied out of the shipped config.**  The landscape moves weekly
  (spec §7); a slug pasted into prose is stale by the next release, so the
  reference must point at the shipped config instead of restating it.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest
import yaml

from tstd.attachments import (
    DEFAULT_MAX_COUNT,
    DEFAULT_MAX_FILE_BYTES,
    DEFAULT_MAX_TOTAL_BYTES,
    AttachmentLimits,
)
from tstd.boundary_config import (
    DEFAULT_MAX_ITERATIONS,
    DEFAULT_SPEND_USD,
    DEFAULT_WALL_CLOCK_HOURS,
    DEFAULT_WRITABLE_PATHS,
    BoundaryConfig,
    BoundarySection,
    CapsSection,
    MemorySection,
    StopCheckSection,
    WorktreeSection,
    load_workspace_boundary,
)
from tstd.config import (
    TIER_NAMES,
    AccessibilityConfig,
    AutonomyConfig,
    ClearToolResultsConfig,
    ComputerUseConfig,
    ConfigError,
    ConnectorsConfig,
    CredentialConfig,
    DiscordNotifyConfig,
    EmailNotifyConfig,
    EmbeddingsConfig,
    EngineConfig,
    GithubConnectorConfig,
    GoogleConnectorConfig,
    GroundingConfig,
    JudgmentsConfig,
    McpConfig,
    McpServerConfig,
    McpToolSearchConfig,
    MicrosoftConnectorConfig,
    ModelConfig,
    NotifyConfig,
    NtfyNotifyConfig,
    Preset,
    ProjectContextConfig,
    RemoteConfig,
    SearchConfig,
    SessionConfig,
    ShellConfig,
    ShellReadOnlyConfig,
    SlackNotifyConfig,
    SpeechConfig,
    SteeringConfig,
    TelegramNotifyConfig,
    TierConfig,
    VoiceConfig,
    WorktreeConfig,
    default_config_yaml,
    load_config,
)
from tstd.hooks_config import AfterWriteHook, HookEntry, HooksConfig, load_workspace_hooks
from tstd.logging import LINUX_DATA_DIR_NAME
from tstd.lsp_config import LspConfig, LspServerConfig
from tstd.policy import PolicyConfig, PolicyRule, load_approved_imports, load_policy
from tstd.shell_sandbox import SandboxSection

ROOT = Path(__file__).resolve().parent.parent.parent
DOC = ROOT / "docs" / "configuration.md"

VALID_KINDS = frozenset({"model", "tier", "workspace"})
INVALID_KINDS = frozenset({"model-invalid", "tier-invalid", "workspace-invalid"})

# `.tst/config.yaml` is one file with several readers, each owning a
# section; the union is what a workspace example may legally declare.
WORKSPACE_SECTIONS = frozenset(
    set(BoundaryConfig.model_fields) | {"policy", "approved_external_imports", "hooks"}
)

_MARKER = re.compile(r"^<!--\s*verify:\s*([a-z-]+)\s*-->\s*$")
_FENCE = re.compile(r"^```(\w*)\s*$")


class Example:
    """One annotated YAML block: its kind, its text, and where it lives."""

    def __init__(self, kind: str, body: str, line: int) -> None:
        self.kind = kind
        self.body = body
        self.line = line

    def __repr__(self) -> str:  # pragma: no cover - pytest ids only
        return f"{self.kind}@L{self.line}"


def _doc_text() -> str:
    assert DOC.exists(), f"{DOC} is missing"
    return DOC.read_text(encoding="utf-8")


def _examples() -> list[Example]:
    """Every ``yaml`` block in the reference, paired with its verify marker.

    An unmarked block is an error rather than a skip: the point is that no
    example can be added to the reference without also being checked.
    """
    lines = _doc_text().split("\n")
    found: list[Example] = []
    pending: str | None = None
    index = 0
    while index < len(lines):
        line = lines[index]
        marker = _MARKER.match(line)
        if marker:
            pending = marker.group(1)
            index += 1
            continue

        fence = _FENCE.match(line)
        if fence and fence.group(1) == "yaml":
            assert pending is not None, f"{DOC}:{index + 1}: yaml block has no `verify:` marker"
            close = index + 1
            while close < len(lines) and lines[close].strip() != "```":
                close += 1
            assert close < len(lines), f"{DOC}:{index + 1}: unterminated yaml block"
            found.append(Example(pending, "\n".join(lines[index + 1 : close]), index + 1))
            pending = None
            index = close + 1
            continue

        if fence or line.strip():
            # A marker only reaches the block that immediately follows it.
            pending = None
        index += 1

    assert found, "the reference has no verifiable examples"
    return found


EXAMPLES = _examples()
VALID = [e for e in EXAMPLES if e.kind in VALID_KINDS]
INVALID = [e for e in EXAMPLES if e.kind in INVALID_KINDS]


def _wrap_tier(block: str) -> str:
    """Put one tier's mapping into an otherwise minimal config."""
    body: Any = yaml.safe_load(block)
    assert isinstance(body, dict), "a `tier` example must be a mapping of tier keys"
    doc = {"presets": {"demo": dict.fromkeys(TIER_NAMES, body)}, "active_preset": "demo"}
    return yaml.safe_dump(doc, sort_keys=False)


def _load(example: Example, tmp: Path) -> None:
    """Run one example through the loader(s) that own its file."""
    kind = example.kind.removesuffix("-invalid")
    if kind in ("model", "tier"):
        text = example.body if kind == "model" else _wrap_tier(example.body)
        path = tmp / "config.yaml"
        path.write_text(text, encoding="utf-8")
        load_config(path)
        return

    workspace = tmp / "workspace"
    (workspace / ".tst").mkdir(parents=True, exist_ok=True)
    (workspace / ".tst" / "config.yaml").write_text(example.body, encoding="utf-8")
    # One file, three readers — a workspace example has to satisfy all of
    # them, since the daemon runs all three over the same bytes.
    load_workspace_boundary(workspace)
    load_policy(workspace)
    load_approved_imports(workspace)
    load_workspace_hooks(workspace)


@pytest.mark.parametrize("example", EXAMPLES, ids=repr)
def test_marker_kinds_are_known(example: Example) -> None:
    assert example.kind in VALID_KINDS | INVALID_KINDS, (
        f"{DOC}:{example.line}: unknown verify kind {example.kind!r}"
    )


@pytest.mark.parametrize("example", VALID, ids=repr)
def test_valid_examples_load(example: Example) -> None:
    """Every example the reference presents as correct actually validates."""
    with TemporaryDirectory() as d:
        try:
            _load(example, Path(d))
        except ConfigError as e:
            raise AssertionError(f"{DOC}:{example.line}: example does not load: {e}") from e


@pytest.mark.parametrize("example", INVALID, ids=repr)
def test_invalid_examples_are_rejected(example: Example) -> None:
    """An example shown as a mistake is still a mistake the loader catches."""
    with TemporaryDirectory() as d, pytest.raises(ConfigError):
        _load(example, Path(d))


_TIER_FIELDS = frozenset(TierConfig.model_fields)
_MODEL_FIELDS = frozenset(ModelConfig.model_fields)
_SEARCH_FIELDS = frozenset(SearchConfig.model_fields)
_EMBEDDINGS_FIELDS = frozenset(EmbeddingsConfig.model_fields)
_PROJECT_CONTEXT_FIELDS = frozenset(ProjectContextConfig.model_fields)
_STEERING_FIELDS = frozenset(SteeringConfig.model_fields)
_SESSION_FIELDS = frozenset(SessionConfig.model_fields)
_CLEAR_TOOL_RESULTS_FIELDS = frozenset(ClearToolResultsConfig.model_fields)
_SHELL_FIELDS = frozenset(ShellConfig.model_fields)
_SHELL_READ_ONLY_FIELDS = frozenset(ShellReadOnlyConfig.model_fields)
_COMPUTER_USE_FIELDS = frozenset(ComputerUseConfig.model_fields)
_GROUNDING_FIELDS = frozenset(GroundingConfig.model_fields)
_ACCESSIBILITY_FIELDS = frozenset(AccessibilityConfig.model_fields)
_JUDGMENTS_FIELDS = frozenset(JudgmentsConfig.model_fields)
_REMOTE_FIELDS = frozenset(RemoteConfig.model_fields)
_NOTIFY_FIELDS = frozenset(NotifyConfig.model_fields)
_AUTONOMY_FIELDS = frozenset(AutonomyConfig.model_fields)
_ENGINE_FIELDS = frozenset(EngineConfig.model_fields)
_VOICE_FIELDS = frozenset(VoiceConfig.model_fields)
_MCP_FIELDS = frozenset(McpConfig.model_fields)
_MCP_SERVER_FIELDS = frozenset(McpServerConfig.model_fields)
_MCP_TOOL_SEARCH_FIELDS = frozenset(McpToolSearchConfig.model_fields)
_SLACK_NOTIFY_FIELDS = frozenset(SlackNotifyConfig.model_fields)
_NTFY_NOTIFY_FIELDS = frozenset(NtfyNotifyConfig.model_fields)
_DISCORD_NOTIFY_FIELDS = frozenset(DiscordNotifyConfig.model_fields)
_TELEGRAM_NOTIFY_FIELDS = frozenset(TelegramNotifyConfig.model_fields)
_EMAIL_NOTIFY_FIELDS = frozenset(EmailNotifyConfig.model_fields)
_CONNECTORS_FIELDS = frozenset(ConnectorsConfig.model_fields)
_GITHUB_CONNECTOR_FIELDS = frozenset(GithubConnectorConfig.model_fields)
_MICROSOFT_CONNECTOR_FIELDS = frozenset(MicrosoftConnectorConfig.model_fields)
_GOOGLE_CONNECTOR_FIELDS = frozenset(GoogleConnectorConfig.model_fields)
_SPEECH_FIELDS = frozenset(SpeechConfig.model_fields)
_PRESET_FIELDS = frozenset(Preset.model_fields)
_CREDENTIAL_FIELDS = frozenset(CredentialConfig.model_fields)
_SECTION_FIELDS = frozenset(BoundarySection.model_fields)
_CAPS_FIELDS = frozenset(CapsSection.model_fields)
_MEMORY_FIELDS = frozenset(MemorySection.model_fields)
_WORKTREE_FIELDS = frozenset(WorktreeConfig.model_fields)
_WORKSPACE_WORKTREE_FIELDS = frozenset(WorktreeSection.model_fields)
_STOP_CHECK_FIELDS = frozenset(StopCheckSection.model_fields)
_SANDBOX_FIELDS = frozenset(SandboxSection.model_fields)
_ATTACHMENT_FIELDS = frozenset(AttachmentLimits.model_fields)
_AFTER_WRITE_FIELDS = frozenset(AfterWriteHook.model_fields)
_POLICY_FIELDS = frozenset(PolicyConfig.model_fields)
_RULE_FIELDS = frozenset(PolicyRule.model_fields)
_HOOKS_FIELDS = frozenset(HooksConfig.model_fields)
_HOOK_FIELDS = frozenset(HookEntry.model_fields)
_LSP_FIELDS = frozenset(LspConfig.model_fields)
_LSP_SERVER_FIELDS = frozenset(LspServerConfig.model_fields)


def _check_keys(mapping: Any, fields: frozenset[str], where: str) -> None:
    assert isinstance(mapping, dict), f"{where}: expected a mapping"
    unknown = sorted(set(mapping) - fields)
    assert not unknown, f"{where}: key(s) not in the schema: {', '.join(unknown)}"


def _check_tier(data: Any, where: str) -> None:
    """A tier's keys, and each backup's (TD-5120): a backup is a tier too."""
    _check_keys(data, _TIER_FIELDS, where)
    for i, backup in enumerate(data.get("fallbacks") or []):
        _check_keys(backup, _TIER_FIELDS - {"fallbacks"}, f"{where}.fallbacks[{i}]")


def _check_hooks(data: Any, where: str) -> None:
    _check_keys(data, _HOOKS_FIELDS, f"{where} hooks")
    for event, entries in data.items():
        fields = _AFTER_WRITE_FIELDS if event == "after_write" else _HOOK_FIELDS
        for i, entry in enumerate(entries or []):
            _check_keys(entry, fields, f"{where} hooks.{event}[{i}]")


def _check_workspace(data: dict[str, Any], where: str) -> None:
    _check_keys(data, WORKSPACE_SECTIONS, where)
    if "hooks" in data:
        _check_hooks(data["hooks"], where)
    if "boundary" in data:
        _check_keys(data["boundary"], _SECTION_FIELDS, f"{where} boundary")
    if "caps" in data:
        _check_keys(data["caps"], _CAPS_FIELDS, f"{where} caps")
    if "attachments" in data:
        _check_keys(data["attachments"], _ATTACHMENT_FIELDS, f"{where} attachments")
    if "memory" in data:
        _check_keys(data["memory"], _MEMORY_FIELDS, f"{where} memory")
    if "worktree" in data:
        _check_keys(data["worktree"], _WORKSPACE_WORKTREE_FIELDS, f"{where} worktree")
    if "stop_check" in data:
        _check_keys(data["stop_check"], _STOP_CHECK_FIELDS, f"{where} stop_check")
    if "sandbox" in data:
        _check_keys(data["sandbox"], _SANDBOX_FIELDS, f"{where} sandbox")
    if "policy" in data:
        _check_keys(data["policy"], _POLICY_FIELDS, f"{where} policy")
        for i, rule in enumerate(data["policy"].get("rules", [])):
            _check_keys(rule, _RULE_FIELDS, f"{where} policy.rules[{i}]")


@pytest.mark.parametrize("example", VALID, ids=repr)
def test_example_keys_exist_in_the_schema(example: Example) -> None:
    """Unknown keys are ignored at load, so they need catching here.

    Without this, an example could keep documenting a key that had been
    renamed or removed and every loader check would still pass.
    """
    where = f"{DOC}:{example.line}"
    data: Any = yaml.safe_load(example.body)
    if data is None:
        return  # a comment-only example declares nothing

    if example.kind == "tier":
        _check_tier(data, where)
    elif example.kind == "model":
        _check_keys(data, _MODEL_FIELDS, where)
        if "search" in data:
            _check_keys(data["search"], _SEARCH_FIELDS, f"{where} search")
        if "embeddings" in data:
            _check_keys(data["embeddings"], _EMBEDDINGS_FIELDS, f"{where} embeddings")
        if "project_context" in data:
            _check_keys(
                data["project_context"], _PROJECT_CONTEXT_FIELDS, f"{where} project_context"
            )
        if "steering" in data:
            _check_keys(data["steering"], _STEERING_FIELDS, f"{where} steering")
        if "session" in data:
            _check_keys(data["session"], _SESSION_FIELDS, f"{where} session")
        if "clear_tool_results" in data:
            _check_keys(
                data["clear_tool_results"],
                _CLEAR_TOOL_RESULTS_FIELDS,
                f"{where} clear_tool_results",
            )
        if "shell" in data:
            _check_keys(data["shell"], _SHELL_FIELDS, f"{where} shell")
            if "read_only" in data["shell"]:
                _check_keys(
                    data["shell"]["read_only"], _SHELL_READ_ONLY_FIELDS, f"{where} shell.read_only"
                )
        if "engine" in data:
            _check_keys(data["engine"], _ENGINE_FIELDS, f"{where} engine")
        if "voice" in data:
            _check_keys(data["voice"], _VOICE_FIELDS, f"{where} voice")
        if "computer_use" in data:
            _check_keys(data["computer_use"], _COMPUTER_USE_FIELDS, f"{where} computer_use")
            if "grounding" in data["computer_use"]:
                _check_keys(
                    data["computer_use"]["grounding"],
                    _GROUNDING_FIELDS,
                    f"{where} computer_use.grounding",
                )
            if "accessibility" in data["computer_use"]:
                _check_keys(
                    data["computer_use"]["accessibility"],
                    _ACCESSIBILITY_FIELDS,
                    f"{where} computer_use.accessibility",
                )
        if "judgments" in data:
            _check_keys(data["judgments"], _JUDGMENTS_FIELDS, f"{where} judgments")
        if "remote" in data:
            _check_keys(data["remote"], _REMOTE_FIELDS, f"{where} remote")
        if "notify" in data:
            _check_keys(data["notify"], _NOTIFY_FIELDS, f"{where} notify")
            if "slack" in data["notify"]:
                _check_keys(data["notify"]["slack"], _SLACK_NOTIFY_FIELDS, f"{where} notify.slack")
            if "ntfy" in data["notify"]:
                _check_keys(data["notify"]["ntfy"], _NTFY_NOTIFY_FIELDS, f"{where} notify.ntfy")
            if "discord" in data["notify"]:
                _check_keys(
                    data["notify"]["discord"], _DISCORD_NOTIFY_FIELDS, f"{where} notify.discord"
                )
            if "telegram" in data["notify"]:
                _check_keys(
                    data["notify"]["telegram"],
                    _TELEGRAM_NOTIFY_FIELDS,
                    f"{where} notify.telegram",
                )
            if "email" in data["notify"]:
                _check_keys(
                    data["notify"]["email"],
                    _EMAIL_NOTIFY_FIELDS,
                    f"{where} notify.email",
                )
        if "connectors" in data:
            _check_keys(data["connectors"], _CONNECTORS_FIELDS, f"{where} connectors")
            if "github" in data["connectors"]:
                _check_keys(
                    data["connectors"]["github"],
                    _GITHUB_CONNECTOR_FIELDS,
                    f"{where} connectors.github",
                )
            if "microsoft" in data["connectors"]:
                _check_keys(
                    data["connectors"]["microsoft"],
                    _MICROSOFT_CONNECTOR_FIELDS,
                    f"{where} connectors.microsoft",
                )
            if "google" in data["connectors"]:
                _check_keys(
                    data["connectors"]["google"],
                    _GOOGLE_CONNECTOR_FIELDS,
                    f"{where} connectors.google",
                )
        if "speech" in data:
            _check_keys(data["speech"], _SPEECH_FIELDS, f"{where} speech")
        if "hooks" in data:
            _check_hooks(data["hooks"], where)
        if "worktree" in data:
            _check_keys(data["worktree"], _WORKTREE_FIELDS, f"{where} worktree")
        if "autonomy" in data:
            _check_keys(data["autonomy"], _AUTONOMY_FIELDS, f"{where} autonomy")
        if "hooks" in data:
            _check_hooks(data["hooks"], where)
        if "mcp" in data:
            _check_keys(data["mcp"], _MCP_FIELDS, f"{where} mcp")
            servers = data["mcp"].get("servers")
            if isinstance(servers, dict):
                for sid, body in servers.items():
                    _check_keys(body, _MCP_SERVER_FIELDS, f"{where} mcp.servers.{sid}")
            search = data["mcp"].get("tool_search")
            if isinstance(search, dict):
                _check_keys(search, _MCP_TOOL_SEARCH_FIELDS, f"{where} mcp.tool_search")
        if "lsp" in data:
            _check_keys(data["lsp"], _LSP_FIELDS, f"{where} lsp")
            for i, server in enumerate(data["lsp"].get("servers") or []):
                _check_keys(server, _LSP_SERVER_FIELDS, f"{where} lsp.servers[{i}]")
        if "credentials" in data:
            for cid, body in data["credentials"].items():
                _check_keys(body, _CREDENTIAL_FIELDS, f"{where} credentials.{cid}")
        for name, preset in data.get("presets", {}).items():
            _check_keys(preset, _PRESET_FIELDS, f"{where} presets.{name}")
            for tier, body in preset.items():
                _check_tier(body, f"{where} presets.{name}.{tier}")
    else:
        _check_workspace(data, where)


def test_every_config_key_is_documented() -> None:
    """Criterion 1: every key of both files appears in the reference.

    Adding a field to any of these schemas fails this until the reference
    names it — the only way a reference stays complete without an audit.
    """
    text = _doc_text()
    keys = (
        _MODEL_FIELDS
        | _SEARCH_FIELDS
        | _EMBEDDINGS_FIELDS
        | _PROJECT_CONTEXT_FIELDS
        | _STEERING_FIELDS
        | _SESSION_FIELDS
        | _CLEAR_TOOL_RESULTS_FIELDS
        | _SHELL_FIELDS
        | _SHELL_READ_ONLY_FIELDS
        | _COMPUTER_USE_FIELDS
        | _GROUNDING_FIELDS
        | _ACCESSIBILITY_FIELDS
        | _JUDGMENTS_FIELDS
        | _REMOTE_FIELDS
        | _NOTIFY_FIELDS
        | _AUTONOMY_FIELDS
        | _ENGINE_FIELDS
        | _VOICE_FIELDS
        | _MCP_FIELDS
        | _MCP_SERVER_FIELDS
        | _MCP_TOOL_SEARCH_FIELDS
        | _SLACK_NOTIFY_FIELDS
        | _NTFY_NOTIFY_FIELDS
        | _DISCORD_NOTIFY_FIELDS
        | _TELEGRAM_NOTIFY_FIELDS
        | _EMAIL_NOTIFY_FIELDS
        | _CONNECTORS_FIELDS
        | _GITHUB_CONNECTOR_FIELDS
        | _MICROSOFT_CONNECTOR_FIELDS
        | _GOOGLE_CONNECTOR_FIELDS
        | _SPEECH_FIELDS
        | _PRESET_FIELDS
        | _CREDENTIAL_FIELDS
        | _TIER_FIELDS
        | WORKSPACE_SECTIONS
        | _SECTION_FIELDS
        | _CAPS_FIELDS
        | _MEMORY_FIELDS
        | _WORKTREE_FIELDS
        | _WORKSPACE_WORKTREE_FIELDS
        | _STOP_CHECK_FIELDS
        | _SANDBOX_FIELDS
        | _ATTACHMENT_FIELDS
        | _HOOKS_FIELDS
        | _AFTER_WRITE_FIELDS
        | _POLICY_FIELDS
        | _RULE_FIELDS
        | _HOOKS_FIELDS
        | _HOOK_FIELDS
        | _LSP_FIELDS
        | _LSP_SERVER_FIELDS
    )
    missing = [key for key in sorted(keys) if f"`{key}`" not in text]
    assert not missing, "undocumented config keys: " + ", ".join(missing)


def test_documented_defaults_match_the_code() -> None:
    """The tables state what the models actually default to."""
    text = _doc_text()
    expected = {
        "writable_paths": json.dumps(list(DEFAULT_WRITABLE_PATHS)),
        "allowed_commands": "[]",
        "network": "deny",
        "spend_usd": str(DEFAULT_SPEND_USD),
        "wall_clock_hours": str(DEFAULT_WALL_CLOCK_HOURS),
        "max_iterations": str(DEFAULT_MAX_ITERATIONS),
        "max_file_bytes": str(DEFAULT_MAX_FILE_BYTES),
        "max_total_bytes": str(DEFAULT_MAX_TOTAL_BYTES),
        "max_count": str(DEFAULT_MAX_COUNT),
        "rules": "[]",
        "class_c_default": str(PolicyConfig.model_fields["class_c_default"].default),
        "claude_global_fallback": "false",
        "keep_recent_tool_results": str(ClearToolResultsConfig().keep_recent_tool_results),
        "clear_at_least_tokens": str(ClearToolResultsConfig().clear_at_least_tokens),
        "exclude_tools": "[]",
        "threshold_percent": f"{McpToolSearchConfig().threshold_percent:g}",
    }
    for key, value in expected.items():
        rows = [line for line in text.split("\n") if line.startswith(f"| `{key}`")]
        assert rows, f"no table row for `{key}`"
        assert any(value in row for row in rows), (
            f"the `{key}` row does not state its real default {value!r}"
        )


def test_shipped_preset_and_tier_names_are_documented() -> None:
    """Preset and tier names are identifiers, not moving values — name them."""
    text = _doc_text()
    shipped = ModelConfig.model_validate(yaml.safe_load(default_config_yaml()))
    for name in shipped.presets:
        assert f"`{name}`" in text, f"shipped preset `{name}` is not documented"
    for tier in TIER_NAMES:
        assert f"`{tier}`" in text, f"tier `{tier}` is not documented"


def test_no_shipped_slug_is_copied_into_the_prose() -> None:
    """Slugs rot.  The reference points at the shipped config instead.

    Restating one here means two places to update when the landscape moves,
    and the doc is the one that gets forgotten.
    """
    text = _doc_text()
    shipped = ModelConfig.model_validate(yaml.safe_load(default_config_yaml()))
    copied = sorted(
        {
            tier.slug
            for preset in shipped.presets.values()
            for tier in (preset.brain, preset.worker, preset.validator)
            if tier.slug is not None and tier.slug in text
        }
    )
    assert not copied, "shipped slugs copied into the reference: " + ", ".join(copied)


def test_linux_data_dir_leaf_is_documented() -> None:
    """Host and CLI share this leaf; the table must not drift to the identifier."""
    text = _doc_text()
    assert LINUX_DATA_DIR_NAME == "tst-desk"
    assert f"{LINUX_DATA_DIR_NAME}/config.yaml" in text
    assert "com.thatsimpletech.tstdesk" in text


def test_absent_workspace_file_means_the_documented_defaults() -> None:
    """The '§4 an absent file means the defaults' claim, checked not asserted."""
    with TemporaryDirectory() as d:
        workspace = Path(d)
        assert load_workspace_boundary(workspace) == BoundaryConfig()
        assert load_policy(workspace) == PolicyConfig()
        assert load_approved_imports(workspace) == frozenset()


def test_the_reference_says_for_whom_the_cap_defaults_hold() -> None:
    """TD-5581: it promised a chat a $25 pause that only an autonomy run has."""
    caps = BoundaryConfig().caps
    assert (caps.spend_usd, caps.wall_clock_hours, caps.max_iterations) == (None, None, None)
    section = _doc_text().partition("### 4.2 `caps`")[2].partition("\n### ")[0]
    assert "An ordinary chat has none of the three" in section
    assert "built-in $25 pause" not in section
