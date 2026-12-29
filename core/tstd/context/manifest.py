"""Workspace manifest — file tree for the model's awareness (TD-507).

The manifest is built from the workspace, respecting ``.gitignore`` and
configurable ignore patterns.  It is depth-capped, entry-capped, and
size-capped so large repositories don't stall session start.

Primary method: ``git ls-files`` (tracks + untracked, respects gitignore
natively).  Fallback: ``os.walk`` with ignore patterns for non-git repos.

A model with a small window gets the folders with the number of files in each, when the list
of files would take too much of it (TD-5595); ``fs_list`` shows the files.

The result is cached with a debounce so it is not rebuilt on every turn
(criterion 3).  The agent loop invalidates the cache as each turn starts
and then keeps the turn's map unchanged until the next one (TD-5194).
"""

from __future__ import annotations

import os
import subprocess
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from ..git_safe import git_command
from ..small_window import FOLDERS_WINDOW_PERCENT, SMALL_WINDOW
from ..valid_text import valid_text
from .tokens import CHARS_PER_TOKEN

# Entries deeper than this are excluded from the manifest.
_DEFAULT_MAX_DEPTH = 8

# Hard cap on the number of files in the manifest.
_DEFAULT_MAX_ENTRIES = 20_000

# Total rendered text size cap (5 MB).  We do not send megabytes of
# filenames into the prompt.
_DEFAULT_MAX_BYTES = 5_242_880

# Directories always excluded from the walk fallback (git already handles
# these via .gitignore, but the fallback path needs its own list).
_FALLBACK_IGNORE = frozenset(
    {
        ".git",
        "node_modules",
        "__pycache__",
        ".venv",
    }
)

# The map is the lowest-priority block in the brain prompt (TD-5006). It
# gets this share of the brain tier's context window and is truncated past
# it, so a large or non-repo folder cannot push the prompt past the model.
MANIFEST_WINDOW_PERCENT = 15

# Never shrink below this: a map too short to name the top-level layout is
# not worth sending.
_MIN_WINDOW_BYTES = 2_000

# How long (in seconds) a cached manifest is considered fresh.
_DEBOUNCE_SECONDS = 60


@dataclass(frozen=True)
class ManifestConfig:
    """Configuration for the workspace manifest.

    Attributes:
        max_depth: Maximum directory depth (relative to the workspace
            root).  Files deeper than this are excluded.
        max_entries: Maximum number of files in the manifest.  Truncated
            when exceeded, with a comment marking the cut.
        max_bytes: Maximum rendered text size.  Truncated when exceeded.
        ignore_patterns: Additional directory name patterns to exclude
            (used only by the ``os.walk`` fallback).  These supplement
            the default set.
        folder_bytes: A list of files longer than this is replaced by the
            folders with the number of files in each, at most this long
            (TD-5595).  ``None`` always lists the files.
    """

    max_depth: int = _DEFAULT_MAX_DEPTH
    max_entries: int = _DEFAULT_MAX_ENTRIES
    max_bytes: int = _DEFAULT_MAX_BYTES
    ignore_patterns: frozenset[str] = field(default_factory=frozenset)
    folder_bytes: int | None = None


