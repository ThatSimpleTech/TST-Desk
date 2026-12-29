"""The command behind what only starts it: ``uv run``, ``docker exec``, ``npx`` (TD-5521).

``docker compose exec -T app npm test`` runs ``npm test``. Read as a run of
``docker`` it said nothing about the tests. The forms listed here are looked
through. A list always misses some, so of a program that takes a command, and
behind any program's ``--``, the first check that is known as one is what it runs.
A word all this misses leaves the command as it was written.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from .plain_checks import CHECK_PROGRAMS, TASK_RUNNERS, known_check, plainly_a_check
from .policy_shell_call import SHELLS
from .policy_shell_words import program_name


@dataclass(frozen=True)
class _Runner:
    """The words that start another command."""

    words: tuple[str, ...]
    #: Its options whose value is a word of its own.
    valued: frozenset[str] = frozenset()
    #: The word before the command says where it runs: a container, a service.
    place: bool = False
    #: It runs a Python script or, after ``-m``, a module.
    python: bool = False


_CONTAINER = frozenset(
    {"-e", "--env", "--env-file", "-u", "--user", "-w", "--workdir", "--detach-keys", "--index"}
)
_COMPOSE = _CONTAINER | {"-f", "--file", "-p", "--project-name", "--profile", "--ansi"}
_COMPOSE_RUN = _COMPOSE | frozenset(
    {"--project-directory", "-v", "--volume", "--name", "--entrypoint", "-l", "--label"}
    | {"--publish", "--cap-add", "--cap-drop", "--pull"}
)
_UV = frozenset(
    {"--with", "--python", "-p", "--extra", "--group", "--only-group", "--project"}
    | {"--directory", "--package", "--env-file"}
)
_COVERAGE = frozenset(
    {"--source", "--omit", "--include", "--rcfile", "--data-file", "--context", "--concurrency"}
)
_NPM = frozenset({"-w", "--workspace", "--prefix", "--package"})
_RUNNERS = (
    _Runner(("uv", "run"), _UV),
    _Runner(("poetry", "run"), frozenset({"-C", "--directory", "-P", "--project"})),
    _Runner(("pipenv", "run")),
    _Runner(("python", "-m"), frozenset({"-W", "-X"})),
    _Runner(("coverage", "run"), _COVERAGE, python=True),
    _Runner(("npx",), frozenset({"-p", "--package"})),
    _Runner(("npm", "exec"), _NPM),
    _Runner(("pnpm", "exec"), frozenset({"-C", "--dir", "-F", "--filter"})),
    _Runner(("bundle", "exec"), frozenset({"--gemfile"})),
    _Runner(("cross-env",)),
    _Runner(("docker", "exec"), _CONTAINER, place=True),
    _Runner(("docker", "compose", "exec"), _COMPOSE, place=True),
    _Runner(("docker", "compose", "run"), _COMPOSE_RUN, place=True),
)
#: The options of `docker run`, and of podman's, that need no word after them:
#: these, `--name=web` and `-p8080:80`.
_RUN_FLAGS = re.compile(
    r"^(-[diPqt]+|--(detach|disable-content-trust|env-host|help|http-proxy|init|interactive"
    r"|no-healthcheck|no-hosts|oom-kill-disable|passwd|privileged|publish-all|quiet|read-only"
    r"|read-only-tmpfs|replace|rm|rmi|sig-proxy|tls-verify|tty|use-api-socket)"
    r"|--.*=.*|-[A-Za-z]+[^A-Za-z].*)$"
)
#: The words that start a command whose own options and names are not listed here.
_TAKE_A_COMMAND = (
    ("bunx",),
    ("cargo", "with"),
    ("conda", "run"),
    ("docker", "run"),
    ("dotenv",),
    ("doppler", "run"),
    ("hatch", "run"),
    ("kubectl", "exec"),
    ("mamba", "run"),
    ("micromamba", "run"),
    ("pdm", "run"),
    ("pipx", "run"),
    ("pnpm", "dlx"),
    ("uv", "tool", "run"),
    ("uvx",),
    ("xvfb-run",),
    ("yarn", "dlx"),
    ("yarn", "exec"),
)
#: What stands behind their `--` is a file, a word to look for, or for the task.
_NAMES_AFTER_DASHES = TASK_RUNNERS | CHECK_PROGRAMS | {"git", "grep", "rg"}
_PYTHON = re.compile(r"^python[0-9.]*$")
#: Python's one-letter options that stand alone, then its ``-m`` and perhaps the module.
_GLUED_MODULE = re.compile(r"^-([bBdEhiIOPqsSuvVx]*)m([\w.]*)$")
_ASSIGNS = re.compile(r"^[A-Za-z_]\w*=")
#: Their short names for ``test``.
_SHORT_TEST = {
    "npm": frozenset({"cit", "install-ci-test", "install-test", "it", "t", "tst"}),
    "pnpm": frozenset({"it", "install-test", "t", "tst"}),
}


def bare(words: Sequence[str]) -> list[str]:
    """*words* from the program that does the work, without its folder."""
    left = list(words)
    if not left:
        return left
    left[0] = program_name(left[0])
    if _PYTHON.match(left[0]):
        left = ["python", *_module_apart(left[1:])]
    elif left[0] in ("docker-compose", "podman-compose"):
        left[:1] = ["docker", "compose"]
    elif left[0] == "podman":
        left[0] = "docker"
    for runner in _RUNNERS:
        if behind := _behind(left, runner):
            return bare(behind)
    if taken := _taken(left):
        return bare(taken)
    return _test_in_full(left)


def _module_apart(arguments: Sequence[str]) -> list[str]:
    """``-munittest`` and ``-um unittest`` as ``-m unittest``."""
    for k, word in enumerate(arguments):
        glued = _GLUED_MODULE.match(word)
        if glued is not None:
            flags, module = glued.groups()
            apart = [*([f"-{flags}"] if flags else []), "-m", *([module] if module else [])]
            return [*arguments[:k], *apart, *arguments[k + 1 :]]
        if not word.startswith("-") or word in ("-", "-W", "-X"):
            break
    return list(arguments)


def _taken(words: Sequence[str]) -> list[str]:
    """The command that a program takes, when it is known as one that checks or that
    starts another; empty otherwise."""
    takes = any(tuple(words[: len(starts)]) == starts for starts in _TAKE_A_COMMAND)
    at = 0
    if not takes:
        if "--" not in words or words[0] in _NAMES_AFTER_DASHES:
            return []
        at = words.index("--")
    elif tuple(words[:2]) == ("docker", "run"):
        words = _from_the_image(words)
    elif words[0] == "kubectl" and "--" in words:
        at = words.index("--")
    for k in range(at + 1, len(words)):
        behind = list(words[k:])
        starts = any(_behind(behind, runner) for runner in _RUNNERS)
        if starts or behind[0] in SHELLS or known_check(behind):
            return behind
        # `docker run node:20 ./run_tests.sh`: with a folder it is a file, and no service.
        if behind[0].startswith("./") and plainly_a_check([program_name(behind[0])]):
            return behind
    return []


def _from_the_image(words: Sequence[str]) -> list[str]:
    """A ``docker run`` from its image on, with what ``--entrypoint`` starts in it:
    ``--entrypoint pytest web -q`` is ``web pytest -q``."""
    at, starts = 2, ""
    while at < len(words) and words[at].startswith("-"):
        name, _, value = words[at].partition("=")
        if name == "--":
            at += 1
            break
        if name == "--entrypoint":
            starts = value or " ".join(words[at + 1 : at + 2])
        at += 1 if _RUN_FLAGS.match(words[at]) else 2
    return [*words[at : at + 1], *([starts] if starts else []), *words[at + 1 :]]


def _behind(words: Sequence[str], runner: _Runner) -> list[str]:
    """The command *runner* starts in *words*; empty when it starts none."""
    at = 0
    for word in runner.words:
        if words[at : at + 1] != [word]:
            at = _past_options(words, at, runner)
        if words[at : at + 1] != [word]:
            return []
        at += 1
    at = _past_options(words, at, runner)
    if runner.place:
        at += 1
    behind = list(words[at:])
    module = behind[:1] == ["-m"] and runner.words[-1] == "run"
    return ["python", *behind] if behind and (module or runner.python) else behind


def _past_options(words: Sequence[str], at: int, runner: _Runner) -> int:
    """The place of the first word from *at* that is no option, value or ``A=1``."""
    while at < len(words):
        word = words[at]
        if word == "--":
            return at + 1
        if word == "-m" or not (word.startswith("-") or _ASSIGNS.match(word)):
            return at
        at += 2 if word in runner.valued else 1
    return at


def _test_in_full(words: list[str]) -> list[str]:
    """``npm t`` as ``npm test``."""
    for k, word in enumerate(words[1:], 1):
        if word in ("run", "--") or not word.startswith("-"):
            if word in _SHORT_TEST.get(words[0], ()):
                words[k] = "test"
            break
    return words
