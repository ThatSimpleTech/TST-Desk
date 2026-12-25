"""Test runs that a command line hides (TD-5521).

``R=$(npm test 2>&1); echo "$R" | tail -3`` runs the tests and shows how they
went, and so does ``docker compose exec app npm test | tail``. Neither was seen
as a test run, so a build that passed beside it ended a job with failing tests
as "Done and checked".
"""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from tests.chat_turns import GOAL, Chat, listed, named, say, shell, write
from tests.test_ending_table import BUILD, project
from tstd.check_commands import read_line
from tstd.job_checks import JobChecks
from tstd.session import Session
from tstd.tools.results import ToolResult
from tstd.tools.shell_writes import writes_workspace_files

__all__ = ["project"]
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX command lines")

PASSED, FAILED, HIDDEN = "passed", "failed", "hidden"


def _said(command: str, code: int) -> dict[str, list[str]]:
    """What the code says of each check, by its whole name."""
    line = read_line(command)
    assert line is not None, command
    found = line.read(code)
    said = {PASSED: found.passed, FAILED: found.failed, HIDDEN: found.hidden}
    return {word: sorted(" ".join(name) for name in names) for word, names in said.items() if names}


@pytest.mark.parametrize(
    "command",
    [
        'R=$(npm test 2>&1); echo "$R" | tail -3',
        'R=`npm test 2>&1`; echo "$R" | tail -3',
        'echo "$(npm test 2>&1 | tail -4)"',
        'echo "`npm test 2>&1`"',
        'echo "tests: $(npm test 2>&1 | grep -c "^not ok")"',
        'R=$(npm test 2>&1 | tail -5); echo "$R"',
        'R=$(npm test); echo "exit $?"',
        "export R=$(npm test)",
        "R=$(npm test; echo done)",
        "R=$(npm test 2>&1 | tail -5)",
        'printf "%s" "$(echo "$(npm test)")"',
        "for t in $(npm test | grep FAIL); do echo $t; done",
        "while read t; do echo $t; done < <(npm test)",
        "A=$(npm test) B=$(date)",
        'R=$(npm test); if [ -n "$R" ]; then echo "$R"; fi',
    ],
)
def test_a_test_run_inside_another_command_is_hidden(command: str) -> None:
    for code in (0, 1):
        assert "npm test" in _said(command, code).get(HIDDEN, []), code


@pytest.mark.parametrize(
    "command",
    [
        "R=$(npm test 2>&1)",
        "R=`npm test 2>&1`",
        "date; R=$(npm test)",
        "R=$(date; npm test)",
        "A=$(date) B=$(npm test)",
        'R=$(npm test); rc=$?; echo "$R" | tail -3; exit $rc',
        'R=$(npm test) || { echo "$R"; exit 1; }',
        'set -e; R=$(npm test); echo "$R" | tail -3',
        "if ! R=$(npm test); then exit 1; fi",
    ],
)
def test_an_assignment_ends_with_the_code_of_what_it_ran(command: str) -> None:
    assert _said(command, 0) == {PASSED: ["npm test"]}
    assert _said(command, 1) == {FAILED: ["npm test"]}


def test_a_folder_inside_the_brackets_ends_with_them() -> None:
    line = read_line("R=$(cd api && npm test); npm run lint")
    assert line is not None
    assert line.names == {("cd", "api", "npm", "test"), ("npm", "lint")}


@pytest.mark.parametrize(
    ("command", "name"),
    [
        ("bash -c 'npm test' | tail -3", "npm test"),
        ("bash -c 'npm test'; echo done", "npm test"),
        ("bash -lc 'npm test; echo done'", "npm test"),
        ("bash -c 'npm test 2>&1 | tail -3' && echo ok", "npm test"),
        ("docker exec web sh -c 'npm test' | tail", "npm test"),
        ("docker compose exec -T app sh -c 'cd api && npm test' | tail", "cd api npm test"),
        ("cd web && bash -c 'cd api && npm test' | tail", "cd web/api npm test"),
        ("""bash -c "sh -c 'npm test'" | tail""", "npm test"),
    ],
)
def test_a_script_given_to_a_shell_hides_its_tests_as_the_line_would(
    command: str, name: str
) -> None:
    for code in (0, 1):
        assert _said(command, code) == {HIDDEN: [name]}
    line = read_line(command)
    assert line is not None and line.names == line.plain


@pytest.mark.parametrize(
    ("command", "checks"),
    [
        ("docker compose exec -T app sh -c 'npm test'", ["npm test"]),
        ("cd api && bash -c 'npm test'", ["cd api npm test"]),
        ("npm run build && bash -c 'npm test'", ["npm build", "npm test"]),
        (
            "bash -c 'npm run build && npm test' && npm run lint",
            ["npm build", "npm lint", "npm test"],
        ),
    ],
)
def test_a_script_that_ends_the_line_gives_its_code(command: str, checks: list[str]) -> None:
    assert _said(command, 0) == {PASSED: checks}
    assert _said(command, 1) == {FAILED: checks}


