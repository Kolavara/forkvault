"""Pluggable approval broker for ``require_approval`` verdicts (ARCHITECTURE §7 AWAITING_APPROVAL).

Brokers: a programmatic callback (tests, the Phase 4 server), an interactive prompt (CLI), and
static ``auto_deny`` / ``auto_approve``. Every broker is bounded by a timeout, and a timeout, a
broker exception, or a non-interactive terminal all resolve to **rejected** (fail closed).
"""

from __future__ import annotations

import queue
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from pydantic import JsonValue

from forkvault.core.errors import ForkVaultError
from forkvault.core.hashing import TAG_BLOB, hash_obj
from forkvault.telemetry.bus import EventBus


@dataclass(frozen=True)
class ApprovalRequest:
    approval_id: str
    surface: str
    subject: str  # secret-free description: normalized argv, "DELETE https://host/path", …
    rule_id: str
    reason: str
    branch: str
    step_seq: int


@dataclass(frozen=True)
class ApprovalResolution:
    approved: bool
    by: str
    reason: str


@dataclass(frozen=True)
class ApprovalSubject:
    """What needs approving (secret-free)."""

    surface: str
    subject: str
    rule_id: str
    reason: str
    decision_id: str | None = None


class ApprovalBroker(Protocol):
    def request(self, req: ApprovalRequest) -> ApprovalResolution: ...


def _rejected(by: str, reason: str) -> ApprovalResolution:
    return ApprovalResolution(approved=False, by=by, reason=reason)


def resolve_with_timeout(
    fn: Callable[[], ApprovalResolution], timeout_seconds: float, by: str
) -> ApprovalResolution:
    """Run ``fn`` on a daemon thread; no answer within the timeout ⇒ rejected."""
    answers: queue.Queue[ApprovalResolution] = queue.Queue(maxsize=1)

    def worker() -> None:
        try:
            answers.put(fn())
        except (ForkVaultError, OSError, ValueError, RuntimeError, EOFError) as exc:
            answers.put(_rejected(by, f"approver failed: {type(exc).__name__}"))

    threading.Thread(target=worker, name="fv-approval", daemon=True).start()
    try:
        return answers.get(timeout=timeout_seconds)
    except queue.Empty:
        return _rejected(by, "approval timed out")


class StaticBroker:
    """``auto_deny`` / ``auto_approve`` (runtime refuses the latter unless FORKVAULT_TEST=1)."""

    def __init__(self, *, approve: bool, by: str) -> None:
        self._approve = approve
        self._by = by

    def request(self, req: ApprovalRequest) -> ApprovalResolution:
        del req
        reason = "auto-approved" if self._approve else "auto-denied"
        return ApprovalResolution(approved=self._approve, by=self._by, reason=reason)


class CallbackBroker:
    """Programmatic approvals: ``fn(request) -> bool | ApprovalResolution`` within a timeout."""

    def __init__(
        self,
        fn: Callable[[ApprovalRequest], bool | ApprovalResolution],
        *,
        timeout_seconds: float,
        by: str = "callback",
    ) -> None:
        self._fn = fn
        self._timeout = timeout_seconds
        self._by = by

    def request(self, req: ApprovalRequest) -> ApprovalResolution:
        def ask() -> ApprovalResolution:
            answer = self._fn(req)
            if isinstance(answer, ApprovalResolution):
                return answer
            return ApprovalResolution(approved=answer is True, by=self._by, reason="callback")

        return resolve_with_timeout(ask, self._timeout, self._by)


class InteractiveBroker:
    """Terminal prompt; anything but ``y``/``yes`` rejects. Bounded by the policy timeout."""

    def __init__(self, prompt: Callable[[str], str], *, timeout_seconds: float) -> None:
        self._prompt = prompt
        self._timeout = timeout_seconds

    def request(self, req: ApprovalRequest) -> ApprovalResolution:
        question = (
            f"[forkvault] approve {req.surface} action on {req.branch} step {req.step_seq}: "
            f"{req.subject} ({req.rule_id}: {req.reason})? [y/N] "
        )

        def ask() -> ApprovalResolution:
            answer = self._prompt(question).strip().lower()
            approved = answer in ("y", "yes")
            return ApprovalResolution(approved, "interactive", "approved" if approved else "no")

        return resolve_with_timeout(ask, self._timeout, "interactive")


class Approvals:
    """Emits ``approval.requested`` / ``approval.resolved`` around one broker call."""

    def __init__(self, broker: ApprovalBroker, bus: EventBus) -> None:
        self.broker = broker
        self._bus = bus

    def ask(self, branch: str, step_seq: int, item: ApprovalSubject) -> ApprovalResolution:
        surface, subject, rule_id = item.surface, item.subject, item.rule_id
        material: list[JsonValue] = [self._bus.run_id, branch, step_seq, surface, subject, rule_id]
        approval_id = "apr_" + hash_obj(TAG_BLOB, material).removeprefix("sha256:")[:20]
        req = ApprovalRequest(approval_id, surface, subject, rule_id, item.reason, branch, step_seq)
        self._bus.emit(
            "approval.requested",
            {
                "approval_id": approval_id,
                "subject": subject,
                "decision_id": item.decision_id,
                "rule_id": rule_id,
            },
            branch=branch,
            step_seq=step_seq,
        )
        resolution = self.broker.request(req)
        self._bus.emit(
            "approval.resolved",
            {
                "approval_id": approval_id,
                "approved": resolution.approved,
                "by": resolution.by,
                "reason": resolution.reason,
            },
            branch=branch,
            step_seq=step_seq,
            severity="info" if resolution.approved else "warn",
        )
        return resolution
