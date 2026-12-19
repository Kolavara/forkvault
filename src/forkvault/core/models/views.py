"""Read-only views over the DAG (ARCHITECTURE §20): derived, never hashed, never authoritative."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from forkvault.core.models.branch import BranchStatus
from forkvault.core.models.db_state import DbDelta
from forkvault.core.models.http import HttpIntent
from forkvault.core.models.node import Usage
from forkvault.core.models.state import StateDigest
from forkvault.core.models.tree import FileDelta


class ViewModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AlertCounts(ViewModel):
    warn: int = 0
    critical: int = 0
    secrets: int = 0


class NodeSummary(ViewModel):
    node_id: str
    kind: str
    parent: str | None
    seq: int
    state: StateDigest
    action_kind: str | None
    action_target: str | None
    outcome: str | None
    fs_changes: int
    db_changes: int
    intents_added: int
    usage: Usage  # this step's budget delta
    cumulative_usd: str  # lineage total, root → this node
    alerts: AlertCounts
    branch_at_creation: str | None
    created_at: str | None


class BranchSummary(ViewModel):
    name: str
    head: str
    fork_point: str
    baseline: str
    generation: int
    status: BranchStatus
    alerts: AlertCounts


class DagEdge(ViewModel):
    parent: str
    child: str


class DagView(ViewModel):
    baseline: str
    branches: tuple[BranchSummary, ...]
    nodes: tuple[NodeSummary, ...]  # ordered by (seq, node_id)
    edges: tuple[DagEdge, ...]


class IntentEntry(ViewModel):
    intent_id: str
    intent: HttpIntent


class Comparison(ViewModel):
    """Unified cross-branch diff: what changes going from ``from_id`` to ``to_id``."""

    from_id: str
    to_id: str
    merge_base: str | None
    files: tuple[FileDelta, ...]
    db: tuple[DbDelta, ...]
    http_only_in_from: tuple[IntentEntry, ...]
    http_only_in_to: tuple[IntentEntry, ...]
    http_shared: int

    @property
    def empty(self) -> bool:
        return not (self.files or self.db or self.http_only_in_from or self.http_only_in_to)
