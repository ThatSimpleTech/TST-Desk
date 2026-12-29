"""Which commands the app may tell the agent to run once more, and which only ask (TD-5609).

``./check_and_send.sh`` has a check in its name, and it sends. So a word that says "check"
is not enough here, as it is for :mod:`tstd.plain_checks`: every word of the command has to
be known, and none may say anything else. ``npm run build:deploy``, ``mvn verify deploy``,
``pytest --send-real-mail`` and a bare ``make`` are left out. What this misses costs little:
the app then asks for a look at the result and names no command.

The other way round, ``./mail --sent`` says by its words that it only asks what came of
``./send.sh``. After ``./prepare.sh`` a ``./send.sh`` says nothing like it.
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence

from .command_runners import bare
from .look_only import part_looks
from .plain_checks import (
    CHECK_PROGRAMS,
    CHECK_TOOLS,
    INTERPRETERS,
    TASK_RUNNERS,
    given_code,
    name_tokens,
    plainly_a_check,
)
from .shell_parts import Part, parts
from .shell_scripts import with_scripts

#: Stands at the end of a text that the list or a note cut: what followed is not known.
CUT_SHORT = "\u2026"
#: What the name of a script or a task has to say, and what it may say besides.
_CHECKS = CHECK_PROGRAMS | frozenset(
    {"build", "builds", "check", "checks", "compile", "e2e", "lint", "linter", "nextest"}
    | {"spec", "specs", "test", "testing", "tests", "typecheck", "validate", "verify", "vet"}
)
_BESIDES = frozenset(
    {"all", "and", "ci", "coverage", "fast", "full", "integration", "quick", "run", "smoke"}
    | {"static", "type", "types", "unit"}
)
#: What follows these is what they look at, whatever it is called.
_ON_FILES = frozenset(
    {"black", "ctest", "eslint", "flake8", "isort", "jest", "mocha", "mypy", "oxlint"}
    | {"phpstan", "phpunit", "prettier", "pylint", "pyright", "pytest", "rspec", "rubocop"}
    | {"shellcheck", "stylelint", "tsc", "unittest", "vitest"}
)
#: What follows their command is: ``ruff check src``, ``go test ./cmd/send``.
_THEN_ON_FILES = frozenset(
    {"biome", "cargo", "dart", "deno", "flutter", "go", "golangci-lint", "mix", "playwright"}
    | {"ruff"}
)
#: The tests of these start real machines.
_REAL = frozenset({"terraform", "tofu"})
#: They run the tests of a project by a command of their own.
_OF_A_PROJECT = frozenset({"artisan", "manage.py"})
#: Options that change nothing but how much a check prints, and how many run at once.
_QUIET = re.compile(
    r"--|-[qsv]+|-j\d*|--(ci|coverage|if-present|quiet|run|silent|verbose|watch(All)?=false)"
)
#: Those of the programs above, which every project has the same. Not among them, as any that
#: is not known: ``--fix``, ``-t:Publish``, ``--send-real-mail``.
_OPTIONS = re.compile(
    rf"{_QUIET.pattern}|-[a-zA-Z]{{1,3}}\d*|-count=\d+|-race|-run=.*"
    r"|--(all|bail|build|check|colou?r|cov|lint|locked|max-warnings|maxfail|no-cov|no-emit"
    r"|no-fail-fast|noEmit|offline|passWithNoTests|project|release|reporter|runInBand|strict"
    r"|tb|test|workspaces?)(=.*)?"
)
#: Options of a task runner whose value, a word of its own, says where it runs.
_WHERE = frozenset({"--cwd", "--dir", "--filter", "--prefix", "--workspace", "-C", "-F", "-w"})
#: What may be set for a check without making it another command.
_SETS = re.compile(r"(CI|FORCE_COLOR|NODE_ENV|NO_COLOR|PYTHONPATH|RUST_BACKTRACE)=")
_ASSIGNS = re.compile(r"[A-Za-z_]\w*\+?=")
_PLAIN_NAME = re.compile(r"[\w.:/@+-]+", re.ASCII)
_SCRIPT = re.compile(r"\.(cjs|js|mjs|php|pl|ps1|py|rb|sh|tsx?)$")
_SYSTEM = ("/bin/", "/usr/")

#: The word that says that a command only asks: ``./mail list``, ``list_sent``.
_ASKS = frozenset(
    {"count", "describe", "find", "get", "history", "list", "ls", "ps", "read", "search"}
    | {"show", "status", "view"}
)
#: What an option of a script asks for: ``--sent``, ``--paid``. ``./mark paid`` pays.
_ASKED_FOR = _ASKS | {"delivered", "deployed", "imported", "paid", "posted", "published", "sent"}
#: Programs whose first or second word is such a verb: ``kubectl get pods``, ``gh run list``.
_BY_VERB = frozenset(
    {"aws", "az", "docker", "fly", "flyctl", "gcloud", "gh", "glab", "helm", "heroku"}
    | {"kubectl", "netlify", "stripe", "vercel", "wrangler"}
)
#: ``curl`` with one of these sends something, and an address with a ``?`` may.
_CURL_SENDS = re.compile(r"-\w*[dFKTX]|--(config|data|form|json|post|request|upload|url-q)|.*\?")


def may_run_again(command: str, *, scripts: bool = False) -> bool:
    """Whether the app may tell the agent to run *command*: each command of the line only
    looks, or is a test, a build, a lint or a type check and nothing besides.

    What a script does nobody knows, also when it is called ``check.sh``. With *scripts* its
    name is believed: the step edited files, so its work was more than running this.
    """
    cut = parts(command) if CUT_SHORT not in command else None
    found = with_scripts(cut) if cut else None
    return bool(found) and all(_harmless(part, scripts=scripts) for part in found or ())


def only_checks(words: Sequence[str], *, scripts: bool = True) -> bool:
    """Whether *words*, a program and its arguments, say that they check and nothing else."""
    if not plainly_a_check(words) or given_code(words):
        return False
    program, rest = words[0], list(words[1:])
    if program in TASK_RUNNERS:
        rest = _without_place(rest)
    options = [word for word in rest if word.startswith("-")]
    asked = [word for word in rest if not word.startswith("-")]
    known = _OPTIONS
    if program in _ON_FILES or (program == "node" and {"--check", "--test"} & set(options)):
        return all(map(known.fullmatch, options))
    if program in _THEN_ON_FILES:
        # `ruff format --check src` formats nothing.
        only_told = "--check" in options and asked[:1] in (["fmt"], ["format"])
        return all(map(known.fullmatch, options)) and (only_told or all(map(_pure, asked[:1])))
    if program in TASK_RUNNERS:
        known = _QUIET  # what comes behind may be for a script of the project
    elif program not in CHECK_PROGRAMS | CHECK_TOOLS - _REAL:
        # A script of the project, by itself or behind its interpreter.
        asked = asked if INTERPRETERS.match(program) else [program, *asked]
        if os.path.basename(asked[0] if asked else "") in _OF_A_PROJECT:
            del asked[0]
        elif scripts:
            known, asked[:1] = _QUIET, [_SCRIPT.sub("", os.path.basename(asked[0]))]
        else:
            return False
    # A bare `make` does what the project's file says first.
    named = program in CHECK_PROGRAMS or any(map(_says_check, asked))
    return named and all(map(known.fullmatch, options)) and all(map(_pure, asked))


def only_asks(part: Part) -> bool:
    """Whether *part*, which the app cannot read, says by its words that it only asks what is
    there: ``./mail --sent``, ``kubectl get pods``, a page that ``curl`` fetches."""
    words = bare(part.words)
    if not words or given_code(words):
        return False
    program, rest = words[0], words[1:]
    if program == "curl":
        return bool(rest) and not any(map(_CURL_SENDS.match, rest))
    if program in _BY_VERB:
        named = [word for word in rest if not word.startswith("-")][:2]
        if program == "aws":  # `aws s3api list-objects`
            named = [word.partition("-")[0] for word in named]
        return not _ASKS.isdisjoint(named)
    if INTERPRETERS.match(program):
        while rest and rest[0].startswith("-"):
            rest = rest[1:]
        rest = rest[1:]
    # One word and nothing behind it: `./send.sh --list guests.csv` sends to that list.
    said = rest[0].removeprefix("--") if len(rest) == 1 else ""
    return said in (_ASKED_FOR if rest[:1] != [said] else _ASKS)


def service_asks(tool: str) -> bool:
    """The same of a tool of a connected service: ``list_sent``, not ``get_or_create``."""
    words = name_tokens(tool)
    return bool(words) and words[0] in _ASKS and not {"and", "or"} & set(words)


def own_program(part: Part) -> bool:
    """Whether *part* runs a file of the project: ``./test`` is not the shell's ``test``."""
    first = part.words[0] if part.words else ""
    return "/" in first and not first.startswith(_SYSTEM)


def _harmless(part: Part, *, scripts: bool) -> bool:
    sets = [word for word in part.led if _ASSIGNS.match(word)]
    if part.writes or part.in_text or not all(map(_SETS.match, sets)):
        return False
    if part_looks(part) and not own_program(part):
        return True
    return only_checks(bare(part.words), scripts=scripts)


def _without_place(words: Sequence[str]) -> list[str]:
    """``--prefix ui test`` as ``test``."""
    left: list[str] = []
    skip = False
    for word in words:
        if skip or word.partition("=")[0] in _WHERE:
            skip = not skip and "=" not in word
        else:
            left.append(word)
    return left


def _says_check(name: str) -> bool:
    return bool(_CHECKS & set(name_tokens(name)))


def _pure(name: str) -> bool:
    """Whether the name of a script or a task has no word that is not of a check."""
    known = _CHECKS | _BESIDES
    return bool(_PLAIN_NAME.fullmatch(name)) and known.issuperset(name_tokens(name))
