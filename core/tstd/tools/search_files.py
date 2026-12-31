"""Which files ``fs_grep`` searches, and the globs that pick them (TD-5102).

Files come from ``git ls-files`` when the search root is in a git work
tree, so ``.gitignore`` is honoured; otherwise from a walk that skips the
same folders ``fs_list`` skips.  What the ignore rules keep out is handed
back too, so the search can name it (TD-5501).

The glob dialect is shared with ``fs_list``: ``*`` and ``?`` stay inside
one path segment, ``**`` crosses segments, ``**/`` also matches no
folder at all, and ``{a,b}`` picks alternatives.  A glob with no ``/``
matches the file name at any depth; one with a ``/`` matches the path
from the search root.
"""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path, PurePosixPath

from ..context.manifest import _FALLBACK_IGNORE
from ..git_safe import git_command

# ── globs ────────────────────────────────────────────────────────────────


def _split_braces(body: str) -> list[str]:
    """Split ``a,b,{c,d}`` on top-level commas only."""
    parts: list[str] = []
    depth = 0
    start = 0
    for i, ch in enumerate(body):
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(body[start:i])
            start = i + 1
    parts.append(body[start:])
    return parts


def _glob_body(pattern: str) -> str:
    """Translate one glob into a regex body (no anchors)."""
    out: list[str] = []
    i = 0
    n = len(pattern)
    while i < n:
        ch = pattern[i]
        if ch == "*":
            if pattern.startswith("**", i):
                i += 2
                if i < n and pattern[i] == "/":
                    out.append("(?:.*/)?")  # zero or more folders
                    i += 1
                else:
                    out.append(".*")
                continue
            out.append("[^/]*")
        elif ch == "?":
            out.append("[^/]")
        elif ch == "[":
            end = pattern.find("]", i + 2 if pattern[i + 1 : i + 2] in ("!", "^") else i + 1)
            if end == -1:
                out.append(re.escape(ch))
            else:
                inner = pattern[i + 1 : end]
                if inner.startswith("!"):
                    inner = "^" + inner[1:]
                out.append("[" + inner.replace("\\", "\\\\") + "]")
                i = end
        elif ch == "{":
            depth = 0
            end = -1
            for j in range(i, n):
                if pattern[j] == "{":
                    depth += 1
                elif pattern[j] == "}":
                    depth -= 1
                    if depth == 0:
                        end = j
                        break
            if end == -1:
                out.append(re.escape(ch))
            else:
                alts = _split_braces(pattern[i + 1 : end])
                out.append("(?:" + "|".join(_glob_body(a) for a in alts) + ")")
                i = end
        else:
            out.append(re.escape(ch))
        i += 1
    return "".join(out)


def glob_matcher(pattern: str) -> Callable[[str], bool]:
    """A predicate over POSIX paths relative to the search root.

    A pattern without ``/`` is tested against the file name, so ``*.py``
    finds Python files at any depth.  A pattern with ``/`` is tested
    against the whole relative path; a leading ``./`` or ``/`` is dropped.
    """
    pat = pattern.strip()
    if pat.startswith("./"):
        pat = pat[2:]
    pat = pat.lstrip("/")
    if not pat:
        pat = "*"
    compiled = re.compile(r"\A" + _glob_body(pat) + r"\Z", re.DOTALL)
    if "/" in pat:
        return lambda rel: compiled.match(rel) is not None
    return lambda rel: compiled.match(rel.rsplit("/", 1)[-1]) is not None


def glob_crosses_folders(pattern: str) -> bool:
    """True when the glob names a path rather than only a file name."""
    return "/" in pattern.strip().lstrip("./") or "**" in pattern


# ── file enumeration ─────────────────────────────────────────────────────


def _ignored_folder(rel: str) -> str | None:
    """The folder that keeps *rel* out of a listing, such as ``a/node_modules/``."""
    parts = rel.split("/")
    for depth, part in enumerate(parts[:-1], start=1):
        if part in _FALLBACK_IGNORE:
            return "/".join(parts[:depth]) + "/"
    return None


# fs_grep is Class A with no approval (TD-5141), so a planted .git/config
# or a committed bare repo folder must not turn a search into a command
# nobody approved. git_command pins core.fsmonitor off and bare repos to
# explicit only (TD-5108); an embedded bare repo makes git fail instead,
# and the search falls back to the walk.
def _git_names(root: Path, *which: str) -> tuple[list[str] | None, bool]:
    """What ``git ls-files`` lists under *root* for the *which* flags, or None,
    and whether it had something to complain about."""
    try:
        result = subprocess.run(
            git_command("-C", str(root), "ls-files", *which, "--exclude-standard", "-z"),
            capture_output=True,
            timeout=30,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        return None, False
    if result.returncode != 0:
        return None, False
    names = result.stdout.decode("utf-8", errors="surrogateescape").split("\0")
    return sorted({n for n in names if n}), bool(result.stderr)


def names_from(root: Path, folder: str) -> str:
    """What the names in *folder* start with as POSIX paths from *root*: ``a/b/``, or nothing.

    Worked out once for a folder: building a path for every name took most of
    the time of a walk (TD-5577).
    """
    rel = Path(folder).relative_to(root).as_posix()
    return "" if rel == "." else f"{rel}/"


def _walk_files(
    root: Path, ignored: list[str], shut: list[str], *, include_ignored: bool = False
) -> Iterator[str]:
    skip = frozenset({".git"}) if include_ignored else _FALLBACK_IGNORE

    def failed(error: OSError) -> None:
        shut.append(f"{Path(error.filename).relative_to(root).as_posix()}/")

    for dirpath, dirnames, filenames in os.walk(root, onerror=failed, followlinks=False):
        start = names_from(root, dirpath)
        ignored += [f"{start}{d}/" for d in dirnames if d in skip and d != ".git"]
        dirnames[:] = sorted(d for d in dirnames if d not in skip)
        for name in sorted(filenames):
            yield start + name


def _shut_folders(root: Path) -> Iterator[str]:
    """The folders under *root* that can't be opened, but for ones never searched."""
    shut: list[str] = []
    for _file in _walk_files(root, [], shut):
        pass
    yield from shut


def iter_files(
    root: Path, ignored: list[str], shut: list[str], *, include_ignored: bool = False
) -> Iterator[str]:
    """Relative POSIX paths under *root*, honouring gitignore unless *include_ignored*.

    What the ignore rules keep out goes in *ignored* and a folder that can't be
    opened in *shut*, both as they are found: from git before the first path,
    from a walk by the time the last one is read. A whole folder is its name
    with a ``/``; *root* itself is ``./``.
    """
    # Tracked plus untracked, non-ignored files.
    listed, complained = (None, False)
    if not include_ignored:
        listed, complained = _git_names(root, "--cached", "--others")
    if listed is None:
        yield from _walk_files(root, ignored, shut, include_ignored=include_ignored)
        return
    if complained:
        # Git names such a folder only in a warning, in the user's language.
        shut += _shut_folders(root)
    folders = {folder for rel in listed if (folder := _ignored_folder(rel)) is not None}
    for name in _git_names(root, "--others", "--ignored", "--directory")[0] or []:
        folders.add(_ignored_folder(name) or name)
    # Git also lists a folder that merely has nothing but ignored files in
    # it, next to those files; the files say it better.
    holding = {f"{parent}/" for name in folders for parent in PurePosixPath(name).parents}
    ignored += sorted(folders - holding)
    yield from (rel for rel in listed if _ignored_folder(rel) is None)