def manifest_config_for_window(
    context_window: int, chars_per_token: float = CHARS_PER_TOKEN
) -> ManifestConfig:
    """Manifest limits for a brain tier with *context_window* tokens (TD-5006).

    *chars_per_token* converts the token share to bytes. Callers pass the
    brain endpoint's learned figure, ``4 / ratio`` (TD-5013): at a ratio
    of 1.17 the flat 4 gave the map about 17.5% of the window in real
    tokens, not 15%. The default is the flat 4. A small window has the
    folders instead of a long list, in :data:`FOLDERS_WINDOW_PERCENT` of it.
    """
    window = context_window * chars_per_token
    budget = int(window * MANIFEST_WINDOW_PERCENT // 100)
    small = context_window <= SMALL_WINDOW
    return ManifestConfig(
        max_bytes=max(_MIN_WINDOW_BYTES, min(_DEFAULT_MAX_BYTES, budget)),
        folder_bytes=int(window * FOLDERS_WINDOW_PERCENT // 100) if small else None,
    )


@dataclass(frozen=True)
class ManifestResult:
    """The generated manifest.

    Attributes:
        text: The rendered manifest text (one file per line, with a
            header and optional truncation markers).
        entry_count: Number of files in the manifest (before truncation
            for the byte cap).
        truncated: ``True`` when the entry cap or byte cap was hit.
        depth: The effective depth limit applied.
    """

    text: str
    entry_count: int
    truncated: bool
    depth: int


class WorkspaceManifest:
    """Generates and caches the workspace manifest."""

    def __init__(self, config: ManifestConfig | None = None) -> None:
        self._config = config or ManifestConfig()
        self._cache: dict[str, tuple[float, ManifestResult]] = {}

    def build(self, workspace_path: str | Path) -> ManifestResult:
        """Build or return a cached manifest for *workspace_path*.

        The result is cached for ``_DEBOUNCE_SECONDS`` (60) so it is
        not rebuilt on every turn (criterion 3).  The agent loop
        invalidates it as each turn starts (TD-5194).
        """
        cache_key = str(Path(workspace_path).resolve())
        now = time.time()
        cached = self._cache.get(cache_key)
        if cached is not None and now - cached[0] < _DEBOUNCE_SECONDS:
            return cached[1]

        result = self._build(workspace_path)
        self._cache[cache_key] = (now, result)
        return result

    def invalidate(self, workspace_path: str | Path) -> None:
        """Force the next call to rebuild the manifest."""
        cache_key = str(Path(workspace_path).resolve())
        self._cache.pop(cache_key, None)

    def _build(self, workspace_path: str | Path) -> ManifestResult:
        workspace = Path(workspace_path).resolve()
        config = self._config

        if self._is_git_repo(workspace):
            return self._build_from_git(workspace, config)
        return self._build_from_walk(workspace, config)

    @staticmethod
    def _is_git_repo(workspace: Path) -> bool:
        return (workspace / ".git").exists()

    def _build_from_git(self, workspace: Path, config: ManifestConfig) -> ManifestResult:
        """Build manifest using ``git ls-files``.

        This respects ``.gitignore`` natively and handles tracked +
        untracked files correctly.
        """
        try:
            result = subprocess.run(
                git_command(
                    "-C",
                    str(workspace),
                    "ls-files",
                    "--cached",
                    "--others",
                    "--exclude-standard",
                ),
                capture_output=True,
                text=True,
                timeout=30,
            )
        except (subprocess.TimeoutExpired, FileNotFoundError):
            # Git unavailable or timeout → fall back to walk
            return self._build_from_walk(workspace, config)

        if result.returncode != 0:
            return self._build_from_walk(workspace, config)

        return self._render_lines(
            result.stdout.splitlines(),
            config,
        )

    def _build_from_walk(self, workspace: Path, config: ManifestConfig) -> ManifestResult:
        """Build manifest via ``os.walk`` (non-git repos)."""
        ignore = _FALLBACK_IGNORE | config.ignore_patterns
        entries: list[str] = []

        for root, dirs, files in os.walk(workspace, followlinks=False):
            # Prune ignored dirs. Hidden directories (.cache, .local, .npm)
            # are tool state, not the user's files, and on a home folder they
            # are almost every entry (TD-5006). A git repo lists what git
            # tracks instead, so this only affects non-repo folders.
            dirs[:] = sorted(d for d in dirs if d not in ignore and not d.startswith("."))
            root_path = Path(root)
            rel = root_path.relative_to(workspace)
            depth = len(rel.parts) if rel.parts else 0
            if depth + 1 > config.max_depth:
                dirs.clear()  # don't descend further
                continue

            for file in sorted(files):
                # POSIX separators always: the manifest is prompt text, and
                # OS-native separators would make the cache prefix differ
                # across platforms.  (``git ls-files`` already emits '/'.)
                rel_path = (rel / file).as_posix() if rel.parts else file
                entries.append(rel_path)

                # Collect one past the cap so the renderer can detect
                # truncation (the renderer trims to max_entries).
                if len(entries) > config.max_entries:
                    break
            if len(entries) > config.max_entries:
                break

        return self._render_lines(entries, config)

    @staticmethod
    def _render_lines(
        lines: list[str],
        config: ManifestConfig,
    ) -> ManifestResult:
        """Render the file list with header and optional truncation.

        Applies depth and byte caps, then adds a truncation marker
        if either was exceeded.
        """
        # Apply depth cap: components = depth + 1, exclude if > max_depth
        filtered: list[str] = []
        for line in lines:
            components = line.count("/") + 1
            if components > config.max_depth:
                continue
            filtered.append(valid_text(line))

        # Apply entry cap
        truncated = False
        if len(filtered) > config.max_entries:
            filtered = filtered[: config.max_entries]
            truncated = True

        # Build text
        header = (
            f"Workspace files (up to {config.max_depth} levels deep, {config.max_entries} max):"
        )
        parts = [header]
        parts.extend(filtered)

        if truncated:
            parts.append(
                f"<!-- ... truncated at {config.max_entries} entries "
                f"(limit: {config.max_entries}) ... -->"
            )

        text = "\n".join(parts)
        if config.folder_bytes is not None and _size(text) > config.folder_bytes:
            return _folders(lines, config, config.folder_bytes)

        # Apply byte cap
        if _size(text) > config.max_bytes:
            # Truncate at the byte boundary, then back to the last whole line
            encoded = text.encode("utf-8")[: config.max_bytes]
            text = encoded.decode("utf-8", errors="ignore")
            if "\n" in text:
                text = text[: text.rindex("\n")]
            text += (
                f"\n<!-- ... truncated at {config.max_bytes} bytes "
                f"(limit: {config.max_bytes}) ... -->"
            )
            truncated = True

        return ManifestResult(
            text=text,
            entry_count=len(filtered),
            truncated=truncated,
            depth=config.max_depth,
        )


def _size(text: str) -> int:
    return len(text.encode("utf-8"))


def _folders(files: list[str], config: ManifestConfig, limit: int) -> ManifestResult:
    """The folders of *files* with the number of files in each, in *limit* bytes (TD-5595).

    When that is too long the files of the deepest folders count for the folder above, level
    by level. A folder of folders without files of its own is in the paths of those below it.
    """
    places = [valid_text(file).split("/")[:-1] for file in files]
    # The walk stops one past the cap.
    known = len(files) != config.max_entries + 1
    count = f"{len(files)}" if known else f"more than {config.max_entries}"
    text = ""
    cut = False
    deepest = min(config.max_depth, max(map(len, places), default=0))
    for depth in range(max(1, deepest), 0, -1):
        held = Counter("/".join(place[:depth]) or "." for place in places)
        below = any(len(place) > depth for place in places)
        head = (
            f"Workspace folders and how many files each holds, {count} in all "
            f"(find files with fs_list){'; deeper folders are counted in these' if below else ''}:"
        )
        text = "\n".join([head, *(f"{name}/ {held[name]}" for name in sorted(held))])
        if _size(text) <= limit:
            break
    else:
        kept = text.encode("utf-8")[:limit].decode("utf-8", errors="ignore")
        text = kept[: kept.rindex("\n")] if "\n" in kept else kept
        text += "\n<!-- ... there are more folders ... -->"
        cut = True
    return ManifestResult(text=text, entry_count=len(files), truncated=cut, depth=config.max_depth)
