"""A command that names thousands of files, and what taking it in costs (TD-5521).

The engine reads every command on the one thread that serves all chats, so its work may
grow with the number of files and no faster.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from tstd import work_checks
from tstd.file_changes import FileChanges
from tstd.job_checks import JobChecks
from tstd.session import Session
from tstd.step_checks import StepChecks
from tstd.tools.results import ToolResult

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX command lines")

PASSED = ToolResult("1", "shell", "success", "exit code: 0")


class _Name(str):
    """A file's name, and below what a file holds, whose comparisons count as calls."""

    __slots__ = ()
    __hash__ = str.__hash__

    def __eq__(self, other: object) -> bool:
        return str.__eq__(self, other)


class _Holds(tuple[object, ...]):
    __slots__ = ()
    __hash__ = tuple.__hash__

    def __eq__(self, other: object) -> bool:
        return tuple.__eq__(self, other)

    def __ne__(self, other: object) -> bool:
        return tuple.__ne__(self, other)


async def _calls_to_take_in(root: Path, files: int) -> int:
    """How many function calls it takes to take in four commands that name *files* files."""
    source = root / "src"
    source.mkdir(parents=True)
    (root / "out").mkdir()
    changes, session = FileChanges(), Session(str(root))
    checks = [StepChecks(session, changes), JobChecks(session, changes)]
    calls = 0

    def count(frame: object, event: str, arg: object) -> None:
        nonlocal calls
        calls += event == "call"

    for name in (names := [f"{n}.py" for n in range(files)]):
        (source / name).write_text("a")
    # The files change, are written as they are, and come after a check that passed.
    for command, folder in (
        ("npm test", None),
        ("sed -i s/a/b/ src/*.py", source),
        ("sed -i s/a/b/ src/*.py", source),
        ("cp src/*.py out/", root / "out"),
    ):
        call = ("shell", {"command": command})
        await changes.before([call], root)
        for name in names if folder is not None else ():
            (folder / name).write_text("b")
        await changes.after([call])
        sys.setprofile(count)
        try:
            for check in checks:
                check.track([(*call, PASSED)], root)
        finally:
            sys.setprofile(None)
    named = "src/0.py, src/1.py, src/10.py, src/100.py, src/101.py"
    assert checks[1].changed_since_pass == f"{named} and {2 * files - 5} more"
    return calls


async def test_taking_in_a_command_grows_no_faster_than_its_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shown, state = work_checks.shown_file, FileChanges._state
    monkeypatch.setattr(work_checks, "shown_file", lambda file, root: _Name(shown(file, root)))
    monkeypatch.setattr(FileChanges, "_state", lambda self, path: _Holds(state(self, path) or ()))
    few = await _calls_to_take_in(tmp_path / "few", 150)
    many = await _calls_to_take_in(tmp_path / "many", 600)
    assert many < 5 * few  # four times the files
