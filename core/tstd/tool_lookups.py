"""Whether a command only asks a tool about itself: its version, its help, its tests (TD-5521).

``go version``, ``npm test -- --help`` and ``pytest --collect-only`` print what a
tool is and what it would run. None of them runs the work, so none is a check.
The work's own program asked the same is another matter: ``python3 cli.py
--help`` runs it.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from .plain_checks import CHECK_PROGRAMS, INTERPRETERS, TASK_RUNNERS, plainly_a_check

#: How a program is asked for its version, alone or with flags after it.
_VERSION = frozenset({"--version", "-V", "-version", "version"})
#: Programs that print more of a run for ``-V``.
_VERBOSE = frozenset({"ctest"})
#: Flags that print help, a list or a setting in place of a run, whatever the tool.
_ASKS = frozenset(
    {"--co", "--collect-only", "--fixtures", "--fixtures-per-test", "--help", "--list"}
    | {"--list-suites", "--list-tests", "--listTests", "--listenvs", "--markers"}
    | {"--print-config", "--showConfig", "--version", "-list"}
)
_DRY_RUN = frozenset({"--dry-run", "--just-print", "--recon", "-n"})
#: What asks only when it is said to this tool: `prettier -l` checks.
_ASKS_OF = {
    "ctest": frozenset({"--show-only", "-N"}),
    "eslint": frozenset({"-v"}),
    "gradle": frozenset({"tasks"}),
    "gradlew": frozenset({"tasks"}),
    "jest": frozenset({"-v"}),
    "just": _DRY_RUN | {"-l"},
    "make": _DRY_RUN,
    "mocha": frozenset({"--dry-run"}),
    "ninja": frozenset({"-n"}),
    "nox": frozenset({"-l"}),
    "rspec": frozenset({"--dry-run"}),
    "tox": frozenset({"-l", "list"}),
    "tsc": frozenset({"--listFilesOnly", "-v"}),
    "vitest": frozenset({"-v", "list"}),
}
#: Task runners whose first argument is the work's own.
_RUN_TASKS = TASK_RUNNERS - {"bun", "npm", "pnpm", "yarn"}
_SCRIPT = re.compile(r"\.(c?js|mjs|php|pl|py|rb|sh|tsx?)$")
#: A path into the work, not into what was installed beside it.
_OWN_PATH = re.compile(r"^(\./)?(?!\.|node_modules/|vendor/|venv/)[^/~$]+(/.*)?$")


def asks_about_itself(words: Sequence[str], started_as: str) -> bool:
    """Whether *words*, a program and its arguments, run nothing and only ask.

    *started_as* is the program as the command line has it, with its folder.
    """
    program, args = words[0], list(words[1:])
    if _asks_version(args) and not (program in _VERBOSE and args[0] == "-V"):
        return True
    if args == ["run"]:  # `npm run` lists the scripts
        return program in TASK_RUNNERS - _RUN_TASKS
    asked = next((k for k, word in enumerate(args) if _is_question(program, word)), None)
    if asked is None and args[-1:] == ["-h"]:
        asked = len(args) - 1
    if asked is None:
        # `make help` runs what the work's own Makefile says, `jest help` some tests.
        if args[:1] != ["help"] or program in CHECK_PROGRAMS | _RUN_TASKS:
            return False
        asked = 0
    return not _runs_the_work(words, args[:asked], started_as)


def _asks_version(args: list[str]) -> bool:
    """``go version``, ``java -version``, ``docker compose version``, ``pip -V``."""
    if args[:1] == ["compose"]:
        args = args[1:]
    return args[:1] != [] and args[0] in _VERSION and all(w.startswith("-") for w in args[1:])


def _is_question(program: str, word: str) -> bool:
    return word.partition("=")[0] in _ASKS or word in _ASKS_OF.get(program, ())


def _runs_the_work(words: Sequence[str], before: Sequence[str], started_as: str) -> bool:
    """Whether the question goes to a program of the work; *before* is what stands
    in front of it."""
    program = words[0]
    if _SCRIPT.search(program) or "-jar" in before:
        return True
    script = next((word for word in before if not word.startswith("-")), "")
    # `bun test --help` asks bun; `bun cli.ts --help` runs the script.
    by_name = program not in ("bun", "deno") or _SCRIPT.search(script)
    if INTERPRETERS.match(program) and script and by_name:
        return True
    if plainly_a_check(words) or program in _RUN_TASKS:
        return False
    if script in ("run", "start") and before[-1] != "run":
        return True
    return "/" in started_as and bool(_OWN_PATH.match(started_as))
