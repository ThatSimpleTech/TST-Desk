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

#: The words that say so, as a program, a script or an argument has them.
_WORDS = frozenset(
    {"build", "builds", "check", "checks", "compile", "e2e", "lint", "linter", "spec", "specs"}
    | {"test", "testing", "tests", "typecheck", "verify"}
)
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
INTERPRETERS = re.compile(
    r"^(ba|da|z|k)?sh$|^(bun|deno|node|perl|php|pwsh|python|ruby|ts-node|tsx)[0-9.]*$"
)
#: The code itself comes after these, not a script.
_INLINE = frozenset({"-", "-c", "-e", "-p", "-r", "--eval", "--print"})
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
    if program in CHECK_PROGRAMS or _says(program) or _FLAGS & set(words[1:]):
        return True
    if program in _BUILDS_BARE and not rest:
        return True
    if INTERPRETERS.match(program) and _runs_a_check(words[1:]):
        return True
    if program in TASK_RUNNERS:
        return not _LOOKS_UP & set(rest[:1]) and _any_says(rest)
    if rest[:1] == ["compose"]:
        # `docker compose build`, or a service named for what it does: `run --rm test`.
        rest = rest[2:] if rest[1:2] == ["run"] else rest[1:]
    return _any_says(rest[:1])


def _runs_a_check(arguments: Sequence[str]) -> bool:
    """Whether the script an interpreter runs is one: its name, its folder, its task."""
    for k, word in enumerate(arguments):
        if word in _INLINE:
            return False
        if word.startswith("-"):
            continue
        *folders, script = re.split(r"[/\\]", word)
        named = _says(script.rsplit(".", 1)[0]) or bool(_TEST_FOLDERS & set(folders))
        return named or _any_says(arguments[k + 1 : k + 2])  # `manage.py test`
    return False


def _any_says(words: Iterable[str]) -> bool:
    return any(_BARE_WORD.match(word) and _says(word) for word in words)


def _says(name: str) -> bool:
    tokens = {token.lower() for token in _TOKEN.findall(name)}
    return bool(tokens & (_WORDS | CHECK_PROGRAMS))
