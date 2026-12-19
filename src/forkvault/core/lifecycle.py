"""Transactional step lifecycle: START → INTERCEPT → STAGE → CHECKPOINT (ARCHITECTURE §7).

Denied and aborted steps create no Node. A tool's own exception is not a policy failure: it is
captured into a structured ``tool_error`` result and the step checkpoints with that outcome.
Budget exhaustion (START, the LLM pre-check, or the intent cap) halts the branch, also without a
Node; actual spend above a cap after reconcile checkpoints the step and then halts the branch.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from types import TracebackType
from typing import Any, Literal, TypeVar

from pydantic import JsonValue

from forkvault.core.approval import ApprovalSubject
from forkvault.core.context import DbConnectionProvider, Providers, ToolContext
from forkvault.core.errors import (
    ApprovalRejectedError,
    BranchStateError,
    BudgetExceededError,
    ForkVaultError,
    PolicyDeniedError,
)
from forkvault.core.hashing import TAG_BLOB, canonical_bytes, digest
from forkvault.core.intercept import Adapter, evaluate, llm_args, subject_of
from forkvault.core.models import ActionDigest, ActionKind, Branch, Node
from forkvault.core.scan_writes import scan_file_writes
from forkvault.core.services import Services
from forkvault.core.step_commit import Staged, checkpoint, halt_branch
from forkvault.core.surface import StepScope, Surface, SurfaceResult
from forkvault.telemetry.events import Severity

T = TypeVar("T")
StepStatus = Literal["ok", "tool_error", "denied", "aborted", "halted"]

__all__ = ["ActionRequest", "Adapter", "StepResult", "ToolErrorCapture", "run_step"]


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
    worst_case: Decimal = Decimal(0)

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

    def halted(self, exc: BudgetExceededError) -> StepResult[Any]:
        halt_branch(self.svc, self.branch_name, exc)
        return StepResult("halted", error=exc.to_result())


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
        hashed_args = svc.scanner.redact_args(request.args) if svc.scanner else dict(request.args)
        args_hash = digest(TAG_BLOB, canonical_bytes(hashed_args))
        target = svc.scanner.redact(request.target) if svc.scanner else request.target
        action = ActionDigest(kind=request.kind, target=target, args_hash=args_hash)
        step = _Step(svc, branch, parent.seq + 1, action)
        step.emit("step.started", {"action": {"kind": action.kind, "target": action.target}})
        try:
            svc.ledger.check_start(step.seq)
        except BudgetExceededError as exc:
            return step.halted(exc)
        return _intercept_and_stage(step, parent, request, fn)


def _intercept_and_stage[T](
    step: _Step, parent: Node, request: ActionRequest, fn: Callable[[ToolContext], T]
) -> StepResult[T]:
    svc = step.svc
    step.emit(
        "action.intercepted",
        {"action": step.action.model_dump(mode="json"), "adapter": request.adapter},
    )
    inter = evaluate(svc, request, step.action, step.emit)
    verdict, decision_id = inter.verdict, inter.decision_id
    if verdict.denied:
        code = "FV-SEC-001" if inter.secret_block else "FV-POL-001"
        code = "FV-BUD-002" if verdict.surface == "budget" else code
        return step.denied(code, verdict.reason, verdict.rule_id, decision_id)
    scope = StepScope(
        step.branch_name, step.seq, parent.state, svc.layout.workspace(step.branch_name)
    )
    if (llm := llm_args(request.args)) is not None and request.kind == "llm.call":
        try:
            step.worst_case = svc.ledger.precheck_llm(
                llm.model, llm.est_input_tokens, llm.max_tokens
            )
        except BudgetExceededError as exc:
            return step.halted(exc)
    if verdict.effect == "require_approval":
        subject = subject_of(request, svc.scanner)
        item = ApprovalSubject(
            verdict.surface, subject, verdict.rule_id, verdict.reason, decision_id
        )
        resolution = svc.approvals.ask(step.branch_name, step.seq, item)
        if not resolution.approved:
            rejected = ApprovalRejectedError(resolution.reason)
            return step.denied(rejected.code, resolution.reason, verdict.rule_id, decision_id)
        scope.approved.add(subject)
    return _stage(step, scope, parent, decision_id, fn)


def _stage[T](
    step: _Step, scope: StepScope, parent: Node, decision_id: str, fn: Callable[[ToolContext], T]
) -> StepResult[T]:
    svc = step.svc
    begun: list[Surface] = []
    capture = ToolErrorCapture()
    value: T | None = None
    try:
        for surface in svc.surfaces:
            surface.begin_step(scope)
            begun.append(surface)
        ctx = ToolContext(scope, svc.engine, _db_provider(svc), Providers(svc.proc, svc.http))
        with capture:
            value = fn(ctx)
        _raise_sticky_denial(scope)
        results: dict[str, SurfaceResult] = {s.name: s.collect(scope) for s in svc.surfaces}
        scan_file_writes(svc, results["fs"].deltaset, step.emit)  # may deny: reverted below
    except BudgetExceededError as exc:
        _abort(begun, scope)
        return step.halted(exc)
    except PolicyDeniedError as exc:
        _abort(begun, scope)
        return step.denied(exc.code, exc.message, exc.rule_id, decision_id)
    except ForkVaultError as exc:
        return step.aborted(exc, _abort(begun, scope))
    except BaseException:
        _abort(begun, scope)
        raise
    error = capture.error or scope.tool_error
    staged = Staged(scope, parent, decision_id, results, error, step.worst_case)
    outcome = checkpoint(svc, step.branch, step.action, staged)
    if isinstance(outcome, ForkVaultError):
        return step.aborted(outcome, _abort(svc.surfaces, scope))
    if error is not None:
        return StepResult("tool_error", node_id=outcome, value=value, error=error)
    return StepResult("ok", node_id=outcome, value=value)


def _raise_sticky_denial(scope: StepScope) -> None:
    """A denial recorded by the gate or runner denies the step even if the tool swallowed it."""
    if scope.denial is not None:
        raise scope.denial


def _db_provider(svc: Services) -> DbConnectionProvider | None:
    for surface in svc.surfaces:
        if surface.name == "db" and hasattr(surface, "connection"):
            provider: DbConnectionProvider = surface  # type: ignore[assignment]
            return provider
    return None
