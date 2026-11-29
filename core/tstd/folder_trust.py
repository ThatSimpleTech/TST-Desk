"""A project's own instructions load only once its folder is trusted (SECUX2-01).

Opening a folder used to load its AGENTS.md or CLAUDE.md, ``.tst/rules``,
every SKILL.md and the workers under ``.tst/agents`` straight into the
model's prompt, with no gate and no word: a cloned repository could steer
the agent before anyone read what it said. The ``.tst/config.yaml`` trust
card (TD-5113) never covered them.

The manager's rules:

- Trust is per folder, keyed by its real path (a symlink or a renamed
  folder inherits nothing), and covers later edits to the kinds of file that
  were there when it was given.
- A kind that appears later (a first SKILL.md, a first worker) asks again,
  listing only the new files; the kinds already trusted keep loading.
- Nothing is grandfathered: a folder with such files and no decision loads
  none of them until the person decides.
- A run nobody is watching (a scheduled job, ``tst run``) still runs, without
  the files, and says so; it never waits on the card.

The user's own ``~/.tstdesk`` files are not a project's and always load.
Decisions live in the data folder, never in the project, so a repository
cannot ship its own trust.
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import yaml

from .data_version import read_only
from .logging import get_logger

log = get_logger("tstd.folder_trust")

TRUST_FILE = "folder_trust.yaml"

Kind = Literal["instructions", "rules", "skills", "workers", "memory", "commands"]
KINDS: tuple[Kind, ...] = ("instructions", "rules", "skills", "workers", "memory", "commands")
#: Accepted contents kept per file: one per worktree branch it is read from.
_HASHES_PER_FILE = 8
State = Literal["none", "pending", "trusted", "declined"]

#: How deep a nested AGENTS.md or CLAUDE.md is looked for, and folders skipped.
_NESTED_DEPTH = 6
#: At most this many folders are looked in for nested files, so a huge tree
#: costs a bounded walk (the 0.5.4 start-up fix).
_NESTED_MAX_DIRS = 2000
#: A folder's view is reused for this long; a decision clears it at once.
_VIEW_TTL_SECONDS = 15.0
_SKIP_DIRS = frozenset({".git", ".tst", "node_modules", ".venv", "venv", "__pycache__", "target"})


@dataclass(frozen=True)
class ProjectFile:
    kind: Kind
    path: str  # relative to the project folder, POSIX


@dataclass(frozen=True)
class FolderView:
    """What the card shows for one project folder."""

    folder: str
    state: State
    files: tuple[
        ProjectFile, ...
    ]  # the files the card asks about (only new ones when some kinds are trusted)
    trusted_kinds: frozenset[Kind]
    #: Files trusted before with other content: changed since (review of TD-5380).
    changed: frozenset[str] = frozenset()


def real(folder: str | Path) -> str:
    return os.path.realpath(os.path.expanduser(str(folder)))


def project_files(folder: str | Path) -> list[ProjectFile]:
    """Every file of the four kinds in *folder*, as the loaders would find them."""
    root = Path(real(folder))
    found: list[ProjectFile] = []

    def add(kind: Kind, path: Path) -> None:
        found.append(ProjectFile(kind, path.relative_to(root).as_posix()))

    for name in ("AGENTS.md", "CLAUDE.md"):
        if (root / name).is_file():
            add("instructions", root / name)
            break
    for path in _nested_instructions(root):
        add("instructions", path)
    # Files those import (`@path`) are part of the instructions too.
    for path in _imported(root, [root / f.path for f in found if f.kind == "instructions"]):
        add("instructions", path)
    rules = root / ".tst" / "rules"
    if rules.is_dir():
        for path in sorted(rules.glob("*.md")):
            if path.is_file():
                add("rules", path)
    for tree in (root / ".tst" / "skills", root / ".claude" / "skills"):
        if tree.is_dir():
            for child in sorted(tree.iterdir()):
                if (child / "SKILL.md").is_file():
                    add("skills", child / "SKILL.md")
    agents = root / ".tst" / "agents"
    if agents.is_dir():
        for path in sorted(agents.glob("*.md")):
            if path.is_file():
                add("workers", path)
    # The audit of 0.5.8: the repo's own memory loads into every turn and
    # its commands into the composer, so a clone could steer through them.
    memory = root / ".tst" / "memory"
    if memory.is_dir():
        for path in sorted(memory.glob("*.md")):
            if path.is_file() and not _shipped_template(path):
                add("memory", path)
    for tree in (root / ".tst" / "commands", root / ".claude" / "commands"):
        if tree.is_dir():
            for path in sorted(tree.glob("*.md")):
                if path.is_file():
                    add("commands", path)
    return found


def _shipped_template(path: Path, content: bytes | None = None) -> bool:
    """A memory file still exactly as TST Desk planted it: nothing to trust."""
    from .memory_store import _TEMPLATES

    template = _TEMPLATES.get(path.name)
    if template is None:
        return False
    if content is not None:
        return content == template.encode("utf-8")
    try:
        return path.read_text(encoding="utf-8") == template
    except (OSError, UnicodeDecodeError):
        return False


def _digest(path: str | Path, content: bytes | None) -> str | None:
    """The hash of *content* when the caller holds it, else of the file now."""
    return hashlib.sha256(content).hexdigest() if content is not None else file_hash(path)


def file_hash(path: str | Path) -> str | None:
    """SHA-256 of the file's bytes, or None when it cannot be read."""
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


