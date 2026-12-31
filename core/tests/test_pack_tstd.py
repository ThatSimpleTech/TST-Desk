"""What the packed engine's code leaves out, and what it keeps (TD-5572)."""

from __future__ import annotations

import dataclasses
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import pack_tstd

SOURCE = b'''"""About the module."""

from __future__ import annotations

import dataclasses


def told():
    """About the function."""
    "And a second text."
    return "kept"


async def only_told():
    """Nothing but this."""


@dataclasses.dataclass
class Told:
    """About the class."""

    size: Undefined = 1

    def method(self):
        """About the method."""
        assert self.size == 1, "still checked"
        return self.size


class Silent:
    pass
'''


def _run(code: Any) -> dict[str, Any]:
    names: dict[str, Any] = {"__name__": "packed"}
    exec(code, names)
    return names


@pytest.fixture
def packed(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setitem(sys.modules, "packed", type(sys)("packed"))
    return _run(pack_tstd.without_docstrings(SOURCE, "packed.py"))


def test_docstrings_are_left_out(packed: dict[str, Any]) -> None:
    assert packed.get("__doc__") is None
    assert packed["told"].__doc__ is None
    assert packed["only_told"].__doc__ is None
    assert packed["Told"].method.__doc__ is None
    assert packed["Silent"].__doc__ is None


def test_a_class_keeps_a_letter_so_that_dataclasses_writes_nothing(packed: dict[str, Any]) -> None:
    assert packed["Told"].__doc__ == "."
    assert dataclasses.is_dataclass(packed["Told"])


def test_the_code_does_what_it_did(packed: dict[str, Any]) -> None:
    assert packed["told"]() == "kept"
    assert packed["Told"]().method() == 1
    with pytest.raises(AssertionError, match="still checked") as failed:
        packed["Told"](size=2).method()
    assert (
        failed.traceback[-1].lineno + 1
        == SOURCE.split(b"\n").index(b'        assert self.size == 1, "still checked"') + 1
    )


def test_the_tools_descriptions_stay(tmp_path: Path) -> None:
    file = tmp_path / "server.py"
    file.write_bytes(SOURCE)
    names = ["mcp.server", "mcp_types", "tst_cu_mcp.server", "tstd.server"]
    before = {name: compile(SOURCE, str(file), "exec", dont_inherit=True) for name in names}
    after = pack_tstd.lighter([(name, str(file), "PYMODULE") for name in names], before)
    changed = [name for name in names if after[name] is not before[name]]
    assert changed == ["tstd.server"]
