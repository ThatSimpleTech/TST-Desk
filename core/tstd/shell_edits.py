"""The files of the work that a shell command changes, as its words say (TD-5521).

``sed -i`` after the tests passed changes the work as ``fs_write`` does: nothing
has checked it since. What a command writes is read from its redirects, from the
programs that are known to write a file, and from inline Python or JavaScript
that opens one. A command that writes outside the workspace or to the chat's
scratch folder, or prints into a ``.log``, changes nothing a check looked at. One
that only removes files wrote nothing that wants a check, but what passed before
it may not pass now: a file that git keeps was work, and its going is an edit.
Whether the files are others afterwards, and which ones a
script wrote without saying so, is for :mod:`tstd.file_changes` to tell.
"""

from __future__ import annotations

import glob
import os
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from .check_commands import CheckName, folders_of, read_line
from .command_runners import bare
from .look_only import answers_by_code, part_looks, part_shows, places_shown
from .plain_checks import kinds_of
from .shell_parts import Part, parts
from .shell_scripts import with_scripts
from .tools.shell_write_forms import (
    INTERPRETER,
    code_writes,
    gawk_in_place,
    interpreter_source,
    perl_files,
    sed_files,
)
from .tools.shell_writes import WriteScope

#: Files of the folder a command runs in, and the command does not say which.
_HERE = "./"
#: What only the shell can spell out: ``$F``, ``{a,b}.js``.
UNREAD = re.compile(r"[$`]|\{[^}]*,")
_TEMP_NAME = re.compile(r"^([A-Za-z_]\w*)=.*\bmktemp\b", re.S)
#: git's own options that take a value; ``-C`` is the folder it works in.
_GIT_VALUED = frozenset({"-C", "-c", "--git-dir", "--work-tree"})
_GIT_WRITES = frozenset({"am", "cherry-pick", "merge", "mv", "pull", "rebase", "revert"})
_NEW_BRANCH = frozenset({"-b", "-B", "-c", "-C", "--create", "--force-create", "--orphan"})
_STASH_KEEPS = frozenset({"clear", "create", "drop", "list", "show", "store"})
_APPLY_KEEPS = frozenset({"--cached", "--check", "--numstat", "--stat", "--summary"})

#: What a check prints is no such file, so `npm test > src/app.js` is an edit (TD-5579).
_CODE = frozenset(
    {".c", ".cc", ".cjs", ".cpp", ".cs", ".css", ".go", ".h", ".hpp", ".java", ".js", ".jsx"}
    | {".kt", ".mjs", ".php", ".py", ".rb", ".rs", ".scss", ".sh", ".sql", ".svelte", ".swift"}
    | {".ts", ".tsx", ".vue"}
)

#: Programs that take no file away, or say which: all others may (TD-5605).
_TAKES_NONE = frozenset(
    {"break", "cat", "chmod", "cmp", "continue", "cp", "curl", "exit", "export", "for", "git"}
    | {"gunzip", "kill", "ln", "mkdir", "mktemp", "patch", "pkill", "set", "tar", "tee", "touch"}
    | {"unzip", "wait", "wget"}
)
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
    #: The checks of the line after which no later command of it changes anything.
    untouched: frozenset[CheckName] = frozenset()
    #: What it reads, lists or searches with no such change after that, and whether its
    #: exit code says what was found: `grep -q x a.md`, not with ` || true` behind it.
    looks: tuple[str, ...] = ()
    quiet: bool = False
    #: It looks at something after its last such change, file or not: `git log`.
    looked: bool = False
    #: git changed files that its words do not name: `git pull`.
    unnamed: bool = False
    #: It runs scripts and nothing that plainly checks, and one of them writes files itself.
    by_script: bool = False


@dataclass(frozen=True)
class FileWrite:
    """A file that one command of a line writes or takes away."""

    #: The command's place in the line.
    at: int
    #: From the workspace. ``src/`` is files of that folder, nobody says which.
    file: str
    gone: bool = False
    #: A later command of the line takes it away again.
    undone: bool = False
    #: git writes it, whose words do not say which files.
    by_git: bool = False


