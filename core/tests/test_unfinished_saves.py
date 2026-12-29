"""What a hard stop left of saving the settings or the stars goes at a start (TD-5579)."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from tstd import config_write, session_stars
from tstd.daemon import Daemon

DAY = 24 * 60 * 60


def _aged(path: Path, seconds: float) -> Path:
    path.write_text("half", encoding="utf-8")
    then = time.time() - seconds
    os.utime(path, (then, then))
    return path


def _cut_off(monkeypatch: pytest.MonkeyPatch, data: Path) -> list[Path]:
    """The two files as the two saves leave them when they never get to their end."""

    class Killed(BaseException):
        pass

    def kill(*_args: object) -> None:
        raise Killed

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", kill)
        patch.setattr(os, "unlink", lambda _path: None)
        with pytest.raises(Killed):
            config_write._atomic_write(data / "config.yaml", "half")
        with pytest.raises(Killed):
            session_stars.save_session_stars(data, ["s1"])
    return sorted(data.glob("*.tmp"))


def test_they_go_once_they_are_a_day_old(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    left = _cut_off(monkeypatch, tmp_path)
    assert len(left) == 2
    Daemon(data_dir=tmp_path)
    # The command line may be saving the settings now.
    assert all(path.exists() for path in left)
    for path in left:
        _aged(path, DAY + 60)
    Daemon(data_dir=tmp_path)
    assert not [path for path in left if path.exists()]


@pytest.mark.parametrize(
    "name",
    ["config.yaml.tmp", "config.yaml.old.tmp", "config.yamlabcd1234.tmp.bak", "notes.tmp"],
)
def test_a_file_of_the_persons_stays(tmp_path: Path, name: str) -> None:
    kept = _aged(tmp_path / name, 30 * DAY)
    Daemon(data_dir=tmp_path)
    assert kept.read_text(encoding="utf-8") == "half"
