"""Looking a tool up is no check (TD-5521).

``pytest --collect-only | tail`` lists the tests and runs none. Through the pipe
it left a finished job "Done, not checked", and without it a job that had only
listed its tests ended as "Done and checked".
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from tests.chat_turns import GOAL, Chat, listed, named, say, shell, write
from tests.test_ending_table import TEST, project
from tstd.check_commands import read_line

__all__ = ["project"]
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX command lines")

LOOK_UPS = [
    "python3 -m unittest --help",
    "python -m pytest --help",
    "node --test --help",
    "node --help",
    "npm test -- --help",
    "npm run build -- --help",
    "npm run --help",
    "npm help test",
    "npm run",
    "go test -h",
    "go help test",
    "cargo test --help",
    "cargo --list",
    "docker compose up --help",
    "docker compose --help",
    "tsc --help",
    "webpack --help",
    "cmake --help",
    "ruff check -h",
    "uvicorn --help",
    "man pytest",
    "pytest --collect-only -q",
    "pytest --co",
    "pytest --fixtures",
    "pytest --markers",
    "npx --no-install vitest list",
    "npx vitest list src/cart.test.ts",
    "npx jest --listTests",
    "npx playwright test --list",
    "cargo test -- --list",
    "go test -list . ./...",
    "ctest -N",
    "dotnet test --list-tests",
    "npx eslint --print-config a.js",
    "npx tsc --showConfig",
    "pytest -q --version",
    "npx vitest -v",
    "npx jest -v",
    "npx tsc -v",
    "npx eslint -v",
    "ruff check --version",
    "npm test -- --version",
    "tox -l",
    "nox --list",
    "make -n test",
    "make --dry-run test",
    "just --list",
]
CHECKS = [
    # The work's own program ran, whatever it was asked.
    "python3 cli.py --help",
    "python3 cli.py --verbose --version",
    "node cli.js --list",
    "python3 tools/report.py -h",
    "cargo run -- --help",
    "go run . --help",
    "npm start -- --help",
    "npm run cli -- --list",
    "node test.js --help",
    # The words mean something else here.
    "ctest -V",
    "ctest -V -R total",
    "npx prettier --list-different .",
    "npx prettier -l .",
    "npx jest list",
    "pytest -v",
    "go test -v",
    "pytest -k help",
    "pytest tests/test_help.py",
    "pg_isready -h localhost",
    "make list",
    "make run",
    "./cli help",
    "./configure --help",
    "make help-pages",
    "npm test",
    "go test ./...",
    "ruff check .",
]


@pytest.mark.parametrize("command", LOOK_UPS)
def test_looking_a_tool_up_checks_nothing(command: str) -> None:
    assert read_line(command) is None
    assert read_line(f"{command} 2>&1 | head -5") is None


@pytest.mark.parametrize("command", CHECKS)
def test_what_runs_the_work_is_a_check(command: str) -> None:
    assert read_line(command) is not None


def test_a_check_beside_a_look_up_counts() -> None:
    line = read_line("pytest --collect-only -q | tail -3; pytest -q")
    assert line is not None
    assert line.read(0).passed == {("pytest",)}


@pytest.mark.parametrize(
    ("look_up", "tested", "ending"),
    [
        ("python3 -m unittest --help | head -5", True, "checked"),
        ("python3 -m unittest --help", True, "checked"),
        ("python3 -m unittest --help", False, "unchecked"),
    ],
)
async def test_the_ending_after_a_look_up(
    project: Path, look_up: str, tested: bool, ending: str
) -> None:
    chat = Chat(project)
    checks = [shell(TEST)] if tested else []
    ended = await chat.send(
        "Fix the total.",
        listed(("Fix the total", "in_progress"), goal=GOAL),
        write(),
        shell(look_up),
        *checks,
        listed(("Fix the total", "done"), goal=GOAL),
        say("Fixed."),
        *(checks or [shell(look_up)]),
        say("All good."),
        *(checks or [shell(look_up)]),
        say("All good."),
    )
    await chat.close()
    assert (ended.outcome, named(ended)) == (ending, [])
