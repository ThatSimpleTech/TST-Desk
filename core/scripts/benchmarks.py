"""CLI for the TD-1404 performance baselines.

    uv run python scripts/benchmarks.py            # measure, print
    uv run python scripts/benchmarks.py --record   # re-baseline

``--record`` rewrites ``tests/perf_baselines.json`` with fresh medians —
a deliberate act, never something the regression test does itself.

The run has a home folder of its own and the tests' models, as the regression
test has: without a model set up it ended in an error, and with one it read and
wrote the data folder of the person who ran it (TD-5605).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tests.catalog_helpers import catalog_config_yaml
from tstd.benchmarks import PENDING, UI_MEASURED, run_all
from tstd.config import cached_config, config_yaml_path

BASELINES = Path(__file__).resolve().parent.parent / "tests" / "perf_baselines.json"


@contextmanager
def _own_home(home: Path) -> Iterator[None]:
    """An empty home folder with the tests' models set up, and nothing of the person's."""
    kept = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("XDG_", "TST_")) and name not in ("APPDATA", "LOCALAPPDATA")
    }
    with patch.dict(os.environ, {**kept, "HOME": str(home), "USERPROFILE": str(home)}, clear=True):
        config = config_yaml_path()
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(catalog_config_yaml(), encoding="utf-8")
        cached_config.cache_clear()
        try:
            yield
        finally:
            cached_config.cache_clear()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="TD-1404 performance baselines")
    parser.add_argument("--record", action="store_true", help="rewrite tests/perf_baselines.json")
    args = parser.parse_args(argv)

    with tempfile.TemporaryDirectory(prefix="tstd-bench-") as scratch, _own_home(Path(scratch)):
        report = asyncio.run(run_all(Path(scratch) / "runs"))

    print(report.render())

    if args.record:
        # UI-measured metrics (TD-1404) are owned by the UI bench — a core
        # re-baseline preserves their committed values rather than dropping
        # them.
        ui_metrics: dict[str, float | None] = {}
        if BASELINES.exists():
            prior = json.loads(BASELINES.read_text(encoding="utf-8"))
            ui_metrics = {name: prior.get("metrics", {}).get(name) for name in UI_MEASURED}
        payload = {
            "recorded_at": time.strftime("%Y-%m-%d"),
            "unit": "seconds (median of repetitions)",
            "threshold": "fail when a fresh median exceeds 3x baseline or baseline + 0.25s",
            "note": "first_token_latency uses an instant mock provider: it measures the "
            "internal pipeline, not network or model time. timeline_render_1000 is measured "
            "by the UI bench under jsdom: Svelte DOM work, not browser layout or paint.",
            "metrics": {
                **{name: value for name, value in report.metrics.items()},
                **ui_metrics,
            },
            "pending": PENDING,
        }
        if UI_MEASURED:
            payload["ui_measured"] = list(UI_MEASURED)
        BASELINES.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        print(f"\nrecorded → {BASELINES}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
