"""Which commands plainly test, build, lint or type-check (TD-5521)."""

from __future__ import annotations

import sys

import pytest

from tstd.check_commands import read_line
from tstd.plain_checks import kinds_of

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
        "npm run ci",
        "make ci",
        "npm run validate",
        "terraform validate",
        "go vet ./...",
        "cargo nextest run",
        "python3 check_invoice.py",
        "bash run_tests.sh",
        "./scripts/smoke-test.sh",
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
        "python3 scripts/seed_test_data.py",
        "node tools/make-check-list.js",
        "./load_test_users.sh",
        "conda list pytest",
        "docker run --rm node:20 node server.js",
        "docker run --name test postgres:16",
        "docker run --name pytest -d web:dev",
        "docker run -d --name jest web",
        "kubectl exec pytest -- ls",
        "kubectl exec test-pod -- ls /tests",
        "uvx cowsay test",
        # Alone they start nothing.
        "uvx",
        "bunx",
        "dotenv",
        "xvfb-run",
        "docker run",
        "docker run --entrypoint",
    ],
)
def test_not_plainly_a_check(command: str) -> None:
    """A line that shows something may be cut short with ``head`` and nobody asks."""
    line = read_line(command)
    assert line is not None
    assert not line.plain


@pytest.mark.parametrize(
    ("command", "same"),
    [
        ("xvfb-run -a npm test", "npm test"),
        ("xvfb-run --server-args='-screen 0 1280x720x24' npx playwright test", "playwright test"),
        ("npm it", "npm test"),
        ("yarn exec jest", "jest"),
        ("yarn exec -- jest", "jest"),
        ("conda run -n web pytest", "pytest"),
        ("conda run --no-capture-output -n web python -m pytest", "pytest"),
        ("dotenv -- npm test", "npm test"),
        ("dotenv -e .env.test -- npm test", "npm test"),
        ("doppler run -- npm test", "npm test"),
        ("doppler run -p site -c dev -- npm test", "npm test"),
        ("kubectl exec deploy/web -c app -- npm test", "npm test"),
        ("docker run --rm -v $PWD:/app -w /app node:20 npm test", "npm test"),
        ("docker run --rm -it --network host web:dev sh -c 'npm test'", "npm test"),
        ("podman run --rm web pytest", "pytest"),
        # The image is no part of the command, whatever its name.
        ("docker run --rm node npm test", "npm test"),
        ("docker run --rm -e CI=1 -w /app node npx jest", "jest"),
        ("docker run -it -p8080:80 python pytest", "pytest"),
        ("docker run --rm deno deno test", "deno test"),
        ("docker run --rm -- node npm test", "npm test"),
        ("docker run --rm --entrypoint pytest web -q", "pytest -q"),
        ("docker run --entrypoint=sh web -c 'npm test'", "npm test"),
        ("docker run --entrypoint '' web pytest", "pytest"),
        ("podman exec web pytest", "pytest"),
        ('eval "npm test"', "npm test"),
        ("eval npm test", "npm test"),
        ("uvx pytest", "pytest"),
        ("uvx --with pytest-cov pytest", "pytest"),
        ("uv tool run ruff check .", "ruff check ."),
        # Nobody listed this one; what follows its `--` is a check all the same.
        ("chamber exec web -- npm test", "npm test"),
    ],
)
def test_a_check_behind_what_starts_it(command: str, same: str) -> None:
    """However it was started: its exit code can be hidden, and it can pass later."""
    line, bare = read_line(command), read_line(same)
    assert line is not None and bare is not None
    assert line.names == bare.names
    assert line.plain == line.names
    hidden = read_line(f"{command} | tail -3")
    assert hidden is not None and hidden.read(0).hidden == bare.names


@pytest.mark.parametrize(
    ("command", "by_name"),
    [
        ("python3 scripts/build_price_table.py", True),
        ("python3 -u check_invoice.py --month 12", True),
        ("bash run_tests.sh", True),
        ("./scripts/smoke-test.sh", True),
        ("./check", True),
        ("npm test", False),
        ("node_modules/.bin/eslint src", False),
        ("ansible-lint site.yml", False),
        ("python3 tests/run_tests.py", False),
        ("python3 test_site.py test", False),
        ("./build.sh --check", False),
        ("python3 show.py", False),
    ],
)
def test_a_script_known_by_its_file_name_alone(command: str, by_name: bool) -> None:
    line = read_line(command)
    assert line is not None
    assert line.by_name == (line.names if by_name else frozenset())


@pytest.mark.parametrize(
    ("command", "kinds"),
    [
        ("npm test", {"test"}),
        ("npm run test:lint", {"test", "lint"}),
        ("pnpm run lint", {"lint"}),
        ("ruff check src", {"lint"}),
        ("npm run type-check", {"typecheck"}),
        ("mypy src", {"typecheck"}),
        ("vite build", {"build"}),
        ("make", {"build"}),
        ("make test", {"test"}),
        ("python tools/check_page.py", set()),
        ("npm run latest", set()),
    ],
)
def test_the_kind_of_a_check(command: str, kinds: set[str]) -> None:
    """What a message calls it: "the lint", "los tests"."""
    assert kinds_of(command.split()) == kinds
