"""Whether a check can still be run (TD-5521).

``npm run typecheck`` in a project without that script fails for the life of the
chat, and no work of a later job makes it pass. What the project holds now says so:
the scripts in ``package.json``, the file an interpreter or a test program was given.
What it does not say is read from the check's last run: a program or a module that was
not found. A command that runs in a container, or in a folder that one of its options
names, is judged by its last run alone: its files are not the ones here.
"""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Sequence
from itertools import pairwise
from pathlib import Path

from .check_commands import NOT_FOUND, CheckName, folders_of, read_line
from .command_runners import bare
from .plain_checks import CHECK_PROGRAMS, INTERPRETERS, plainly_a_check
from .policy_shell_words import program_name
from .shell_parts import Part

_SCRIPT_RUNNERS = frozenset({"bun", "npm", "pnpm", "yarn"})
_RUN = frozenset({"run", "run-script"})
#: What is run is somewhere else, in a folder these name.
_ELSEWHERE = re.compile(r"^(-C|-F|-w|--cwd|--dir|--directory|--filter|--prefix|--workspaces?)(=|$)")
#: Modules are looked for there too.
_PATH = "PYTHONPATH="
_CONTAINERS = re.compile(r"^(docker|kubectl|podman)")
#: What a shell, a runner or an interpreter prints of what it was to start.
_NO_SCRIPT = re.compile(r"missing script:? \S|script not found|command \S+ not found", re.I)
_NO_PROJECT = re.compile(r"(could not read|couldn't find a|no) package\.json", re.I)
#: As the interpreter says it of ``-m``; what code imports stands in quotes.
_NO_MODULE = re.compile(r": No module named ([\w.]+)$", re.M)
_NO_RULE = re.compile(r"No rule to make target|don't know how to (build|make)", re.I)
#: `deno test` is a command of deno's, not a file.
_OWN_COMMANDS = frozenset({"bun", "deno", "tsx"})
_ENDING = re.compile(r"\.[a-z]+$")
#: The next word is the option's: `--ignore tests/old.py`, `-c conf/pytest.ini`.
_VALUED = re.compile(r"^(--[^=]+|-[ckmnoprW])$")
#: The long options of test programs that stand alone.
_ALONE = re.compile(
    r"^--(test|test-only|[fln]f|sw|(disable|experimental|no|strict)-(?!loader)[\w-]+)$"
    r"|^--(buffer|failfast|failed-first|last-failed|quiet|stepwise|verbose)$"
)
_MODULE = re.compile(r"^[A-Za-z_][\w.]*$")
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
        if _is_gone(line.found[k], root / folders[k], reason, output)
    )


def _is_gone(part: Part, folder: Path, reason: str, output: str) -> bool:
    if "$" in str(folder) or "`" in str(folder):
        return False
    if not folder.is_dir():
        return True
    started_as, (program, *args) = part.words[0], bare(part.words)
    module = any(re.match(r"-[a-zA-Z]*m", word) for word in part.words)
    starters = map(program_name, (*part.led, started_as))
    here = not any(map(_ELSEWHERE.match, (*part.led, *part.words)))
    here = here and not any(map(_CONTAINERS.match, starters))
    if "/" not in started_as and _not_found(started_as, reason, output):
        return True
    if here and program in _SCRIPT_RUNNERS:
        return _no_script(program, args, folder, output)
    if module and program in _NO_MODULE.findall(output):  # `python -m pytest`
        return True
    if here and any(_no_file(file, folder) for file in _test_files(program, args)):
        return True
    apart = any(word.startswith(_PATH) for word in (*part.led, *part.words))
    modules = _modules(args) if here and program == "unittest" and not apart else []
    if any(_no_module(module, folder) for module in modules):
        return True
    if here and INTERPRETERS.match(program) and args:
        return _no_code(program, args[0], folder)
    if program == "make" and _NO_RULE.search(output):
        return True
    if here and "/" in started_as and started_as.endswith(program):
        return _no_file(started_as, folder)
    return _not_found(program, reason, output)


def _not_found(program: str, reason: str, output: str) -> bool:
    """Whether the shell did not find *program*, and the computer still has none."""
    said = re.search(_NOT_FOUND.format(re.escape(program)), output, re.M)
    return bool(reason == NOT_FOUND or said) and shutil.which(program) is None


def _no_script(program: str, args: Sequence[str], folder: Path, output: str) -> bool:
    """Whether ``package.json`` has no such script (any more)."""
    task = next((arg for arg in args if arg not in _RUN and not arg.startswith("-")), "")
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


def _test_files(program: str, args: Sequence[str]) -> list[str]:
    """The files that ``pytest``, ``unittest`` or ``node --test`` was given."""
    node = "--test" in args and INTERPRETERS.match(program)
    if program not in ("pytest", "unittest") and not node:
        return []
    files = (arg.partition("::")[0] for arg in _named(args))
    if program == "unittest":  # `shop.tests` is a module
        return [file for file in files if "/" in file or file.endswith(".py")]
    return [file for file in files if "/" in file or _ENDING.search(file)]


def _modules(args: Sequence[str]) -> list[str]:
    """The modules that ``python -m unittest`` was given by name."""
    if "discover" in args:
        return []
    return [arg for arg in _named(args) if _MODULE.match(arg) and not arg.endswith(".py")]


def _named(args: Sequence[str]) -> list[str]:
    """What *args* name, without the options and their values."""
    pairs = pairwise(("", *args))
    valued = (bool(_VALUED.match(before) and not _ALONE.match(before)) for before, _ in pairs)
    return [a for a, value in zip(args, valued, strict=True) if not (value or a.startswith("-"))]


def _no_module(name: str, folder: Path) -> bool:
    """Whether ``tests.test_total.Total.test_tax`` is in no file of *folder*. False when
    the folder it should be in is not there: then it is found some other way."""
    path, module = folder, re.split(r"\.(?=[A-Z])", name)[0]
    for step in module.split("."):
        path /= step
        if path.with_suffix(".py").is_file():
            return False
        if not path.is_dir():
            return path.parent != folder or path.name == module
    return False


def _no_file(path: str, folder: Path) -> bool:
    """False too for a path that only the shell can read."""
    if any(sign in path for sign in "$`*?[{"):
        return False
    return not (folder / Path(path).expanduser()).exists()
