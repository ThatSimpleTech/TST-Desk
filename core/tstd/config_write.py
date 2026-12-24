"""Writing configuration back to the user's ``config.yaml`` (TD-1101, TD-1703).

Split from :mod:`tstd.config` because loading and writing are different jobs:
that module parses and validates, this one edits a file a human also edits.

Every write here is surgical rather than a PyYAML dump, and for one reason:
the shipped config is mostly teaching. The block above ``local:`` explains
why ``context_window`` is a compaction budget and not a request parameter,
and a round-trip would drop all of it. So each function finds the one line it
owns and replaces it, leaving the rest of the document byte-identical.

Writes are atomic — same-directory temp file plus ``os.replace`` — so a crash
mid-write never leaves a torn config behind.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import ValidationError

from .config import (
    CREDENTIAL_ID_RE,
    DEFAULT_CREDENTIAL_ID,
    RESERVED_CREDENTIAL_IDS,
    TIER_NAMES,
    ConfigError,
    JudgmentsConfig,
    McpServerConfig,
    ModelConfig,
    config_from_data,
    ensure_user_config,
    is_loopback_url,
    load_config,
)
from .config_recovery import remember_good
from .config_txn import commit, shared_on_path, unshare
from .data_version import read_only


def save_active_preset(name: str, path: Path | None = None) -> Path:
    """Persist ``active_preset: <name>`` in the user config (TD-1101).

    The shipped config is comment-heavy and survives a PyYAML round-trip
    poorly, so instead of dumping we surgically rewrite the single top-level
    ``active_preset:`` line — appending it when absent.  The write is atomic
    (same-directory temp file + ``os.replace``), so a crash mid-write never
    leaves a torn config.

    Returns the path written.  Raises ``ConfigError`` if the name is not a
    declared preset of the loaded config.
    """
    config_path = ensure_user_config(path)
    config = load_config(config_path)
    if name not in config.presets:
        raise ConfigError(
            f"Unknown preset {name!r}; declared presets: {', '.join(sorted(config.presets))}"
        )

    old_text = config_path.read_text(encoding="utf-8")
    text = old_text
    new_line = f"active_preset: {name}"
    pattern = re.compile(r"^active_preset:.*$", re.MULTILINE)
    if pattern.search(text):
        text = pattern.sub(new_line, text, count=1)
    else:
        text = text.rstrip("\n") + "\n\n" + new_line + "\n"

    commit(config_path, old_text, text, [("active_preset",)])
    return config_path


def save_engine_kind(kind: str, path: Path | None = None) -> Path:
    """Persist ``engine.kind`` in the user config.

    New sessions use the new engine; running sessions keep the loop they
    started with. Surgical rewrite so comments survive.
    """
    cleaned = kind.strip().lower()
    if cleaned not in {"native", "grok"}:
        raise ConfigError(f"Unknown engine {kind!r}; expected 'native' or 'grok'")
    config_path = ensure_user_config(path)
    old_text = config_path.read_text(encoding="utf-8")
    text = old_text
    engine_kind = re.compile(
        r"(^engine:\s*\n(?:[ \t].*\n)*?[ \t]+kind:\s*)\S+",
        re.MULTILINE,
    )
    if engine_kind.search(text):
        text = engine_kind.sub(rf"\g<1>{cleaned}", text, count=1)
    elif re.search(r"^engine:\s*$", text, re.MULTILINE):
        text = re.sub(
            r"^engine:\s*$",
            f"engine:\n  kind: {cleaned}",
            text,
            count=1,
            flags=re.MULTILINE,
        )
    else:
        text = text.rstrip("\n") + f'\n\nengine:\n  kind: {cleaned}\n  binary: ""\n'
    commit(config_path, old_text, text, [("engine",)])
    return config_path


def _atomic_write(config_path: Path, text: str, *, newline: str | None = None) -> None:
    """Replace *config_path*'s contents in one step.

    Same-directory temp file plus ``os.replace``, so a crash mid-write never
    leaves a torn config behind. *newline* is ``open``'s: ``""`` writes the
    text's own line endings, for a caller that read the file byte for byte.
    """
    if read_only() is not None:  # UPGRADE-02: a newer version's folder
        return
    fd, tmp_name = tempfile.mkstemp(dir=config_path.parent, prefix=config_path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline=newline) as f:
            f.write(text)
        os.replace(tmp_name, config_path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def check_config_text(text: str, config_path: Path, why: str = "") -> ModelConfig:
    """Load *text* as the daemon would load *config_path*, or raise ``ConfigError``."""
    import yaml

    lead = why or "The change was not saved: config.yaml would no longer load"
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise ConfigError(f"{lead} ({e})") from e
    if not isinstance(data, dict):
        raise ConfigError(lead)
    try:
        return config_from_data(data, config_path)
    except (ConfigError, ValidationError) as e:
        raise ConfigError(f"{lead} ({e})") from e


def write_config(
    config_path: Path, text: str, *, why: str = "", newline: str | None = None
) -> None:
    """Replace config.yaml with *text* only when *text* loads (SETMODEL-01/-02).

    Every writer edits the file by line to keep its comments, and a line
    edit can break a shape it does not read, such as a YAML alias. Checking
    the whole would-be file first means a refused edit leaves the file as
    it was, never a file the daemon cannot start on.
    """
    check_config_text(text, config_path, why)
    _atomic_write(config_path, text, newline=newline)
    # SETMODEL-04: the file loads, so it is the copy to fall back to.
    remember_good(config_path)


def _block_bounds(lines: list[str], start: int, header_indent: int) -> int:
    """Index one past the last line belonging to the block opened at *start*.

    A block ends at the first later line that has content at or left of the
    header's own indent; blank lines and comments carry no indent of their
    own and so never end it.
    """
    for i in range(start + 1, len(lines)):
        stripped = lines[i].strip()
        if not stripped:
            continue
        indent = len(lines[i]) - len(lines[i].lstrip())
        if indent <= header_indent:
            return i
    return len(lines)


def _find_key(lines: list[str], lo: int, hi: int, key: str, indent: int) -> int:
    """Index of ``key:`` between *lo* and *hi* at exactly *indent*, or -1."""
    for i in range(lo, hi):
        line = lines[i]
        if not line.strip() or line.strip().startswith("#"):
            continue
        if len(line) - len(line.lstrip()) != indent:
            continue
        if line.strip().split(":", 1)[0].strip() == key:
            return i
    return -1


_PLACEHOLDER = re.compile(r"#\s*slug:")


def save_tier_slug(preset: str, tier: str, slug: str, path: Path | None = None) -> Path:
    """Persist *slug* for *preset*'s *tier* in the user config (TD-1703).

    Surgical for the same reason as :func:`save_active_preset`: the shipped
    config is comment-heavy — most of what it teaches lives in the comments
    around ``context_window`` — and a PyYAML round-trip would drop every one
    of them.  The slug ships commented out (``# slug: your-model-tag``), so
    the placeholder is replaced where it sits and a line is inserted at the
    tier's own indent otherwise.

    The value is written JSON-encoded, which is always a valid YAML
    double-quoted scalar.  Model tags carry colons (``qwen3.8:27b``) and a
    raw newline would inject arbitrary YAML into the user's config, so the
    quoting is a boundary, not a style choice.

    Returns the path written.  Raises ``ConfigError`` if the preset or tier
    is not declared, if the slug is blank, or if the file's shape is not the
    one described above.

    Note it loads before it writes, so it cannot repair a config that a
    missing slug already made invalid — an off-box tier without one fails
    validation.  Unreachable from the settings screen, which only ever edits
    a config the daemon already loaded, but it does mean this is not a
    recovery tool.
    """
    cleaned = slug.strip()
    if not cleaned:
        raise ConfigError(
            "A model slug cannot be blank; remove the key to fall back to discovery", "slug"
        )

    config_path = ensure_user_config(path)
    config = load_config(config_path)
    if preset not in config.presets:
        raise ConfigError(
            f"Unknown preset {preset!r}; declared presets: {', '.join(sorted(config.presets))}"
        )
    if tier not in TIER_NAMES:
        raise ConfigError(f"Unknown tier {tier!r}; tiers are: {', '.join(TIER_NAMES)}")

    old_text = config_path.read_text(encoding="utf-8")
    # A role shared through an anchor gets its own entry first (audit of 0.5.8).
    lines = unshare(old_text, ("presets", preset, tier)).split("\n")
    presets_at = _find_key(lines, 0, len(lines), "presets", 0)
    if presets_at < 0:
        raise ConfigError(f"{config_path} has no top-level `presets:` block to edit")

    presets_end = _block_bounds(lines, presets_at, 0)
    preset_at = _find_key(lines, presets_at + 1, presets_end, preset, 2)
    if preset_at < 0:
        raise ConfigError(f"{config_path} declares no `{preset}:` block under `presets:`")

    preset_end = _block_bounds(lines, preset_at, 2)
    tier_at = _find_key(lines, preset_at + 1, preset_end, tier, 4)
    if tier_at < 0:
        raise ConfigError(f"{config_path} declares no `{tier}:` block under `presets: {preset}:`")

    tier_end = _block_bounds(lines, tier_at, 4)
    body_indent = 6
    for i in range(tier_at + 1, tier_end):
        if lines[i].strip() and not lines[i].strip().startswith("#"):
            body_indent = len(lines[i]) - len(lines[i].lstrip())
            break

    new_line = f"{' ' * body_indent}slug: {json.dumps(cleaned)}"
    live_at = _find_key(lines, tier_at + 1, tier_end, "slug", body_indent)
    if live_at >= 0:
        lines[live_at] = new_line
    else:
        # The commented placeholder marks where the author meant it to go:
        # at the tier's own indent only, so a commented key inside a nested
        # block (a `fallbacks` entry, TD-5161) is never spliced over.
        placeholder = next(
            (
                i
                for i in range(tier_at + 1, tier_end)
                if len(lines[i]) - len(lines[i].lstrip()) == body_indent
                and _PLACEHOLDER.match(lines[i].lstrip())
            ),
            -1,
        )
        if placeholder >= 0:
            lines[placeholder] = new_line
        else:
            lines.insert(tier_at + 1, new_line)

    commit(config_path, old_text, "\n".join(lines), [("presets", preset, tier, "slug")])
    return config_path


def split_role(preset: str, tier: str, path: Path | None = None) -> Path:
    """Give *preset*'s *tier* its own entry where it shares one (SETMODEL-02).

    Nothing the file means changes, and ``commit`` proves it: no path may
    differ in the resolved tree.
    """
    config_path = ensure_user_config(path)
    old_text = config_path.read_text(encoding="utf-8")
    new_text = unshare(old_text, ("presets", preset, tier))
    if new_text != old_text:
        commit(config_path, old_text, new_text, [])
    return config_path


def shared_with(text: str, preset: str, tier: str) -> list[str]:
    """The other entries *preset*'s *tier* shares through an anchor, for the window."""
    labels: list[str] = []
    for path in shared_on_path(text, ("presets", preset, tier)):
        if path[:1] != ("presets",) or path == ("presets", preset, tier):
            continue
        label = ".".join(path[1:])
        if label and label not in labels:
            labels.append(label)
    return labels


def _ensure_credentials_header(lines: list[str]) -> tuple[int, int]:
    """Index of ``credentials:`` and one past its block, creating the header if needed."""
    at = _find_key(lines, 0, len(lines), "credentials", 0)
    if at >= 0:
        return at, _block_bounds(lines, at, 0)
    if lines and lines[-1].strip():
        lines.append("")
    lines.append("credentials:")
    return len(lines) - 1, len(lines)


def save_credential(
    credential_id: str,
    name: str,
    path: Path | None = None,
    *,
    base_url: str | None = None,
) -> Path:
    """Create or rename a catalog entry (TD-1717). Never writes the secret.

    ``base_url`` is optional (TD-1718). ``None`` leaves an existing host
    line alone. A string writes or inserts it. An empty string removes it.
    """
    cleaned_id = credential_id.strip()
    cleaned_name = name.strip()
    if not CREDENTIAL_ID_RE.match(cleaned_id):
        raise ConfigError(
            f"credential id {cleaned_id!r} must be a lowercase slug [a-z][a-z0-9-]{{0,31}}"
        )
    if cleaned_id in RESERVED_CREDENTIAL_IDS:
        raise ConfigError(f"credential id {cleaned_id!r} is reserved for another keychain account")
    if not cleaned_name:
        raise ConfigError("The name can't be blank.", "name")
    if len(cleaned_name) > 40:
        raise ConfigError("Use at most 40 characters.", "name")

    config_path = ensure_user_config(path)
    old_text = config_path.read_text(encoding="utf-8")
    lines = old_text.split("\n")
    cred_at, cred_end = _ensure_credentials_header(lines)
    id_at = _find_key(lines, cred_at + 1, cred_end, cleaned_id, 2)
    name_line = f"    name: {json.dumps(cleaned_name)}"
    cleaned_host = None if base_url is None else base_url.strip()
    host_line = None if not cleaned_host else f"    base_url: {json.dumps(cleaned_host)}"
    if id_at < 0:
        lines.insert(cred_end, f"  {cleaned_id}:")
        lines.insert(cred_end + 1, name_line)
        if host_line:
            lines.insert(cred_end + 2, host_line)
    else:
        id_end = _block_bounds(lines, id_at, 2)
        name_at = _find_key(lines, id_at + 1, id_end, "name", 4)
        if name_at >= 0:
            lines[name_at] = name_line
        else:
            lines.insert(id_at + 1, name_line)
            id_end += 1
        if base_url is not None:
            host_at = _find_key(lines, id_at + 1, id_end, "base_url", 4)
            if host_line:
                if host_at >= 0:
                    lines[host_at] = host_line
                else:
                    lines.insert(id_at + 2, host_line)
            elif host_at >= 0:
                del lines[host_at]

    commit(config_path, old_text, "\n".join(lines), [("credentials", cleaned_id)])
    return config_path


def _without_credential_entry(text: str, credential_id: str, where: Path) -> str:
    lines = text.split("\n")
    cred_at = _find_key(lines, 0, len(lines), "credentials", 0)
    if cred_at < 0:
        raise ConfigError(f"{where} has no top-level `credentials:` block to edit")
    cred_end = _block_bounds(lines, cred_at, 0)
    id_at = _find_key(lines, cred_at + 1, cred_end, credential_id, 2)
    if id_at < 0:
        raise ConfigError(f"{where} declares no credential {credential_id!r}")
    id_end = _block_bounds(lines, id_at, 2)
    del lines[id_at:id_end]
    return "\n".join(lines)


def delete_credential_entry(credential_id: str, path: Path | None = None) -> Path:
    """Remove a catalog entry. The keychain secret is the caller's job."""
    cleaned_id = credential_id.strip()
    config_path = ensure_user_config(path)
    old_text = config_path.read_text(encoding="utf-8")
    new_text = _without_credential_entry(old_text, cleaned_id, config_path)
    commit(config_path, old_text, new_text, [("credentials", cleaned_id)])
    return config_path


def remove_credential(
    credential_id: str, unbind: list[tuple[str, str]], path: Path | None = None
) -> Path:
    """Unbind *credential_id* from every role in *unbind* and drop its entry, in one write.

    ONBOARD-01, as the audit of 0.5.8 found it: each role was unbound in a
    write of its own, so a failure partway (a role shared through an anchor)
    left the file half-changed and the daemon's copy out of step with it.
    Every change is made on one text and committed once, or not at all.
    """
    cleaned_id = credential_id.strip()
    config_path = ensure_user_config(path)
    old_text = config_path.read_text(encoding="utf-8")
    text = old_text
    intended: list[tuple[str, ...]] = []
    for preset, tier in unbind:
        text = _tier_credential_text(text, preset, tier, None, config_path)
        intended.append(("presets", preset, tier, "credential"))
    if _has_credential_entry(text, cleaned_id):
        text = _without_credential_entry(text, cleaned_id, config_path)
        intended.append(("credentials", cleaned_id))
    commit(config_path, old_text, text, intended)
    return config_path


def _has_credential_entry(text: str, credential_id: str) -> bool:
    lines = text.split("\n")
    cred_at = _find_key(lines, 0, len(lines), "credentials", 0)
    if cred_at < 0:
        return False
    return _find_key(lines, cred_at + 1, _block_bounds(lines, cred_at, 0), credential_id, 2) >= 0


def save_tier_credential(
    preset: str, tier: str, credential: str | None, path: Path | None = None
) -> Path:
    """Bind or unbind a named key on one tier (TD-1717). Empty unbinds."""
    cleaned = (credential or "").strip() or None
    if cleaned is not None and not CREDENTIAL_ID_RE.match(cleaned):
        raise ConfigError(
            f"credential id {cleaned!r} must be a lowercase slug [a-z][a-z0-9-]{{0,31}}"
        )
    if cleaned in RESERVED_CREDENTIAL_IDS:
        raise ConfigError(f"credential id {cleaned!r} is reserved for another keychain account")

    config_path = ensure_user_config(path)
    config = load_config(config_path)
    if preset not in config.presets:
        raise ConfigError(
            f"Unknown preset {preset!r}; declared presets: {', '.join(sorted(config.presets))}"
        )
    if tier not in TIER_NAMES:
        raise ConfigError(f"Unknown tier {tier!r}; tiers are: {', '.join(TIER_NAMES)}")
    if (
        cleaned is not None
        and cleaned not in config.credentials
        and cleaned != DEFAULT_CREDENTIAL_ID
    ):
        raise ConfigError(
            f"Unknown credential {cleaned!r}; declared: "
            f"{', '.join(sorted(config.credentials)) or '(none)'}"
        )

    old_text = config_path.read_text(encoding="utf-8")
    new_text = _tier_credential_text(old_text, preset, tier, cleaned, config_path)
    commit(config_path, old_text, new_text, [("presets", preset, tier, "credential")])
    return config_path


def _tier_credential_text(
    text: str, preset: str, tier: str, cleaned: str | None, config_path: Path
) -> str:
    """*text* with *preset*'s *tier* bound to *cleaned*, or unbound when None."""
    # A role shared through an anchor gets its own entry first (audit of 0.5.8).
    lines = unshare(text, ("presets", preset, tier)).split("\n")
    presets_at = _find_key(lines, 0, len(lines), "presets", 0)
    if presets_at < 0:
        raise ConfigError(f"{config_path} has no top-level `presets:` block to edit")

    presets_end = _block_bounds(lines, presets_at, 0)
    preset_at = _find_key(lines, presets_at + 1, presets_end, preset, 2)
    if preset_at < 0:
        raise ConfigError(f"{config_path} declares no `{preset}:` block under `presets:`")

    preset_end = _block_bounds(lines, preset_at, 2)
    tier_at = _find_key(lines, preset_at + 1, preset_end, tier, 4)
    if tier_at < 0:
        raise ConfigError(f"{config_path} declares no `{tier}:` block under `presets: {preset}:`")

    tier_end = _block_bounds(lines, tier_at, 4)
    body_indent = 6
    for i in range(tier_at + 1, tier_end):
        if lines[i].strip() and not lines[i].strip().startswith("#"):
            body_indent = len(lines[i]) - len(lines[i].lstrip())
            break

    live_at = _find_key(lines, tier_at + 1, tier_end, "credential", body_indent)
    if cleaned is None:
        if live_at >= 0:
            del lines[live_at]
    else:
        new_line = f"{' ' * body_indent}credential: {json.dumps(cleaned)}"
        if live_at >= 0:
            lines[live_at] = new_line
        else:
            lines.insert(tier_at + 1, new_line)

    return "\n".join(lines)


def save_judgments(
    judgments: JudgmentsConfig,
    path: Path | None = None,
) -> Path:
    """Persist the ``judgments:`` block in the user config (TD-708 dev).

    Surgical like every writer here: the block's five lines are replaced
    in place when the header exists, appended when it does not, and the
    rest of the file — teaching comments included — is byte-identical.

    Returns the path written.
    """
    if not isinstance(judgments, JudgmentsConfig):
        raise ConfigError(f"save_judgments expects a JudgmentsConfig, got {type(judgments)!r}")
    config_path = ensure_user_config(path)
    old_text = config_path.read_text(encoding="utf-8")
    lines = old_text.split("\n")
    block = [
        "judgments:",
        f"  verification: {'true' if judgments.verification else 'false'}",
        f"  semantic_breaker: {'true' if judgments.semantic_breaker else 'false'}",
        f"  candidate_selection: {'true' if judgments.candidate_selection else 'false'}",
        f"  confidence_threshold: {judgments.confidence_threshold}",
        f"  max_state_chars: {judgments.max_state_chars}",
        f"  backend: {judgments.backend}",
        f"  typesafe_base_url: {json.dumps(judgments.typesafe_base_url)}",
        f"  typesafe_model: {json.dumps(judgments.typesafe_model)}",
        f"  typesafe_credential: {json.dumps(judgments.typesafe_credential)}",
    ]
    at = _find_key(lines, 0, len(lines), "judgments", 0)
    if at < 0:
        if lines and lines[-1].strip():
            lines.append("")
        lines.extend(block)
    else:
        end = _block_bounds(lines, at, 0)
        lines[at:end] = block
    commit(config_path, old_text, "\n".join(lines), [("judgments",)])
    return config_path


def _expand_inline_empty_map(lines: list[str], index: int, key: str, indent: int) -> None:
    """Turn ``key: {}`` into a block header so children can be inserted."""
    stripped = lines[index].strip()
    if stripped in {f"{key}: {{}}", f"{key}:{{}}"}:
        lines[index] = f"{' ' * indent}{key}:"


def _assert_mcp_http_url(url: str, *, allow_remote: bool = False) -> None:
    """Refuse an HTTP MCP URL we must never persist (TD-4403).

    Off-box needs the server's own ``allow_remote`` and https (TD-5136).
    """
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise ConfigError(
            "The URL must start with http:// or https://, such as http://127.0.0.1:3000/mcp.",
            "url",
        )
    if is_loopback_url(url):
        return
    if not allow_remote:
        raise ConfigError(
            "This URL is on another computer. Use Import to add it, or set "
            "allow_remote: true for it in config.yaml.",
            "url",
        )
    if parts.scheme != "https":
        raise ConfigError("A URL on another computer must start with https://.", "url")


def _mcp_server_lines(server_id: str, spec: McpServerConfig) -> list[str]:
    """One server block.

    ``env`` and ``headers`` are written as the spec holds them: literals
    the user put in this file, and ``keychain:<entry>`` references. A
    secret's value is never in a spec, so it never reaches the file
    (TD-5110).
    """
    block = [
        f"    {server_id}:",
        f"      transport: {spec.transport}",
    ]
    if spec.transport == "stdio":
        block.append(f"      command: {json.dumps(list(spec.command))}")
    else:
        block.append(f"      url: {json.dumps(spec.url)}")
    block.append(f"      enabled: {'true' if spec.enabled else 'false'}")
    # TD-5105: timeouts are hand-set keys; keep them when Settings rewrites.
    for key in ("timeout_seconds", "startup_timeout_seconds", "max_call_seconds"):
        value = getattr(spec, key)
        if value is not None:
            block.append(f"      {key}: {value:g}")
    # TD-5123: also hand-set; Settings has no field for it.
    if spec.read_only_tools:
        block.append(f"      read_only_tools: {json.dumps(list(spec.read_only_tools))}")
    if spec.inherit_env:
        block.append(f"      inherit_env: {json.dumps(list(spec.inherit_env))}")
    # TD-5136: the off-box opt-in is hand-set too.
    if spec.allow_remote:
        block.append("      allow_remote: true")
    # TD-5424: so is opting out of the proxy.
    if not spec.use_proxy:
        block.append("      use_proxy: false")
    for key, mapping in (("env", spec.env), ("headers", spec.headers)):
        if mapping:
            block.append(f"      {key}:")
            block.extend(
                f"        {json.dumps(name)}: {json.dumps(value)}"
                for name, value in mapping.items()
            )
    return block


def _ensure_mcp_servers_header(lines: list[str]) -> tuple[int, int]:
    """Index of ``servers:`` under ``mcp:`` and one past that block."""
    mcp_at = _find_key(lines, 0, len(lines), "mcp", 0)
    if mcp_at < 0:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append("mcp:")
        lines.append("  servers:")
        return len(lines) - 1, len(lines)
    _expand_inline_empty_map(lines, mcp_at, "mcp", 0)
    mcp_end = _block_bounds(lines, mcp_at, 0)
    servers_at = _find_key(lines, mcp_at + 1, mcp_end, "servers", 2)
    if servers_at < 0:
        lines.insert(mcp_at + 1, "  servers:")
        servers_at = mcp_at + 1
    _expand_inline_empty_map(lines, servers_at, "servers", 2)
    return servers_at, _block_bounds(lines, servers_at, 2)


def save_mcp_server(server_id: str, spec: McpServerConfig, path: Path | None = None) -> Path:
    """Create or replace one ``mcp.servers`` entry (TD-4403).

    Surgical for the same reason as :func:`save_credential`: teaching
    comments around ``mcp:`` survive. HTTP destinations are loopback-checked
    before the write so an off-box URL cannot land in the file unless the
    server opted in with ``allow_remote`` (TD-5136).
    """
    cleaned_id = server_id.strip()
    if not CREDENTIAL_ID_RE.match(cleaned_id):
        raise ConfigError(
            f'The id "{cleaned_id}" can\'t be used. Use lowercase letters, numbers and dashes, '
            "starting with a letter, such as my-notes.",
            "id",
        )
    if spec.transport == "http" and spec.url:
        _assert_mcp_http_url(spec.url, allow_remote=spec.allow_remote)

    config_path = ensure_user_config(path)
    old_text = config_path.read_text(encoding="utf-8")
    lines = old_text.split("\n")
    servers_at, servers_end = _ensure_mcp_servers_header(lines)
    id_at = _find_key(lines, servers_at + 1, servers_end, cleaned_id, 4)
    block = _mcp_server_lines(cleaned_id, spec)
    if id_at < 0:
        for i, line in enumerate(block):
            lines.insert(servers_end + i, line)
    else:
        id_end = _block_bounds(lines, id_at, 4)
        lines[id_at:id_end] = block

    commit(config_path, old_text, "\n".join(lines), [("mcp", "servers", server_id)])
    return config_path


def delete_mcp_server_entry(server_id: str, path: Path | None = None) -> Path:
    """Remove one ``mcp.servers`` entry. Unknown id is an error."""
    cleaned_id = server_id.strip()
    config_path = ensure_user_config(path)
    old_text = config_path.read_text(encoding="utf-8")
    lines = old_text.split("\n")
    mcp_at = _find_key(lines, 0, len(lines), "mcp", 0)
    if mcp_at < 0:
        raise ConfigError(f"{config_path} has no top-level `mcp:` block to edit")
    mcp_end = _block_bounds(lines, mcp_at, 0)
    servers_at = _find_key(lines, mcp_at + 1, mcp_end, "servers", 2)
    if servers_at < 0:
        raise ConfigError(f"{config_path} has no `mcp.servers:` block to edit")
    servers_end = _block_bounds(lines, servers_at, 2)
    id_at = _find_key(lines, servers_at + 1, servers_end, cleaned_id, 4)
    if id_at < 0:
        raise ConfigError(f"{config_path} declares no MCP server {cleaned_id!r}")
    id_end = _block_bounds(lines, id_at, 4)
    del lines[id_at:id_end]
    servers_end = _block_bounds(lines, servers_at, 2)
    remaining = any(
        lines[i].strip() and not lines[i].strip().startswith("#")
        for i in range(servers_at + 1, servers_end)
    )
    if not remaining:
        lines[servers_at] = "  servers: {}"

    commit(config_path, old_text, "\n".join(lines), [("mcp", "servers", server_id)])
    return config_path


def save_model_preset(
    name: str,
    *,
    label: str,
    description: str,
    base_url: str,
    slug: str,
    credential: str | None,
    context_window: int,
    max_output_tokens: int,
    input_price: float = 0.0,
    output_price: float = 0.0,
    cache_read_price: float | None = None,
    cache_write_price: float | None = None,
    reasoning_effort: bool = True,
    path: Path | None = None,
) -> Path:
    """Append a single-model preset to the user config (TD-5172).

    One model on all three tiers, with a picker ``label`` and
    ``description``. Surgical like every writer here: the block is spliced
    in after the last preset (or over the shipped ``presets: {}``), and
    the rest of the file stays byte-identical. Every string is written
    JSON-encoded, a valid YAML double-quoted scalar, so a label cannot
    inject YAML. Never writes a secret: ``credential`` is a catalog id.

    Raises ``ConfigError`` when *name* is taken or not a slug, or the
    credential is not declared.
    """
    if not CREDENTIAL_ID_RE.match(name):
        raise ConfigError(f"preset name {name!r} must be a lowercase slug [a-z][a-z0-9-]{{0,31}}")
    cleaned_url = base_url.strip().rstrip("/")
    if urlsplit(cleaned_url).scheme not in ("http", "https"):
        raise ConfigError("The endpoint URL must start with http:// or https://")
    if not slug.strip():
        raise ConfigError("Pick a model first")

    config_path = ensure_user_config(path)
    config = load_config(config_path)
    if name in config.presets:
        raise ConfigError(f"A preset named {name!r} already exists")
    if (
        credential is not None
        and credential not in config.credentials
        and credential != DEFAULT_CREDENTIAL_ID
    ):
        raise ConfigError(f"Unknown credential {credential!r}")

    tier_lines = [
        f"      slug: {json.dumps(slug.strip())}",
        f"      base_url: {json.dumps(cleaned_url)}",
    ]
    if credential is not None:
        tier_lines.append(f"      credential: {json.dumps(credential)}")
    # Unknown: a cached token costs what any other does.
    cached = input_price if cache_read_price is None else cache_read_price
    tier_lines += [
        f"      input_price: {float(input_price)!r}",
        f"      output_price: {float(output_price)!r}",
        f"      cache_read_price: {float(cached)!r}",
        f"      context_window: {int(context_window)}",
        f"      max_output_tokens: {int(max_output_tokens)}",
    ]
    if cache_write_price is not None:
        tier_lines.append(f"      cache_write_price: {float(cache_write_price)!r}")
    if reasoning_effort:
        tier_lines.append("      reasoning_effort: true")
    block = [
        f"  {name}:",
        f"    label: {json.dumps(label.strip())}",
    ]
    if description.strip():
        block.append(f"    description: {json.dumps(description.strip())}")
    for tier in TIER_NAMES:
        block.append(f"    {tier}:")
        block += tier_lines

    old_text = config_path.read_text(encoding="utf-8")
    lines = old_text.split("\n")
    presets_at = _find_key(lines, 0, len(lines), "presets", 0)
    if presets_at < 0:
        if lines and lines[-1].strip():
            lines.append("")
        lines += ["presets:", *block, ""]
    elif lines[presets_at].split(":", 1)[1].strip() in ("", "{}"):
        lines[presets_at] = "presets:"
        presets_end = _block_bounds(lines, presets_at, 0)
        # After the last real line of the block, so a comment that opens
        # the next section stays with it.
        at = presets_at + 1
        for i in range(presets_at + 1, presets_end):
            stripped = lines[i].strip()
            if stripped and not stripped.startswith("#"):
                at = i + 1
        lines[at:at] = block
    else:
        raise ConfigError(f"{config_path} has a `presets:` value this writer cannot edit")

    commit(config_path, old_text, "\n".join(lines), [("presets", name)])
    return config_path
