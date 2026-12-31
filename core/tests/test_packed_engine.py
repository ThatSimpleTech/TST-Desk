"""The packed engine outlives its own files (TD-5572)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ENTRY = Path(__file__).resolve().parent.parent / "scripts" / "tstd_sidecar_entry.py"

#: What PyInstaller's start leaves behind, with two modules in the program's
#: archive and two in Python's own, and then what an update does to the files.
_PROGRAM = """
import os, runpy, sys, zipfile
from pathlib import Path
import PyInstaller
from PyInstaller.archive.writers import ZlibArchiveWriter
sys.path.insert(0, str(Path(PyInstaller.__file__).parent / "loader"))
sys._MEIPASS = sys.argv[1]
import pyimod01_archive, pyimod02_importers

here, how, entry, fate = Path(sys.argv[1]), *sys.argv[2:]
def pack(name, says):
    code = {m: compile(f"text = {says + m!r}", m, "exec") for m in ("early", "later")}
    files = [(m, f"{m}.py", "PYMODULE") for m in code]
    ZlibArchiveWriter(str(here / name), files, code_dict=code)
    with zipfile.ZipFile(here / f"{name}.zip", "w") as z:
        for m in code:
            z.writestr(f"zip_{m}.py", f"text = {says + 'zip ' + m!r}")
            z.writestr(f"folder_{m}/__init__.py", "")
            z.writestr(f"folder_{m}/zip_inner.py", "")

def show(name):
    names = {}
    exec(pyimod02_importers.pyz_archive.extract(name), names)
    print(names["text"])
    print(__import__(f"zip_{name}").text)

pack("engine", "own ")
pyimod02_importers.pyz_archive = pyimod01_archive.ZlibArchiveReader(str(here / "engine"))
sys.path.insert(0, str(here / "engine.zip"))
show("early")
import folder_early.zip_inner
sys.frozen = True
opened = len(os.listdir("/proc/self/fd"))
if how == "held":
    runpy.run_path(entry)["hold_files"]()
    assert len(os.listdir("/proc/self/fd")) == opened + 2
if fate == "replaced":
    pack("newer", "another " * 200)
for name in ("engine", "engine.zip"):
    if fate == "replaced":
        os.replace(here / name.replace("engine", "newer"), here / name)
    else:
        os.unlink(here / name)
show("later")
"""


@pytest.mark.skipif(sys.platform != "linux", reason="only there is the engine a folder")
@pytest.mark.parametrize("fate", ["replaced", "removed"])
def test_an_import_after_an_update_is_read_from_the_old_files(tmp_path: Path, fate: str) -> None:
    pytest.importorskip("PyInstaller", reason="the packing tools are not installed")

    def run(how: str) -> list[str]:
        folder = tmp_path / how
        folder.mkdir()
        argv = [sys.executable, "-c", _PROGRAM, str(folder), how, str(ENTRY), fate]
        done = subprocess.run(argv, capture_output=True, text=True)
        return [*done.stdout.splitlines(), *done.stderr.splitlines()[-1:]]

    early = ["own early", "own zip early"]
    assert run("held") == [*early, "own later", "own zip later"]
    # What this is for: by its path alone the file is another one, or gone.
    alone = run("alone")
    assert alone[:2] == early and "own later" not in alone
