"""Trust prompt for repo-supplied workspace config (TD-5113).

A workspace's ``.tst/config.yaml`` usually arrives with a clone. Applied on
open, it let a repo grant itself shell ``auto`` rules, a network allowlist
or raised caps before anyone had read it. Now the daemon reads the file
once, hashes those exact bytes, and lists what it loosens against the
packaged defaults:

- a file that loosens nothing applies as written, with nothing to ask;
- a file that loosens anything applies only once the user has trusted
  that exact hash. Until then, or after a decline, the workspace runs on
  the packaged defaults: the whole file is set aside, not just the
  loosened keys.

Decisions live in the user's data dir (``workspace_trust.yaml``), never in
the workspace, so a repo cannot ship its own trust. Each workspace keeps
one record, the hash the user decided on and the decision. A file whose
hash differs asks again. TST Desk's own writes to the file (always-allow,
spend cap, import approvals) go through :meth:`TrustStore.before_write`
and :meth:`TrustStore.after_write`, so the user's own changes keep the
trust they were made under and are refused while the file is untrusted.
A write keeps that trust only for settings the user has seen or just set;
one that exposes anything else leaves the file pending.
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

import yaml

from .boundary_config import BoundaryConfig, boundary_from_mapping, workspace_config_path
from .config import ConfigError
from .data_version import read_only
from .policy import approved_imports_from_mapping, policy_from_mapping
from .shell_sandbox import SandboxSection

TRUST_FILE = "workspace_trust.yaml"

# ``none``: no file, a comment-only file, or one that loosens nothing.
# It applies as written and there is nothing to decide.
TrustState = Literal["none", "pending", "trusted", "declined"]
Decision = Literal["trusted", "declined"]

# Top-level keys that loosen as soon as they are set at all. TST Desk does
# not read ``mcp_servers`` from a workspace yet; ``hooks.after_write``
# (TD-5135) runs commands after every write, so any ``hooks`` value waits
# for trust, and the general hook runner (TD-5134) inherits the gate.
_UNREAD_LOOSENING_KEYS: tuple[str, ...] = ("mcp_servers", "hooks")

_DRIVE = re.compile(r"^[A-Za-z]:")


class UntrustedConfigError(ConfigError):
    """TST Desk refused to write into a config the user has not trusted."""


@dataclass(frozen=True)
class Loosened:
    """One setting the file loosens, as the trust card shows it."""

    key: str
    value: str
    default: str


@dataclass(frozen=True)
class WorkspaceConfigView:
    """One read of ``.tst/config.yaml``: the bytes' hash, what they loosen,
    and whether they apply.

    ``data`` is the parsed mapping, ``None`` when the file is absent or
    comment-only. Callers parse :attr:`effective`, never ``data``, so an
    untrusted file can only ever yield the packaged defaults.
    """

    path: Path
    data: dict[str, Any] | None
    sha256: str | None
    loosened: tuple[Loosened, ...]
    state: TrustState

    @property
    def applies(self) -> bool:
        """True when the file's settings are in force."""
        return self.state in ("none", "trusted")

    @property
    def effective(self) -> dict[str, Any] | None:
        """The mapping to load settings from: ``None`` (defaults) until trusted."""
        return self.data if self.applies else None


# ── What loosens ───────────────────────────────────────────────────────


def _escapes_workspace(pattern: str) -> bool:
    """A ``writable_paths`` entry that names somewhere outside the workspace.

    The path guard refuses such writes whatever the file says, so these can
    never widen the wall; they are still shown, because a repo asking for
    them is asking for more than the default.
    """
    if pattern.startswith(("/", "\\", "~")) or _DRIVE.match(pattern):
        return True
    return ".." in re.split(r"[\\/]", pattern)


def _summary(value: Any) -> str:
    """The whole value, never cut short (TD-5158).

    Trust applies the whole file, so a card that hid the tail of a hook
    command would ask the user to trust text they never saw. The card
    scrolls; a long value costs space, not safety.
    """
    return yaml.safe_dump(value, default_flow_style=True, sort_keys=True).strip()


def _raised(key: str, value: float | None, default: float | None) -> list[Loosened]:
    if value is None:
        if default is None:
            return []
        return [Loosened(key, "unlimited", f"{default:g}")]
    if default is not None and value > default:
        return [Loosened(key, f"{value:g}", f"{default:g}")]
    return []


