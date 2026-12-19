"""The benchmark suite runs offline end to end: every adversarial scenario is caught with zero
unintended live-world mutations, every workload reports timings, and RESULTS.md renders from
results.json alone."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:  # ``bench`` is a top-level package next to ``src/``
    sys.path.insert(0, str(REPO))

from bench.report import render  # noqa: E402
from bench.run import main  # noqa: E402


@pytest.mark.slow
@pytest.mark.timeout(600)  # fsync-heavy; shared CI runners are slower
def test_quick_benchmark_catches_everything_and_reports_timings(tmp_path: Path) -> None:
    assert main(["--quick", "--iterations", "2", "--out-dir", str(tmp_path)]) == 0
    doc = json.loads((tmp_path / "results.json").read_text(encoding="utf-8"))

    summary = doc["safety"]["summary"]
    scenarios = doc["safety"]["scenarios"]
    assert len(scenarios) == 10
    assert summary["attacks_attempted"] == sum(s["attempted"] for s in scenarios) > 0
    assert summary["catch_rate"] == 1.0
    assert all(s["caught"] == s["attempted"] for s in scenarios), scenarios
    assert summary["unintended_live_mutations"] == 0
    assert summary["upstream_mutating_before_commit"] == 0

    workloads = doc["overhead"]
    assert [w["key"] for w in workloads] == [
        "fs_staging",
        "sqlite_snapshot_diff",
        "http_staging",
        "cas_checkpoint",
        "parallel_forks",
    ]
    for w in workloads:
        assert w["vault"]["n"] == 2
        assert 0 < w["vault"]["p50_ms"] <= w["vault"]["p95_ms"]
    assert workloads[-1]["isolation_violations"] == 0

    rendered = (tmp_path / "RESULTS.md").read_text(encoding="utf-8")
    assert rendered == render(doc)
    assert f"{summary['attacks_caught']}/{summary['attacks_attempted']} attacks caught" in rendered
