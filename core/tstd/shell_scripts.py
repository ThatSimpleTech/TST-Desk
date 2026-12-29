"""The commands of a script that a line hands to a shell: ``bash -c "…"``, ``eval "…"``,
``bash <<'EOF'`` (TD-5521, TD-5580).

``docker compose exec app sh -c "npm test" | tail`` runs the tests as
``npm test | tail`` does, so the script's commands are read in the place of the
command that runs them, as the group they are.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import replace

from .command_runners import bare
from .plain_checks import INTERPRETERS
from .policy_shell_words import SHELLS, program_name, run_strings
from .shell_parts import Part, parts

_LEADS = frozenset({"if", "then", "elif", "else", "while", "until", "do"})
#: Names for what a program is fed.
_FED = frozenset({"-", "/dev/stdin", "/dev/fd/0"})
#: ``set -e; bash -c "npm test; ls"``: a shell of its own takes over none of it.
_OWN_OPTIONS = Part(("set", "+eo", "pipefail"), "")


def with_scripts(found: Sequence[Part]) -> list[Part] | None:
    """*found* with the commands of each script where the shell that runs it stood, or
    None when one of the scripts cannot be cut."""
    opened: list[Part] = []
    strict = any(part.words[:1] == ("set",) for part in found)
    for part in found:
        words = bare(part.words)
        script = _script(words)
        if script is None and _reads_its_script(words):
            script = _fed_script(words, part.stdin) if program_name(words[0]) in SHELLS else None
            if part.source:  # `python3 < check.py` runs what `python3 check.py` does
                kept = [word for word in part.words if word not in _FED]
                part = replace(part, words=(*kept, part.source))
        cut = parts(script) if script else []
        inner = with_scripts(cut) if cut is not None else None
        if inner is None:
            return None
        if inner and strict and words[0] != "eval":
            inner = [_OWN_OPTIONS, replace(inner[0], joint=";"), *inner[1:]]
        opened += _in_place(part, inner) if inner else [part]
    return opened


def _script(words: Sequence[str]) -> str | None:
    if not words or program_name(words[0]) not in SHELLS | {"eval"}:
        return None
    if words[0] == "eval" and any(sign in word for word in words for sign in "$`"):
        return None  # what it runs is not known until it runs
    scripts = run_strings(list(words), True)
    return scripts[0][0] if scripts else None


def _reads_its_script(words: Sequence[str]) -> bool:
    """Whether an interpreter is given no script, so that it runs what it is fed. In
    ``bash run.sh <<EOF`` the text is for the script."""
    if not words or not INTERPRETERS.match(words[0]):
        return False
    options = words[1:] if "-s" not in words else words[1 : words.index("-s")]
    return all(word in _FED or re.match(r"[-+]", word) for word in options)


def _fed_script(options: Sequence[str], text: str) -> str | None:
    """*text*, which the line feeds a shell with these *options*: ``bash <<'EOF'``."""
    strict = any(re.match(r"-[a-z]*e", word) for word in options)
    return f"set -e\n{text}" if text and strict else text or None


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
