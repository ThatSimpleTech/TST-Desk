"""Whether a check can still be run (TD-5521)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from tstd.check_commands import NOT_FOUND
from tstd.checks_gone import checks_gone

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX command lines")

FAILED = "exited with code 1"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A project with a test script and a check in ``tools``."""
    package = {"scripts": {"test": "jest", "build": "vite build"}}
    (tmp_path / "package.json").write_text(json.dumps(package), encoding="utf-8")
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools" / "check_page.py").write_text("", encoding="utf-8")
    (tmp_path / "tools" / "check_all.mjs").write_text("", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "run.js").write_text("", encoding="utf-8")
    (tmp_path / "tests" / "test_here.py").write_text("", encoding="utf-8")
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "package.json").write_text('{"name": "web"}', encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize(
    ("command", "output"),
    [
        ("npm run typecheck", 'npm error Missing script: "typecheck"'),
        # The project says it, whatever its last run printed.
        ("npm run lint", ""),
        ("yarn test:e2e", ""),
        ("bun run test:e2e", ""),
        ("cd web && npm test", ""),
        ("cd shop && npm test", ""),
        ("python tests/check_total.py", ""),
        ("python tests/check_total", ""),
        ("bash tools/check_links", ""),
        ("./run_tests.sh", ""),
        ("python -m pytest", "/usr/bin/python: No module named pytest"),
        ("make check", "make: *** No rule to make target 'check'.  Stop."),
        ("uv run python -m mypy src", "/work/.venv/bin/python3: No module named mypy"),
        ("no-such-linter-here src", "sh: 1: no-such-linter-here: not found"),
    ],
)
def test_a_check_that_can_no_longer_be_run(command: str, output: str, root: Path) -> None:
    assert len(checks_gone(command, FAILED, output, root)) == 1


OLD = "tests/test_old.py"


@pytest.mark.parametrize(
    "command",
    [
        f"pytest {OLD} -q",
        f"python3 -m pytest -x --tb=short {OLD}::test_a",
        f"pytest --lf --disable-warnings {OLD}",
        f"PYTHONPATH=. pytest {OLD}",
        "PYTHONPATH=src python3 tests/check_old.py",
        f"uv run pytest tests/test_here.py {OLD}",
        "pytest tests/unit",
        f"python3 -m unittest {OLD}",
        "python3 -m unittest -v tests.test_old",
        "python3 -m unittest tests.test_old.Total.test_tax",
        "cd web && python3 -m unittest test_old.Total",
        "node --test tests/old.test.js",
        "node --import tsx --test --test-reporter=spec tests/run.js tests/old.test.ts",
        "node --test --experimental-strip-types tests/old.test.ts",
        f"pytest {OLD} 2>&1 | tail -3",
    ],
)
def test_a_test_file_that_is_gone(command: str, root: Path) -> None:
    assert len(checks_gone(command, FAILED, "1 failed", root)) == 1


@pytest.mark.parametrize(
    "command",
    [
        "pytest tests/test_here.py::test_a",
        f"pytest --ignore {OLD}",
        "pytest -k test_old.py -m slow",
        "pytest -c conf/pytest.ini -o log_file=run/all.log -p my.plugin tests/test_here.py",
        "python3 -m unittest tests.test_here.Here.test_a",
        "python3 -m unittest -k test_old tests.test_here",
        "python3 -m unittest discover -s tests -p 'old_*.py'",
        "node --test",
        "node --test 'tests/**/*.test.js'",
        "node -r dotenv/config --test tests/run.js",
        "node --test --experimental-loader ./load.mjs tests/run.js",
        "pytest --no-header --junitxml out/report.xml tests/test_here.py",
        # Python finds it in another folder.
        "python3 -m unittest shop.tests.test_old",
        "PYTHONPATH=src python3 -m unittest test_old",
        # Nor are these the files of this folder.
        f"uv run --directory ../api pytest {OLD}",
        f"docker compose exec -T app pytest {OLD}",
        f"docker compose exec app sh -c 'cd /srv && pytest {OLD}'",
        "kubectl exec web -- python3 tools/check_old.py",
        "docker exec web npm run lint",
        "cargo test --test tests/old.rs",
    ],
)
def test_a_test_file_that_is_there_or_elsewhere(command: str, root: Path) -> None:
    assert checks_gone(command, FAILED, "1 failed", root) == frozenset()


def test_a_program_that_was_not_found(root: Path) -> None:
    """Unless the computer has it by now."""
    assert checks_gone("no-such-linter-here src", NOT_FOUND, "", root)
    assert not checks_gone("make lint", NOT_FOUND, "", root)


@pytest.mark.parametrize(
    ("command", "output"),
    [
        ("npm test", "1 failing"),
        ("npm run build", "error TS2322"),
        # Another folder's scripts, which are not looked up.
        ("npm test --prefix ../api", ""),
        ("npm --workspace api run lint", ""),
        # yarn starts the program of that name, npm audit is npm's own.
        ("yarn jest", ""),
        ("npm audit", "3 vulnerabilities"),
        ("python tools/check_page.py", "Traceback"),
        ("python $TOOLS/check_all.py", ""),
        # The project's own code lacks a module, not the check.
        ("python -m pytest", "E   ModuleNotFoundError: No module named 'requests'"),
        ("make check", "1 test failed"),
        ("pytest", "sh: 1: jq: not found"),
        # A test of the project started another Python, which lacks it.
        ("pytest", "ModuleNotFoundError: No module named 'pytest'"),
        # A command of the program itself, or a file named without its ending.
        ("deno test", "error: Test failed"),
        ("node tests/run", "AssertionError"),
        ("node tools/check_all", "AssertionError"),
        ("bun test", "1 fail"),
    ],
)
def test_a_check_that_can_run_and_fails(command: str, output: str, root: Path) -> None:
    assert checks_gone(command, FAILED, output, root) == frozenset()


def test_bun_has_a_test_command_of_its_own(root: Path) -> None:
    (root / "package.json").write_text('{"scripts": {}}', encoding="utf-8")
    assert not checks_gone("bun test", FAILED, "1 fail", root)
    # The files whose name has "run" in it.
    assert not checks_gone("bun test run", FAILED, "1 fail", root)
    assert checks_gone("bun run test", FAILED, "", root)


@pytest.mark.parametrize(
    ("command", "program"),
    [
        ("python tools/check_page.py", "python"),
        ("node --test", "node"),
        ("xvfb-run npm test", "xvfb-run"),
        ("docker run --rm node npm test", "docker"),
    ],
)
def test_what_starts_the_check_was_not_found(
    command: str, program: str, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The interpreter, or the program that was to run the check in its place."""
    there: set[str] = set()
    monkeypatch.setattr("tstd.checks_gone.shutil.which", lambda name: name in there or None)
    assert checks_gone(command, NOT_FOUND, "", root)
    assert checks_gone(command, FAILED, f"sh: 1: {program}: not found", root)
    assert not checks_gone(command, FAILED, "1 failing", root)
    there.add(program)
    assert not checks_gone(command, FAILED, f"sh: 1: {program}: not found", root)


def test_only_the_part_that_is_gone(root: Path) -> None:
    gone = checks_gone("npm run lint; npm test", FAILED, "1 failing", root)
    assert len(gone) == 1
    assert "lint" in str(gone)


def test_a_script_that_is_there_again(root: Path) -> None:
    assert checks_gone("npm run lint", FAILED, "", root)
    (root / "package.json").write_text('{"scripts": {"lint": "eslint"}}', encoding="utf-8")
    assert not checks_gone("npm run lint", FAILED, 'Missing script: "lint"', root)


def test_nothing_is_said_without_a_folder_or_a_check(root: Path) -> None:
    assert not checks_gone("npm run lint", FAILED, "", None)
    assert not checks_gone("ls -la", FAILED, "", root)
