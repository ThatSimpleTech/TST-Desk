"""What a shell command would delete or overwrite, read from its words (APPROVE-02).

Every shell command already asks (the B floor, TD-4805). This tells the
card which ones are dangerous: a command that deletes, moves over,
truncates or rewrites the permissions of something outside the workspace,
or one that runs with raised privileges. Those rate Class C, so the card
shows them as dangerous and never offers Always allow. So do the other
commands that spec §12.2 names (TD-5579): a write outside the workspace, a
force-push, ``git clean``, installing a system package, and showing or
copying a stored key.

It reads the common forms only: ``rm``, ``rmdir``, ``unlink``, ``shred``,
``mv``, ``cp`` (its destination), ``dd of=``, ``truncate``,
``chmod``/``chown``/``chgrp``, ``find … -delete``, ``find … -exec rm`` and
``find … | xargs rm``, disk tools that need no target to be dangerous, and
for what is written the forms :mod:`tstd.shell_edits` knows (``sed -i``, a
redirect). :mod:`tstd.shell_parts` cuts the line, so the commands on a
second line, after ``then``, in ``$( … )`` and in ``bash -c '…'`` are read
too, each from the folder that the ``cd`` before it leads to, and so are those
that another program is given to run (``env -S``, ``find … -exec``) or that
stand in a here-document. The name of a ``for`` loop is each of its words. ``~`` and
``$HOME`` are the home folder; any other ``$VAR`` is left to the B floor. A
line that cannot be cut is read by its words alone, one that has no words
yields nothing here, and both keep the B floor.
"""

from __future__ import annotations

import os
import re
import shlex
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from itertools import pairwise
from pathlib import Path, PurePath

from ..policy_shell import host_dialects
from ..policy_shell_call import SHELLS
from ..policy_shell_words import (
    brace_words,
    given_commands,
    past_git_options,
    program_name,
    run_strings,
)
from ..shell_parts import Part, leaves_a_list_out, parts

_SEPARATORS = frozenset({"|", "&", ";", "||", "&&", "|&", ";;", "(", ")"})
_REDIRECTS = frozenset({">", ">>", "&>", "&>>", ">&", ">|", "<", "<<", "<<<"})

#: Run what follows with raised privileges.
PRIVILEGED = frozenset({"sudo", "doas", "pkexec", "su", "run0"})
#: Run what follows as it is (their own options are skipped).
_WRAPPERS = frozenset({"env", "command", "nice", "nohup", "time", "timeout", "exec", "builtin"})
#: Dangerous with any arguments: they act on disks and filesystems.
_ALWAYS = frozenset({"mkfs", "wipefs", "fdisk", "sfdisk", "parted", "mkswap", "blkdiscard"})
#: Every operand is deleted, moved or emptied.
_EVERY_OPERAND = frozenset({"rm", "rmdir", "unlink", "shred", "srm", "mv", "truncate"})
#: The first operand is a mode or owner; the rest are changed.
_AFTER_FIRST = frozenset({"chmod", "chown", "chgrp"})
#: The last operand is overwritten.
_LAST_OPERAND = frozenset({"cp", "install", "rsync"})
#: They show or copy what is in the files they are given.
_SHOW_FILES = frozenset(
    {"awk", "base32", "base64", "bat", "cat", "cp", "curl", "cut", "dd", "egrep", "fgrep"}
    | {"gawk", "grep", "gzip", "head", "hexdump", "install", "jq", "less", "more", "nl", "od"}
    | {"openssl", "paste", "rg", "rsync", "scp", "sed", "sort", "strings", "tac", "tail"}
    | {"tar", "wget", "xxd", "yq", "zip"}
)
_ADDS = frozenset({"install", "reinstall", "upgrade"})
#: What installs a package for the whole computer, by its command that does.
_PACKAGES: dict[str, frozenset[str]] = {
    **{name: _ADDS | {"dist-upgrade", "full-upgrade"} for name in ("apt", "apt-get", "aptitude")},
    **{name: _ADDS | {"localinstall", "update"} for name in ("dnf", "microdnf", "yum")},
    "apk": frozenset({"add", "upgrade"}),
    "brew": _ADDS,
    "choco": _ADDS,
    "flatpak": _ADDS | {"update"},
    "port": _ADDS,
    "scoop": _ADDS | {"update"},
    "snap": _ADDS | {"refresh"},
    "winget": _ADDS,
    "zypper": _ADDS | {"dup", "in", "up", "update"},
}
#: Those whose options say it: ``pacman -Syu``, not ``pacman -Ss``.
_PACKAGE_FLAGS = {
    "dpkg": re.compile(r"-i|--install"),
    "pacman": re.compile(r"-(S[yuw]*|U)|--sync|--upgrade"),
    "rpm": re.compile(r"-[iU][vh]*|--install|--upgrade"),
}
_ONLY_TRIES = frozenset({"--dry-run", "--just-print", "--simulate"})
#: ``bash -c "bash -c '…'"`` is read this many levels deep.
_MAX_SCRIPTS = 4
#: The home folder, as the start of a path.
_HOME = re.compile(r"(?:~|\$HOME|\$\{HOME\})(?=/|\Z)")