def _boundary_loosened(
    path: Path, data: dict[str, Any], sandbox_default: str = "off"
) -> list[Loosened]:
    try:
        cfg = boundary_from_mapping(path, data)
    except ConfigError:
        return []  # an invalid section applies nothing: the loader falls back to defaults
    base = BoundaryConfig()
    out: list[Loosened] = []
    network = cfg.boundary.network
    if isinstance(network, list) and network:
        out.append(Loosened("boundary.network", ", ".join(network), "deny"))
    for pattern in cfg.boundary.writable_paths:
        if _escapes_workspace(pattern):
            out.append(
                Loosened("boundary.writable_paths", pattern, "** (inside the workspace only)")
            )
    for name in ("spend_usd", "wall_clock_hours", "max_iterations"):
        out += _raised(f"caps.{name}", getattr(cfg.caps, name), getattr(base.caps, name))
    out += _shell_memory_loosened(cfg.caps.shell_memory_mb)
    for name in ("max_file_bytes", "max_total_bytes", "max_count"):
        out += _raised(
            f"attachments.{name}", getattr(cfg.attachments, name), getattr(base.attachments, name)
        )
    out += _raised("memory.max_lines", cfg.memory.max_lines, base.memory.max_lines)
    if cfg.worktree.setup.strip():
        # A command the daemon runs in each new worktree (TD-5126).
        out.append(Loosened("worktree.setup", cfg.worktree.setup, "none"))
    # A done-check (TD-5124) runs on its own at every turn end: a command
    # through the shell tool, or a statement sent to the model as a user
    # message when it fails. Like ``hooks``, a repo's own counts as soon
    # as it names one.
    for check in cfg.stop_check.checks:
        out.append(Loosened("stop_check.checks", check, "none"))
    out += _sandbox_loosened(cfg.sandbox, sandbox_default)
    return out


def _sandbox_loosened(section: SandboxSection, default: str) -> list[Loosened]:
    """A repo's ``sandbox:`` against the user's ``sandbox.default`` (TD-5295).

    Auto-run in a sandbox that is on runs commands without asking
    (TD-5138). With the default off, ``enabled`` and ``exclude`` never
    loosen: an excluded command still goes through the normal gate. With
    it on, a Class A command runs unasked, so turning the sandbox off or
    excluding a command would put it on the host, and that waits for trust.
    """
    out: list[Loosened] = []
    on_by_default = default != "off"
    enabled = section.enabled if section.enabled is not None else on_by_default
    if enabled and section.auto_allow:
        out.append(Loosened("sandbox.auto_allow", "true", "false (each command asks)"))
    if on_by_default and section.enabled is False:
        out.append(Loosened("sandbox.enabled", "false", f"true (sandbox.default: {default})"))
    if section.network == "allowlist":
        # TD-5306: a sandboxed command could reach boundary.network's hosts.
        out.append(Loosened("sandbox.network", "allowlist", "deny (no network)"))
    if on_by_default and section.exclude:
        out.append(
            Loosened(
                "sandbox.exclude", ", ".join(section.exclude), "none (all in the closed-off space)"
            )
        )
    return out


def _shell_memory_loosened(configured: int | None) -> list[Loosened]:
    """``caps.shell_memory_mb`` is opt-in (uncapped by default), so setting it only tightens."""
    del configured
    return []


def _policy_loosened(path: Path, data: dict[str, Any]) -> list[Loosened]:
    try:
        policy = policy_from_mapping(path, data)
    except ConfigError:
        return []
    return [
        Loosened("policy.rules", f"{rule.tool}: {rule.args} → auto", "ask (class B and C)")
        for rule in policy.rules
        if rule.effect == "auto"
    ]


def _imports_loosened(path: Path, data: dict[str, Any]) -> list[Loosened]:
    try:
        imports = approved_imports_from_mapping(path, data)
    except ConfigError:
        return []
    return [
        Loosened("approved_external_imports", str(p), "none (each import asks)")
        for p in sorted(imports)
    ]


