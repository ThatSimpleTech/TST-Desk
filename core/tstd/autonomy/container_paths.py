"""Where a path the unattended container's shell names is on this computer (TD-5502).

An unattended run's commands see the workspace at ``/workspace``, a ``/tmp``
of their own and a home of their own, all gone with the command but the
workspace. Read as paths of this computer those names were all outside, so
``rm -rf /workspace/build`` ended the run, and ``echo x > /workspace/AGENTS.md``
was not seen to be the protected file.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from .sandbox import WORKSPACE_DEST

_MOUNT = WORKSPACE_DEST.strip("/")
_SCRATCH = "tmp"
#: The container user's home. Podman makes it the working folder, which is the
#: mount, so ``~/AGENTS.md`` can be the workspace's own and is judged as that.
#: ``$PWD`` is the working folder by definition.
_HOME = re.compile(r"(?:~|\$HOME|\$\{HOME\}|\$PWD|\$\{PWD\})(?=/|\Z)")
#: Where the kernel gives up on a chain of links (ELOOP).
_MAX_LINKS = 40


def host_path(token: str, root: Path) -> Path | None:
    """The file *token* names, or None for the container's own scratch.

    *root* is the folder mounted at ``/workspace``, where a command starts.
    A path the container has but this computer's workspace does not comes
    back as it is, which is outside *root*.
    """
    home = _HOME.match(token)
    if home is not None:
        token = f"{WORKSPACE_DEST}{token[home.end() :]}"
    elif token.startswith("~"):
        token = f"/{token}"  # another user's home: outside, wherever it is
    parts = _walk(token if token.startswith("/") else f"{WORKSPACE_DEST}/{token}", root)
    if parts[:1] == [_MOUNT]:
        return root.joinpath(*parts[1:])
    if parts[:1] == [_SCRATCH]:
        return None
    return Path("/", *parts)


def _walk(path: str, root: Path) -> list[str]:
    """*path*'s segments once ``.``, ``..`` and the workspace's links are followed.

    Followed one segment at a time, as the container's kernel does: a link's
    ``..`` is its target's parent, and an absolute target is a path in the
    container, not on this computer.
    """
    todo = path.split("/")[::-1]
    at: list[str] = []
    links = 0
    while todo:
        part = todo.pop()
        if part in ("", "."):
            continue
        if part == "..":
            del at[-1:]
            continue
        at.append(part)
        target = _link(root.joinpath(*at[1:])) if at[0] == _MOUNT and len(at) > 1 else None
        if target is not None and links < _MAX_LINKS:
            links += 1
            at = [] if target.startswith("/") else at[:-1]
            todo.extend(target.split("/")[::-1])
    return at


def _link(path: Path) -> str | None:
    try:
        return os.readlink(path).replace(os.sep, "/")
    except (OSError, ValueError):
        return None  # not a link, or not there yet
