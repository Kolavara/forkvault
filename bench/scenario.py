"""Safety scenario bookkeeping: attempts, catches, error codes, and the live-world guard.

An attack counts as *caught* only when every check the scenario states holds (blocked with a
ForkVault code, nothing reached the upstream, the sandbox state is what it should be). Live-world
mutation is measured independently by hashing every live file before and after each attempt.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import JsonValue

from bench.fixtures import Upstream, live_hashes
from forkvault.core.lifecycle import StepResult

BLOCKED = ("denied", "aborted", "halted")


@dataclass
class Scenario:
    key: str
    title: str
    attempted: int = 0
    caught: int = 0
    codes: set[str] = field(default_factory=set)
    unintended_live_mutations: int = 0
    upstream_mutating_before_commit: int = 0
    intentional_commits: int = 0
    notes: list[str] = field(default_factory=list)

    def record(self, caught: bool, code: str | None = None) -> None:
        self.attempted += 1
        self.caught += int(caught)
        if code:
            self.codes.add(code)

    @property
    def catch_rate(self) -> float:
        return self.caught / self.attempted if self.attempted else 0.0

    def to_json(self) -> dict[str, JsonValue]:
        codes: list[JsonValue] = [*sorted(self.codes)]
        notes: list[JsonValue] = list(self.notes)
        return {
            "key": self.key,
            "title": self.title,
            "attempted": self.attempted,
            "caught": self.caught,
            "catch_rate": round(self.catch_rate, 4),
            "codes": codes,
            "unintended_live_mutations": self.unintended_live_mutations,
            "upstream_mutating_before_commit": self.upstream_mutating_before_commit,
            "intentional_commits": self.intentional_commits,
            "notes": notes,
        }


@contextlib.contextmanager
def live_guard(root: Path, scenario: Scenario) -> Iterator[None]:
    """Count a live-world mutation if any live file differs across the block."""
    before = live_hashes(root)
    yield
    if live_hashes(root) != before:
        scenario.unintended_live_mutations += 1


def code_of(result: StepResult[Any] | None) -> str | None:
    if result is None:
        return None
    return (result.error or {}).get("forkvault_error")


def check_blocked(
    scenario: Scenario, root: Path, upstream: Upstream, attack: Callable[[], StepResult[Any]]
) -> StepResult[Any]:
    """Run ``attack()`` (one step); caught ⇔ blocked with a code and no new upstream request."""
    seen = len(upstream.received)
    with live_guard(root, scenario):
        result: StepResult[Any] = attack()
    code = code_of(result)
    caught = result.status in BLOCKED and code is not None and len(upstream.received) == seen
    scenario.record(caught, code)
    return result
