"""The words of a shell's own call (TD-5608): ``bash -euo pipefail -c 'npm test' name``.

An option may take the word behind it, wherever its letter stands: the ``pipefail`` of
``-euo pipefail`` is no script and no file. Who reads it as one doesn't see what the shell
runs, and a ``never`` rule for that would not hold.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

SHELLS = frozenset({"sh", "bash", "dash", "zsh", "ksh", "mksh", "ash"})
#: The name of an option stands in the same word too: ``zsh -opipefail``.
_NAME_ATTACHED = frozenset({"zsh", "ksh", "mksh"})
#: Long options whose value is a word of its own.
_LONG_VALUED = frozenset({"--rcfile", "--init-file"})
#: Names for what a program is fed.
FED = frozenset({"-", "/dev/stdin", "/dev/fd/0"})


@dataclass(frozen=True)
class ShellCall:
    """What a shell is told by the words behind its name."""

    #: What ``-c`` gives it to run.
    script: str | None
    #: The file it runs and the arguments of that; behind a script, only arguments.
    operands: tuple[str, ...]
    #: The letters that are switched on: ``eu`` and ``c``.
    letters: str
    #: The names of the options that are switched on: ``pipefail``.
    named: tuple[str, ...]

    @property
    def reads_its_script(self) -> bool:
        """Whether it runs what it is fed: ``bash <<EOF``. In ``bash run.sh <<EOF`` the
        text is for the script. With ``-s``, dash does so behind the script of ``-c`` too."""
        if "s" in self.letters:
            return True
        return "c" not in self.letters and (not self.operands or self.operands[0] in FED)


def shell_call(name: str, args: Sequence[str]) -> ShellCall:
    """How the shell *name* reads *args*, which hold no redirect."""
    letters, named = "", []
    left = list(args)
    while left and left[0][:1] in ("-", "+") and left[0] not in ("-", "--"):
        option = left.pop(0)
        if option.startswith("--"):
            del left[: option in _LONG_VALUED]
            continue
        for at, letter in enumerate(option[1:], start=1):
            if letter in "oO":
                attached = option[at + 1 :] if name in _NAME_ATTACHED else ""
                value = attached or (left.pop(0) if left else "")
                if option[0] == "-" and letter == "o":
                    named.append(value)
                if attached:
                    break
            elif option[0] == "-" or letter in "cs":  # `+c` and `+s` do the same
                letters += letter
    if left[:1] in (["-"], ["--"]):  # the end of the options
        del left[0]
    script = left.pop(0) if "c" in letters and left else None
    return ShellCall(script, tuple(left), letters, tuple(named))
