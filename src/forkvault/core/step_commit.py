"""CHECKPOINT (ARCHITECTURE §7): StateDigest (FS + DB + intent log), Node, head CAS, telemetry.

Budget reconcile happens here, on the usage the step's tools reported: each call is priced at the
model the response named. Spend above a cap (or an unpriceable model) still checkpoints — the
money is already spent — and then halts the branch.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from pydantic import JsonValue

from forkvault.core.errors import BudgetExceededError, ConcurrencyError, ForkVaultError
from forkvault.core.models import (
    ActionDigest,
    Branch,
    Node,
    NodeMeta,
    StateDigest,
    StepRecord,
    Usage,
)
from forkvault.core.services import Services
from forkvault.core.surface import StepScope, SurfaceResult


@dataclass(frozen=True)
class Staged:
    scope: StepScope
    parent: Node
    decision_id: str
    results: dict[str, SurfaceResult]
    error: dict[str, str] | None
    worst_case: Decimal


def _reconcile(svc: Services, staged: Staged) -> tuple[Usage, BudgetExceededError | None]:
    usd, tokens_in, tokens_out, cache = Decimal(0), 0, 0, 0
    halt: BudgetExceededError | None = None
    for report in staged.scope.usage:
        charge = svc.ledger.reconcile(
            report.model,
            (report.input_tokens, report.output_tokens, report.cache_read_tokens),
            staged.worst_case,
        )
        usd += charge.usd
        tokens_in += charge.input_tokens
        tokens_out += charge.output_tokens
        cache += charge.cache_read_tokens
        if not charge.priced and halt is None:
            halt = BudgetExceededError(
                "the response named a model with no price; spend was charged at the worst case",
                code="FV-BUD-002",
                context={"rule_id": "budget.pricing_usd_per_mtok", "cap": "pricing"},
            )
    usage = Usage(
        input_tokens=tokens_in, output_tokens=tokens_out, cache_read_tokens=cache, usd=str(usd)
    )
    return usage, halt or svc.ledger.over_cap()


def checkpoint(
    svc: Services, branch: Branch, action: ActionDigest, staged: Staged
) -> str | ForkVaultError:
    """Write the Node and advance the head; returns the node id, or the CAS failure."""
    scope, parent, results = staged.scope, staged.parent, staged.results
    outcome: Literal["ok", "tool_error"] = "ok" if staged.error is None else "tool_error"
    added = list(scope.intents)
    http_root = svc.intents.extend(parent.state.http_root, added)
    state = StateDigest.build(results["fs"].root, results["db"].root, http_root)
    usage, halt = _reconcile(svc, staged)
    record = StepRecord(
        seq=scope.seq,
        action=action,
        decisions=(staged.decision_id,),
        fs_deltas=results["fs"].deltaset,
        db_deltas=results["db"].deltaset,
        intents_added=tuple(added),
        outcome=outcome,
        usage=usage,
    )
    node = Node(kind="step", parents=(branch.head,), state=state, step=record)
    node_id = svc.put_node(node)
    try:
        svc.refs.update_branch(branch.model_copy(update={"head": node_id}), branch.generation)
    except ConcurrencyError as exc:  # CAS on generation (I-07)
        return exc
    for surface in svc.surfaces:
        surface.release(scope)
    svc.intents.mark(added, "staged", unless=("flushed",))
    _write_meta(svc, node_id, branch.name)
    _emit_after(svc, staged, node_id, state, outcome)
    if halt is not None:
        halt_branch(svc, branch.name, halt)
    return node_id


def halt_branch(svc: Services, branch_name: str, exc: BudgetExceededError) -> None:
    """``budget.exceeded`` + branch ``halted`` (the budget stops the agent, not the operator)."""
    data: dict[str, JsonValue] = {
        "cap": str(exc.context.get("cap", exc.rule_id)),
        "limit": _json(exc.context.get("limit")),
        "attempted": _json(exc.context.get("attempted")),
    }
    svc.bus.emit("budget.exceeded", data, branch=branch_name, severity="warn")
    svc.set_status(svc.refs.read_branch(branch_name), "halted", exc.code)


def _json(value: object) -> JsonValue:
    return value if isinstance(value, int | str) or value is None else str(value)


def _emit_after(
    svc: Services,
    staged: Staged,
    node_id: str,
    state: StateDigest,
    outcome: Literal["ok", "tool_error"],
) -> None:
    scope, results = staged.scope, staged.results
    deferred = [e for r in results.values() for e in r.events] + list(scope.events)
    for event_type, data in deferred:
        svc.bus.emit(event_type, data, branch=scope.branch, step_seq=scope.seq, node_id=node_id)
    counts: dict[str, JsonValue] = {
        "fs": results["fs"].count,
        "db": results["db"].count,
        "intents": len(scope.intents),
    }
    checkpoint_data: dict[str, JsonValue] = {
        "parents": [staged.parent.node_id],
        "state": state.model_dump(mode="json"),
        "counts": counts,
        "outcome": outcome,
    }
    svc.bus.emit(
        "checkpoint.created",
        checkpoint_data,
        branch=scope.branch,
        step_seq=scope.seq,
        node_id=node_id,
    )
    svc.ledger.record_step(len(scope.intents))
    svc.bus.emit("budget.updated", svc.ledger.snapshot(), branch=scope.branch, step_seq=scope.seq)


def _write_meta(svc: Services, node_id: str, branch: str) -> None:
    meta = NodeMeta(
        node_id=node_id, run_id=svc.run_id, created_at=svc.clock.now(), branch_at_creation=branch
    )
    path = svc.layout.meta / f"{node_id.removeprefix('sha256:')}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(meta.model_dump_json(), encoding="utf-8")
