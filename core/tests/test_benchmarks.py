"""Performance regression gates (TD-1404).

Each measured metric is compared against the committed baseline in
``perf_baselines.json``; a run fails when its median exceeds the stated
threshold — 3x the baseline or baseline + 250 ms, whichever is larger.
The slack term keeps sub-100 ms metrics from flapping on loaded CI
runners while the factor catches real algorithmic regressions.

Baselines are re-recorded deliberately, never by this suite:
``uv run python scripts/benchmarks.py --record``.
"""

from __future__ import annotations

import json
import os
import runpy
from pathlib import Path

import pytest

from tstd import benchmarks

BASELINE_PATH = Path(__file__).parent / "perf_baselines.json"
SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "benchmarks.py"

REGRESSION_FACTOR = 3.0
REGRESSION_SLACK_S = 0.25


def _payload() -> dict:
    return json.loads(BASELINE_PATH.read_text(encoding="utf-8"))


@pytest.mark.parametrize("metric", list(benchmarks.MEASURERS))
async def test_no_regression(metric: str, tmp_path: Path) -> None:
    baseline = _payload()["metrics"][metric]
    assert baseline is not None, f"{metric} has no baseline — record one first"
    value = await benchmarks.MEASURERS[metric](tmp_path / metric)
    ceiling = max(baseline * REGRESSION_FACTOR, baseline + REGRESSION_SLACK_S)
    assert value <= ceiling, (
        f"{metric} regressed: {value:.3f}s vs baseline {baseline:.3f}s "
        f"(ceiling {ceiling:.3f}s = 3x baseline or +{REGRESSION_SLACK_S}s)"
    )


def test_baselines_cover_every_measurer() -> None:
    """A measurer without a baseline row is a silent gap in the gate."""
    payload = _payload()
    for metric in benchmarks.MEASURERS:
        assert metric in payload["metrics"], f"{metric} missing from perf_baselines.json"


def test_pending_metrics_name_their_blocker() -> None:
    """Pending criteria stay visible with the story that unblocks them."""
    payload = _payload()
    assert payload["pending"] == benchmarks.PENDING
    for metric, story in payload["pending"].items():
        assert payload["metrics"].get(metric) is None
        assert story.startswith("TD-")


def test_ui_measured_metrics_have_baselines() -> None:
    """UI-measured metrics are gated by the UI bench, but a deleted or null
    row in the shared file must fail loudly here too."""
    payload = _payload()
    assert payload.get("ui_measured") == list(benchmarks.UI_MEASURED)
    for metric in benchmarks.UI_MEASURED:
        value = payload["metrics"].get(metric)
        assert isinstance(value, (int, float)), f"{metric} missing — run the UI bench to record"


@pytest.mark.shipped_config
def test_the_script_runs_by_itself_and_leaves_the_persons_folder_alone(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """TD-5605: with no model set up it ended in an error; with one it used the person's."""
    one = {"first_token_latency": benchmarks.first_token_latency}
    monkeypatch.setattr(benchmarks, "MEASURERS", one)
    before = dict(os.environ)
    assert runpy.run_path(str(SCRIPT))["main"]([]) == 0
    assert "first_token_latency" in capsys.readouterr().out
    assert dict(os.environ) == before
    assert not list(Path(before["HOME"]).iterdir())
