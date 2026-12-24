"""Commands that only look, so they are no change to the work (TD-5524).

A person asks "is my disk full?" and the model runs ``df -h``. The loop took
every shell command off the permission list (:mod:`tstd.shell_read_only`) for
a change, so it asked for a goal first, and the answer could end as "Needs
you". This is a second, wider reading for that one question. It allows
nothing: whether a command may run is still up to the permission rules.
"""

from __future__ import annotations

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
#: Programs that look unless one of these options, or these words, is among theirs.
_LOOKS_WITHOUT: dict[str, tuple[str, ...]] = {
    "date": ("-s", "--set"),
    "journalctl": ("--vacuum", "--rotate", "--flush", "--sync", "--relinquish", "--smart"),
    "sort": ("-o", "--output"),
}
#: Programs that look only with one of these as their first argument.
_LOOKS_WITH: dict[str, frozenset[str]] = {
    "brew": frozenset({"list", "info", "outdated"}),
    "command": frozenset({"-v", "-V"}),
    "docker": frozenset({"ps", "images", "info", "inspect", "logs", "version"}),
    "npm": frozenset({"ls", "list", "outdated", "view"}),
    "nvidia-smi": frozenset(
        {"-L", "--list-gpus", "-q", "--query", "--query-gpu", "--query-compute-apps"}
    ),
    "pip": frozenset({"list", "show", "freeze"}),
    "systemctl": frozenset(
        {"cat", "is-active", "is-enabled", "is-failed", "list-timers", "list-units", "show"}
        | {"list-unit-files", "status"}
    ),
}
_VERSION = frozenset({"--version", "-V", "version"})
_SHORT_VERSION = frozenset({"node", "npm", "npx", "php", "pnpm", "yarn"})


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


def _looks(words: Sequence[str]) -> bool:
    program, *rest = words
    if program in _LOOKS:
        return True
    if len(rest) == 1 and (rest[0] in _VERSION or (rest[0] == "-v" and program in _SHORT_VERSION)):
        return True
    without = _LOOKS_WITHOUT.get(program)
    if without is not None:
        return not any(word.startswith(without) for word in rest)
    if program in ("hostname", "nvidia-smi") and not rest:
        return True
    return bool(rest) and rest[0].partition("=")[0] in _LOOKS_WITH.get(program, frozenset())
