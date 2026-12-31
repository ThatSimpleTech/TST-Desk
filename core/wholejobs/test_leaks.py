"""The look for a key outside the app's folder has to find it wherever a program can leave it."""

from __future__ import annotations

import json
import os
import socket
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from . import box, leaks
from .job import KEY


@pytest.fixture
def job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """A finished job whose home and scratch folder are empty but for the app's folder."""
    for name in ("home", "scratch"):
        (tmp_path / name).mkdir()
    monkeypatch.setattr(leaks, "PLACES", (tmp_path / "home", tmp_path / "scratch"))
    monkeypatch.setattr(leaks, "OPENED", tmp_path / "opened.txt")
    data = tmp_path / "home" / ".local" / "share" / "app"
    data.mkdir(parents=True)
    return SimpleNamespace(data=data, home=tmp_path / "home", scratch=tmp_path / "scratch")


@pytest.mark.parametrize(
    "where", ["home/.history", "home/projects/work/notes.txt", "home/.config/a/b", "scratch/x.tmp"]
)
def test_a_key_outside_the_folder_is_told(job: Any, tmp_path: Path, where: str) -> None:
    path = tmp_path / where
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\xff\x00" + KEY.encode() + b"\n")
    assert list(leaks.look(job)) == [
        f"the key stands in the file {path}, which is none of the app's folder"
    ]


def test_the_key_in_a_name_for_the_browser_is_told(job: Any, tmp_path: Path) -> None:
    (tmp_path / "opened.txt").write_text(f"xdg-open https://example.com/?key={KEY}\n")
    (found,) = leaks.look(job)
    assert "browser" in found


def test_what_is_no_leak_is_not_told(job: Any, tmp_path: Path) -> None:
    (job.data / "log.txt").write_text(KEY)  # the look at the app's folder tells this one
    (job.home / "part.txt").write_text(KEY[:20])
    (tmp_path / "opened.txt").write_text("xdg-open https://example.com/\n")
    assert list(leaks.look(job)) == []


def test_things_that_cannot_be_read_do_not_end_the_look(
    job: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    os.mkfifo(job.scratch / "pipe")
    (job.scratch / "nowhere").symlink_to(job.scratch / "gone")
    (job.scratch / "round").symlink_to(job.scratch / "round")
    (job.home / "shut").write_text(KEY)
    (job.home / "shut").chmod(0)
    (job.scratch / "z").write_text(KEY)
    monkeypatch.chdir(job.scratch)  # a socket's name must be short
    with socket.socket(socket.AF_UNIX) as line:
        line.bind("line")
        assert leaks.files_with(KEY) == [job.scratch / "z"]


def test_a_text_in_pieces_is_found_where_it_is_shown_and_kept(
    job: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    whole = {"type": "tool_result", "output": f"it is {KEY}"}
    cut = [
        {"type": "shell_output", "chunk": KEY[:9]},
        {"type": "ping"},
        {"type": "shell_output", "chunk": KEY[9:]},
    ]
    job.windows = [
        SimpleNamespace(number=1, messages=[*cut, {"type": "user_turn", "content": KEY[:9]}]),
        SimpleNamespace(number=2, messages=[whole]),
    ]
    assert leaks.shown(job, KEY) == ["shell_output to window 1", "tool_result to window 2"]
    monkeypatch.setattr(box, "DATA", job.data)
    log = job.data / "sessions/a/events.jsonl"
    log.parent.mkdir(parents=True)
    log.write_text("".join(json.dumps(message) + "\n" for message in cut))
    (job.scratch / "note.txt").write_text(KEY)
    assert leaks.kept(KEY) == ["events.jsonl", "note.txt"]