_IMPORT = re.compile(r"^\s*@(?P<path>\S+)\s*$")
_IMPORT_DEPTH = 4


def _imported(root: Path, sources: list[Path]) -> list[Path]:
    """Files inside *root* the instruction files import, to the loader's depth."""
    seen = {p.resolve() for p in sources}
    found: list[Path] = []
    frontier = list(sources)
    for _ in range(_IMPORT_DEPTH):
        nxt: list[Path] = []
        for source in frontier:
            try:
                text = source.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            fenced = False
            for line in text.splitlines():
                if line.lstrip().startswith(("```", "~~~")):
                    fenced = not fenced
                    continue
                m = None if fenced else _IMPORT.match(line)
                if m is None or m.group("path").startswith("~"):
                    continue
                target = (source.parent / m.group("path")).resolve()
                try:
                    target.relative_to(root.resolve())
                except ValueError:
                    continue
                if target.is_file() and target not in seen:
                    seen.add(target)
                    found.append(target)
                    nxt.append(target)
        frontier = nxt
    return found


def _nested_instructions(root: Path) -> list[Path]:
    out: list[Path] = []
    seen = 0
    for dirpath, dirnames, filenames in os.walk(root):
        seen += 1
        if seen > _NESTED_MAX_DIRS:
            break
        here = Path(dirpath)
        depth = len(here.relative_to(root).parts)
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS and not d.startswith("."))
        if depth >= _NESTED_DEPTH:
            dirnames[:] = []
        if here == root:
            continue
        for name in ("AGENTS.md", "CLAUDE.md"):
            if name in filenames:
                out.append(here / name)
                break
    return out


