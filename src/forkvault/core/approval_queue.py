"""Human-in-the-loop approval queue (ARCHITECTURE §20): steps wait, a UI or API resolves.

A waiting step writes ``approvals/<id>.json``. A resolver (the Cockpit server, possibly in
another process) writes ``approvals/<id>.resolution.json``. The waiting broker wakes up on an
in-process signal or by polling the file, and removes both files once it has its answer. No
answer within the policy timeout rejects (fail closed), exactly like every other broker.
"""

from __future__ import annotations

import contextlib
import threading
import time
from pathlib import Path
from typing import Final

from pydantic import ValidationError

from forkvault.core.approval import ApprovalRequest, ApprovalResolution
from forkvault.core.clock import Clock, format_ts
from forkvault.core.errors import ApprovalNotFoundError, IntegrityError
from forkvault.core.fsutil import atomic_write_bytes
from forkvault.core.models import MutableModel

RESOLUTION_SUFFIX: Final = ".resolution.json"


class PendingApproval(MutableModel):
    approval_id: str
    surface: str
    subject: str  # secret-free (normalized argv, redacted URL, …)
    rule_id: str
    reason: str
    branch: str
    step_seq: int
    requested_at: str


class ApprovalAnswer(MutableModel):
    approved: bool
    by: str
    reason: str


class ApprovalQueue:
    def __init__(self, directory: Path, clock: Clock) -> None:
        self._dir = directory
        self._clock = clock
        self._changed = threading.Condition()

    def _request_path(self, approval_id: str) -> Path:
        if not approval_id.startswith("apr_") or not approval_id[4:].isalnum():
            raise ApprovalNotFoundError("unknown approval id", context={"approval_id": "?"})
        return self._dir / f"{approval_id}.json"

    def _answer_path(self, approval_id: str) -> Path:
        return self._dir / f"{approval_id}{RESOLUTION_SUFFIX}"

    # ------------------------------------------------------------------ waiting side
    def submit(self, req: ApprovalRequest) -> None:
        pending = PendingApproval(
            approval_id=req.approval_id,
            surface=req.surface,
            subject=req.subject,
            rule_id=req.rule_id,
            reason=req.reason,
            branch=req.branch,
            step_seq=req.step_seq,
            requested_at=format_ts(self._clock.now()),
        )
        self._dir.mkdir(parents=True, exist_ok=True)
        self._answer_path(req.approval_id).unlink(missing_ok=True)  # never reuse a stale answer
        atomic_write_bytes(
            self._request_path(req.approval_id), pending.model_dump_json().encode("utf-8")
        )

    def wait(
        self, approval_id: str, timeout_seconds: float, poll_seconds: float
    ) -> ApprovalAnswer | None:
        """Block until answered (in-process signal or file poll) or the timeout elapses."""
        deadline = time.monotonic() + timeout_seconds
        while True:
            answer = self._read_answer(approval_id)
            remaining = deadline - time.monotonic()
            if answer is not None or remaining <= 0:
                return answer
            with self._changed:
                self._changed.wait(min(poll_seconds, remaining))

    def withdraw(self, approval_id: str) -> None:
        for path in (self._request_path(approval_id), self._answer_path(approval_id)):
            with contextlib.suppress(FileNotFoundError):
                path.unlink()

    def _read_answer(self, approval_id: str) -> ApprovalAnswer | None:
        path = self._answer_path(approval_id)
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            return None
        try:
            return ApprovalAnswer.model_validate_json(raw)
        except ValidationError as exc:
            raise IntegrityError(
                "corrupt approval answer", context={"object_id": approval_id}
            ) from exc

    # ------------------------------------------------------------------ resolving side
    def pending(self) -> list[PendingApproval]:
        """Unanswered requests, oldest first."""
        if not self._dir.is_dir():
            return []
        out = []
        for path in self._dir.glob("apr_*.json"):
            if path.name.endswith(RESOLUTION_SUFFIX) or self._answer_path(path.stem).exists():
                continue
            with contextlib.suppress(FileNotFoundError):  # withdrawn while listing
                out.append(PendingApproval.model_validate_json(path.read_bytes()))
        return sorted(out, key=lambda p: (p.requested_at, p.approval_id))

    def resolve(self, approval_id: str, *, approved: bool, by: str, reason: str) -> PendingApproval:
        """Answer a pending request; unknown or already-answered ids raise ``FV-APR-003``."""
        path = self._request_path(approval_id)
        answer_path = self._answer_path(approval_id)
        if not path.is_file() or answer_path.exists():
            raise ApprovalNotFoundError(
                "no pending approval with this id", context={"approval_id": approval_id}
            )
        pending = PendingApproval.model_validate_json(path.read_bytes())
        answer = ApprovalAnswer(approved=approved, by=by, reason=reason)
        atomic_write_bytes(answer_path, answer.model_dump_json().encode("utf-8"))
        with self._changed:
            self._changed.notify_all()
        return pending


class QueueBroker:
    """``ApprovalBroker`` backed by an :class:`ApprovalQueue` (Cockpit / REST approvals)."""

    def __init__(
        self, queue: ApprovalQueue, *, timeout_seconds: float, poll_seconds: float = 0.05
    ) -> None:
        self.queue = queue
        self._timeout = timeout_seconds
        self._poll = poll_seconds

    def request(self, req: ApprovalRequest) -> ApprovalResolution:
        self.queue.submit(req)
        try:
            answer = self.queue.wait(req.approval_id, self._timeout, self._poll)
        finally:
            self.queue.withdraw(req.approval_id)
        if answer is None:
            return ApprovalResolution(approved=False, by="queue", reason="approval timed out")
        return ApprovalResolution(approved=answer.approved, by=answer.by, reason=answer.reason)
