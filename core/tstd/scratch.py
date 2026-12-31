"""A scratch folder for each chat (TD-5479).

A model that wants a throwaway file (a test script, notes, a download to
look at) reaches for ``/tmp``, which is outside the workspace wall and is
refused. Each chat gets ``.tst/scratch/<chat id>/`` in its workspace
instead. Being inside the wall, the file tools, the classifier and an
autonomy run's container reach it as they reach any workspace file; the
shell sandbox, which keeps ``.tst/`` read-only, binds this one folder back
writable (``shell_sandbox.build_plan``). It lasts as long as the workspace
does, so every turn of the chat finds what the last one left. A worker the
chat delegates to shares it, in the worker's own worktree when it has one.

``.tst/`` already holds the workspace's memory templates. A ``.gitignore``
of ``*`` in ``.tst/scratch/`` keeps the folder out of git status (and, in a
git repo, the workspace map) without touching the person's own ignore files.

Leaf module: nothing from ``tstd`` is imported when it is loaded.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

SCRATCH_PARTS = (".tst", "scratch")
_IGNORE_TEXT = "# TST Desk's throwaway files for each chat; never committed.\n*\n"


def scratch_dir(workspace: str | Path, chat_id: str) -> Path:
    """The chat's scratch folder in *workspace*, canonical."""
    return Path(workspace).resolve().joinpath(*SCRATCH_PARTS, chat_id)


def ensure_scratch(folder: Path) -> bool:
    """Create *folder* (a :func:`scratch_dir`) and the ignore file beside it.

    Never creates the workspace itself: a chat whose folder was moved or
    deleted must not get a ghost copy of it back (ERRORS-02). False when
    the workspace is gone or the folder cannot be made.
    """
    base = folder.parent
    workspace = base.parent.parent
    if not workspace.is_dir():
        return False
    from .held_folder import leads_out, write_own

    try:
        if leads_out(folder, workspace) or leads_out(base / ".gitignore", workspace):
            return False
        folder.mkdir(parents=True, exist_ok=True)
        ignore = base / ".gitignore"
        if not ignore.exists():
            write_own(ignore, workspace, _IGNORE_TEXT)
    except OSError:
        return False
    return True


def prompt_line(folder: Path) -> str:
    """The one line of the system prompt that names the folder."""
    return (
        "Scratch folder for throwaway files (test scripts, notes, downloads to inspect): "
        f"{folder.as_posix()}"
    )


def _temp_roots() -> list[Path]:
    """``/tmp``, ``/private/tmp`` and ``$TMPDIR`` (or the platform's own), canonical."""
    names = ["/tmp", "/private/tmp", tempfile.gettempdir(), os.environ.get("TMPDIR", "")]
    roots: list[Path] = []
    for name in names:
        if name:
            root = Path(os.path.realpath(name))
            if root not in roots:
                roots.append(root)
    return roots


def is_temp_path(path: Path) -> bool:
    """Whether *path* lies in a temp folder."""
    real = Path(os.path.realpath(path))
    return any(real.is_relative_to(root) for root in _temp_roots())


def refusal_hint(refused: Path, folder: Path | None) -> str | None:
    """What a write refused outside the workspace adds when it aimed at temp."""
    if folder is None or not is_temp_path(refused):
        return None
    return f"For throwaway files use this chat's scratch folder: {folder.as_posix()}"