@dataclass(frozen=True)
class Look:
    """What one command of a line reads, lists or searches."""

    at: int
    places: tuple[str, ...] = ()
    #: Its exit code says what it found.
    quiet: bool = False


@dataclass(frozen=True)
class LineWrites:
    """What the words of a command line say that it writes, and the checks it runs."""

    writes: tuple[FileWrite, ...] = ()
    checks: Mapping[int, CheckName] = field(default_factory=dict)
    #: The place of its last command that may write without saying so: a script, and no
    #: test or build.
    script: int = -1
    #: The place of its last command that may take files away without saying which: a
    #: script, ``find -delete``, ``rm $f``. -1 for none.
    takes: int = -1
    #: One of its checks plainly is one: a test, a build.
    plainly: bool = False
    looks: tuple[Look, ...] = ()
    #: How many commands it has.
    length: int = 0

    def edits(
        self,
        happened: Callable[[FileWrite], bool] = lambda _: True,
        unsaid: Iterable[str] = (),
        taken: Iterable[str] = (),
    ) -> ShellEdits:
        """The writes that *happened*, and the files it wrote *unsaid* or that were *taken*
        away without a word."""
        done = [write for write in self.writes if happened(write)]
        done += [FileWrite(self.script, file) for file in unsaid]
        done += [FileWrite(self.takes, file) for file in taken]
        last, places = max(self.checks, default=-1), [write.at for write in done]
        wrote = [write for write in done if not (write.gone or write.undone)]
        then = max(places, default=-1)
        looks = [look for look in self.looks if look.at > then]
        return ShellEdits(
            tuple(write.file for write in wrote if write.at < last),
            tuple(write.file for write in wrote if write.at >= last),
            only=not self.checks and not all(w.gone or w.undone for w in self.writes),
            removed=tuple(write.file for write in done if write.gone),
            changes=bool(done),
            changes_first=any(at < last for at in places),
            untouched=frozenset(name for k, name in self.checks.items() if k >= then),
            looks=tuple(place for look in looks for place in look.places),
            quiet=any(look.quiet and look.at == self.length - 1 for look in looks),
            looked=bool(looks),
            unnamed=any(write.by_git for write in done),
            by_script=bool(self.checks) and not self.plainly and self.script in places,
        )


def shell_edits(command: str, root: Path | None) -> ShellEdits:
    """The files of the work in *root* that *command* writes, by its words alone."""
    return line_writes(command, root).edits()


def changes_files(command: str, root: Path | None = None) -> bool:
    """Whether *command* writes or removes files of the work: ``cp``, ``git rm``."""
    return shell_edits(command, root).changes


def line_writes(command: str, root: Path | None) -> LineWrites:
    """The files that *command*, started in *root*, says it writes or takes away."""
    cut = parts(command) or []
    found = with_scripts(cut) or cut
    line = read_line(command, root)
    checks = line.checks if line is not None else {}
    plain = line.plain if line is not None else frozenset()
    work = _Work(root, found)
    writes: list[FileWrite] = []
    looks: list[Look] = []

    def note(at: int, folder: str, words: Iterable[str], *, gone: bool = False) -> None:
        by_git = (bare(found[at].words) or [""])[0] == "git"
        for word in words:
            for file in _spelled_out(word, os.path.join(root or "", folder)):
                name = _from(folder, file)
                if work.has(name, printed=not gone):
                    writes.append(FileWrite(at, name, gone=gone, by_git=by_git))

    folders = folders_of(found, root)
    for k, (part, folder) in enumerate(zip(found, folders, strict=True)):
        if part_shows(part):
            places = tuple(_from(folder, place) for place in places_shown(part))
            looks.append(Look(k, places, answers_by_code(part)))
        note(k, folder, _by_code(part))
        here = os.path.join(root or "", folder)
        group = folders[group_begins(found, k)] if part.group_targets else folder
        if checked := [found[place] for place in _pipe_to(found, k) if place in checks]:
            # `npm test | tee out.txt` keeps what the check printed.
            if not any("build" in kinds_of(bare(check.words)) for check in checked):
                note(k, folder, _over_code(_written(part, here)))
                note(k, group, _over_code(part.group_targets))
            continue
        at = len(writes)
        note(k, folder, _removed(part), gone=True)
        if _surely_removes(part):
            # `echo $! > server.pid; …; rm server.pid` leaves nothing behind.
            taken = {write.file for write in writes[at:]}
            writes[:at] = [
                replace(w, undone=w.undone or (not w.gone and w.file in taken)) for w in writes[:at]
            ]
        note(k, folder, _written(part, here))
        note(k, group, part.group_targets)
    scripts = [k for k, name in checks.items() if name not in plain]
    script = max(scripts, default=-1 if checks else len(found))
    named = {k for k, name in checks.items() if name in plain}
    takes = max((k for k, p in enumerate(found) if k not in named and _may_take(p)), default=-1)
    return LineWrites(tuple(writes), checks, script, takes, bool(plain), tuple(looks), len(found))


