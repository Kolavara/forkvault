"""Delta sets (``fv.deltaset.v1``) and the run record (``fv.run.v1``)."""

from __future__ import annotations

from typing import Literal

from forkvault.core.models.base import FrozenModel, Hash
from forkvault.core.models.db_state import DbDelta
from forkvault.core.models.tree import FileDelta


class DeltaSet(FrozenModel):
    surface: Literal["fs", "db"]
    fs: tuple[FileDelta, ...] = ()
    db: tuple[DbDelta, ...] = ()


class RunRecord(FrozenModel):
    policy_digest: Hash
    baseline: Hash
    agent_kind: str
