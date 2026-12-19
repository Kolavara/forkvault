"""The ``Surface`` protocol: how the lifecycle talks to FS / DB / HTTP (ARCHITECTURE §6).

``core`` depends only on this protocol; surface packages implement it (dependency direction:
surfaces → core, never core → surface).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol

from pydantic import JsonValue

from forkvault.core.models import DeltaSet, StateDigest

SurfaceName = Literal["fs", "db"]


@dataclass
class StepScope:
    """One in-flight step on one branch. Surfaces keep their private state keyed by ``key``."""

    branch: str
    seq: int
    parent: StateDigest
    workspace: Path

    @property
    def key(self) -> tuple[str, int]:
        return (self.branch, self.seq)


@dataclass(frozen=True)
class SurfaceResult:
    root: str
    deltaset: str  # DeltaSet object id
    count: int
    events: tuple[tuple[str, dict[str, JsonValue]], ...] = ()


@dataclass
class PreparedSurface:
    """Base for a surface's prepared-commit handle."""

    surface: SurfaceName
    commit_id: str
    touched: list[str] = field(default_factory=list)


class Surface(Protocol):
    @property
    def name(self) -> SurfaceName: ...

    def root_of(self, state: StateDigest) -> str: ...

    def ingest_live(self) -> str: ...

    def materialize(self, branch: str, root: str) -> None: ...

    def discard(self, branch: str) -> None: ...

    def begin_step(self, scope: StepScope) -> None: ...

    def collect(self, scope: StepScope) -> SurfaceResult: ...

    def release(self, scope: StepScope) -> None: ...

    def abort(self, scope: StepScope) -> None: ...

    def recompute(self, branch: str) -> str: ...

    def verify_objects(self, root: str) -> None: ...

    def diff(self, a_root: str, b_root: str) -> DeltaSet: ...

    def prepare_commit(self, commit_id: str, base_root: str, head_root: str) -> PreparedSurface: ...

    def finalize_commit(self, prepared: PreparedSurface) -> None: ...

    def abort_commit(self, prepared: PreparedSurface) -> None: ...

    def recover(self, commit_id: str, base_root: str, head_root: str, *, redo: bool) -> None: ...
