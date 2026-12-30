"""The repository's own check before a commit (TD-5581).

A project often checks its files in a ``pre-commit`` hook: a formatter, a
linter, a search for keys. The daemon's own git runs no hooks
(:mod:`tstd.git_safe`), so "Merge back" used to commit files that hook would
have refused. This runs that one hook over the files about to be committed,
when a person asked for the commit, and tells what it says.

It runs where ``git commit`` would run it: outside the shell sandbox, whose
read-only ``.git`` such hooks can't work with. ``commit-msg`` is not run: it
judges a message, and this one is worded by the app.

A check that is cut off ends with everything it started, and the files it had
put aside are put back (TD-5605, :mod:`tstd.kept_edits`).

A chat's copy has none of what git ignores, so a check that starts a program
from ``node_modules`` or ``.venv`` refuses there whatever the files are like.
Such a refusal is an exception of its own, and the person may then merge
without the check (TD-5608).
"""

from __future__ import annotations

import asyncio
import os
import re
import sys
from collections.abc import Mapping
from pathlib import Path

from .clip_text import keep_end, keep_start
from .data_writes import write_off_loop
from .git_raw import GitRawError, checked_git, run_git
from .git_safe import git_command
from .in_time import in_time
from .kept_edits import drop, folder_for, keep, put_back
from .proc_lifecycle import reap_subprocess
from .sandbox.git_outside import hook_in_front
from .tools.shell import _kill_process_group
from .worktree import uncommitted_paths

#: A hook may run a project's tests. One that hangs must end some time.
_TIMEOUT = 600.0
#: How long the end of a killed one is waited for; the app's own quit has 5 s.
_REAP = 1.0
#: The line every hook of husky 4.3 to 8 begins with.
_HUSKY = re.compile(r"^\s*(\.|source)\s.*/_/husky\.sh\b", re.MULTILINE)
HUSKY_NOTE = (
    "The repository's own check (pre-commit) did not run: husky, which it needs, "
    "is not installed in this copy (`npm install` does it)."
)
#: Of what the hook said, the end: that is where a refusal stands.
_SAID_CHARS = 2000
#: What a shell's own exit code says when it finds no such program.
_NO_SUCH_PROGRAM = 127
#: How programs say that something is not there: shells, npm, npx, yarn, pnpm,
#: bun, node, python, ruby, cargo, make and the ``pre-commit`` tool.
_NOT_THERE = re.compile(
    r"command not found|^(?:.+: (?:line )?\d+|\S*sh): \S+: not found$"
    r"|not recognized as (?:an internal or external command|the name of a cmdlet)"
    r"|cannot find (?:module|package)|no module named|no such command"
    r"|command \S+ not found|`pre-commit` not found|error 127$"
    r"|no such file or directory|cannot find the (?:path|file) specified"
    r"|could not determine executable to run|missing packages and no yes option"
    r"|node_modules (?:missing|state file)|doesn't seem to have been installed"
    r"|could not find (?:gem )?\S+ in (?:any of the sources|locally installed gems)",
    re.IGNORECASE | re.MULTILINE,
)
#: Of the line that says so, enough to know it by.
_LINE_CHARS = 200


class CheckLacksSomething(GitRawError):
    """The check refused, and what it said reads as if something is not there."""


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


def _lacks_husky(hook: Path) -> bool:
    """A husky hook where husky is not installed: ``npm install`` makes the file it reads.

    A chat's copy often has none. Newer husky keeps the hooks themselves in
    that folder, so git finds none there and commits (TD-5605).
    """
    if (hook.parent / "_" / "husky.sh").exists():
        return False
    try:
        return _HUSKY.search(hook.read_text(encoding="utf-8", errors="replace")) is not None
    except OSError:
        return False


def _what_is_missing(said: str, code: int | None) -> str | None:
    """The line in which the check says that something is not there, if one does.

    Read from its words and its exit code, for a hook answers in no other way:
    a sign, not a proof. An empty string is a program not found, told by the
    code alone.
    """
    for line in said.splitlines():
        if _NOT_THERE.search(line.strip()):
            return keep_start(line.strip(), _LINE_CHARS, "")
    return "" if code == _NO_SUCH_PROGRAM else None


async def pre_commit(top: Path, index_env: Mapping[str, str]) -> str:
    """Run the repository's ``pre-commit`` hook, if it has one. A sentence when it can't run.

    Raises:
        CheckLacksSomething: the hook refused and seems to need something
            that this copy does not have.
        GitRawError: the hook refused, did not start or did not end; the
            message holds what it said.
    """
    folder = await _hooks_folder(top, index_env)
    hook = folder / "pre-commit"
    if not await asyncio.to_thread(_runs, hook):
        return ""
    if await asyncio.to_thread(_lacks_husky, hook):
        return HUSKY_NOTE
    if sys.platform == "win32":  # git brings the shell that runs a hook
        argv = git_command(
            "-C", str(top), "-c", f"core.hooksPath={folder}", "hook", "run", "pre-commit"
        )
    else:  # by sh, so that one without a "#!" line runs as git runs it
        argv = [*hook_in_front(top), "/bin/sh", "-c", 'exec "$0"', str(hook)]
    env = {name: value for name, value in index_env.items() if name != "GIT_INDEX_FILE"}
    kept = folder_for(top)
    loose = await uncommitted_paths(top, env)
    await write_off_loop(keep, top, loose, kept)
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
        out, _err = await in_time(proc.communicate(), _TIMEOUT)
    except BaseException as cut:
        _kill_process_group(proc)  # first of all, so that nothing goes on in the files
        try:
            await reap_subprocess(proc, timeout=_REAP)
        finally:
            await write_off_loop(put_back, top, kept)
        if not isinstance(cut, TimeoutError):
            raise
        raise GitRawError(
            "the repository's own check (pre-commit) did not end in "
            f"{int(_TIMEOUT / 60)} minutes and was stopped"
        ) from None
    await write_off_loop(drop, kept)
    if proc.returncode != 0:
        whole = out.decode("utf-8", "replace").strip()
        said = keep_end(whole, _SAID_CHARS)
        refusal = (
            f"the repository's own check (pre-commit) refused the files:\n{said}"
            if said
            else "the repository's own check (pre-commit) refused the files and said nothing"
        )
        missing = await asyncio.to_thread(_what_is_missing, whole, proc.returncode)
        if missing is None:
            raise GitRawError(refusal)
        raise CheckLacksSomething(
            f"{refusal}\nIt seems to need something this copy does not have"
            + (f": {missing}" if missing and missing not in said else ".")
        )
    return ""


__all__ = ["CheckLacksSomething", "pre_commit"]