def named_files(part: Part, here: str) -> tuple[list[str], list[str]]:
    """The files that *part*, run in the folder *here*, writes and those that it takes
    away, wherever they are: for the check of dangerous commands (TD-5579)."""

    def spelled(words: Iterable[str]) -> list[str]:
        return [file for word in words for file in _spelled_out(word, here)]

    return spelled([*_by_code(part), *_written(part, here)]), spelled(_removed(part))


def _may_take(part: Part) -> bool:
    """Whether *part* may take files away that its words do not name."""
    program, *args = bare(part.words) or [""]
    if program in ("mv", "rm") or (program == "git" and _git_command(args)[1] == "rm"):
        named = _removed(part)
        return not named or any(map(UNREAD.search, named))  # `xargs rm`, `rm $f`
    return bool(program) and program not in _TAKES_NONE and not part_looks(part)


def _surely_removes(part: Part) -> bool:
    """Whether *part* takes away what it names, if what stands before it went well."""
    program = (bare(part.words) or [""])[0]
    return program in ("mv", "rm") and part.joint != "||" and not _BRANCH.intersection(part.led)


def _from(folder: str, place: str) -> str:
    return place if place.startswith(("$", "~")) else os.path.join(folder, place)


class _Work:
    """The files that are the work: those of the workspace, scratch folders aside."""

    def __init__(self, root: Path | None, found: Sequence[Part]) -> None:
        self._scope = WriteScope.of(root, None) if root is not None else None
        if self._scope is not None:
            words = (word for part in found for word in (*part.led, *part.words))
            self._scope.temp_names |= {m.group(1) for m in map(_TEMP_NAME.match, words) if m}

    def has(self, file: str, *, printed: bool = True) -> bool:
        """*printed*: something was written to it, and into a ``.log`` that is no work."""
        if printed and file.lower().endswith(".log"):
            return False
        if self._scope is None:
            return True
        # `git checkout .` names the workspace itself.
        return any(self._scope.inside(f, self._scope.roots[0]) for f in (file, f"{file}/*"))


def _spelled_out(word: str, here: str) -> list[str]:
    """The files that *word* stands for in the folder *here*: ``src/*.js``."""
    if UNREAD.search(word) or not glob.has_magic(word):
        return [word]
    name = os.path.expanduser(word)
    if os.path.lexists(os.path.join(here, name)):
        return [word]
    return sorted(glob.glob(name, root_dir=here)) or [word]


def _pipe_to(found: Sequence[Part], k: int) -> list[int]:
    """The places of the commands that pipe into command *k*, and its own."""
    places = [k]
    for at in range(k - 1, -1, -1):
        if found[places[-1]].joint != "|":
            break
        if found[at].depth == found[k].depth:
            places.append(at)
    return places


def group_begins(found: Sequence[Part], k: int) -> int:
    """The place where the outermost group that ends with command *k* begins."""
    at, open_ = k, len(found[k].closes)
    while at and (open_ := open_ - len(found[at].opens)) > 0:
        at -= 1
        open_ += len(found[at].closes)
    return at


def _over_code(files: Iterable[str]) -> list[str]:
    """Those of *files* that are code: `npm test > src/app.js` writes over it."""
    return [file for file in files if os.path.splitext(file)[1].lower() in _CODE]