def test_a_folder_inside_a_script_ends_with_it() -> None:
    line = read_line("bash -c 'cd api && npm test'; npm run lint")
    assert line is not None
    assert line.names == {("cd", "api", "npm", "test"), ("npm", "lint")}


def test_a_script_under_a_time_limit_ran_out_of_time() -> None:
    line = read_line("date; timeout 5 bash -c 'npm test'")
    assert line is not None
    assert line.read(124).unended == {("npm", "test")}


@pytest.mark.parametrize(
    "command",
    [
        "dir=$(mktemp -d)",
        "V=$(node -p \"require('./package.json').version\")",
        "kill $(lsof -t -i:3000)",
        'echo "$(cat <<EOF\nnpm test\nEOF\n)"',
        "echo '$(npm test)'",
        'grep "npm test" README.md',
    ],
)
def test_a_value_that_is_only_fetched_is_no_check(command: str) -> None:
    assert read_line(command) is None


@pytest.mark.parametrize(
    ("command", "name"),
    [
        ("bundle exec rspec", "rspec"),
        ("bundle exec rails test", "rails test"),
        ("docker exec web pytest -q", "pytest"),
        ("docker exec -it -e CI=1 -w /app web npm test", "npm test"),
        ("docker compose exec -T web pytest", "pytest"),
        ("docker compose -f dev.yml exec -T --user me web npm run lint", "npm lint"),
        ("docker compose run --rm web pytest", "pytest"),
        ("docker compose run --rm -e CI=1 web npm test", "npm test"),
        ("docker-compose exec web pytest", "pytest"),
        ("pnpm exec vitest run", "vitest run"),
        ("pnpm --filter web exec vitest run", "vitest run"),
        ("npm exec vitest run", "vitest run"),
        ("npm exec --yes -- vitest run", "vitest run"),
        ("npx --yes vitest run", "vitest run"),
        ("coverage run -m pytest", "pytest"),
        ("coverage run --branch --source app -m pytest", "pytest"),
        ("python -m coverage run -m pytest", "pytest"),
        ("coverage run manage.py test", "python manage.py test"),
        ("cross-env CI=1 NODE_ENV=test npm test", "npm test"),
        ("npx cross-env CI=1 jest", "jest"),
        ("npm t", "npm test"),
        ("npm tst", "npm test"),
        ("npm --silent t", "npm test"),
        ("uv run --frozen --with rich pytest", "pytest"),
        ("uv run -m pytest", "pytest"),
    ],
)
def test_a_test_run_behind_a_wrapper(command: str, name: str) -> None:
    assert _said(command, 0) == {PASSED: [name]}
    assert _said(command, 1) == {FAILED: [name]}
    line = read_line(f"{command} 2>&1 | tail -15")
    assert line is not None
    # Plainly a check: a hidden result of it is one the ending has to name.
    assert line.read(0).hidden == line.plain == {tuple(name.split(" "))}


def test_a_service_named_for_what_it_does() -> None:
    line = read_line("docker compose run --rm test | tail")
    assert line is not None and line.plain == line.names


@pytest.mark.parametrize(
    "command",
    [
        "docker exec web ls -la",
        "docker compose exec db ps aux",
        "npm run t -- --version",
        "pnpm exec tsc --version",
        "bundle exec rspec --version",
    ],
)
def test_a_wrapper_does_not_make_a_look_a_check(command: str) -> None:
    line = read_line(command)
    assert line is None or not line.plain


@pytest.mark.parametrize(
    "command",
    ["R=$(npm test 2>&1)", "R=`npm test 2>&1`", "(npm test 2>&1)", "R=$(npm test 2>/dev/null)"],
)
def test_reading_what_was_printed_changes_no_file(command: str, tmp_path: Path) -> None:
    assert not writes_workspace_files(command, tmp_path)
    assert writes_workspace_files(command.replace("test ", "test > out.txt "), tmp_path)


# ── How the job ends ─────────────────────────────────────────────────────


@pytest.fixture
async def chat(project: Path) -> AsyncIterator[Chat]:
    (project / "test.code").write_text("1", encoding="utf-8")
    for name in ("bundle", "docker", "pnpm", "coverage", "rspec"):
        program = project.parent / "bin" / name
        program.write_text("#!/bin/sh\necho '1 example, 1 failure'\nexit 1\n", encoding="utf-8")
        program.chmod(0o755)
    chat = Chat(project)
    yield chat
    await chat.close()


