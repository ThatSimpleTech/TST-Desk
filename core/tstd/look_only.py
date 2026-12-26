"""Commands that only look, so they are no change to the work (TD-5524).

A person asks "is my disk full?" and the model runs ``df -h``. The loop took
every shell command off the permission list (:mod:`tstd.shell_read_only`) for
a change, so it asked for a goal first, and the answer could end as "Needs
you". This is a second, wider reading for that one question. It allows
nothing: whether a command may run is still up to the permission rules.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Sequence

from .policy_shell_words import program_name
from .shell_parts import Part, every_part
from .shell_read_only import reads_only

#: Programs that print and change nothing, whatever their options.
_LOOKS = frozenset(
    {":", "[", "arch", "basename", "cd", "cksum", "column", "comm", "cut", "df", "diff"}
    | {"dirname", "du", "echo", "expr", "fold", "free", "getconf", "groups", "head", "id"}
    | {"jq", "last", "lsb_release", "lsblk", "lscpu", "lsof", "lspci", "lsusb", "md5sum"}
    | {"nl", "nproc", "pgrep", "printenv", "printf", "ps", "pstree", "readlink", "realpath"}
    | {"seq", "sha1sum", "sha256sum", "shasum", "sleep", "sw_vers", "test", "tr", "true"}
    | {"tty", "type", "uname", "uptime", "vm_stat", "vmstat", "w", "wc", "whereis", "which"}
    | {"who", "whoami"}
)
#: Those that show nothing of the work.
_SHOWS_NOTHING = frozenset(
    {":", "cd", "date", "echo", "expr", "printf", "pwd", "seq", "sleep", "true"}
)
#: Programs that look unless this is among their arguments. Short options can
#: be joined ("-uo") and long ones cut short ("--outp").
_LOOKS_WITHOUT: dict[str, re.Pattern[str]] = {
    "date": re.compile(r"(^| )(-[ujnR]*s|--s)|^(-u |--u\S* )?\d{8}"),
    "hostname": re.compile(r"."),
    "journalctl": re.compile(r"(^| )--(va|ro|fl|syn|rel|sm|cursor-f)"),
    "nvidia-smi": re.compile(r"(^| )-(?!L( |$)|q( |$)|-query|-format|-list)"),
    "sort": re.compile(r"(^| )(-\w*o|--o|--comp)"),
}
#: Programs that look only with one of these as their first argument.
_LOOKS_WITH: dict[str, frozenset[str]] = {
    "brew": frozenset({"list", "info", "outdated"}),
    "command": frozenset({"-v", "-V"}),
    "docker": frozenset({"ps", "images", "info", "inspect", "logs", "version"}),
    "npm": frozenset({"ls", "list", "outdated", "view"}),
    "pip": frozenset({"list", "show", "freeze"}),
    "systemctl": frozenset(
        {"cat", "is-active", "is-enabled", "is-failed", "list-timers", "list-units", "show"}
        | {"list-unit-files", "status"}
    ),
}
#: Programs whose ``-v`` or ``-V`` asks for the version. To ``ctest`` it means "say more".
_SHORT_VERSION = frozenset({"node", "npm", "npx", "php", "pnpm", "python", "python3", "yarn"})


def looks_only(command: str) -> bool:
    """True when every command *command* can run only looks."""
    found = every_part(command)
    if not found:
        return False
    return all(not part.writes and part_looks(part) for part in found)


def part_looks(part: Part) -> bool:
    """Whether one command of a line only looks, wherever its output goes."""
    if not part.words:
        return True
    words = [program_name(part.words[0]), *part.words[1:]]
    return _looks(words) or reads_only(shlex.join(words))


def part_shows(part: Part) -> bool:
    """Whether one command of a line reads, lists or searches: ``ls``, not ``echo``."""
    if not part.words or program_name(part.words[0]) in _SHOWS_NOTHING:
        return False
    return part_looks(part)


def _looks(words: Sequence[str]) -> bool:
    program, *rest = words
    if program in _LOOKS:
        return True
    if rest == ["--version"] or (rest in (["-v"], ["-V"]) and program in _SHORT_VERSION):
        return True
    without = _LOOKS_WITHOUT.get(program)
    if without is not None:
        return not without.search(" ".join(rest))
    return bool(rest) and rest[0].partition("=")[0] in _LOOKS_WITH.get(program, frozenset())
