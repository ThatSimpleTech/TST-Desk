"""The files of the work that a shell command changes, as its words say (TD-5521).

``sed -i`` after the tests passed changes the work as ``fs_write`` does: nothing
has checked it since. What a command writes is read from its redirects and from
the programs that are known to write a file. A command that writes outside the
workspace, to the chat's scratch folder or to a ``.log`` changes nothing a check
looked at. One that only removes files wrote nothing that wants a check, but
what passed before it may not pass now. A script that writes files without saying
so is not seen.
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from .check_commands import CheckName, folders_of, read_line
from .command_runners import bare
from .look_only import answers_by_code, part_shows, places_shown
from .scratch import SCRATCH_PARTS
from .shell_parts import Part, parts
from .shell_scripts import with_scripts
from .tools.shell_write_forms import gawk_in_place, perl_files, sed_files
from .tools.shell_writes import WriteScope

_HERE = "."
_TEMP_NAME = re.compile(r"^([A-Za-z_]\w*)=.*\bmktemp\b", re.S)
#: git's own options that take a value; ``-C`` is the folder it works in.
_GIT_VALUED = frozenset({"-C", "-c", "--git-dir", "--work-tree"})
_GIT_WRITES = frozenset({"am", "cherry-pick", "merge", "mv", "pull", "rebase", "revert"})
_NEW_BRANCH = frozenset({"-b", "-B", "-c", "-C", "--create", "--force-create", "--orphan"})
_STASH_KEEPS = frozenset({"clear", "create", "drop", "list", "show", "store"})
_APPLY_KEEPS = frozenset({"--cached", "--check", "--numstat", "--stat", "--summary"})

#: What stands before a command that may not have run.
_BRANCH = frozenset({"then", "elif", "else", "do"})


@dataclass(frozen=True)
class ShellEdits:
    """The files a command line writes, by whether a check of the line comes after."""

    before: tuple[str, ...] = ()
    after: tuple[str, ...] = ()
    #: It writes files and checks nothing.
    only: bool = False
    #: What it takes away.
    removed: tuple[str, ...] = ()
    #: It writes or removes files, and it does so before its last check.
    changes: bool = False
    changes_first: bool = False
    #: The checks of the line with no such change after them.
    untouched: frozenset[CheckName] = frozenset()
    #: What it reads, lists or searches with no such change after that, and whether its
    #: exit code says what was found: `grep -q x a.md`, not with ` || true` behind it.
    looks: tuple[str, ...] = ()
    quiet: bool = False
    #: It looks at something after its last such change, file or not: `git log`.
    looked: bool = False
    #: git changed files that its words do not name: `git pull`.
    unnamed: bool = False


def shell_edits(command: str, root: Path | None) -> ShellEdits:
    """The files of the work in *root* that *command* writes; a folder where its
    words name no file."""
    cut = parts(command) or []
    found = with_scripts(cut) or cut
    line = read_line(command, root)
    checks = line.checks if line is not None else {}
    work = _Work(root, found)
    before: list[str] = []
    after: list[str] = []
    removed: list[str] = []
    last, changed, unnamed = max(checks, default=-1), [], False
    folders = folders_of(found, root)
    for k, (part, folder) in enumerate(zip(found, folders, strict=True)):
        if any(place in checks for place in _pipe_to(found, k)):
            continue  # `npm test | tee out.txt` keeps what the check printed
        files = [file for f in _written(part) if work.has(file := _from(folder, f))]
        gone = [file for f in _removed(part) if work.has(file := _from(folder, f))]
        removed.extend(gone)
        program = (bare(part.words) or [""])[0]
        unnamed = unnamed or (program == "git" and bool(files or gone))
        by_name = program in ("mv", "rm")
        if by_name and part.joint != "||" and not _BRANCH.intersection(part.led):
            # `echo $! > server.pid; …; rm server.pid` leaves nothing behind.
            before, after = ([f for f in fs if f not in gone] for fs in (before, after))
        (before if k < last else after).extend(files)
        if files or gone:
            changed.append(k)
    then = max(changed, default=-1)
    return ShellEdits(
        tuple(before),
        tuple(after),
        removed=tuple(removed),
        only=bool(after) and not checks,
        changes=bool(changed),
        changes_first=any(k < last for k in changed),
        untouched=frozenset(name for k, name in checks.items() if k > then),
        looks=tuple(
            _from(folder, place)
            for part, folder in list(zip(found, folders, strict=True))[then + 1 :]
            for place in places_shown(part)
        ),
        quiet=any(map(answers_by_code, found[then + 1 :][-1:])),
        looked=any(map(part_shows, found[then + 1 :])),
        unnamed=unnamed,
    )


def changes_files(command: str, root: Path | None = None) -> bool:
    """Whether *command* writes or removes files of the work: ``cp``, ``git rm``."""
    return shell_edits(command, root).changes


class _Work:
    """The files that are the work: those of the workspace, scratch folders aside."""

    def __init__(self, root: Path | None, found: Sequence[Part]) -> None:
        self._scope = WriteScope.of(root, None) if root is not None else None
        if self._scope is not None:
            words = (word for part in found for word in (*part.led, *part.words))
            self._scope.temp_names |= {m.group(1) for m in map(_TEMP_NAME.match, words) if m}

    def has(self, file: str) -> bool:
        if file.lower().endswith(".log"):
            return False
        if self._scope is None:
            return True
        for top in self._scope.roots:
            path = os.path.normpath(os.path.join(top, file))
            if path.startswith(os.path.join(top, *SCRATCH_PARTS) + os.sep):
                return False
        # `cp x.js .` names the workspace itself.
        return any(self._scope.inside(f, self._scope.roots[0]) for f in (file, f"{file}/*"))


def _from(folder: str, file: str) -> str:
    return file if file.startswith(("$", "~")) else os.path.join(folder, file)


def _pipe_to(found: Sequence[Part], k: int) -> list[int]:
    """The places of the commands that pipe into command *k*, and its own."""
    places = [k]
    for at in range(k - 1, -1, -1):
        if found[places[-1]].joint != "|":
            break
        if found[at].depth == found[k].depth:
            places.append(at)
    return places


def _written(part: Part) -> list[str]:
    """What *part* writes, as its words name it."""
    program, *args = bare(part.words) or [""]
    files = list(part.targets)
    if program == "find":
        for k, word in enumerate(args):
            if word in ("-exec", "-execdir"):
                files += _written(replace(part, words=tuple(args[k + 1 :]), targets=()))
        return files
    if program == "tee":
        return files + _operands(args)
    if program in ("cp", "ln", "mv"):
        return files + _destination(args)
    if program in ("perl", "sed"):
        edited = sed_files(args) if program == "sed" else perl_files(args)
        return files if edited is None else files + (edited or [_HERE])
    if program == "gawk" and gawk_in_place(args):
        return files + [f for f in _operands(args) if f != "inplace"][1:]
    if program == "dd":
        return files + [arg.removeprefix("of=") for arg in args if arg.startswith("of=")]
    if program == "git":
        return files + _by_git(args)
    if program == "patch":
        return files if "--dry-run" in args else [*files, _value(args, "-d", "--directory")]
    if program in ("gunzip", "tar", "unzip"):
        return files + _unpacked(program, args)
    return files


def _removed(part: Part) -> list[str]:
    """What *part* takes away."""
    program, *args = bare(part.words) or [""]
    if program == "git":
        folder, command, _ = _git_command(args)
        return [folder] if command in ("clean", "rm") else []
    if program == "mv":
        return _operands(args)[:-1]
    return _operands(args) if program == "rm" else []


def _operands(args: Sequence[str]) -> list[str]:
    return [arg for arg in args if not arg.startswith("-")]


def _value(args: Sequence[str], short: str, long: str) -> str:
    """The value of an option that names a folder; the current one without it."""
    for k, arg in enumerate(args):
        if arg in (short, long) and k + 1 < len(args):
            return args[k + 1]
        if arg.startswith(f"{long}="):
            return arg.partition("=")[2]
    return _HERE


def _destination(args: Sequence[str]) -> list[str]:
    named = _value(args, "-t", "--target-directory")
    files = _operands(args)
    if named != _HERE or len(files) == 1:  # `ln -s ../x.js` links it here
        return [named]
    return files[-1:]


def _unpacked(program: str, args: Sequence[str]) -> list[str]:
    short = "".join(arg[1:] for arg in args if re.match(r"^-[a-zA-Z]+$", arg))
    if program == "gunzip":
        return [] if set(short) & set("clt") else _operands(args)
    if program == "unzip":
        return [] if set(short) & set("lptvZ") else [_value(args, "-d", "-d")]
    short += args[0] if args and not args[0].startswith("-") else ""
    if "x" in short or "--extract" in args:
        return [_value(args, "-C", "--directory")]
    if not set(short) & set("cru") and "--create" not in args:
        return []
    # The archive itself: `tar -czf site.tgz dist`.
    ends = [k for k, arg in enumerate(args[:-1]) if re.match(r"^-?[a-zA-Z]*f$", arg)]
    return [args[k + 1] for k in ends[:1] if args[k + 1] != "-"]


def _git_command(args: Sequence[str]) -> tuple[str, str, Sequence[str]]:
    """The folder git works in, its command, and what follows it."""
    folder, at = _HERE, 0
    while at < len(args) and args[at].startswith("-"):
        if args[at] == "-C":
            folder = "".join(args[at + 1 : at + 2])
        at += 2 if args[at] in _GIT_VALUED else 1
    return folder, "".join(args[at : at + 1]), args[at + 1 :]


def _by_git(args: Sequence[str]) -> list[str]:
    folder, command, rest = _git_command(args)
    flags, names = {arg for arg in rest if arg.startswith("-")}, _operands(rest)
    if command in ("checkout", "switch"):
        # `git checkout -b fix` begins a branch from what is there.
        writes = not flags & _NEW_BRANCH or len(names) > 1
    elif command == "restore":
        writes = not flags & {"--staged", "-S"} or bool(flags & {"--worktree", "-W"})
    elif command == "reset":
        writes = bool(flags & {"--hard", "--keep", "--merge"})
    elif command == "stash":
        writes = not set(names[:1]) & _STASH_KEEPS
    elif command == "apply":
        writes = not flags & _APPLY_KEEPS
    else:
        writes = command in _GIT_WRITES
    return [folder] if writes else []
