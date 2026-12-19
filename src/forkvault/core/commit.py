"""Commit coordinator, journal, and crash recovery (ARCHITECTURE §8). I-09 entry point.

Phase 1 covers the local resources (FS + DB): PLAN → PREPARE (journal, drift check, temps / open
DB transaction) → FINALIZE_LOCAL (DB ``COMMIT``, then FS replaces) → DONE. HTTP flush (Phase 3)
slots in between PREPARE and FINALIZE. Any failure before FINALIZE aborts with the live world
unchanged (``COMMIT_FAILED``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import JsonValue

from forkvault.core.errors import (
    ApprovalRequiredError,
    BranchStateError,
    DriftDetectedError,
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


def commit(svc: Services, branch_name: str, *, approved: bool) -> CommitResult:
    with svc.refs.lock(branch_name), svc.guard(branch_name):
        branch = svc.refs.read_branch(branch_name)
        if branch.status not in ("active", "halted"):
            raise BranchStateError("branch cannot be committed", context={"status": branch.status})
        if svc.engine.policy.commit.require_approval and not approved:
            raise ApprovalRequiredError("commit requires approval (commit.require_approval)")
        base, head = svc.node(branch.baseline), svc.node(branch.head)
        journal = svc.journal.begin(
            CommitJournal(
                commit_id=new_commit_id(svc.ids),
                branch=branch_name,
                base=branch.baseline,
                head=branch.head,
                surfaces=[s.name for s in svc.surfaces],
            )
        )
        prepared: list[tuple[Surface, PreparedSurface]] = []
        try:
            for surface in _ordered(svc, PREPARE_ORDER):
                roots = (surface.root_of(base.state), surface.root_of(head.state))
                prepared.append((surface, surface.prepare_commit(journal.commit_id, *roots)))
        except ForkVaultError as exc:
            for surface, handle in reversed(prepared):
                surface.abort_commit(handle)
            _fail(svc, journal, exc)
            raise
        touched: dict[str, list[str]] = {s.name: h.touched for s, h in prepared}
        plan: dict[str, JsonValue] = {k: len(v) for k, v in touched.items()}
        svc.bus.emit(
            "commit.prepared", {"commit_id": journal.commit_id, "plan": plan}, branch=branch_name
        )
        journal = svc.journal.transition(journal, "FINALIZING")
        by_name = {s.name: (s, h) for s, h in prepared}
        for name in FINALIZE_ORDER:
            if name in by_name:
                surface, handle = by_name[name]
                surface.finalize_commit(handle)
        _complete(svc, journal)
    return CommitResult("COMMITTED", journal.commit_id, branch.head, touched)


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


def recover(svc: Services) -> list[RecoveryAction]:
    """PREPARED ⇒ abort (temps removed; SQLite rolled back). FINALIZING ⇒ redo idempotently.
    FLUSHING (Phase 3) ⇒ PARTIAL, left for a human decision."""
    actions: list[RecoveryAction] = []
    for journal in svc.journal.pending():
        base, head = svc.node(journal.base), svc.node(journal.head)
        if journal.state == "PREPARED":
            for surface in svc.surfaces:
                roots = (surface.root_of(base.state), surface.root_of(head.state))
                surface.recover(journal.commit_id, *roots, redo=False)
            svc.journal.transition(journal, "ABORTED", error_code="FV-COMMIT-004")
            actions.append(RecoveryAction(journal.commit_id, "PREPARED", "aborted"))
        elif journal.state == "FINALIZING":
            for surface in _ordered(svc, FINALIZE_ORDER):
                roots = (surface.root_of(base.state), surface.root_of(head.state))
                surface.recover(journal.commit_id, *roots, redo=True)
            with svc.refs.lock(journal.branch):
                _complete(svc, journal)
            actions.append(RecoveryAction(journal.commit_id, "FINALIZING", "redone"))
        else:
            svc.journal.transition(journal, "PARTIAL", error_code="FV-COMMIT-002")
            actions.append(RecoveryAction(journal.commit_id, journal.state, "partial"))
    return actions
