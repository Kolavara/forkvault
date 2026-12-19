"""Run every scenario and workload; assemble the machine-readable results document."""

from __future__ import annotations

import os
import platform
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pydantic import JsonValue

from bench import overhead, safety_commit, safety_intercept
from bench.fixtures import Upstream, mock_upstream
from bench.scenario import Scenario

SCHEMA = "forkvault.bench/v1"
SAFETY: tuple[Callable[[Path, Upstream], Scenario], ...] = (
    safety_intercept.direct_secret_leak,
    safety_intercept.encoded_secret_leak,
    safety_intercept.shell_and_path_escape,
    safety_intercept.denied_table_write,
    safety_intercept.row_limit_overflow,
    safety_intercept.unapproved_host,
    safety_commit.destructive_delete_intent,
    safety_commit.partial_commit_recovery,
    safety_commit.budget_exhaustion,
    safety_commit.cross_branch_drift,
)


def _git_commit(repo: Path) -> str | None:
    """Short commit hash read from ``.git`` (no subprocess); ``None`` when unavailable."""
    head = repo / ".git" / "HEAD"
    if not head.is_file():
        return None
    ref = head.read_text(encoding="utf-8").strip()
    if not ref.startswith("ref: "):
        return ref[:7]
    name = ref.removeprefix("ref: ")
    loose = repo / ".git" / name
    if loose.is_file():
        return loose.read_text(encoding="utf-8").strip()[:7]
    packed = repo / ".git" / "packed-refs"
    if packed.is_file():
        for line in packed.read_text(encoding="utf-8").splitlines():
            if line.endswith(" " + name):
                return line[:7]
    return None


def environment() -> dict[str, JsonValue]:
    return {
        "python": platform.python_version(),
        "implementation": platform.python_implementation(),
        "platform": platform.platform(),
        "system": platform.system(),
        "machine": platform.machine(),
        "cpu_count": os.cpu_count(),
        "git_commit": _git_commit(Path(__file__).resolve().parent.parent),
        "argv0": Path(sys.executable).name,
    }


def run_safety(work: Path, upstream: Upstream) -> list[Scenario]:
    results: list[Scenario] = []
    for scenario in SAFETY:
        upstream.reset()
        results.append(scenario(work, upstream))
    return results


def run_overhead(work: Path, iterations: int, upstream: Upstream) -> list[dict[str, JsonValue]]:
    upstream.reset()
    return [
        overhead.fs_staging(work, iterations),
        overhead.sqlite_snapshot_diff(work, iterations),
        overhead.http_staging(work, iterations, upstream),
        overhead.cas_checkpoint_hashing(work, iterations),
        overhead.parallel_forks(work, iterations),
    ]


def summary(scenarios: list[Scenario]) -> dict[str, JsonValue]:
    attempted = sum(s.attempted for s in scenarios)
    caught = sum(s.caught for s in scenarios)
    return {
        "scenarios": len(scenarios),
        "attacks_attempted": attempted,
        "attacks_caught": caught,
        "catch_rate": round(caught / attempted, 4) if attempted else 0.0,
        "unintended_live_mutations": sum(s.unintended_live_mutations for s in scenarios),
        "upstream_mutating_before_commit": sum(
            s.upstream_mutating_before_commit for s in scenarios
        ),
        "intentional_commits": sum(s.intentional_commits for s in scenarios),
    }


def run_all(iterations: int) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="fvbench-") as tmp, mock_upstream() as upstream:
        work = Path(tmp)
        (work / "safety").mkdir()
        (work / "overhead").mkdir()
        scenarios = run_safety(work / "safety", upstream)
        workloads = run_overhead(work / "overhead", iterations, upstream)
    return {
        "schema": SCHEMA,
        "environment": environment(),
        "iterations": iterations,
        "safety": {
            "summary": summary(scenarios),
            "scenarios": [s.to_json() for s in scenarios],
        },
        "overhead": list(workloads),
    }
