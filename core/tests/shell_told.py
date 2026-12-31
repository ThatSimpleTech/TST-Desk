"""Whether the shell says how each check of a line ended (:mod:`tstd.shell_watch`, TD-5590).

It does where bash 5 runs the commands. Where none does, as on Windows or a new Mac, the app
has the line's own code and what the line printed. A test whose ending differs runs both ways.
"""

from __future__ import annotations

import shutil
import subprocess
import sys

import pytest


def _has_bash_5() -> bool:
    bash = shutil.which("bash") if sys.platform != "win32" else None
    if bash is None:
        return False
    asked = subprocess.run([bash, "-c", "((BASH_VERSINFO[0] >= 5))"], capture_output=True)
    return asked.returncode == 0


HAS_BASH_5 = _has_bash_5()
needs_bash = pytest.mark.skipif(not HAS_BASH_5, reason="bash 5 says how the checks ended")
#: For ``@pytest.mark.parametrize("told", BOTH, indirect=True)``.
BOTH = [pytest.param(True, id="told", marks=needs_bash), pytest.param(False, id="not told")]


@pytest.fixture
def told(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> bool | None:
    """Whether the shell says it, None for as this computer has it."""
    says: bool | None = getattr(request, "param", None)
    if says is False:
        monkeypatch.setattr("tstd.shell_watch.watch_line", lambda *_: None)
    return says
