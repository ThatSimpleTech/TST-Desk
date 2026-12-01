"""Doctor's ``display`` row after the host relaunched its window (TD-5427)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tstd import display_notice

from .test_diagnostics import _report, _row

_REASON = "the web process crashed"


def test_the_reason_is_taken_once_so_nothing_else_inherits_it() -> None:
    env = {display_notice.NOTICE_ENV: f" {_REASON} ", "PATH": "/bin"}
    assert display_notice.take(env) == _REASON
    assert env == {"PATH": "/bin"}
    assert display_notice.take(env) is None


async def test_doctor_says_the_window_was_relaunched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(display_notice.NOTICE_ENV, _REASON)
    row = _row(await _report(tmp_path), "display")
    assert row["status"] == "warn"
    assert row["detail"] == (
        "relaunched without compositing because the web view did not draw (the web process crashed)"
    )
    assert display_notice.NOTICE_ENV not in os.environ


async def test_doctor_has_no_display_row_without_a_relaunch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(display_notice.NOTICE_ENV, raising=False)
    assert "display" not in [c["name"] for c in await _report(tmp_path)]
