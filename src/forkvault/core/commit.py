"""Commit coordinator, journal, and crash recovery (ARCHITECTURE §8). I-09 entry point.

Last-Resource commit: PLAN → PREPARE (journal, drift check, FS temps / open DB transaction) →
FLUSH_HTTP (staged intents in order, journaled one by one) → FINALIZE_LOCAL (DB ``COMMIT``, then
FS replaces) → DONE. Any failure before the first successful send aborts with the live world
unchanged (``COMMIT_FAILED``). A failure after k > 0 sends rolls the local resources back and ends
``COMMIT_PARTIAL`` with the flushed / pending split; retrying the commit flushes only the rest.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from pydantic import JsonValue

from forkvault.core.commit_flush import FlushReport, flush_intents, plan_intents, require_flusher
from forkvault.core.errors import (
    ApprovalRequiredError,
    BranchStateError,
    CommitPartialError,
    DriftDetectedError,
    EgressError,
    ForkVaultError,
)
from forkvault.core.ids import new_commit_id
from forkvault.core.journal import CommitJournal
from forkvault.core.services import Services
from forkvault.core.surface import PreparedSurface, Surface

PREPARE_ORDER = ("fs", "db")
FINALIZE_ORDER = ("db", "fs")


@dataclass(frozen=True)
class CommitResult:
    outcome: Literal["COMMITTED"]
    commit_id: str
    new_baseline: str
    touched: dict[str, list[str]]
    flushed: list[str] = field(default_factory=list)


def _ordered(svc: Services, order: tuple[str, ...]) -> list[Surface]:
    return [s for name in order for s in svc.surfaces if s.name == name]


def _fail(svc: Services, journal: CommitJournal, exc: ForkVaultError) -> None:
    svc.journal.transition(journal, "ABORTED", error_code=exc.code)
    if isinstance(exc, DriftDetectedError):
        found = exc.context.get("paths") or exc.context.get("tables") or []
        listed: list[JsonValue] = [str(x) for x in found]
        svc.bus.emit(
            "drift.detected",
            {"surface": str(exc.context.get("surface", "")), "paths_or_tables": listed},
            branch=journal.branch,
            severity="warn",
        )
    svc.bus.emit(
        "commit.failed",
        {"commit_id": journal.commit_id, "code": exc.code, "reason": exc.message},
        branch=journal.branch,
        severity="warn",
    )


def _abort_local(prepared: list[tuple[Surface, PreparedSurface]]) -> None:
    for surface, handle in reversed(prepared):
        surface.abort_commit(handle)


def commit(svc: Services, branch_name: str, *, approved: bool) -> CommitResult:
    with svc.refs.lock(branch_name), svc.guard(branch_name):
        branch = svc.refs.read_branch(branch_name)
        if branch.status not in ("active", "halted"):
            raise BranchStateError("branch cannot be committed", context={"status": branch.status})
        if svc.engine.policy.commit.require_approval and not approved:
            raise ApprovalRequiredError("commit requires approval (commit.require_approval)")
        base, head = svc.node(branch.baseline), svc.node(branch.head)
        intents = plan_intents(svc, base.state.http_root, head.state.http_root)
        flusher = require_flusher(svc, intents)
        journal = svc.journal.begin(
            CommitJournal(
                commit_id=new_commit_id(svc.ids),
                branch=branch_name,
                base=branch.baseline,
                head=branch.head,
                surfaces=[s.name for s in svc.surfaces],
                intents=intents,
            )
        )
        prepared: list[tuple[Surface, PreparedSurface]] = []
        try:
            for surface in _ordered(svc, PREPARE_ORDER):
                roots = (surface.root_of(base.state), surface.root_of(head.state))
                prepared.append((surface, surface.prepare_commit(journal.commit_id, *roots)))
        except ForkVaultError as exc:
            _abort_local(prepared)
            _fail(svc, journal, exc)
            raise
        touched: dict[str, list[str]] = {s.name: h.touched for s, h in prepared}
        plan: dict[str, JsonValue] = {k: len(v) for k, v in touched.items()}
        plan["intents"] = len(intents)
        svc.bus.emit(
            "commit.prepared", {"commit_id": journal.commit_id, "plan": plan}, branch=branch_name
        )
        flushed: list[str] = []
        if flusher is not None:
            journal = svc.journal.transition(journal, "FLUSHING")
            journal, report = flush_intents(svc, flusher, journal)
            if not report.ok:
                _abort_local(prepared)
                _flush_failed(svc, journal, report)
            flushed = report.flushed
        journal = svc.journal.transition(journal, "FINALIZING")
        by_name = {s.name: (s, h) for s, h in prepared}
        for name in FINALIZE_ORDER:
            if name in by_name:
                surface, handle = by_name[name]
                surface.finalize_commit(handle)
        _complete(svc, journal)
    touched["http"] = flushed
    return CommitResult("COMMITTED", journal.commit_id, branch.head, touched, flushed)


def _flush_failed(svc: Services, journal: CommitJournal, report: FlushReport) -> None:
    """Local resources are already rolled back. 0 sends ⇒ COMMIT_FAILED, else COMMIT_PARTIAL."""
    reason = f"HTTP flush failed: {report.first_error}"
    if not report.flushed:
        exc = EgressError(reason, code="FV-HTTP-005", context={"failed": report.failed})
        _fail(svc, journal, exc)
        raise exc
    pending = [i for i in journal.intents if i not in report.flushed]
    svc.journal.transition(journal, "PARTIAL", error_code="FV-COMMIT-002")
    flushed_json: list[JsonValue] = list(report.flushed)
    pending_json: list[JsonValue] = list(pending)
    svc.bus.emit(
        "commit.partial",
        {"commit_id": journal.commit_id, "flushed": flushed_json, "pending": pending_json},
        branch=journal.branch,
        severity="critical",
    )
    raise CommitPartialError(
        reason + " after earlier intents were sent; local changes were rolled back",
        context={"commit_id": journal.commit_id, "flushed": report.flushed, "pending": pending},
    )


def _complete(svc: Services, journal: CommitJournal) -> None:
    svc.journal.transition(journal, "DONE")
    svc.refs.write_baseline(journal.head)
    branch = svc.refs.read_branch(journal.branch)
    svc.set_status(branch, "committed", journal.commit_id)
    svc.bus.emit(
        "commit.completed",
        {"commit_id": journal.commit_id, "new_baseline": journal.head},
        branch=journal.branch,
    )


@dataclass(frozen=True)
class RecoveryAction:
    commit_id: str
    previous_state: str
    outcome: Literal["aborted", "redone", "partial"]


def recover(svc: Services, *, branch: str | None = None) -> list[RecoveryAction]:
    """PREPARED ⇒ abort (temps removed; SQLite rolled back). FINALIZING ⇒ redo idempotently.
    FLUSHING ⇒ local resources aborted, journal PARTIAL: the human decides (retry the commit to
    flush only the intents that were not journaled as sent)."""
    actions: list[RecoveryAction] = []
    for journal in svc.journal.pending():
        if branch is not None and journal.branch != branch:
            continue
        base, head = svc.node(journal.base), svc.node(journal.head)
        if journal.state == "FINALIZING":
            for surface in _ordered(svc, FINALIZE_ORDER):
                roots = (surface.root_of(base.state), surface.root_of(head.state))
                surface.recover(journal.commit_id, *roots, redo=True)
            with svc.refs.lock(journal.branch):
                _complete(svc, journal)
            actions.append(RecoveryAction(journal.commit_id, "FINALIZING", "redone"))
            continue
        for surface in svc.surfaces:
            roots = (surface.root_of(base.state), surface.root_of(head.state))
            surface.recover(journal.commit_id, *roots, redo=False)
        if journal.state == "PREPARED":
            svc.journal.transition(journal, "ABORTED", error_code="FV-COMMIT-004")
            actions.append(RecoveryAction(journal.commit_id, "PREPARED", "aborted"))
            continue
        svc.intents.mark(list(journal.flushed), "flushed")
        pending = [i for i in journal.intents if i not in journal.flushed]
        svc.intents.mark(pending, "approved", unless=("flushed",))
        svc.journal.transition(journal, "PARTIAL", error_code="FV-COMMIT-002")
        actions.append(RecoveryAction(journal.commit_id, journal.state, "partial"))
    return actions
