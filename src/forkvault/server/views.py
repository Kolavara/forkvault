"""Builders that turn vault state into API response models (no HTTP concerns here)."""

from __future__ import annotations

from decimal import Decimal

from pydantic import JsonValue

from forkvault.core.hashing import TAG_DECISION, TAG_DELTASET
from forkvault.core.layout import STORAGE_VERSION
from forkvault.core.models import DeltaSet, PolicyDecision
from forkvault.core.models.views import IntentEntry
from forkvault.core.vault import Vault
from forkvault.fs.diff import unified_diff
from forkvault.server.schemas import (
    BudgetLedger,
    DiffResponse,
    NodeDetail,
    PolicySummary,
    StatusResponse,
)


def policy_summary(vault: Vault) -> PolicySummary:
    policy = vault.engine.policy
    return PolicySummary(
        policy_digest=vault.engine.digest,
        commands_default=policy.commands.default,
        http_default=policy.http.default,
        http_read_mode=policy.http.read_mode,
        http_mutating_mode=policy.http.mutating.mode,
        allow_hosts=list(policy.http.allow_hosts),
        deny_hosts=list(policy.http.deny_hosts),
        databases=[db.alias for db in policy.databases],
        approvals_mode=policy.approvals.mode,
        commit_requires_approval=policy.commit.require_approval,
    )


def budget_ledger(vault: Vault) -> BudgetLedger:
    cfg = vault.engine.policy.budget
    caps: dict[str, JsonValue] = {
        "max_steps": cfg.max_steps,
        "max_usd": str(Decimal(cfg.max_usd)),
        "max_input_tokens": cfg.max_input_tokens,
        "max_output_tokens": cfg.max_output_tokens,
        "max_http_intents": cfg.max_http_intents,
        "max_wall_seconds": cfg.max_wall_seconds,
    }
    snapshot = vault.services.ledger.snapshot()
    spent, remaining = snapshot["spent"], snapshot["remaining"]
    if not isinstance(spent, dict) or not isinstance(remaining, dict):  # pragma: no cover
        raise TypeError("ledger snapshot has an unexpected shape")
    return BudgetLedger(caps=caps, spent=spent, remaining=remaining)


def status(vault: Vault, active_branch: str, pending_approvals: int) -> StatusResponse:
    dag = vault.dag()
    return StatusResponse(
        project=vault.root.name,
        run_id=vault.run_id,
        storage_version=STORAGE_VERSION,
        baseline=dag.baseline,
        active_branch=active_branch,
        branches=list(dag.branches),
        policy=policy_summary(vault),
        budget=budget_ledger(vault),
        pending_approvals=pending_approvals,
    )


def node_detail(vault: Vault, ref: str) -> NodeDetail:
    node_id = vault.resolve(ref)
    node = vault.node(node_id)
    store = vault.services.store
    decisions: list[PolicyDecision] = []
    files, rows, intents = [], [], []
    if node.step is not None:
        step = node.step
        decisions = [store.get_model(d, TAG_DECISION, PolicyDecision) for d in step.decisions]
        files = list(store.get_model(step.fs_deltas, TAG_DELTASET, DeltaSet).fs)
        rows = list(store.get_model(step.db_deltas, TAG_DELTASET, DeltaSet).db)
        queue = vault.services.intents
        intents = [IntentEntry(intent_id=i, intent=queue.intent(i)) for i in step.intents_added]
    return NodeDetail(
        summary=vault.index.summary(node_id),
        node=node,
        decisions=decisions,
        files=files,
        db=rows,
        intents=intents,
    )


def diff(vault: Vault, from_ref: str, to_ref: str, *, patch: bool) -> DiffResponse:
    comparison = vault.compare(from_ref, to_ref)
    patches: dict[str, str] = {}
    if patch:
        store = vault.services.store
        patches = {d.path: unified_diff(store, d) for d in comparison.files if d.kind == "file"}
    return DiffResponse(comparison=comparison, patches=patches)
