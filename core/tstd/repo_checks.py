"""The repository's own check before a commit (TD-5581).

A project often checks its files in a ``pre-commit`` hook: a formatter, a
linter, a search for keys. The daemon's own git runs no hooks
(:mod:`tstd.git_safe`), so "Merge back" used to commit files that hook would
have refused. This runs that one hook over the files about to be committed,
when a person asked for the commit, and tells what it says.

It runs where ``git commit`` would run it: outside the shell sandbox, whose
read-only ``.git`` such hooks can't work with. ``commit-msg`` is not run: it
judges a message, and this one is worded by the app.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import sys
from collections.abc import Mapping
from pathlib import Path

from .git_raw import GitRawError, checked_git, run_git
from .git_safe import git_command
from .proc_lifecycle import finish_subprocess

#: A hook may run a project's tests. One that hangs must end some time.
_TIMEOUT = 600.0
#: Of what the hook said, the end: that is where a refusal stands.
_SAID_CHARS = 2000


async def _hooks_folder(top: Path, env: Mapping[str, str]) -> Path:
    """Where git looks for this repository's hooks, without the daemon's own pin."""
    rc, out, _err = await run_git(
        top, "config", "-z", "--show-scope", "--type=path", "--get-all", "core.hooksPath", env=env
    )
    if rc == 0:
        fields = os.fsdecode(out).split("\0")
        chosen = [
            value
            for scope, value in zip(fields[::2], fields[1::2], strict=False)
            if scope != "command"
        ]
        if chosen:
            return top / chosen[-1]  # a relative one counts from the top
    common = await checked_git(top, "rev-parse", "--git-common-dir", env=env)
    return top / os.fsdecode(common.rstrip(b"\r\n")) / "hooks"


def _runs(hook: Path) -> bool:
    return hook.is_file() and (sys.platform == "win32" or os.access(hook, os.X_OK))


async def pre_commit(top: Path, index_env: Mapping[str, str]) -> None:
    """Run the repository's ``pre-commit`` hook, if it has one.

    Raises:
        GitRawError: the hook refused, did not start or did not end; the
            message holds what it said.
    """
    folder = await _hooks_folder(top, index_env)
    hook = folder / "pre-commit"
    if not await asyncio.to_thread(_runs, hook):
        return
    if sys.platform == "win32":  # git brings the shell that runs a hook
        argv = git_command(
            "-C", str(top), "-c", f"core.hooksPath={folder}", "hook", "run", "pre-commit"
        )
    else:  # by sh, so that one without a "#!" line runs as git runs it
        argv = ["/bin/sh", "-c", 'exec "$0"', str(hook)]
    proc = await asyncio.create_subprocess_exec(
        *argv,
        cwd=str(top),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        env={**index_env, "GIT_EDITOR": ":", "GIT_PREFIX": ""},
        start_new_session=sys.platform != "win32",
    )
    try:
        out, _err = await finish_subprocess(proc, timeout=_TIMEOUT)
    except TimeoutError:
        if sys.platform != "win32":  # and what it started
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, signal.SIGKILL)
        raise GitRawError(
            "the repository's own check (pre-commit) did not end in "
            f"{int(_TIMEOUT / 60)} minutes and was stopped"
        ) from None
    if proc.returncode != 0:
        said = out.decode("utf-8", "replace").strip()[-_SAID_CHARS:]
        raise GitRawError(
            f"the repository's own check (pre-commit) refused the files:\n{said}"
            if said
            else "the repository's own check (pre-commit) refused the files and said nothing"
        )


__all__ = ["pre_commit"]
