"""I-03: identical inputs give identical ids regardless of absolute path, branch name, or time."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from forkvault import ActionRequest, ToolContext
from forkvault.core.clock import FrozenClock, SteppingClock
from forkvault.core.ids import SeededIdProvider
from forkvault.runtime import init_vault
from fvtest import build_project


def scenario(ctx: ToolContext) -> None:
    ctx.write_text("src/gen.py", "VALUE = 'é'\n")  # NFC text, non-ASCII
    ctx.write_bytes("docs/data.bin", bytes(range(256)))
    db = ctx.db("app")
    db.execute("INSERT INTO users (name, score, avatar) VALUES ('zoë', 0.1, x'0102')")
    db.execute("UPDATE tags SET weight = weight + 1")


def run(root: Path, branch: str, seed: str, clock_start: int) -> list[str]:
    project = build_project(root)
    clock = (
        SteppingClock(datetime(2026, 1, 1, tzinfo=UTC))
        if clock_start == 0
        else FrozenClock(datetime(2030 + clock_start, 6, 1, tzinfo=UTC))
    )
    vault = init_vault(project.root, policy=project.policy, ids=SeededIdProvider(seed), clock=clock)
    if branch != "main":
        vault.fork(branch)
    vault.step(branch, ActionRequest("tool.call", "scenario", {"n": 1}), scenario)
    vault.step(branch, ActionRequest("tool.call", "noop"), lambda ctx: None)
    return [node_id for node_id, _ in vault.log(branch)]


def test_node_ids_independent_of_location_branch_seed_and_clock(tmp_path: Path) -> None:
    a = run(tmp_path / "first" / "deep" / "path", "main", "seed-a", 0)
    b = run(tmp_path / "x", "feature-7", "seed-b", 1)
    assert a == b
    assert len(set(a)) == 3