class FolderTrustStore:
    """Decisions per project folder, in the data folder's ``folder_trust.yaml``."""

    def __init__(self, data_dir: str | Path) -> None:
        self.path = Path(data_dir) / TRUST_FILE
        self._lock = threading.Lock()
        self._aliases: dict[str, str] = {}
        self._lookup: Callable[[str], str | None] | None = None
        self._views: dict[str, tuple[float, FolderView]] = {}

    # ── records ───────────────────────────────────────────────────────

    def _load(self) -> dict[str, dict[str, object]]:
        try:
            raw = yaml.safe_load(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, yaml.YAMLError) as exc:
            log.warning("folder_trust.yaml unreadable", extra={"extra_fields": {"error": str(exc)}})
            return {}
        folders = raw.get("folders") if isinstance(raw, dict) else None
        return (
            {str(k): v for k, v in folders.items() if isinstance(v, dict)}
            if isinstance(folders, dict)
            else {}
        )

    def _save(self, records: dict[str, dict[str, object]]) -> None:
        if read_only() is not None:  # UPGRADE-02: a newer version's folder
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".folder_trust.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                yaml.safe_dump({"folders": records}, handle, sort_keys=True)
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def _record(self, folder: str) -> tuple[str | None, frozenset[Kind]]:
        decision, kinds, _ = self._full_record(folder)
        return decision, kinds

    def _full_record(self, folder: str) -> tuple[str | None, frozenset[Kind], dict[str, list[str]]]:
        rec = self._load().get(folder)
        if rec is None:
            return None, frozenset(), {}
        decision = rec.get("decision")
        kinds = rec.get("kinds")
        trusted = frozenset(k for k in (kinds if isinstance(kinds, list) else ()) if k in KINDS)
        raw = rec.get("files")
        files = (
            {
                str(rel): [str(h) for h in hashes]
                for rel, hashes in raw.items()
                if isinstance(hashes, list)
            }
            if isinstance(raw, dict)
            else {}
        )
        return (decision if decision in ("trusted", "declined") else None), trusted, files

    # ── worktrees ─────────────────────────────────────────────────────

    def alias(self, workspace: str | Path, project: str | Path) -> None:
        """A chat's worktree reads its project's trust."""
        if real(workspace) != real(project):
            self._aliases[real(workspace)] = real(project)

    def set_project_lookup(self, lookup: Callable[[str], str | None]) -> None:
        """The daemon's answer to "which project is this chat's worktree of"."""
        self._lookup = lookup

    def project_of(self, workspace: str | Path) -> str:
        key = real(workspace)
        if key in self._aliases:
            return self._aliases[key]
        found = self._lookup(key) if self._lookup is not None else None
        return real(found) if found else key

    # ── questions ─────────────────────────────────────────────────────

    def allows(self, workspace: str | Path, kind: Kind) -> bool:
        decision, kinds = self._record(self.project_of(workspace))
        return decision == "trusted" and kind in kinds

    def allows_file(self, workspace: str | Path, kind: Kind, path: str | Path) -> bool:
        """Whether this file may load: its content is one the person trusted, or ours.

        Trust is given to what the card showed. A file changed from outside
        TST Desk (a git pull, another editor) or new since then waits for the
        card again. Content the person wrote in TST Desk (``note_written``)
        loads while the folder is trusted; a decline withholds it too.
        """
        if kind == "memory" and _shipped_template(Path(path)):
            return True
        folder = self.project_of(workspace)
        rel = _relative(workspace, path)
        current = file_hash(path) if rel is not None else None
        if rel is None or current is None:
            return False
        decision, kinds, files = self._full_record(folder)
        if decision != "trusted":
            return False
        if current in self._own(folder).get(rel, []):
            return True
        return kind in kinds and current in files.get(rel, [])

    def trusts_content(
        self, workspace: str | Path, path: str | Path, content: bytes | None = None
    ) -> bool:
        """Whether *content* (else *path*'s bytes now) is trusted there, of any kind.

        A steering proposal's card shows a diff, not the whole file, so its
        accept may trust the result only when what it changed was trusted
        (review of TD-5380, kept by TD-5395).
        """
        if _shipped_template(Path(path), content):
            return True
        folder = self.project_of(workspace)
        rel = _relative(workspace, path)
        current = _digest(path, content) if rel is not None else None
        if rel is None or current is None:
            return False
        decision, _, files = self._full_record(folder)
        if decision != "trusted":
            return False
        return current in self._own(folder).get(rel, []) or current in files.get(rel, [])

    def note_written(
        self,
        workspace: str | Path,
        path: str | Path,
        *,
        by_user: bool,
        content: bytes | None = None,
    ) -> None:
        """TST Desk wrote *path*: record its new content as trusted, or nothing.

        Only a write the person made in TST Desk records trust (the Memory
        pane, an accepted distill or steering proposal), and only in a folder
        they have trusted. Then it is recorded whatever the file held before,
        a template planted by an older version included (audit of 0.5.10).
        The agent's own writes (``fs_write``, ``fs_edit``) never record
        trust: a file it creates or changes waits for the card, so a
        prompt injection cannot make itself persistent. A declined or
        undecided folder stays untrusted whoever writes.
        """
        if not by_user:
            return
        folder = self.project_of(workspace)
        rel = _relative(workspace, path)
        current = _digest(path, content) if rel is not None else None
        if rel is None or current is None or not _gated(rel):
            return
        with self._lock:
            records = self._load()
            decision, _, _ = self._full_record(folder)
            if decision != "trusted":
                return
            own = self._own(folder)
            own[rel] = [*(h for h in own.get(rel, []) if h != current), current][-_HASHES_PER_FILE:]
            rec = dict(records.get(folder) or {})
            rec.pop(_LEGACY_OWN, None)
            rec[_OWN] = own
            records[folder] = rec
            self._save(records)
        self._forget_views(folder)

    def _own(self, folder: str) -> dict[str, list[str]]:
        raw = (self._load().get(folder) or {}).get(_OWN)
        if not isinstance(raw, dict):
            return {}
        return {str(r): [str(h) for h in hs] for r, hs in raw.items() if isinstance(hs, list)}

    def _forget_views(self, folder: str) -> None:
        for key in [k for k in self._views if k == folder or self.project_of(k) == folder]:
            self._views.pop(key, None)

    def view(self, workspace: str | Path) -> FolderView:
        folder = self.project_of(workspace)
        view = self._compute_view(folder, real(workspace))
        # Keyed by the chat's own tree: a worktree's files are its own.
        self._views[real(workspace)] = (time.monotonic(), view)
        return view

    def recent_view(self, workspace: str | Path) -> FolderView:
        """The view, reusing one computed in the last few seconds.

        For the chat snapshot only, where reviving many chats in one folder
        tree would walk it once per chat. Loading never reads this: it asks
        ``allows_file``, so a changed file still waits for the card.
        """
        cached = self._views.get(real(workspace))
        if cached is not None and time.monotonic() - cached[0] < _VIEW_TTL_SECONDS:
            return cached[1]
        return self.view(workspace)

    def _compute_view(self, folder: str, root: str) -> FolderView:
        # The files of the chat's own tree (a worktree may differ from its
        # project): what the card shows is what would load. Ours need no card.
        own = self._own(folder)
        files = [
            f
            for f in project_files(root)
            if file_hash(Path(root) / f.path) not in own.get(f.path, [])
        ]
        decision, kinds, accepted = self._full_record(folder)
        if not files:
            return FolderView(folder, "none", (), kinds)
        if decision == "declined":
            return FolderView(folder, "declined", tuple(files), kinds)
        new = [
            f
            for f in files
            if decision != "trusted"
            or f.kind not in kinds
            or file_hash(Path(root) / f.path) not in accepted.get(f.path, [])
        ]
        if decision == "trusted" and not new:
            return FolderView(folder, "trusted", (), kinds)
        changed = frozenset(f.path for f in new if decision == "trusted" and accepted.get(f.path))
        return FolderView(
            folder,
            "pending",
            tuple(new),
            kinds if decision == "trusted" else frozenset(),
            changed,
        )

    def decide(
        self, workspace: str | Path, trusted: bool, shown: dict[str, str] | None = None
    ) -> FolderView:
        """Record the person's answer for the files the card showed.

        *shown* maps each file the card listed to the hash of the text it
        showed. A file is trusted only while its content is still that: one
        that changed while the card was open, or that the card could not show
        in full, asks again (review of TD-5380). None (an older window)
        trusts what is on disk now.
        """
        folder = self.project_of(workspace)
        root = real(workspace)
        with self._lock:
            records = self._load()
            kept_own = (records.get(folder) or {}).get(_OWN) if trusted else None
            if trusted:
                present = project_files(root)
                _, old_kinds, files = self._full_record(folder)
                kinds = sorted({*old_kinds, *(f.kind for f in present)})
                for item in present:
                    digest = file_hash(Path(root) / item.path)
                    if digest is None:
                        continue
                    if shown is not None and shown.get(item.path) != digest:
                        continue
                    kept = [h for h in files.get(item.path, []) if h != digest]
                    files[item.path] = [*kept, digest][-_HASHES_PER_FILE:]
                record: dict[str, object] = {"decision": "trusted", "kinds": kinds, "files": files}
            else:
                record = {"decision": "declined", "kinds": []}
            if isinstance(kept_own, dict):
                record[_OWN] = kept_own
            records[folder] = record
            self._save(records)
        self._forget_views(folder)
        return self.view(workspace)

    def revoke(self, folder: str | Path) -> None:
        key = real(folder)
        self._views.pop(key, None)
        with self._lock:
            records = self._load()
            records.pop(key, None)
            records.pop(str(folder), None)
            self._save(records)

    def trusted_folders(self) -> list[tuple[str, list[str]]]:
        out: list[tuple[str, list[str]]] = []
        for folder, rec in sorted(self._load().items()):
            if rec.get("decision") == "trusted":
                kinds = rec.get("kinds")
                out.append((folder, [str(k) for k in kinds] if isinstance(kinds, list) else []))
        return out


