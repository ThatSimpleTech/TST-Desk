"""What a chat's lasting closed-off space keeps on the disk (TD-5592).

``<data>/box/<project>/`` holds ``caches/``, what package managers download, for all chats of
the project, and ``tmp/<chat>/``, the ``/tmp`` of one chat. That one outlives a space: when a
new one has to be opened, only what was running is gone. ``git/`` is for commands that run
outside (:mod:`.git_outside`); nothing in a space sees it.

The home folder is read-only in there, and that is where package managers keep their
downloads, so each is told of a place of its own (:data:`CACHE_ENV`). A tool that finds what
is already there and needs to write nothing (Playwright's browsers, pre-commit) is left alone.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import shutil
import stat
import tempfile
from collections.abc import Collection
from pathlib import Path

from ..shell_sandbox import CACHES_AT, SpaceFolders
from ..undo_git import repository_of

FOLDER_NAME = "box"
_GONE = ".gone-"

#: Where each package manager keeps what it downloads, in :data:`CACHES_AT`.
CACHE_ENV: dict[str, str] = {
    "npm_config_cache": f"{CACHES_AT}/npm",
    "PNPM_HOME": f"{CACHES_AT}/pnpm",
    "YARN_GLOBAL_FOLDER": f"{CACHES_AT}/yarn",
    "BUN_INSTALL_CACHE_DIR": f"{CACHES_AT}/bun",
    "DENO_DIR": f"{CACHES_AT}/deno",
    "PIP_CACHE_DIR": f"{CACHES_AT}/pip",
    "UV_CACHE_DIR": f"{CACHES_AT}/uv",
    # The cache and the project are two mounts, so a file can't be in both; uv says so in a
    # warning for each install unless it is told to copy.
    "UV_LINK_MODE": "copy",
    "POETRY_CACHE_DIR": f"{CACHES_AT}/poetry",
    "CARGO_HOME": f"{CACHES_AT}/cargo",
    "GOMODCACHE": f"{CACHES_AT}/go-mod",
    "GOCACHE": f"{CACHES_AT}/go-build",
    "BUNDLE_USER_CACHE": f"{CACHES_AT}/bundle",
}

#: A line of ``.npmrc`` with a password or a token in it.
_NPM_SECRET = re.compile(rb"[^=]*(?:_auth|_password)")


def project_folder(data_dir: Path, workspace: Path) -> Path:
    """Where the spaces of the project keep things; a chat's own copy counts as its project."""
    whole = os.fsencode(os.path.realpath(repository_of(workspace)))
    return data_dir / FOLDER_NAME / hashlib.sha256(whole).hexdigest()[:24]


def chat_tmp(data_dir: Path, workspace: Path, chat: str) -> Path:
    """Where the ``/tmp`` of *chat* is, if it is there."""
    return project_folder(data_dir, workspace) / "tmp" / chat


def space_folders(data_dir: Path, workspace: Path, chat: str, home: Path) -> SpaceFolders:
    """The folders for *chat*, made if they are missing.

    Raises:
        OSError: They can't be made.
    """
    folder = project_folder(data_dir, workspace)
    own = SpaceFolders(chat_tmp(data_dir, workspace, chat), folder / "caches", _npmrc(folder, home))
    for path in (folder.parent, folder, own.tmp.parent, own.tmp, own.caches):
        path.mkdir(mode=0o700, exist_ok=True, parents=True)
    return own


def _npmrc(folder: Path, home: Path) -> tuple[Path, Path] | None:
    """The person's ``.npmrc`` without its passwords, and where it lies.

    It says which registry to ask, so it can't be hidden like the others. With the token in
    it, a script in there could publish a package in the person's name.
    """
    theirs = (home / ".npmrc").resolve()
    try:
        said = theirs.read_bytes()
    except OSError:
        return None
    kept = b"".join(line for line in said.splitlines(True) if not _NPM_SECRET.match(line))
    if kept == said:
        return None
    ours = folder / "npmrc"
    if not ours.is_file() or ours.read_bytes() != kept:
        folder.mkdir(mode=0o700, exist_ok=True, parents=True)
        ours.write_bytes(kept)
    return ours, theirs


def _writable(function: object, path: str, _error: object) -> None:
    """Go's downloads are read-only, folders too: open them up and try once more."""
    with contextlib.suppress(OSError):
        for each in (os.path.dirname(path), path):
            if not os.path.islink(each):
                os.chmod(each, stat.S_IRWXU)
        if callable(function):
            function(path)


def take_away(folder: Path) -> None:
    """Delete *folder* with all that is in it, as far as it can be."""
    shutil.rmtree(folder, onerror=_writable)


def set_aside(data_dir: Path) -> Path | None:
    """At the engine's start, before a chat opens a space: the ``/tmp`` of each chat that the
    last engine left, and each ``git`` it made for commands outside, moved where nobody finds
    them, for :func:`clear_out` to delete."""
    box = data_dir / FOLDER_NAME
    old = [*box.glob("*/tmp"), *box.glob("*/git"), *box.glob(f"{_GONE}*")]
    if not old:
        return None
    gone = Path(tempfile.mkdtemp(prefix=_GONE, dir=box))
    for number, folder in enumerate(old):
        with contextlib.suppress(OSError):
            folder.rename(gone / str(number))
    return gone


def clear_out(data_dir: Path, gone: Path | None, workspaces: Collection[Path]) -> None:
    """Delete what :func:`set_aside` moved, and the downloads of each project that has no chat
    any more. *workspaces* are the folders of all chats."""
    if gone is not None:
        take_away(gone)
    kept = {project_folder(data_dir, workspace) for workspace in workspaces}
    for folder in (data_dir / FOLDER_NAME).glob(f"[!{_GONE[0]}]*"):
        if folder not in kept and not (folder / "tmp").exists():
            take_away(folder)


__all__ = [
    "CACHE_ENV",
    "FOLDER_NAME",
    "clear_out",
    "project_folder",
    "set_aside",
    "space_folders",
    "take_away",
]
