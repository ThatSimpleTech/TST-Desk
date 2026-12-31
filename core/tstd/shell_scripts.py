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
from .plain_checks import INTERPRETERS, plainly_a_check
from .policy_shell_call import FED, SHELLS, shell_call
from .policy_shell_words import program_name, run_strings
from .shell_functions import with_functions
from .shell_parts import Part, parts

_LEADS = frozenset({"if", "then", "elif", "else", "while", "until", "do"})


def cut_line(command: str) -> list[Part] | None:
    """The commands of *command* as :func:`tstd.shell_parts.parts` cuts them, with those of
    a function of its own where the line calls it to run a check, or to leave."""
    found = parts(command)
    return with_functions(found, command, _decides) if found else found


def _decides(found: Sequence[Part]) -> bool:
    """Whether *found* holds a check, or ends the line: ``fail() { echo "$1"; exit 1; }``."""
    inner = with_scripts(found) or ()
    leaves = any(part.words[:1] == ("exit",) for part in inner)
    return leaves or any(plainly_a_check(bare(part.words)) for part in inner)


def with_scripts(found: Sequence[Part]) -> list[Part] | None:
    """*found* with the commands of each script where the shell that runs it stood, or
    None when one of the scripts cannot be cut."""
    opened: list[Part] = []
    strict = any(part.words[:1] == ("set",) for part in found)
    for part in found:
        words = bare(part.words)
        script = _script(words)
        if words[:1] == ["eval"]:  # what it runs, runs in this shell, and nobody sees it end
            part = replace(part, unclear=True)
        if script is None and _reads_its_script(words):
            script = (part.stdin or None) if program_name(words[0]) in SHELLS else None
            if part.source:  # `python3 < check.py` runs what `python3 check.py` does
                kept = [word for word in part.words if word not in FED]
                part = replace(part, words=(*kept, part.source))
        cut = cut_line(script) if script else []
        inner = with_scripts(cut) if cut is not None else None
        if inner is None:
            return None
        if inner and words[0] != "eval" and ((own := _own_options(words)) or strict):
            begins = Part(("set", "+eo", "pipefail", *own), "")
            inner = [begins, replace(inner[0], joint=";"), *inner[1:]]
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
    if (name := program_name(words[0])) in SHELLS:
        return shell_call(name, words[1:]).reads_its_script
    options = words[1:] if "-s" not in words else words[1 : words.index("-s")]
    return all(word in FED or re.match(r"[-+]", word) for word in options)


def _own_options(words: Sequence[str]) -> list[str]:
    """What the shell of a script is told of how it ends: ``-e`` and ``-o pipefail`` in
    ``bash -eo pipefail -c "…"``. It takes over none of that from the line it stands in."""
    call = shell_call(program_name(words[0]), words[1:])
    named = [word for word in call.named if word in ("errexit", "pipefail")]
    own = ["-e"] if "e" in call.letters else []
    return own + [word for name in named for word in ("-o", name)]


def _in_place(shell: Part, inner: Sequence[Part]) -> list[Part]:
    """*inner* as a group that stands where *shell* stood. ``eval`` runs it in the same shell,
    any other in one of its own, with none of what this one has set (TD-5605)."""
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
            unclear=part.unclear or shell.unclear,
        )
        for part in inner
    ]
    joint, opens = shell.joint, shell.opens
    before: list[Part] = []
    if keywords:  # they stand in front of the group
        before = [Part((), joint, led=keywords, opens=opens, depth=shell.depth)]
        joint, opens = ";", ""
    begins, ends = "{}" if shell.words[0] == "eval" else "[)"
    group[0] = replace(group[0], joint=joint, opens=f"{opens}{begins}{group[0].opens}")
    last = group[-1]
    group[-1] = replace(
        last,
        group_targets=last.group_targets + shell.targets + shell.group_targets,
        closes=f"{last.closes}{ends}{shell.closes}",
    )
    return before + group
