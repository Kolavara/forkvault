"""Shared service bundle for lifecycle, branch, and commit operations."""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

from forkvault.core.approval import Approvals
from forkvault.core.cas import ObjectStore
from forkvault.core.clock import Clock
from forkvault.core.errors import BranchStateError, IntegrityError, ObjectMissingError
from forkvault.core.exchange import HttpProvider, IntentFlusher, ProcProvider
from forkvault.core.hashing import TAG_NODE
from forkvault.core.ids import IdProvider
from forkvault.core.intents import IntentQueue
from forkvault.core.intercept import ActionScanner
from forkvault.core.journal import JournalStore
from forkvault.core.layout import Layout
from forkvault.core.models import Branch, BranchStatus, Node
from forkvault.core.refs import RefStore
from forkvault.core.surface import Surface
from forkvault.policy.engine import PolicyEngine
from forkvault.policy.ledger import RunLedger
from forkvault.telemetry.bus import EventBus


@dataclass
class Services:
    layout: Layout
    store: ObjectStore
    refs: RefStore
    journal: JournalStore
    engine: PolicyEngine
    surfaces: list[Surface]
    bus: EventBus
    clock: Clock
    ids: IdProvider
    run_id: str
    intents: IntentQueue
    ledger: RunLedger
    approvals: Approvals
    scanner: ActionScanner | None = None
    proc: ProcProvider | None = None
    http: HttpProvider | None = None
    flusher: IntentFlusher | None = None
    closers: list[Callable[[], None]] = field(default_factory=list)

    def close(self) -> None:
        """Release background resources (egress proxy threads, HTTP clients)."""
        while self.closers:
            self.closers.pop()()

    def surface(self, name: str) -> Surface:
        for surface in self.surfaces:
            if surface.name == name:
                return surface
        raise BranchStateError("surface not configured", context={"surface": name})

    def node(self, node_id: str) -> Node:
        return self.store.get_model(node_id, TAG_NODE, Node)

    def put_node(self, node: Node) -> str:
        for parent in node.parents:  # I-02: parents exist before the child
            if not self.store.has(parent):
                raise ObjectMissingError("parent node missing", context={"object_id": parent})
        return self.store.put_model(TAG_NODE, node)

    def set_status(self, branch: Branch, status: BranchStatus, reason: str) -> Branch:
        if branch.status == status:
            return branch
        updated = self.refs.update_branch(
            branch.model_copy(update={"status": status}), branch.generation
        )
        self.bus.emit(
            "branch.status_changed",
            {"from": branch.status, "to": status, "reason": reason},
            branch=branch.name,
        )
        return updated

    @contextlib.contextmanager
    def guard(self, branch_name: str) -> Iterator[None]:
        """Integrity failures quarantine the branch (never auto-repaired), then propagate."""
        try:
            yield
        except IntegrityError as exc:
            self.quarantine(branch_name, exc)
            raise

    def quarantine(self, branch_name: str, exc: IntegrityError) -> None:
        self.bus.emit(
            "integrity.violation",
            {
                "object_id": str(exc.context.get("object_id", "")),
                "expected": str(exc.context.get("expected", "")),
                "actual": exc.context.get("actual"),
            },
            branch=branch_name,
            severity="critical",
        )
        if self.refs.has_branch(branch_name):
            self.set_status(self.refs.read_branch(branch_name), "quarantined", exc.code)