# ── the loaders' gate ────────────────────────────────────────────────

_store: FolderTrustStore | None = None


def bind(store: FolderTrustStore | None) -> None:
    """The daemon's store. Unbound (a library caller, a test) loads everything as before."""
    global _store
    _store = store


def bound() -> FolderTrustStore | None:
    return _store


def allows(workspace: str | Path, kind: Kind) -> bool:
    """Whether the project's own files of *kind* may load for *workspace*."""
    return True if _store is None else _store.allows(workspace, kind)


def allows_file(workspace: str | Path, kind: Kind, path: str | Path) -> bool:
    """Whether this project file may load, content included (see the store)."""
    return True if _store is None else _store.allows_file(workspace, kind, path)


def trusts_content(workspace: str | Path, path: str | Path, content: bytes | None = None) -> bool:
    """Whether *path* holds trusted content (see the store)."""
    return True if _store is None else _store.trusts_content(workspace, path, content)


def note_written(
    workspace: str | Path, path: str | Path, *, by_user: bool, content: bytes | None = None
) -> None:
    """TST Desk wrote this project file; trusted only if the person made the write."""
    if _store is not None:
        _store.note_written(workspace, path, by_user=by_user, content=content)


_GATED = (
    re.compile(r"^(.*/)?(AGENTS|CLAUDE)\.md$"),
    re.compile(r"^\.tst/(rules|memory|commands|agents)/[^/]+\.md$"),
    re.compile(r"^\.claude/commands/[^/]+\.md$"),
    re.compile(r"^\.(tst|claude)/skills/[^/]+/SKILL\.md$"),
)


# The person's own TST Desk writes. 0.5.10 kept them under "own" with the
# agent's fs_write results mixed in, so those are never read (TD-5395): a
# 0.5.10 edit asks once more on the card instead.
_OWN = "edited"
_LEGACY_OWN = "own"


def _gated(rel: str) -> bool:
    """A path the gate covers; an imported file counts once it was trusted."""
    return any(pattern.match(rel) for pattern in _GATED)


def _relative(workspace: str | Path, path: str | Path) -> str | None:
    """*path* relative to the workspace's real path, POSIX; None if outside it."""
    try:
        return Path(real(path)).relative_to(real(workspace)).as_posix()
    except ValueError:
        return None


def withheld(workspace: str | Path) -> list[ProjectFile]:
    """The project files a run in *workspace* goes without, for a one-line note."""
    if _store is None:
        return []
    view = _store.view(workspace)
    return list(view.files) if view.state in ("pending", "declined") else []


def kinds_label(files: Iterable[ProjectFile]) -> str:
    names = {
        "instructions": "AGENTS.md",
        "rules": "rules",
        "skills": "skills",
        "workers": "workers",
        "memory": "memory",
        "commands": "commands",
    }
    return ", ".join(dict.fromkeys(names[f.kind] for f in files))
