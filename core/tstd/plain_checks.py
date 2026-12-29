"""Whether a command is plainly a check: a test, a build, a lint or a type check (TD-5521).

``python report.py | head`` shows something; ``npm test | tail`` checks
something and hides how it went. Only the words of the command tell the two
apart, so they are read where they say what it does: the program, its first
arguments, and the script an interpreter runs. A word this misses leaves the
command out, as if it only showed something.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from itertools import pairwise

#: The words that say so, as a program, a script or an argument has them.
_WORDS = frozenset(
    {"build", "builds", "check", "checks", "compile", "e2e", "lint", "linter", "spec", "specs"}
    | {"test", "testing", "tests", "typecheck", "validate", "verify"}
)
#: Those that say it only as the name of a task: `make ci`, `go vet`, `cargo nextest`.
_TASKS = frozenset({"ci", "nextest", "vet"})
#: Programs that do nothing else, whose name says it to those who know them.
CHECK_PROGRAMS = frozenset(
    {"biome", "clippy", "cmake", "ctest", "cypress", "eslint", "flake8", "jest", "mocha"}
    | {"mypy", "nox", "oxlint", "phpstan", "phpunit", "pylint", "pyright", "pytest", "rspec"}
    | {"rubocop", "shellcheck", "stylelint", "tox", "tsc", "unittest", "vitest", "webpack"}
    | {"xcodebuild"}
)
#: They build when no argument says what else to do.
_BUILDS_BARE = frozenset({"make", "ninja"})
#: They run what a later argument names: `make -C api test`, `yarn workspace web test`.
TASK_RUNNERS = frozenset(
    {"bun", "gradle", "gradlew", "grunt", "gulp", "hatch", "just", "lerna", "make", "mvn"}
    | {"mvnw", "ninja", "npm", "nx", "pdm", "pnpm", "rake", "task", "turbo", "yarn"}
)
#: What those do that runs nothing of the project.
_LOOKS_UP = frozenset(
    {"config", "exec", "help", "info", "list", "ls", "outdated", "search", "show", "view", "why"}
)
#: They fetch or ask: `psql test`, `curl localhost/test`.
_ASKS = frozenset(
    {"[", "cksum", "cmp", "comm", "createdb", "curl", "diff", "dropdb", "http", "jq", "mongosh"}
    | {"mysql", "psql", "redis-cli", "sqlite3", "ssh", "test", "wget"}
)
#: Tools with a command that checks: `cargo test`, `go vet`, `terraform validate`.
CHECK_TOOLS = TASK_RUNNERS | frozenset(
    {"cargo", "dart", "dotnet", "flutter", "go", "golangci-lint", "mix", "playwright"}
    | {"prettier", "ruff", "swift", "terraform", "tofu", "vite"}
)
INTERPRETERS = re.compile(
    r"^(ba|da|z|k)?sh$|^(bun|deno|node|perl|php|pwsh|python|ruby|ts-node|tsx)[0-9.]*$"
)
#: The option before the code itself, by interpreter. `node -c` checks a file's
#: syntax, and `bash -e` runs one.
_CODE_FLAGS = (
    (
        re.compile(r"^(bun|deno|node|perl|ruby|ts-node|tsx)"),
        re.compile(r"^(-\w*[ep]|--eval|--print|eval)$"),
    ),
    (re.compile(r"^php"), re.compile(r"^(-r|--run)$")),
)
_SHELL_CODE = re.compile(r"^-\w*c$")
#: The next word is the option's: `python3 -W error -c "…"`, `ruby -r json -e "…"`.
_VALUED = re.compile(r"^(python\S* -[WX]|\S+ (-r|--(import|input-type|loader|require)))$")
#: The script is what the command is fed: ``python3 /dev/stdin <<EOF``.
_FED = frozenset({"-", "/dev/fd/0", "/dev/stdin"})
_TEST_FOLDERS = frozenset({"__tests__", "e2e", "spec", "specs", "test", "tests"})
#: A command with one of these flags checks, whatever its program does otherwise.
_FLAGS = frozenset({"--build", "--check", "--lint", "--test"})
#: It runs until it is stopped, so it has no result to wait for.
_WATCHES = frozenset({"--watch", "--watchAll"})

_BARE_WORD = re.compile(r"^[A-Za-z][\w:-]*$")
_TOKEN = re.compile(r"[A-Z]?[a-z]+[0-9][a-z]+|[A-Z]?[a-z]+|[A-Z]+(?![a-z])")


def plainly_a_check(words: Sequence[str]) -> bool:
    """Whether *words*, a program and its arguments, say that they check the work."""
    if not words or words[0] in _ASKS or _WATCHES & set(words):
        return False
    program, rest = words[0], [w for w in words[1:] if not w.startswith("-")]
    if program in CHECK_PROGRAMS or _named_for_it(program) or _FLAGS & set(words[1:]):
        return True
    if program in _BUILDS_BARE and not rest:
        return True
    if INTERPRETERS.match(program) and not given_code(words) and _runs_a_check(words[1:]):
        return True
    if program in TASK_RUNNERS:
        return not _LOOKS_UP & set(rest[:1]) and _any_says(rest)
    if rest[:1] == ["compose"]:
        # `docker compose build`, or a service named for what it does: `run --rm test`.
        rest = rest[2:] if rest[1:2] == ["run"] else rest[1:]
    return _any_says(rest[:1])


def given_code(words: Sequence[str]) -> bool:
    """Whether an interpreter gets its code from the command line, not from a file:
    ``python - <<EOF``, ``node -e "…"``."""
    if not words or not INTERPRETERS.match(words[0]):
        return False
    flag = next((flag for names, flag in _CODE_FLAGS if names.match(words[0])), _SHELL_CODE)
    for before, word in pairwise(words):
        if word in _FED or flag.match(word):
            return True
        if not (word.startswith("-") or _VALUED.match(f"{words[0]} {before}")):
            return False
    runs = {word.partition("=")[0] for word in words[1:]}
    return not runs & (_FLAGS | {"--run"})  # `node --test`; else a heredoc or a pipe feeds it


def known_check(words: Sequence[str]) -> bool:
    """Whether *words* begin with a program known by its name and say that they check:
    ``npm test`` in ``docker run --rm node:20 npm test``, not the ``test`` in it."""
    known = words[0] in CHECK_PROGRAMS | CHECK_TOOLS or INTERPRETERS.match(words[0])
    return bool(known) and plainly_a_check(words)


#: What a person calls the kinds of check, and the names that say each.
_KINDS = {
    "build": frozenset({"build", "builds", "cmake", "compile", "webpack", "xcodebuild"}),
    "lint": frozenset(
        {"biome", "clippy", "eslint", "flake8", "lint", "linter", "oxlint", "phpstan"}
        | {"pylint", "rubocop", "ruff", "shellcheck", "stylelint", "vet"}
    ),
    "test": frozenset(
        {"ctest", "cypress", "e2e", "jest", "mocha", "nextest", "nox", "phpunit", "playwright"}
        | {"pytest", "rspec", "spec", "specs", "test", "testing", "tests", "tox", "unittest"}
        | {"vitest"}
    ),
    "typecheck": frozenset({"mypy", "pyright", "tsc", "typecheck"}),
}


def kinds_of(words: Sequence[str]) -> frozenset[str]:
    """Which kinds of check *words* name: ``npm run test:lint`` tests and lints."""
    for word in words:
        tokens = {*name_tokens(word), word}
        found = {kind for kind, names in _KINDS.items() if names & tokens}
        if {"type", "check"} <= tokens:
            found.add("typecheck")
        if found:
            return frozenset(found)
    return frozenset({"build"}) if words[:1] == ["make"] else frozenset()


def _runs_a_check(arguments: Sequence[str]) -> bool:
    """Whether the script an interpreter runs is one: its name, its folder, its task."""
    for k, word in enumerate(arguments):
        if word.startswith("-"):
            continue
        *folders, script = re.split(r"[/\\]", word)
        named = _named_for_it(script) or bool(_TEST_FOLDERS & set(folders))
        return named or _any_says(arguments[k + 1 : k + 2])  # `manage.py test`
    return False


def _any_says(words: Iterable[str]) -> bool:
    return any(_BARE_WORD.match(word) and (word in _TASKS or _says(word)) for word in words)


def _says(name: str) -> bool:
    return any(token in _WORDS | CHECK_PROGRAMS for token in name_tokens(name))


def _named_for_it(file: str) -> bool:
    """Whether a file is named for a check: ``run_tests.sh`` and ``check_invoice.py``
    are, ``seed_test_data.py`` is not."""
    tokens = name_tokens(file.rsplit(".", 1)[0])
    return any(token in _WORDS | CHECK_PROGRAMS for token in (*tokens[:1], *tokens[-1:]))


def name_tokens(name: str) -> list[str]:
    """The words that a name is made of: ``run_tests.sh`` is run, tests and sh."""
    return [token.lower() for token in _TOKEN.findall(name)]
