"""The packed engine outlives its own file (TD-5572)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ENTRY = Path(__file__).resolve().parent.parent / "scripts" / "tstd_sidecar_entry.py"

#: What PyInstaller's start leaves behind, with an archive of two modules, and
#: then what an update does to the file the engine runs from.
_PROGRAM = """
import os, runpy, sys
from pathlib import Path
import PyInstaller
from PyInstaller.archive.writers import ZlibArchiveWriter
sys.path.insert(0, str(Path(PyInstaller.__file__).parent / "loader"))
sys._MEIPASS = sys.argv[1]
import pyimod01_archive, pyimod02_importers

here = Path(sys.argv[1])
def pack(name, says):
    code = {m: compile(f"text = {says + m!r}", m, "exec") for m in ("early", "later")}
    ZlibArchiveWriter(str(here / name), [(m, f"{m}.py", "PYMODULE") for m in code], code_dict=code)
    return pyimod01_archive.ZlibArchiveReader(str(here / name))

def text(name):
    names = {}
    exec(archive.extract(name), names)
    return names["text"]

archive = pyimod02_importers.pyz_archive = pack("engine", "the engine's own ")
sys.frozen = True
if sys.argv[2] == "held":
    runpy.run_path(sys.argv[3])["hold_archive"]()
print(text("early"))
if sys.argv[4] == "replaced":
    pack("newer", "another " * 200)
    os.replace(here / "newer", here / "engine")
else:
    os.rename(here / "engine", here / "aside")
print(text("later"))
"""


@pytest.mark.skipif(sys.platform == "win32", reason="Windows locks a program that runs")
@pytest.mark.parametrize("fate", ["replaced", "moved"])
def test_an_import_after_an_update_is_read_from_the_old_file(tmp_path: Path, fate: str) -> None:
    pytest.importorskip("PyInstaller", reason="the packing tools are not installed")

    def run(how: str) -> subprocess.CompletedProcess[str]:
        folder = tmp_path / how
        folder.mkdir()
        argv = [sys.executable, "-c", _PROGRAM, str(folder), how, str(ENTRY), fate]
        return subprocess.run(argv, capture_output=True, text=True)

    assert run("held").stdout.splitlines() == ["the engine's own early", "the engine's own later"]
    # What this is for: PyInstaller alone opens the file by its path again.
    assert "the engine's own later" not in run("alone").stdout
