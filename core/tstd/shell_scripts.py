"""The commands of a script that a line hands to a shell: ``bash -c "…"``, ``eval "…"`` (TD-5521).

``docker compose exec app sh -c "npm test" | tail`` runs the tests as
``npm test | tail`` does, so the script's commands are read in the place of the
command that runs them, as the group they are.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

from .command_runners import bare
from .policy_shell_words import SHELLS, program_name, run_strings
from .shell_parts import Part, parts

_LEADS = frozenset({"if", "then", "elif", "else", "while", "until", "do"})


def with_scripts(found: Sequence[Part]) -> list[Part] | None:
    """*found* with the commands of each script where the shell that runs it stood, or
    None when one of the scripts cannot be cut."""
    opened: list[Part] = []
    for part in found:
        script = _script(bare(part.words))
        cut = parts(script) if script else []
        inner = with_scripts(cut) if cut is not None else None
        if inner is None:
            return None
        opened += _in_place(part, inner) if inner else [part]
    return opened


def _script(words: Sequence[str]) -> str | None:
    if not words or program_name(words[0]) not in SHELLS | {"eval"}:
        return None
    if words[0] == "eval" and any(sign in word for word in words for sign in "$`"):
        return None  # what it runs is not known until it runs
    scripts = run_strings(list(words), True)
    return scripts[0][0] if scripts else None


def _in_place(shell: Part, inner: Sequence[Part]) -> list[Part]:
    """*inner* as a group that stands where *shell* stood."""
    keywords = tuple(word for word in shell.led if word in _LEADS)
    if "!" in shell.led:
        return [shell]  # a code turned round is read of one command, not of a group
    limit = ("timeout",) if shell.timed else ()
    # `docker exec web sh -c "…"`: where its commands run.
    place = shell.words[:1] if program_name(shell.words[0]) not in SHELLS else ()
    group = [
        replace(
            part,
            led=limit + place + part.led,
            depth=shell.depth + part.depth,
            background=part.background or shell.background,
        )
        for part in inner
    ]
    joint, opens = shell.joint, shell.opens
    before: list[Part] = []
    if keywords:  # they stand in front of the group
        before = [Part((), joint, led=keywords, opens=opens, depth=shell.depth)]
        joint, opens = ";", ""
    group[0] = replace(group[0], joint=joint, opens=f"{opens}({group[0].opens}")
    last = group[-1]
    group[-1] = replace(
        last,
        group_targets=last.group_targets + shell.targets + shell.group_targets,
        closes=f"{last.closes}){shell.closes}",
    )
    return before + group
