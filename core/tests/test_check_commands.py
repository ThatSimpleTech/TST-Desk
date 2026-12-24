"""What a command line's exit code says about the work (TD-5520)."""

from __future__ import annotations

import sys

import pytest

from tstd.check_commands import changes_files, read_line

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX command lines")


@pytest.mark.parametrize(
    "command",
    [
        "",
        "mkdir -p dist",
        "git add -A && git commit -m done",
        "rm -rf build && cp a b",
        "echo done",
        "cat page.html",
        "sleep 2",
        "npm install",
        "python3 -m pip install -r requirements.txt",
        "df -h",
        "node --version",
        "X=1",
        "node server.js &",
        "cat > page.py <<'EOF'\nprint(1)\nEOF",
    ],
)
def test_a_line_with_no_check(command: str) -> None:
    assert read_line(command) is None


@pytest.mark.parametrize(
    ("command", "zero", "one"),
    [
        ("pytest -q", True, False),
        ("cd app && npm test", True, False),
        ("npm run lint && npm run build", True, False),
        ("npm install && npm test", True, False),
        ("pytest > log.txt 2>&1", True, False),
        ("pytest || exit 1", True, False),
        ("npm test || exit 1; npm run build || exit 1", True, False),
        ("set -e; npm test; npm run build", True, False),
        ("set -o pipefail; pytest | tail -5", True, False),
        ("node server.js & sleep 2; curl -sf localhost:3000", True, False),
        ("for f in *.js; do node --check $f || exit 1; done", True, False),
        ("cat data.json | python check.py", True, False),
        ('bash -c "pytest"', True, False),
        # The exit code is another command's.
        ("pytest | tail -5", None, None),
        ("pytest 2>&1 | grep -c FAILED", None, None),
        ("(cd app && npm test) | tail", None, None),
        ('bash -c "pytest | tail"', None, None),
        ("pytest; echo done", None, None),
        ("pytest > log; tail log", None, None),
        ("for f in *.js; do node --check $f; done", None, None),
        ("if pytest; then echo ok; else echo no; fi", None, None),
        ("echo $((1+2)); pytest | tail -3", None, None),
        # A failure is the check's own; a pass may be what followed it.
        ("pytest || true", None, False),
        ("npm test; npm run build", None, False),
    ],
)
def test_what_an_exit_code_says(command: str, zero: bool | None, one: bool | None) -> None:
    line = read_line(command)
    assert line is not None
    assert (line.passed(0), line.passed(1)) == (zero, one)
    assert line.passed(None) is None


@pytest.mark.parametrize(
    ("first", "again", "same"),
    [
        ("pytest", "cd . && uv run pytest -q 2>&1", True),
        ("npm run test", "npm test", True),
        ("python -m pytest tests", "timeout 60 python3 -m pytest -x tests", True),
        ("pytest | tail -5", "pytest", True),
        ("npm test", "npm run build", False),
        ("pytest", "pytest tests/test_page.py", False),
        ("curl -f localhost", "curl localhost", False),
        ("python - <<'EOF'\nprint(1)\nEOF", "python - <<'EOF'\nprint(2)\nEOF", False),
    ],
)
def test_the_same_check_however_it_is_written(first: str, again: str, same: bool) -> None:
    one, two = read_line(first), read_line(again)
    assert one is not None and two is not None
    assert (one.names == two.names) is same


@pytest.mark.parametrize(
    ("command", "changes"),
    [
        ("sed -i 's/a/b/' page.html", True),
        ("cat > page.py <<'EOF'\nprint(1)\nEOF", True),
        ("npm install left-pad", True),
        ("printf hi | tee page.txt", True),
        ("pytest | tee log.txt", False),
        ("pytest > log.txt", False),
        ("sed -n 1,5p page.html", False),
        ("mkdir -p dist", False),
        ("git commit -m done", False),
        ("ls 2>/dev/null", False),
    ],
)
def test_what_changes_files(command: str, changes: bool) -> None:
    assert changes_files(command) is changes
