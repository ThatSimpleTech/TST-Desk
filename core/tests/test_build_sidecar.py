"""Sidecar smoke helpers (TD-1302 / TD-1304)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import build_sidecar as sidecar


def test_is_descendant_of_self() -> None:
    me = os.getpid()
    assert sidecar._is_descendant(me, me)


@pytest.mark.skipif(sys.platform == "win32", reason="uses getppid walk via ps")
def test_is_descendant_of_parent() -> None:
    me = os.getpid()
    parent = os.getppid()
    assert sidecar._is_descendant(parent, me)
    assert not sidecar._is_descendant(me, parent)


@pytest.mark.skipif(sys.platform != "win32", reason="Toolhelp32 parent walk")
def test_win_parent_pid_matches_getppid() -> None:
    me = os.getpid()
    assert sidecar._win_parent_pid(me) == os.getppid()


def _timer(times: list[float]):  # type: ignore[no-untyped-def]
    """A stand-in for ``smoke`` that returns *times* in order."""
    left = list(times)
    calls: list[Path] = []

    def measure(binary: Path) -> float:
        calls.append(binary)
        return left.pop(0)

    return measure, calls


def test_a_fast_first_launch_is_the_only_launch() -> None:
    # TD-5199: a passing build is launched once.
    measure, calls = _timer([1.2, 9.0, 9.0])
    best, times = sidecar.best_startup(Path("tstd"), measure)
    assert (best, times, len(calls)) == (1.2, [1.2], 1)


def test_a_slow_cold_launch_is_tried_again() -> None:
    # A cold first launch over the budget, then a warm one under it.
    measure, calls = _timer([5.8, 4.1, 9.0])
    best, times = sidecar.best_startup(Path("tstd"), measure)
    assert (best, times, len(calls)) == (4.1, [5.8, 4.1], 2)


def test_every_launch_over_the_budget_still_fails() -> None:
    measure, _calls = _timer([5.8, 5.3, 5.4])
    best, times = sidecar.best_startup(Path("tstd"), measure)
    assert times == [5.8, 5.3, 5.4]
    assert best == 5.3 and best >= sidecar.STARTUP_BUDGET_S


class TestTheFolder:
    """On Linux the engine is a folder, and ``tstd`` a few lines that start it (TD-5572)."""

    INSTALLED = "usr/libexec/tst-desk"

    @pytest.fixture
    def bin(self, tmp_path: Path) -> Path:
        """``usr/bin/tstd``, with nothing for it to start yet."""
        folder = tmp_path / "an app" / "usr" / "bin"
        folder.mkdir(parents=True)
        sidecar.write_launcher(folder / "tstd")
        return folder

    def _engine(self, at: Path) -> None:
        (at / "engine").mkdir(parents=True)
        engine = at / "engine" / "tstd"
        engine.write_text('#!/bin/sh\necho "$0" "$$"\nfor a; do echo "[$a]"; done\nexit 3\n')
        engine.chmod(0o755)

    def _run(self, *argv: str | Path, path: str = "/none") -> tuple[int, int, list[str]]:
        """Exit code, process id and lines. Without programs, as the package tests start it."""
        with subprocess.Popen(
            [str(a) for a in argv], stdout=subprocess.PIPE, text=True, env={"PATH": path}
        ) as proc:
            out, _ = proc.communicate(timeout=30)
        return proc.returncode, proc.pid, out.splitlines()

    @pytest.mark.skipif(sys.platform == "win32", reason="a shell script")
    @pytest.mark.parametrize("place", ["{usr}/libexec/tst-desk", "{usr}/bin", "{usr}/../binaries"])
    def test_it_starts_the_engine_as_the_same_process(self, bin: Path, place: str) -> None:
        self._engine(Path(place.format(usr=bin.parent)))
        code, pid, out = self._run(bin / "tstd", "--data-dir", "a folder/x", "")
        assert out[0].endswith(f"/engine/tstd {pid}")
        assert out[1:] == ["[--data-dir]", "[a folder/x]", "[]"]
        assert code == 3

    @pytest.mark.skipif(sys.platform == "win32", reason="a shell script")
    def test_a_link_to_it_works(self, bin: Path, tmp_path: Path) -> None:
        self._engine(bin.parent / "libexec" / "tst-desk")
        (tmp_path / "one").symlink_to(bin / "tstd")
        (tmp_path / "two").symlink_to("one")
        code, pid, out = self._run(tmp_path / "two", path=os.environ["PATH"])  # for readlink
        assert code == 3 and out[0].endswith(f"/engine/tstd {pid}")

    @pytest.mark.skipif(sys.platform == "win32", reason="a shell script")
    def test_it_says_what_is_missing(self, bin: Path) -> None:
        proc = subprocess.run([bin / "tstd"], capture_output=True, text=True)
        assert proc.returncode == 127 and "engine" in proc.stderr

    def test_every_linux_package_carries_it_where_the_launcher_looks(self) -> None:
        config = sidecar.REPO / "shell" / "tauri.linux.conf.json"
        packages = json.loads(config.read_text(encoding="utf-8"))["bundle"]["linux"]
        for kind in ("appimage", "deb", "rpm"):
            assert packages[kind]["files"] == {f"/{self.INSTALLED}/engine": "binaries/engine"}
        assert "$here/../libexec/tst-desk" in sidecar.LAUNCHER

    def test_a_one_file_engine_of_before_is_built_again(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(sidecar, "BINARIES", tmp_path)
        monkeypatch.setattr(sidecar, "ENGINE", tmp_path / "engine")
        sidecar.target_path("host").write_bytes(b"one file")
        assert sidecar.is_built("host") is not sidecar.as_folder()
        self._engine(tmp_path)
        assert sidecar.is_built("host")

    @pytest.mark.skipif(sys.platform == "win32", reason="links need a right of their own")
    def test_a_library_does_not_come_twice(self, tmp_path: Path) -> None:
        inner = tmp_path / "tstd" / "_internal"
        (inner / "a.libs").mkdir(parents=True)
        (inner / "a.libs" / "liba.so").write_bytes(b"a")
        (inner / "liba.so").symlink_to("a.libs/liba.so")
        (tmp_path / "outside").write_bytes(b"b")
        (inner / "outside").symlink_to(tmp_path / "outside")
        sidecar.drop_links(tmp_path / "tstd")
        left = sorted(str(p.relative_to(inner)) for p in inner.rglob("*") if not p.is_dir())
        assert left == ["a.libs/liba.so", "outside"]
