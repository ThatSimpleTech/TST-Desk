"""Which commands plainly test, build, lint or type-check (TD-5521)."""

from __future__ import annotations

import sys

import pytest

from tstd.check_commands import read_line

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX command lines")


@pytest.mark.parametrize(
    "command",
    [
        "npm test",
        "npm run build:prod",
        "npm --prefix api test",
        "yarn workspace web test",
        "pytest tests/unit",
        "uv run mypy --strict src",
        "python3 -m unittest",
        "python -m build",
        "npx tsc --noEmit",
        "npx vue-tsc",
        "npx playwright test",
        "node --test",
        "node test.js",
        "node scripts/runTests.mjs",
        "python tests/run.py",
        "python manage.py test",
        "bash scripts/check-all.sh",
        "./run-tests.sh",
        "make",
        "make -C api test",
        "cargo clippy",
        "go test ./...",
        "./gradlew check",
        "mvn verify",
        "ruff check .",
        "prettier --check .",
        "golangci-lint run",
        "docker build .",
        "docker compose build web",
    ],
)
def test_plainly_a_check(command: str) -> None:
    line = read_line(command)
    assert line is not None
    assert line.plain == line.names


@pytest.mark.parametrize(
    "command",
    [
        "python show.py",
        "node build/index.js",
        "node server.js",
        "npm start",
        "npm run dev",
        "npx tsc --watch",
        "make help",
        "curl -s localhost:3000/test",
        "psql test",
        "psql -c 'select * from test'",
        "sqlite3 test.db .schema",
        "python -c \"print('test')\"",
        "node latest.js",
        "python inspect.py",
        "jq .build package.json",
        "test -f dist/app.js",
        "diff a.txt b.txt",
        "ssh test uptime",
    ],
)
def test_not_plainly_a_check(command: str) -> None:
    """A line that shows something may be cut short with ``head`` and nobody asks."""
    line = read_line(command)
    assert line is not None
    assert not line.plain
