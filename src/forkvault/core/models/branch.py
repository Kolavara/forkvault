"""Mutable branch refs (ARCHITECTURE §4, I-07)."""

from __future__ import annotations

from typing import Literal

from forkvault.core.models.base import BranchName, Hash, MutableModel

BranchStatus = Literal[
    "active", "awaiting_approval", "halted", "committed", "abandoned", "quarantined"
]


class Branch(MutableModel):
    name: BranchName
    head: Hash
    fork_point: Hash
    baseline: Hash
    generation: int = 0
    status: BranchStatus = "active"
    run_id: str | None = None