@pytest.mark.parametrize(
    "command",
    [
        'R=$(npm test 2>&1); echo "$R" | tail -3',
        'R=`npm test 2>&1`; echo "$R" | tail -3',
        'echo "$(npm test 2>&1 | tail -4)"',
        "npm t 2>&1 | tail -12",
        "bundle exec rspec 2>&1 | tail -15",
        "docker exec web pytest -q 2>&1 | tail -15",
        "docker compose exec -T web pytest 2>&1 | tail -15",
        "docker compose run --rm web pytest 2>&1 | tail -15",
        "docker compose run --rm test 2>&1 | tail -15",
        "pnpm exec vitest run 2>&1 | tail -15",
        "coverage run -m pytest 2>&1 | tail -15",
    ],
)
async def test_a_failure_nobody_was_told_of_is_not_checked(chat: Chat, command: str) -> None:
    ran = [shell(BUILD), shell(command)]
    job = [listed(("Fix the cart", "in_progress"), goal=GOAL), write(), *ran]
    done = listed(("Fix the cart", "done"), goal=GOAL)
    ended = await chat.send("Fix the cart.", *job, done, say("Fixed."), *ran, say("Fine."))
    assert (ended.outcome, named(ended)) == ("unchecked", [("unsettled", command)])


async def test_an_assignment_that_failed_is_a_failed_check(chat: Chat) -> None:
    command = "R=$(npm test 2>&1)"
    ran = [shell(BUILD), shell(command)]
    job = [listed(("Fix the cart", "in_progress"), goal=GOAL), write(), *ran]
    done = listed(("Fix the cart", "done"), goal=GOAL)
    ended = await chat.send("Fix the cart.", *job, done, say("Fixed."), *ran, say("Fine."))
    assert ended.outcome == "needs_you"
    assert command in [text for _, text in named(ended)]
    # Nor is the model told that it changed files that way.
    assert "changed workspace files" not in chat.said()


# ── A script that only its file name calls a check ───────────────────────

SCRIPT = "python3 scripts/build_price_table.py | tail -3"
BOTH = "npm run lint | tail; bash check_format.sh | tail"


def _left(tmp_path: Path, *ran: tuple[str, int]) -> list[str]:
    """What the commands *ran*, each with its exit code, leave open."""
    work = JobChecks(Session(str(tmp_path)))
    for command, code in ran:
        ended = ToolResult("1", "shell", "success", f"exit code: {code}")
        work.track([("shell", {"command": command}, ended)], tmp_path)
    return [check.command for check in work.left]


@pytest.mark.parametrize(
    ("ran", "left"),
    [
        ([(SCRIPT, 0)], [SCRIPT]),
        ([(SCRIPT, 0), ("npm test", 0)], []),
        ([(f"{SCRIPT}; npm test", 0)], []),
        # It ran after the pass, or what passed is no more than a name either.
        ([("npm test", 0), (SCRIPT, 0)], [SCRIPT]),
        ([(f"npm test && {SCRIPT}", 0)], [f"npm test && {SCRIPT}"]),
        ([(SCRIPT, 0), ("bash check_format.sh", 0)], [SCRIPT]),
        ([(SCRIPT, 0), ("python3 show.py", 0)], [SCRIPT]),
        # A check that failed, and one that says so in more than a name, need their own.
        ([("bash run_tests.sh", 1), ("npm test", 0)], ["bash run_tests.sh"]),
        ([("npm run lint | tail", 0), ("npm test", 0)], ["npm run lint | tail"]),
        ([(BOTH, 0), ("npm test", 0)], [BOTH]),
    ],
)  # fmt: skip
def test_a_script_named_like_a_check_is_settled_by_a_plain_one(
    tmp_path: Path, ran: list[tuple[str, int]], left: list[str]
) -> None:
    assert _left(tmp_path, *ran) == left


async def test_a_script_named_like_a_check_does_not_mark_the_job(chat: Chat) -> None:
    root = Path(chat.session.workspace_path or "")
    (root / "test.code").write_text("0", encoding="utf-8")
    (root / "build_prices.sh").write_text("echo '100 -> 119'\n", encoding="utf-8")
    command = "sh build_prices.sh | tail -3"
    job = [listed(("Fix the cart", "in_progress"), goal=GOAL), write(), shell(command)]
    done = listed(("Fix the cart", "done"), goal=GOAL)
    test = shell("npm test")
    ended = await chat.send("Fix it.", *job, test, done, say("Fixed."), test, say("Fine."))
    assert (ended.outcome, named(ended)) == ("checked", [])


async def test_a_script_from_the_last_job_is_settled_by_a_plain_check(chat: Chat) -> None:
    root = Path(chat.session.workspace_path or "")
    (root / "test.code").write_text("0", encoding="utf-8")
    (root / "build_prices.sh").write_text("echo '100 -> 119'\n", encoding="utf-8")
    command = "sh build_prices.sh | tail -3"
    job = [listed(("Fix the cart", "in_progress"), goal=GOAL), write(), shell(command)]
    done = listed(("Fix the cart", "done"), goal=GOAL)
    ended = await chat.send("Fix it.", *job, done, say("Fixed."), shell(command), say("Fine."))
    assert (ended.outcome, named(ended)) == ("unchecked", [("unsettled", command)])
    again = [listed(("Fix the page", "in_progress"), goal="The page works"), write("page.py")]
    done = listed(("Fix the page", "done"), goal="The page works")
    test = shell("npm test")
    ended = await chat.send("Now the page.", *again, test, done, say("Fixed."), test, say("Fine."))
    assert (ended.outcome, named(ended), ended.before) == ("checked", [], [])