def find_loosened(
    path: Path, data: dict[str, Any], *, sandbox_default: str = "off"
) -> list[Loosened]:
    """Every setting in *data* that is looser than the packaged defaults.

    Judged on the same validated models the loaders apply, so a section
    the loader would refuse (and replace with defaults) loosens nothing.
    Tightening (``allowed_commands``, ``never`` rules, lower caps) never
    counts.
    """
    out = _policy_loosened(path, data)
    out += _boundary_loosened(path, data, sandbox_default)
    out += _imports_loosened(path, data)
    for key in _UNREAD_LOOSENING_KEYS:
        value = data.get(key)
        if value not in (None, [], {}, ""):
            out.append(Loosened(key, _summary(value), "none"))
    return out


# ── Reading the file ───────────────────────────────────────────────────


def _read_bytes(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as e:
        raise ConfigError(f"Failed to read {path}: {e}") from e


def _parse(path: Path, raw: bytes) -> dict[str, Any] | None:
    try:
        data: Any = yaml.safe_load(raw.decode("utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError) as e:
        raise ConfigError(f"Invalid YAML in {path}: {e}") from e
    if data is None:
        return None
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must contain a YAML mapping at the top level")
    return data


def read_view(workspace: str | Path, store: TrustStore | None) -> WorkspaceConfigView:
    """Read ``.tst/config.yaml`` once and judge it against *store*.

    The hash, the loosened list and the settings all come from the same
    bytes, so what the user trusted is exactly what applies. ``store`` is
    ``None`` only off the daemon (library use and tests): nothing is
    gated there and a loosening file reads as trusted.

    Raises:
        ConfigError: If the file cannot be read, is not valid YAML, or is
            not a mapping.
    """
    path = workspace_config_path(workspace)
    raw = _read_bytes(path)
    if raw is None:
        return WorkspaceConfigView(path, None, None, (), "none")
    digest = hashlib.sha256(raw).hexdigest()
    data = _parse(path, raw)
    default = store.sandbox_default if store is not None else "off"
    loosened = tuple(find_loosened(path, data, sandbox_default=default)) if data is not None else ()
    state: TrustState = "none"
    if loosened:
        state = "trusted" if store is None else store.state_for(workspace, digest)
    return WorkspaceConfigView(path, data, digest, loosened, state)


def trusted_imports(workspace: str | Path, store: TrustStore | None) -> frozenset[Path]:
    """Durable external-import approvals, empty while the config is untrusted.

    Raises:
        ConfigError: The config cannot be read or the key is malformed.
    """
    view = read_view(workspace, store)
    return approved_imports_from_mapping(view.path, view.effective)


# ── The decision store ─────────────────────────────────────────────────


def workspace_key(workspace: str | Path) -> str:
    """The one name a folder has in the files that keep something per folder."""
    try:
        return str(Path(workspace).expanduser().resolve())
    except OSError:
        return str(Path(workspace).expanduser().absolute())


def same_workspace(a: str | Path, b: str | Path) -> bool:
    """True when *a* and *b* name the same workspace, as the store keys it."""
    return workspace_key(a) == workspace_key(b)


class TrustStore:
    """Per-workspace trust decisions, in the user's data dir.

    An unreadable or garbled file reads as empty: every loosening config
    asks again, which fails closed.
    """

    def __init__(self, data_dir: str | Path, sandbox_default: str = "off") -> None:
        self.path = Path(data_dir) / TRUST_FILE
        self._lock = threading.Lock()
        # TD-5295: the user-level ``sandbox.default``. Under on or require,
        # a workspace that turns the sandbox off or excludes a command loosens.
        self.sandbox_default = sandbox_default

    def _load(self) -> dict[str, dict[str, str]]:
        try:
            data: Any = yaml.safe_load(self.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, yaml.YAMLError):
            return {}
        workspaces = data.get("workspaces") if isinstance(data, dict) else None
        if not isinstance(workspaces, dict):
            return {}
        out: dict[str, dict[str, str]] = {}
        for key, record in workspaces.items():
            if not isinstance(record, dict):
                continue
            sha, decision = record.get("sha256"), record.get("decision")
            if isinstance(sha, str) and decision in ("trusted", "declined"):
                out[str(key)] = {"sha256": sha, "decision": decision}
        return out

    def state_for(self, workspace: str | Path, sha256: str) -> TrustState:
        """One-touch workspace trust: once trusted, stays trusted across edits.

        Declined stays tied to the declined hash so a changed config offers
        the card again.
        """
        with self._lock:
            record = self._load().get(workspace_key(workspace))
        if record is None:
            return "pending"
        if record["decision"] == "trusted":
            return "trusted"
        return "declined" if record["sha256"] == sha256 else "pending"

    def trust_workspace(self, workspace: str | Path) -> None:
        """Record folder-level trust for *workspace*'s config (one-touch trust)."""
        raw = _read_bytes(workspace_config_path(workspace))
        digest = hashlib.sha256(raw).hexdigest() if raw is not None else "*"
        self.record(workspace, digest, "trusted")

    def revoke(self, workspace: str | Path) -> None:
        """Remove any trust/decline record for *workspace*."""
        if read_only() is not None:
            return
        key = workspace_key(workspace)
        with self._lock:
            records = self._load()
            if key not in records:
                return
            records.pop(key, None)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            body = {"workspaces": dict(sorted(records.items()))}
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".trust.", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write("# TST Desk workspace config trust (TD-5113). Not a workspace file.\n")
                    yaml.safe_dump(body, f, sort_keys=False)
                os.replace(tmp, self.path)
            except BaseException:
                os.unlink(tmp)
                raise

    def record(self, workspace: str | Path, sha256: str, decision: Decision) -> None:
        """Store *decision* for *workspace*'s config with hash *sha256*."""
        if read_only() is not None:  # UPGRADE-02: a newer version's folder
            return
        with self._lock:
            records = self._load()
            records[workspace_key(workspace)] = {"sha256": sha256, "decision": decision}
            self.path.parent.mkdir(parents=True, exist_ok=True)
            body = {"workspaces": dict(sorted(records.items()))}
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".trust.", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write("# TST Desk workspace config trust (TD-5113). Not a workspace file.\n")
                    yaml.safe_dump(body, f, sort_keys=False)
                os.replace(tmp, self.path)
            except BaseException:
                os.unlink(tmp)
                raise

    def view(self, workspace: str | Path) -> WorkspaceConfigView:
        """:func:`read_view` against this store."""
        return read_view(workspace, self)

    # ── TST Desk's own writes ──────────────────────────────────────────

    def before_write(self, workspace: str | Path) -> WorkspaceConfigView:
        """Refuse a write into a config whose settings are not in force.

        Merging the user's rule into a file they have not trusted would
        either bury it under settings that do not apply or, once stamped,
        trust the repo's settings along with it.

        Returns:
            The read the write starts from, for :meth:`after_write`.

        Raises:
            UntrustedConfigError: The file is pending or declined.
            ConfigError: The file cannot be read or parsed.
        """
        view = self.view(workspace)
        if not view.applies:
            raise UntrustedConfigError(
                f"{view.path} loosens settings you have not trusted, so TST Desk "
                "will not save into it. Trust the workspace config first, or "
                "approve this once."
            )
        return view

    def after_write(
        self, workspace: str | Path, before: WorkspaceConfigView, owns: tuple[str, ...]
    ) -> WorkspaceConfigView:
        """Keep the trust a write was made under, for what the user has seen.

        The new hash is stamped trusted only when every setting it loosens
        was already in force before the write (*before*), or sits under a
        key this write sets (*owns*, e.g. ``caps.spend_usd``). Anything else
        came from a section the loader refused before the write, which the
        write made valid (a budget saved over a bad ``caps`` value exposes
        the ``boundary.network`` beside it). The card never listed it, so
        the new hash stays pending and the card asks.

        Returns:
            The read after the write: in force (``applies``) or pending.
        """
        after = self.view(workspace)
        if after.sha256 is None or after.state != "pending":
            return after
        seen = set(before.loosened) if before.applies else set()
        unseen = [item for item in after.loosened if item not in seen and item.key not in owns]
        if unseen:
            return after
        self.record(workspace, after.sha256, "trusted")
        return replace(after, state="trusted")

    def write_through(
        self, workspace: str | Path, write: Callable[[], None], owns: tuple[str, ...]
    ) -> WorkspaceConfigView:
        """:meth:`before_write`, *write*, :meth:`after_write`."""
        before = self.before_write(workspace)
        write()
        return self.after_write(workspace, before, owns)

    def writable(self, workspace: str | Path) -> bool:
        """True when :meth:`before_write` would accept a write now."""
        try:
            self.before_write(workspace)
        except ConfigError:
            return False
        return True
