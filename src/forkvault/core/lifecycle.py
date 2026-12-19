"""Transactional step lifecycle: START → INTERCEPT → STAGE → CHECKPOINT (ARCHITECTURE §7).

Denied and aborted steps create no Node. A tool's own exception is not a policy failure: it is
captured into a structured ``tool_error`` result and the step checkpoints with that outcome.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from types import TracebackType
from typing import Any, Literal, TypeVar

from pydantic import JsonValue

from forkvault.core.context import DbConnectionProvider, ToolContext
from forkvault.core.errors import (
    BranchStateError,
    BudgetExceededError,
    ConcurrencyError,
    ForkVaultError,
    PathEscapeError,
    PolicyDeniedError,
)
from forkvault.core.hashing import TAG_BLOB, TAG_DECISION, canonical_bytes, digest
from forkvault.core.models import (
    ActionDigest,
    ActionKind,
    Branch,
    Node,
    NodeMeta,
    StateDigest,
    StepRecord,
    Usage,
)
from forkvault.core.relpath import normalize_rel_path
from forkvault.core.services import Services
from forkvault.core.surface import StepScope, Surface, SurfaceResult
from forkvault.policy.engine import PolicyEngine, Verdict
from forkvault.telemetry.events import Severity

T = TypeVar("T")
StepStatus = Literal["ok", "tool_error", "denied", "aborted", "halted"]
Adapter = Literal["tool", "proc", "http", "mcp", "agent"]


@dataclass(frozen=True)
class ActionRequest:
    kind: ActionKind
    target: str
    args: Mapping[str, object] = field(default_factory=dict)
    adapter: Adapter = "tool"


@dataclass(frozen=True)
class StepResult[T]:
    status: StepStatus
    node_id: str | None = None
    value: T | None = None
    error: dict[str, str] | None = None

    @property
    def ok(self) -> bool:
        return self.status == "ok"


class ToolErrorCapture:
    """Records (never hides) an ordinary tool exception so the step can checkpoint it.

    ForkVault errors and non-``Exception`` signals (KeyboardInterrupt, SystemExit) propagate.
    """

    def __init__(self) -> None:
        self.error: dict[str, str] | None = None
        self.error_type: str | None = None

    def __enter__(self) -> ToolErrorCapture:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> bool:
        if exc is None or isinstance(exc, ForkVaultError) or not isinstance(exc, Exception):
            return False
        self.error_type = type(exc).__name__
        self.error = {"tool_error": self.error_type, "message": str(exc)}
        return True


def intercept(engine: PolicyEngine, request: ActionRequest) -> Verdict:
    """Pre-execution policy for the action envelope (fail closed for unsupported kinds)."""
    if request.kind in ("fs.write", "fs.delete"):
        try:
            return engine.write(normalize_rel_path(request.target))
        except PathEscapeError as exc:
            return Verdict("fs", "deny", exc.rule_id, exc.message)
    if request.kind == "proc.exec":
        argv = request.args.get("argv")
        if not isinstance(argv, list | tuple) or not all(isinstance(a, str) for a in argv):
            return Verdict("proc", "deny", "builtin.argv", "proc.exec requires an argv list")
        return engine.command([str(a) for a in argv])
    if request.kind in ("tool.call", "db.execute"):
        return Verdict("fs", "allow", "builtin.tool_call", "gated per surface operation")
    return Verdict("fs", "deny", "builtin.unsupported", f"{request.kind} is not available yet")


def _abort(surfaces: list[Surface], scope: StepScope) -> list[str]:
    for surface in reversed(surfaces):
        surface.abort(scope)
    return [s.name for s in surfaces]


@dataclass
class _Step:
    svc: Services
    branch: Branch
    seq: int
    action: ActionDigest

    @property
    def branch_name(self) -> str:
        return self.branch.name

    def emit(
        self,
        event_type: str,
        data: dict[str, JsonValue],
        *,
        node_id: str | None = None,
        severity: Severity = "info",
    ) -> None:
        self.svc.bus.emit(
            event_type,
            data,
            branch=self.branch_name,
            step_seq=self.seq,
            node_id=node_id,
            severity=severity,
        )

    def denied(
        self, code: str, reason: str, rule_id: str, decision_id: str | None
    ) -> StepResult[Any]:
        data: dict[str, JsonValue] = {
            "decision_id": decision_id,
            "code": code,
            "reason": reason,
            "rule_id": rule_id,
        }
        self.emit("step.denied", data, severity="warn")
        return StepResult("denied", error={"forkvault_error": code, "reason": reason})

    def aborted(self, exc: ForkVaultError, reverted: list[str]) -> StepResult[Any]:
        reverted_json: list[JsonValue] = list(reverted)
        data: dict[str, JsonValue] = {
            "code": exc.code,
            "reason": exc.message,
            "surfaces_reverted": reverted_json,
        }
        self.emit("step.aborted", data, severity="warn")
        return StepResult("aborted", error=exc.to_result())


def run_step[T](
    svc: Services,
    branch_name: str,
    request: ActionRequest,
    fn: Callable[[ToolContext], T],
) -> StepResult[T]:
    with svc.refs.lock(branch_name), svc.guard(branch_name):
        branch = svc.refs.read_branch(branch_name)
        if branch.status != "active":
            raise BranchStateError(
                "branch does not accept steps",
                context={"branch": branch_name, "status": branch.status},
            )
        parent = svc.node(branch.head)
        args_hash = digest(TAG_BLOB, canonical_bytes(dict(request.args)))
        action = ActionDigest(kind=request.kind, target=request.target, args_hash=args_hash)
        step = _Step(svc, branch, parent.seq + 1, action)
        step.emit("step.started", {"action": {"kind": action.kind, "target": action.target}})
        try:
            svc.engine.budget.check_steps(step.seq)
        except BudgetExceededError as exc:
            svc.bus.emit("budget.exceeded", _budget_data(exc), branch=branch_name, severity="warn")
            svc.set_status(branch, "halted", exc.code)
            return StepResult("halted", error=exc.to_result())
        return _intercept_and_stage(step, branch.head, parent, request, fn)


def _budget_data(exc: BudgetExceededError) -> dict[str, JsonValue]:
    return {
        "cap": str(exc.context.get("cap")),
        "limit": exc.context.get("limit"),
        "attempted": exc.context.get("attempted"),
    }


def _intercept_and_stage[T](
    step: _Step,
    parent_id: str,
    parent: Node,
    request: ActionRequest,
    fn: Callable[[ToolContext], T],
) -> StepResult[T]:
    svc = step.svc
    step.emit(
        "action.intercepted",
        {"action": step.action.model_dump(mode="json"), "adapter": request.adapter},
    )
    verdict = intercept(svc.engine, request)
    decision = svc.engine.decision(verdict, step.action)
    decision_id = svc.store.put_model(TAG_DECISION, decision)
    step.emit(
        "policy.decided", {"decision": decision.model_dump(mode="json"), "decision_id": decision_id}
    )
    if verdict.effect != "allow":
        code = "FV-APR-001" if verdict.effect == "require_approval" else "FV-POL-001"
        return step.denied(code, verdict.reason, verdict.rule_id, decision_id)
    scope = StepScope(
        step.branch_name, step.seq, parent.state, svc.layout.workspace(step.branch_name)
    )
    begun: list[Surface] = []
    capture = ToolErrorCapture()
    value: T | None = None
    try:
        for surface in svc.surfaces:
            surface.begin_step(scope)
            begun.append(surface)
        ctx = ToolContext(scope, svc.engine, _db_provider(svc))
        with capture:
            value = fn(ctx)
        results: dict[str, SurfaceResult] = {s.name: s.collect(scope) for s in svc.surfaces}
    except PolicyDeniedError as exc:
        _abort(begun, scope)
        return step.denied(exc.code, exc.message, exc.rule_id, decision_id)
    except ForkVaultError as exc:
        return step.aborted(exc, _abort(begun, scope))
    except BaseException:
        _abort(begun, scope)
        raise
    staged = _Staged(scope, parent_id, parent, decision_id, results, capture)
    return _checkpoint(step, staged, value)


def _db_provider(svc: Services) -> DbConnectionProvider | None:
    for surface in svc.surfaces:
        if surface.name == "db" and hasattr(surface, "connection"):
            provider: DbConnectionProvider = surface  # type: ignore[assignment]
            return provider
    return None


@dataclass(frozen=True)
class _Staged:
    scope: StepScope
    parent_id: str
    parent: Node
    decision_id: str
    results: dict[str, SurfaceResult]
    capture: ToolErrorCapture


def _checkpoint[T](step: _Step, staged: _Staged, value: T | None) -> StepResult[T]:
    scope, parent_id, parent = staged.scope, staged.parent_id, staged.parent
    results, capture = staged.results, staged.capture
    svc = step.svc
    outcome: Literal["ok", "tool_error"] = "ok" if capture.error is None else "tool_error"
    state = StateDigest.build(results["fs"].root, results["db"].root, parent.state.http_root)
    record = StepRecord(
        seq=step.seq,
        action=step.action,
        decisions=(staged.decision_id,),
        fs_deltas=results["fs"].deltaset,
        db_deltas=results["db"].deltaset,
        intents_added=(),
        outcome=outcome,
        usage=Usage(),
    )
    node = Node(kind="step", parents=(parent_id,), state=state, step=record)
    node_id = svc.put_node(node)
    branch = step.branch.model_copy(update={"head": node_id})
    try:
        svc.refs.update_branch(branch, step.branch.generation)  # CAS on generation (I-07)
    except ConcurrencyError as exc:
        return step.aborted(exc, _abort(svc.surfaces, scope))
    for surface in svc.surfaces:
        surface.release(scope)
    _write_meta(svc, node_id, step.branch_name)
    for result in results.values():
        for event_type, data in result.events:
            svc.bus.emit(
                event_type, data, branch=step.branch_name, step_seq=step.seq, node_id=node_id
            )
    counts: dict[str, JsonValue] = {
        "fs": results["fs"].count,
        "db": results["db"].count,
        "intents": 0,
    }
    checkpoint: dict[str, JsonValue] = {
        "parents": [parent_id],
        "state": state.model_dump(mode="json"),
        "counts": counts,
        "outcome": outcome,
    }
    step.emit("checkpoint.created", checkpoint, node_id=node_id)
    if capture.error_type is not None:
        return StepResult("tool_error", node_id=node_id, error=capture.error)
    return StepResult("ok", node_id=node_id, value=value)


def _write_meta(svc: Services, node_id: str, branch: str) -> None:
    meta = NodeMeta(
        node_id=node_id, run_id=svc.run_id, created_at=svc.clock.now(), branch_at_creation=branch
    )
    path = svc.layout.meta / f"{node_id.removeprefix('sha256:')}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(meta.model_dump_json(), encoding="utf-8")