@dataclass
class Danger:
    """What one command line would delete or overwrite, and how it runs."""

    targets: list[str] = field(default_factory=list)
    #: Where ``find … -delete`` starts: what is under it goes, not it.
    search_roots: list[str] = field(default_factory=list)
    privileged: bool = False
    disk_tool: bool = False
    #: Every file it writes, in whatever way, and those it takes away (TD-5579).
    written: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    #: The files whose text it shows, copies or sends.
    shown: list[str] = field(default_factory=list)
    #: ``git push --force``, and ``git clean``, which deletes what git doesn't know.
    force_push: bool = False
    #: ``git push`` of any kind: it sends the project to another computer.
    pushes: bool = False
    cleans: bool = False
    #: It installs a package for the whole computer.
    installs: bool = False
    #: The line could be cut into its commands, every word of it.
    cut: bool = False
    #: The targets that the line's words show without cutting it.
    plain: list[str] = field(default_factory=list)


def _segments(command: str) -> list[list[str]]:
    lexer = shlex.shlex(command, posix=True, punctuation_chars="|&;()<>")
    lexer.whitespace_split = True
    segments: list[list[str]] = [[]]
    for token in lexer:
        if token in _SEPARATORS:
            segments.append([])
        else:
            segments[-1].append(token)
    return [s for s in segments if s]


def _without_redirects(words: list[str]) -> list[str]:
    out: list[str] = []
    skip = False
    for word in words:
        if skip:
            skip = False
            continue
        if word in _REDIRECTS:
            skip = True
            continue
        out.append(word)
    return out


def _strip_prefix(words: list[str], danger: Danger) -> list[str]:
    """Drop ``FOO=bar`` assignments and wrappers; note a privilege raise."""
    i = 0
    while i < len(words):
        word = words[i]
        name = PurePath(word).name
        if "=" in word and not word.startswith("-") and name == word and word.index("=") > 0:
            i += 1
        elif name in PRIVILEGED:
            danger.privileged = True
            i += 1
            while i < len(words) and words[i].startswith("-"):
                i += 1
        elif name in _WRAPPERS:
            i += 1
            while i < len(words) and (words[i].startswith("-") or "=" in words[i]):
                i += 1
            if name == "timeout" and i < len(words):
                i += 1  # its duration
        else:
            break
    return words[i:]


def _operands(args: list[str]) -> list[str]:
    out: list[str] = []
    ended = False
    for arg in args:
        if not ended and arg == "--":
            ended = True
        elif ended or not arg.startswith("-") or arg == "-":
            out.append(arg)
    return out


def _find_targets(args: list[str]) -> list[str]:
    deletes = "-delete" in args or any(
        a in ("-exec", "-execdir", "-ok", "-okdir")
        and i + 1 < len(args)
        and PurePath(args[i + 1]).name in _EVERY_OPERAND
        for i, a in enumerate(args)
    )
    return _starts(args) if deletes else []


def _starts(args: Sequence[str]) -> list[str]:
    """The folders ``find`` looks through."""
    starts: list[str] = []
    for arg in args:
        if arg.startswith(("-", "!", "(")):
            break
        starts.append(arg)
    return starts or ["."]


