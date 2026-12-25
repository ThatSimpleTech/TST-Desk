"""Whether a check can still be run (TD-5521).

``npm run typecheck`` in a project without that script fails for the life of the
chat, and no work of a later job makes it pass. What the project holds now says so:
the scripts in ``package.json``, the file an interpreter was given. What it does not
say is read from the check's last run: a program or a module that was not found.
"""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Sequence
from pathlib import Path

from .check_commands import NOT_FOUND, CheckName, folders_of, read_line
from .command_runners import bare
from .plain_checks import CHECK_PROGRAMS, INTERPRETERS, plainly_a_check

_SCRIPT_RUNNERS = frozenset({"bun", "npm", "pnpm", "yarn"})
_RUN = frozenset({"run", "run-script"})
#: npm's own short words for its test script.
_NPM_TEST = frozenset({"cit", "install-ci-test", "install-test", "it", "t", "tst"})
#: The script is another project's, in a folder these name.
_ELSEWHERE = re.compile(r"^(-C|-F|-w|--cwd|--dir|--filter|--prefix|--workspaces?)(=|$)")
#: What a shell, a runner or an interpreter prints of what it was to start.
_NO_SCRIPT = re.compile(r"missing script:? \S|script not found|command \S+ not found", re.I)
_NO_PROJECT = re.compile(r"(could not read|couldn't find a|no) package\.json", re.I)
#: As the interpreter says it of ``-m``; what code imports stands in quotes.
_NO_MODULE = re.compile(r": No module named ([\w.]+)$", re.M)
_NO_RULE = re.compile(r"No rule to make target|don't know how to (build|make)", re.I)
#: `deno test` is a command of deno's, not a file.
_OWN_COMMANDS = frozenset({"bun", "deno", "tsx"})
_NOT_FOUND = r"(^|[\s:]){0}: (command )?not found|command not found: {0}\b"


def checks_gone(command: str, reason: str, output: str, root: Path | None) -> frozenset[CheckName]:
    """The checks of *command* that can no longer be run in *root*.

    *reason* and *output* are how its last run fell short and what it printed.
    """
    line = read_line(command, root)
    if line is None or root is None or not line.found:
        return frozenset()
    folders = folders_of(line.found, root)
    return frozenset(
        name
        for k, name in line.checks.items()
        if _is_gone(line.found[k].words, root / folders[k], reason, output)
    )


def _is_gone(words: Sequence[str], folder: Path, reason: str, output: str) -> bool:
    if "$" in str(folder) or "`" in str(folder):
        return False
    if not folder.is_dir():
        return True
    started_as, module, words = words[0], "-m" in words, bare(words)
    program, args = words[0], words[1:]
    if "/" not in started_as and _not_found(started_as, reason, output):
        return True
    if program in _SCRIPT_RUNNERS and not any(map(_ELSEWHERE.match, args)):
        return _no_script(program, args, folder, output)
    if module and program in _NO_MODULE.findall(output):  # `python -m pytest`
        return True
    if INTERPRETERS.match(program) and args:
        return _no_code(program, args[0], folder)
    if program == "make" and _NO_RULE.search(output):
        return True
    if "/" in started_as and started_as.endswith(program):
        return _no_file(started_as, folder)
    return _not_found(program, reason, output)


def _not_found(program: str, reason: str, output: str) -> bool:
    """Whether the shell did not find *program*, and the computer still has none."""
    said = re.search(_NOT_FOUND.format(re.escape(program)), output, re.M)
    return bool(reason == NOT_FOUND or said) and shutil.which(program) is None


def _no_script(program: str, args: Sequence[str], folder: Path, output: str) -> bool:
    """Whether ``package.json`` has no such script (any more)."""
    task = next((arg for arg in args if arg not in _RUN and not arg.startswith("-")), "")
    task = "test" if program == "npm" and task in _NPM_TEST else task
    scripts = _scripts(folder)
    if scripts is None:
        return bool(_NO_PROJECT.search(output))
    if not task or task in scripts:
        return False
    # `yarn jest` starts a program, `npm audit` is npm's own.
    named = plainly_a_check(["npm", task]) and task not in CHECK_PROGRAMS
    first = next((arg for arg in args if not arg.startswith("-")), "")
    own = program == "bun" and first in ("build", "test")
    return (named and not own) or bool(_NO_SCRIPT.search(output))


def _scripts(folder: Path) -> frozenset[str] | None:
    """The scripts of the nearest ``package.json``, as npm looks for it; None when
    there is none that can be read."""
    for place in (folder, *folder.parents):
        try:
            package = json.loads((place / "package.json").read_text(encoding="utf-8"))
        except OSError:
            continue
        except ValueError:
            return None
        scripts = package.get("scripts") if isinstance(package, dict) else None
        return frozenset(scripts) if isinstance(scripts, dict) else frozenset()
    return None


def _no_code(program: str, script: str, folder: Path) -> bool:
    """Whether an interpreter has no such file: ``node tests/run`` takes ``run.js``."""
    path = folder / script
    if script.startswith("-") or (program in _OWN_COMMANDS and not path.suffix):
        return False
    return _no_file(script, folder) and not any(path.parent.glob(f"{path.name}.*"))


def _no_file(path: str, folder: Path) -> bool:
    """False too for a path that only the shell can read."""
    if any(sign in path for sign in "$`*?["):
        return False
    return not (folder / Path(path).expanduser()).exists()
