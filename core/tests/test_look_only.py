"""Commands that only look are no change to the work (TD-5524)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from tstd.look_only import looks_only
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
        ("cat /etc/os-release", True),
        ("ls -la ~", True),
        ("du -sh * | sort -h | tail -5", True),
        ("ps aux | grep node", True),
        ("date", True),
        ("hostname", True),
        ("systemctl status nginx", True),
        ("nvidia-smi --query-gpu=name --format=csv", True),
        # The same programs, or their pipes and words, that do more.
        ("", False),
        ("df -h > disk.txt", False),
        ("df $(rm page.py)", False),
        ("df -h && rm page.py", False),
        ("ls | xargs rm", False),
        ("cat a | tee b", False),
        ("command node build.js", False),
        ("pytest -v", False),
        ("date -s 12:00", False),
        ("hostname box", False),
        ("sort -o a a", False),
        ("nvidia-smi -pl 200", False),
        ("systemctl restart nginx", False),
        ("find . -delete", False),
        ("git commit -m x", False),
        ("bash setup.sh", False),
    ],
)
def test_what_only_looks(tmp_path: Path, command: str, looks: bool) -> None:
    assert looks_only(command) is looks
    assert is_change("shell", {"command": command}, tmp_path) is not looks