def _by_code(part: Part) -> list[str]:
    """The files that the code on the line opens for writing, as far as it spells them out."""
    program, *args = bare(part.words) or [""]
    if not INTERPRETER.match(program):
        return []
    source, code = interpreter_source(program, args)
    files: list[str] = []

    def note(path: str) -> bool:
        files.append(path)
        return False

    for text in [code] if source == "arg" and code else part.fed if source == "stdin" else ():
        code_writes(text, note)
    return files


def _written(part: Part, here: str) -> list[str]:
    """What *part*, run in the folder *here*, writes, as its words name it."""
    program, *args = bare(part.words) or [""]
    files = list(part.targets)
    if program == "find":
        for k, word in enumerate(args):
            if word in ("-exec", "-execdir"):
                files += _written(replace(part, words=tuple(args[k + 1 :]), targets=()), here)
        return files
    if program == "tee":
        return files + _operands(args)
    if program in ("cp", "ln", "mv"):
        return files + _put(program, args, here)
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
        return files if "--dry-run" in args else [*files, _in(_value(args, "-d", "--directory"))]
    if program in ("gunzip", "tar", "unzip"):
        return files + _unpacked(program, args)
    return files


def _removed(part: Part) -> list[str]:
    """What *part* takes away."""
    program, *args = bare(part.words) or [""]
    if program == "git":
        folder, command, rest = _git_command(args)
        if command == "rm":
            return [os.path.normpath(os.path.join(folder, file)) for file in _operands(rest)]
        return [_in(folder)] if command == "clean" else []
    if program == "mv":
        return _moved(args)[0]
    return _operands(args) if program == "rm" else []


def _operands(args: Sequence[str]) -> list[str]:
    return [arg for arg in args if not arg.startswith("-")]


def _in(folder: str) -> str:
    """Files of *folder*, whichever they are."""
    return os.path.join(folder, "")


def _value(args: Sequence[str], short: str, long: str) -> str:
    """The value of an option that names a folder; the current one without it."""
    for k, arg in enumerate(args):
        if arg in (short, long) and k + 1 < len(args):
            return args[k + 1]
        if arg.startswith(f"{long}="):
            return arg.partition("=")[2]
    return _HERE


def _moved(args: Sequence[str]) -> tuple[list[str], str]:
    """What ``cp``, ``mv`` and ``ln`` take, and where they put it."""
    folder, files = _value(args, "-t", "--target-directory"), _operands(args)
    if folder != _HERE:
        return [file for file in files if file != folder], _in(folder)
    if len(files) == 1:  # `ln -s ../x.js` links it here
        return files, _HERE
    return files[:-1], "".join(files[-1:])


def _put(program: str, args: Sequence[str], here: str) -> list[str]:
    """The files that ``cp``, ``mv`` and ``ln`` make."""
    named, to = _moved(args)
    if not to:
        return []
    into = to.endswith("/") or os.path.isdir(os.path.join(here, os.path.expanduser(to)))
    made: list[str] = []
    for source in (file for word in named for file in _spelled_out(word, here)):
        name = os.path.basename(source.rstrip("/"))
        if into and (name in ("", ".", "..") or UNREAD.search(name)):
            made.append(_in(to))
            continue
        file = os.path.join(to, name) if into else to
        # Nobody looks through the files of a folder.
        whole = program != "ln" and os.path.isdir(os.path.join(here, os.path.expanduser(source)))
        made.append(_in(file) if whole else file)
    return made


def _unpacked(program: str, args: Sequence[str]) -> list[str]:
    short = "".join(arg[1:] for arg in args if re.match(r"^-[a-zA-Z]+$", arg))
    if program == "gunzip":
        return [] if set(short) & set("clt") else _operands(args)
    if program == "unzip":
        return [] if set(short) & set("lptvZ") else [_in(_value(args, "-d", "-d"))]
    short += args[0] if args and not args[0].startswith("-") else ""
    if "x" in short or "--extract" in args:
        return [_in(_value(args, "-C", "--directory"))]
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
    return [_in(folder)] if writes else []