def _segment_targets(words: list[str], danger: Danger) -> None:
    words = _strip_prefix(words, danger)
    if not words:
        return
    name = program_name(words[0])
    args = words[1:]
    if name in _ALWAYS or name.startswith("mkfs."):
        danger.disk_tool = True
    elif name in _EVERY_OPERAND:
        danger.targets += _operands(args)
    elif name in _AFTER_FIRST:
        danger.targets += _operands(args)[1:]
    elif name in _LAST_OPERAND:
        operands = _operands(args)
        if len(operands) >= 2:
            danger.targets.append(operands[-1])
    elif name == "dd":
        danger.targets += [a[3:] for a in args if a.startswith("of=")]
    elif name == "find":
        danger.search_roots += _find_targets(args)
        danger.privileged |= any(
            before in ("-exec", "-execdir") and PurePath(word).name in PRIVILEGED
            for before, word in pairwise(args)
        )


def _read_words(command: str, danger: Danger) -> None:
    """A line as its words alone: one that can't be cut into commands."""
    try:
        segments = _segments(command)
    except ValueError:
        return
    for words in segments:
        _segment_targets(_without_redirects(words), danger)


def _read_parts(command: str, root: Path | None, folder: str, danger: Danger, level: int) -> bool:
    """Each command of the line where it runs, from *folder* on; False if it can't be cut, or
    not all of it: what an array holds may be a command (TD-5580 cuts the rest)."""
    from ..check_commands import folders_of  # local import: no cycle
    from ..shell_edits import group_begins

    found = parts(command)
    if found is None:
        return False
    folders = [_at(folder, here) for here in folders_of(found, root)]
    found = _with_loops(found)
    for k, (part, here) in enumerate(zip(found, folders, strict=True)):
        _read_part(part, here, root, danger)
        if part.group_targets:
            begun = folders[group_begins(found, k)]
            danger.written += [_at(begun, file) for file in part.group_targets]
        if k and part.joint == "|" and "xargs" in part.led:
            # `find ~ -name '*.log' | xargs rm`
            before, removes = found[k - 1].words, part.words[:1]
            if before[:1] == ("find",) and removes and program_name(removes[0]) in _EVERY_OPERAND:
                danger.search_roots += [_at(folders[k - 1], at) for at in _starts(before[1:])]
        for script in (*_scripts(part), *part.in_text):
            if level == _MAX_SCRIPTS or not _read_parts(script, root, here, danger, level + 1):
                _read_words(script, danger)
    return not leaves_a_list_out(command)


def _scripts(part: Part) -> list[str]:
    """What *part* runs as commands: ``bash -c '…'``, ``bash <<EOF``."""
    words = list(part.words)
    scripts = [script for script, _ in run_strings(words, True)]
    if words and program_name(words[0]) in SHELLS and not scripts:
        scripts += [*part.fed, *([part.stdin] if not part.fed and part.stdin else [])]
    if words and program_name(words[0]) == "find":
        # What it finds is named by the folder it stands in: `find ~/.ssh -exec cat {} +`.
        names = [word for before, word in pairwise(words) if before in ("-name", "-iname")]
        name = names[0] if len(names) == 1 and "/" not in names[0] else "{}"
        return given_commands(words, found=[os.path.join(at, name) for at in _starts(words[1:])])
    return scripts + given_commands(words)


#: The name of a loop where it is used: ``$f``, ``${f}``.
_USED = re.compile(r"\$(?:\{(\w+)\}|(\w+))")
#: No more words than this are made of one.
_MAX_LOOP_WORDS = 64


def _with_loops(found: Sequence[Part]) -> list[Part]:
    """*found* with each word of ``for f in WORDS`` where ``$f`` stands (TD-5605)."""
    loops: dict[str, list[str]] = {}

    def each(words: Sequence[str]) -> tuple[str, ...]:
        return tuple(out for word in words for out in put_in(word))

    def put_in(word: str) -> list[str]:
        for used in _USED.finditer(word):
            for value in loops.get(used.group(1) or used.group(2), ()):
                made.append(f"{word[: used.start()]}{value}{word[used.end() :]}")
            if made:
                out, made[:] = made[:_MAX_LOOP_WORDS], []
                return out
        return [word]

    made: list[str] = []
    read: list[Part] = []
    for part in found:
        words = part.words
        if words[:1] == ("for",) and words[2:3] == ("in",):
            loops[words[1]] = list(each(words[3:]))
        elif loops:
            part = replace(part, words=each(words), targets=each(part.targets))
        read.append(part)
    return read


