"""Commands that only look are no change to the work (TD-5524)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from tstd.look_only import looks_only
from tstd.shell_edits import shell_edits
from tstd.work_checks import is_change

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX command lines")


@pytest.mark.parametrize(
    ("command", "looks"),
    [
        ("df -h", True),
        ("df -h / 2>/dev/null", True),
        ("uname -a", True),
        ("which node", True),
        ("command -v node", True),
        ("id", True),
        ("node --version && npm -v", True),
        ("python3 -V", True),
        ("cat /etc/os-release", True),
        ("ls -la ~", True),
        ("du -sh * | sort -h | tail -5", True),
        ("ps aux | grep node", True),
        ("date", True),
        ("hostname", True),
        ("systemctl status nginx", True),
        ("date -u +%F", True),
        ("date -Iseconds", True),
        ("date -d 20261224 +%s", True),
        ("sort -t, -k2 -nu names.txt", True),
        ("journalctl --system -u nginx --since today", True),
        ("nvidia-smi -L", True),
        ("nvidia-smi", True),
        ("ls 2>&1 >/dev/null", True),
        ("echo 'a>b' \"c > d\" e\\>f", True),
        ("grep -c '->' $(ls a.py 2>/dev/null)", True),
        ("wc -l <names.txt", True),
        ("nvidia-smi --query-gpu=name --format=csv", True),
        # TD-5551: `$( … )` in double quotes begins quotes of its own.
        ('echo "last: $(git log -1 --format="%h > %s")"', True),
        ('echo "$(grep -rn "<div>" ui | wc -l) divs"', True),
        ('echo "$(grep -c "a > \\"b\\"" "$(ls "x > y")") hits"', True),
        ('echo "$(date)" > notes.txt', False),
        ('echo "$(date "+%F > %T")">notes.txt', False),
        ('echo "$(date "+%F" > notes.txt)"', False),
        # The same programs, or their pipes and words, that do more.
        ("", False),
        # A redirect to a file, with a space or without one.
        ("df -h > disk.txt", False),
        ("df -h>disk.txt", False),
        ("echo '<h1>Hi</h1>'>index.html", False),
        ("printf 'x=1'>>app.py", False),
        ("cat names.txt>copy.txt", False),
        ("cat <<EOF>index.html\n<h1>Hi</h1>\nEOF", False),
        ("ls 2>&1>list.txt", False),
        ("ls 2>errors.txt", False),
        ("echo hi &>f", False),
        ("echo hi >& f", False),
        ("echo hi > 1", False),
        ("echo $(cat a>b)", False),
        ("df $(rm page.py)", False),
        ("df -h && rm page.py", False),
        ("ls | xargs rm", False),
        ("cat a | tee b", False),
        ("command node build.js", False),
        ("pytest -v", False),
        ("ctest -V", False),
        ("date -s 12:00", False),
        ("hostname box", False),
        ("sort -o a a", False),
        ("nvidia-smi -pl 200", False),
        ("nvidia-smi -L -pl 200", False),
        ("nvidia-smi -q -f out.txt", False),
        # An option joined to others or cut short, a date to set, and the word "version".
        ("sort -uo names.txt names.txt", False),
        ("sort --outp=a a", False),
        ("date -us 12:00", False),
        ("date 122409002026", False),
        ("date -u 122409002026", False),
        ("rm version", False),
        ("touch version", False),
        ("make version", False),
        ("echo 2.0 | tee version", False),
        ("./deploy.sh version", False),
        # What runs is in the wrapper's options.
        ('env -S "rm a"', False),
        ("sudo -s", False),
        ("systemctl restart nginx", False),
        ("find . -delete", False),
        ("git commit -m x", False),
        ("bash setup.sh", False),
    ],
)
def test_what_only_looks(tmp_path: Path, command: str, looks: bool) -> None:
    assert looks_only(command) is looks
    assert is_change("shell", {"command": command}, tmp_path) is not looks


@pytest.mark.parametrize(
    ("command", "places"),
    [
        ("ls", ["."]),
        ("ls -la out docs", ["out", "docs"]),
        ("cat a.md | head -n 5", ["a.md"]),
        ("tail -n 20 a.md", ["a.md"]),
        ("grep -rn 'x y' .", ["."]),
        ("grep -rn x", ["."]),
        ("grep -e x -e y a.md", ["a.md"]),
        ("grep -A 3 x a.md", ["a.md"]),
        ("find out docs -name '*.md'", ["out", "docs"]),
        ("cd docs && ls && cat ../a.md", ["docs/.", "docs/../a.md"]),
        ("git diff", ["."]),
        ("git diff HEAD~1", ["."]),
        ("git diff main..dev", ["."]),
        ("git diff v1.2 b.md", ["b.md"]),
        ("git show HEAD~1:docs/b.md", ["docs/b.md"]),
        ("git diff main -- src", ["src"]),
        ("git log --oneline", []),
        ("date; pwd; echo a.md", []),
        ("sed -i s/a/b/ a.md && cat a.md", ["a.md"]),
        ("cat a.md && sed -i s/a/b/ a.md", []),
    ],
)
def test_what_a_command_looks_at(tmp_path: Path, command: str, places: list[str]) -> None:
    assert list(shell_edits(command, tmp_path).looks) == places


@pytest.mark.parametrize(
    ("command", "quiet"),
    [
        ("grep -q x a.md", True),
        ("grep -q x a.md && grep -q y b.md", True),
        ("grep -q x a.md || true", False),
        ("grep x a.md", False),
        ("ls a.md", False),
    ],
)
def test_whose_exit_code_says_what_was_found(tmp_path: Path, command: str, quiet: bool) -> None:
    assert shell_edits(command, tmp_path).quiet == quiet
