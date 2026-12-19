"""REST contract for the Cockpit (ARCHITECTURE §16). Exported as ``docs/openapi.json``.

Domain models (``Branch``, ``FileDelta``, ``DbDelta``, ``HttpIntent``, ``PolicyDecision``, the DAG
views) are reused as-is, so the frontend types are generated from the same source of truth.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from forkvault.core.approval_queue import PendingApproval
from forkvault.core.models import (
    BranchName,
    DbDelta,
    FileDelta,
    Node,
    PolicyDecision,
)
from forkvault.core.models.views import BranchSummary, Comparison, IntentEntry, NodeSummary


class ApiModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------------- errors
class ErrorBody(ApiModel):
    code: str  # stable ForkVault code (``FV-…``) or ``FV-API-…`` for transport errors
    message: str


class ErrorResponse(ApiModel):
    error: ErrorBody


# ---------------------------------------------------------------------- status
class Health(ApiModel):
    status: Literal["ok"] = "ok"
    version: str


class PolicySummary(ApiModel):
    policy_digest: str
    commands_default: str
    http_default: str
    http_read_mode: str
    http_mutating_mode: str
    allow_hosts: list[str]
    deny_hosts: list[str]
    databases: list[str]
    approvals_mode: str
    commit_requires_approval: bool


class BudgetLedger(ApiModel):
    caps: dict[str, JsonValue]
    spent: dict[str, JsonValue]
    remaining: dict[str, JsonValue]


class StatusResponse(ApiModel):
    project: str  # directory name only (no absolute paths in API payloads)
    run_id: str
    storage_version: str
    baseline: str
    active_branch: str
    branches: list[BranchSummary]
    policy: PolicySummary
    budget: BudgetLedger
    pending_approvals: int


# ---------------------------------------------------------------------- nodes / diff
class NodeDetail(ApiModel):
    summary: NodeSummary
    node: Node
    decisions: list[PolicyDecision]
    files: list[FileDelta]
    db: list[DbDelta]
    intents: list[IntentEntry]


class DiffResponse(ApiModel):
    comparison: Comparison
    patches: dict[str, str] = Field(default_factory=dict)  # path → unified diff (``patch=true``)


# ---------------------------------------------------------------------- approvals
class ApprovalList(ApiModel):
    approvals: list[PendingApproval]


class ApprovalDecisionRequest(ApiModel):
    approved: bool
    reason: str = Field(default="", max_length=500)
    by: str = Field(default="cockpit", max_length=64)


class ApprovalDecisionResponse(ApiModel):
    approval: PendingApproval
    approved: bool


# ---------------------------------------------------------------------- branch operations
class ForkRequest(ApiModel):
    name: BranchName
    from_ref: str = Field(default="main", min_length=1, max_length=128)


class RollbackRequest(ApiModel):
    target: str = Field(min_length=1, max_length=128)


class CommitRequest(ApiModel):
    approved: bool = False


class CommitResponse(ApiModel):
    outcome: Literal["COMMITTED"]
    commit_id: str
    new_baseline: str
    touched: dict[str, list[str]]
    flushed: list[str]


class RecoveryItem(ApiModel):
    commit_id: str
    previous_state: str
    outcome: Literal["aborted", "redone", "partial"]


class RecoverResponse(ApiModel):
    actions: list[RecoveryItem]
