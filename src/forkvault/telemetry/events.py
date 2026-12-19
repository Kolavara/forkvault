"""Telemetry event contract ``forkvault.event/v1`` (ARCHITECTURE §12).

Producers validate ``data`` against the per-type model below; consumers must ignore unknown
fields and types. ``data`` never carries raw secrets (I-10).
"""

from __future__ import annotations

from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints

from forkvault.core.hashing import TAG_EVENT, hash_obj, short

EVENT_SCHEMA: Final = "forkvault.event/v1"
Severity = Literal["debug", "info", "warn", "critical"]
EventId = Annotated[str, StringConstraints(pattern=r"^evt_[0-9a-f]{20}$")]


def event_id(run_id: str, seq: int) -> str:
    """``evt_`` + 20 hex of ``H(fv.event.v1, canon([run_id, seq]))`` — deterministic."""
    return "evt_" + hash_obj(TAG_EVENT, [run_id, seq]).removeprefix("sha256:")[:20]


class EventEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    schema_: Literal["forkvault.event/v1"] = Field(default=EVENT_SCHEMA, alias="schema")
    event_id: EventId
    seq: Annotated[int, Field(ge=1)]
    ts: str
    run_id: str
    branch: str | None
    step_seq: int | None
    node_id: str | None
    type: str
    severity: Severity
    data: dict[str, JsonValue]

    def to_json(self) -> str:
        return self.model_dump_json(by_alias=True)


class _Data(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RunStarted(_Data):
    policy_digest: str
    baseline_node: str
    budget: dict[str, JsonValue]
    agent: dict[str, JsonValue]


class RunFinished(_Data):
    status: Literal["completed", "halted", "failed"]
    totals: dict[str, JsonValue]


class StepStarted(_Data):
    action: dict[str, JsonValue]


class ActionIntercepted(_Data):
    action: dict[str, JsonValue]
    adapter: Literal["tool", "proc", "http", "mcp", "agent"]


class PolicyDecided(_Data):
    decision: dict[str, JsonValue]
    decision_id: str


class StepDenied(_Data):
    decision_id: str | None
    code: str
    reason: str
    rule_id: str


class StepAborted(_Data):
    code: str
    reason: str
    surfaces_reverted: list[str]


class FsDeltaEvent(_Data):
    deltas: list[dict[str, JsonValue]]
    truncated: bool


class DbDeltaEvent(_Data):
    db: str
    deltas: list[dict[str, JsonValue]]
    truncated: bool
    tables_touched: list[str]


class CheckpointCreated(_Data):
    parents: list[str]
    state: dict[str, JsonValue]
    counts: dict[str, int]
    outcome: Literal["ok", "tool_error"]


class BranchForked(_Data):
    from_node: str
    new_branch: str


class BranchRolledBack(_Data):
    from_node: str
    to_node: str
    discarded_intents: list[str]


class BranchStatusChanged(_Data):
    from_: str = Field(alias="from")
    to: str
    reason: str


class BudgetExceededEvent(_Data):
    cap: str
    limit: JsonValue
    attempted: JsonValue


class DriftDetected(_Data):
    surface: str
    paths_or_tables: list[str]


class CommitPrepared(_Data):
    commit_id: str
    plan: dict[str, int]


class CommitCompleted(_Data):
    commit_id: str
    new_baseline: str | None


class CommitFailed(_Data):
    commit_id: str
    code: str
    reason: str


class IntegrityViolation(_Data):
    object_id: str
    expected: str
    actual: str | None


class ProcStarted(_Data):
    argv_normalized: str
    cwd_rel: str


class ProcExited(_Data):
    exit_code: int | None
    duration_ms: int
    stdout_blob: str | None
    stderr_blob: str | None
    timed_out: bool
    truncated: bool


class SecretDetected(_Data):
    surface: str
    finding: dict[str, JsonValue]
    action_taken: Literal["block", "redact", "warn"]
    canary: bool


class HttpRead(_Data):
    method: str
    url: str
    mode: str
    status: int
    cassette_hit: bool


class HttpIntentStaged(_Data):
    intent_id: str
    intent: dict[str, JsonValue]
    synthetic_status: int


class ApprovalRequested(_Data):
    approval_id: str
    subject: str
    decision_id: str | None
    rule_id: str


class ApprovalResolved(_Data):
    approval_id: str
    approved: bool
    by: str
    reason: str


class BudgetUpdated(_Data):
    spent: dict[str, JsonValue]
    remaining: dict[str, JsonValue]


class CommitIntentFlushed(_Data):
    commit_id: str
    intent_id: str
    status: int | None
    attempt: int
    ok: bool


class CommitPartial(_Data):
    commit_id: str
    flushed: list[str]
    pending: list[str]


DATA_MODELS: Final[dict[str, type[_Data]]] = {
    "run.started": RunStarted,
    "run.finished": RunFinished,
    "step.started": StepStarted,
    "action.intercepted": ActionIntercepted,
    "policy.decided": PolicyDecided,
    "step.denied": StepDenied,
    "step.aborted": StepAborted,
    "fs.delta": FsDeltaEvent,
    "db.delta": DbDeltaEvent,
    "checkpoint.created": CheckpointCreated,
    "branch.forked": BranchForked,
    "branch.rolled_back": BranchRolledBack,
    "branch.status_changed": BranchStatusChanged,
    "budget.exceeded": BudgetExceededEvent,
    "drift.detected": DriftDetected,
    "commit.prepared": CommitPrepared,
    "commit.completed": CommitCompleted,
    "commit.failed": CommitFailed,
    "integrity.violation": IntegrityViolation,
    "proc.started": ProcStarted,
    "proc.exited": ProcExited,
    "secret.detected": SecretDetected,
    "http.read": HttpRead,
    "http.intent.staged": HttpIntentStaged,
    "approval.requested": ApprovalRequested,
    "approval.resolved": ApprovalResolved,
    "budget.updated": BudgetUpdated,
    "commit.intent_flushed": CommitIntentFlushed,
    "commit.partial": CommitPartial,
}

INLINE_DELTA_LIMIT: Final = 500


def validate_data(event_type: str, data: dict[str, JsonValue]) -> None:
    """Producer-side check. Unknown types are rejected here (consumers ignore them)."""
    model = DATA_MODELS.get(event_type)
    if model is None:
        raise ValueError(f"unknown event type {event_type!r}")
    model.model_validate(data)


def node_ref(node_id: str | None) -> str | None:
    return None if node_id is None else short(node_id)