def _read_part(part: Part, here: str, root: Path | None, danger: Danger) -> None:
    """One command of a line, which runs in the folder *here*."""
    from ..shell_edits import named_files  # local import: no cycle

    own, words = Danger(), list(part.words)
    program, args = program_name(words[0]) if words else "", words[1:]
    asks = words[:1] == ["command"]  # `command -v sudo` runs nothing
    if not asks:
        led = (word for word in part.led if "=" not in word)
        own.privileged = any(program_name(word) in PRIVILEGED for word in led)
        _segment_targets(words, own)
    if program in ("docker", "podman"):  # what `docker exec` writes is in there
        own.written, own.removed = list(part.targets), []
    else:
        there = os.path.join(root or "", os.path.expanduser(here))
        own.written, own.removed = named_files(part, there)
    if program in ("install", "rsync", "truncate"):
        own.written += own.targets
    elif program in _EVERY_OPERAND:
        own.removed += own.targets
    elif program == "git":
        _read_git(args, own)
    own.shown = [*part.sources, *(_shown(args) if program in _SHOW_FILES else ())]
    for ours, its in (
        (danger.targets, own.targets),
        (danger.search_roots, own.search_roots),
        (danger.written, own.written),
        (danger.removed, own.removed),
        (danger.shown, own.shown),
    ):
        ours += [_at(here, file) for file in its]
    danger.privileged |= own.privileged
    danger.disk_tool |= own.disk_tool
    danger.force_push |= own.force_push
    danger.pushes |= own.pushes
    danger.cleans |= own.cleans
    danger.installs |= _installs(program, args)


def _at(folder: str, file: str) -> str:
    """*file* as it is named from the workspace, when the command runs in *folder*."""
    return file if file[:1] in ("~", "$") else os.path.join(folder, file)


def _letters(args: Sequence[str]) -> str:
    """The one-letter options among *args*."""
    return "".join(arg[1:] for arg in args if re.fullmatch(r"-[A-Za-z]+", arg))


def _read_git(args: list[str], own: Danger) -> None:
    command, *rest = past_git_options(args) or [""]
    if command in ("mv", "rm") and "--cached" not in rest:
        own.removed += _operands(rest)
    if _ONLY_TRIES.intersection(rest) or "n" in _letters(rest):
        return
    forced = "f" in _letters(rest) or "--force" in rest
    if command == "push":
        own.pushes = True
        # `+main` and `--mirror` force the branches they name.
        own.force_push = forced or any(
            arg == "--mirror" or arg.startswith(("+", "--force-with-lease")) for arg in rest
        )
    elif command == "clean":
        own.cleans = forced or any(arg.lower() == "clean.requireforce=false" for arg in args)


def _shown(args: Sequence[str]) -> list[str]:
    """The files among *args*, also as ``if=FILE`` and ``@FILE``; ``-i KEY`` only signs in."""
    return [
        re.split(r"[=@]", arg)[-1]
        for before, arg in zip(("", *args), args, strict=False)
        if before != "-i"
    ]


def _installs(program: str, args: Sequence[str]) -> bool:
    if _ONLY_TRIES.intersection(args) or (program.startswith("apt") and "-s" in args):
        return False
    if flags := _PACKAGE_FLAGS.get(program):
        return any(flags.fullmatch(arg) for arg in args)
    command = next((arg for arg in _operands(list(args)) if "=" not in arg), "")
    return command in _PACKAGES.get(program, ())


def read_danger(command: str, root: Path | None = None) -> Danger:
    """What ``command``, run in *root*, would delete or overwrite, best effort."""
    danger = Danger()
    danger.cut = _read_parts(command, root, "", danger, 0)
    words = Danger()
    _read_words(command, words)
    plain = [*words.targets, *words.search_roots]
    danger.plain = [one for word in plain for one in (brace_words(word) or [word])]
    if not danger.cut or "cmd" in host_dialects():
        _read_words(command, danger)
    return danger


def at_home(target: str) -> str:
    """*target* with the home folder written out where it begins with ``~`` or ``$HOME``."""
    home = _HOME.match(target)
    if home is None:
        return target
    return f"{os.path.expanduser('~')}{target[home.end() :]}"


def unplaceable(target: str) -> bool:
    """A target in another user's home folder (``~name``), or in one nobody knows.

    Shell variables (``$VAR``) and substitutions are left to the normal Class B
    shell approval gate rather than auto-escalated to Class C lockout.
    """
    return target.startswith("~")
