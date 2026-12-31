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

from tests.chat_turns import GOAL, Chat, listed, met, named, say, shell, write
from tests.shell_told import BOTH, told
from tests.test_ending_table import BUILD, project
from tstd.check_commands import read_line
from tstd.job_checks import JobChecks
from tstd.session import Session
from tstd.tools.results import ToolResult
from tstd.tools.shell_writes import writes_workspace_files

__all__ = ["project", "told"]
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
        # A brace group in it ends where it ends, wherever the script runs.
        ("docker exec web bash -c 'npm test || { cat t.log; exit 1; }'; ls", "npm test"),
        ("docker compose exec -T app sh <<'SH'; ls\nnpm test || { exit 1; }\nSH", "npm test"),
        ("timeout 60 bash -c 'npm test || { cat t.log; exit 1; }'; ls", "npm test"),
        # The options of the shell in one word, with a value behind them.
        ("bash -euo pipefail -c 'npm test; ls' | tail", "npm test"),
        ("bash -O extglob -c 'npm test; ls'", "npm test"),
        ("docker exec web bash -eo pipefail -c 'npm test; ls'; ls", "npm test"),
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
        ("bash -ec 'npm test; ls'", ["npm test"]),
        ("set -e; sh -ec 'npm test; ls'", ["npm test"]),
        ("docker exec web bash -euo pipefail -c 'npm test | tail; ls'", ["npm test"]),
        ("set -o pipefail; bash -o pipefail -c 'npm test | tail'", ["npm test"]),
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
@pytest.mark.parametrize("told", BOTH, indirect=True)
async def test_a_failure_nobody_was_told_of_is_not_checked(
    chat: Chat, command: str, told: bool
) -> None:
    """Unless the shell tells of it: then the person is needed."""
    ran = [shell(BUILD), shell(command)]
    job = [listed(("Fix the cart", "in_progress"), goal=GOAL), write(), *ran]
    done = listed(("Fix the cart", "done"), goal=GOAL)
    ended = await chat.send("Fix the cart.", *job, done, say("Fixed."), *ran, say("Fine."))
    left = ("needs_you", [("check", command)]) if told else ("unchecked", [("unsettled", command)])
    assert (ended.outcome, named(ended)) == left


@pytest.mark.parametrize(
    "command",
    [
        'npm test 2>&1 | tail -5; echo "$((1+1))"',
        'fail=0; npm test || fail=$((fail+1)); echo "failed: $fail"',
        'npm test > t.log 2>&1; [[ $? -ne 0 && -n "$CI" ]] || cat t.log',
        "case x in x) npm test 2>&1 | tail -5;; esac",
    ],
)
@pytest.mark.parametrize("told", BOTH, indirect=True)
async def test_a_line_that_cannot_be_read_does_not_pass_the_job(
    chat: Chat, command: str, told: bool
) -> None:
    """Nothing but this line ran. The tests in it can still pass by themselves."""
    job = [listed(("Fix the cart", "in_progress"), goal=GOAL), write(), shell(command)]
    done = [listed(("Fix the cart", "done"), goal=GOAL), say("Fixed.")]
    ended = await chat.send("Fix the cart.", *job, *done, shell(command), *met("Fine.", 4))
    left = ("needs_you", [("check", command)]) if told else ("unchecked", [("unsettled", command)])
    assert (ended.outcome, named(ended)) == left
    (chat.root / "test.code").write_text("0", encoding="utf-8")
    ended = await chat.send("continue", write(), shell("npm test"), say("They pass."))
    assert (ended.outcome, named(ended)) == ("checked", [])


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

SCRIPT = "python3 scripts/check_invoice.py | tail -3"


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
        ([(SCRIPT, 0), ("npm run build", 0)], [SCRIPT]),
        ([(SCRIPT, 0), ("npm test", 0)], [SCRIPT]),
        ([("npm test", 0), (SCRIPT, 0)], [SCRIPT]),
        ([(f"{SCRIPT}; npm test", 0)], [f"{SCRIPT}; npm test"]),
        # It passed itself, or its name does not call it a check.
        ([(SCRIPT, 0), ("python3 scripts/check_invoice.py", 0)], []),
        ([("python3 seed_test_data.py | tail -3", 0), ("npm test", 0)], []),
    ],
)
def test_only_its_own_pass_settles_a_script(
    tmp_path: Path, ran: list[tuple[str, int]], left: list[str]
) -> None:
    assert _left(tmp_path, *ran) == left


@pytest.mark.parametrize("last", [BUILD, "python3 -m py_compile check_invoice.py"])
async def test_a_build_does_not_hide_the_tests_in_a_script(chat: Chat, last: str) -> None:
    """``echo "exit:$?"`` shows that they fail, and the job was "Done and checked"."""
    (chat.root / "check_invoice.py").write_text("raise SystemExit(1)\n", encoding="utf-8")
    command = 'python3 check_invoice.py; echo "exit:$?"'
    ran = [shell(command), shell(last)]
    job = [listed(("Fix the cart", "in_progress"), goal=GOAL), write(), *ran]
    done = listed(("Fix the cart", "done"), goal=GOAL)
    ended = await chat.send("Fix it.", *job, done, say("Fixed."), *ran, say("One still fails."))
    assert (ended.outcome, named(ended)) == ("unchecked", [("unsettled", command)])
