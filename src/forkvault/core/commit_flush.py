"""FLUSH_HTTP (ARCHITECTURE §8): send staged intents in ``seq`` order, journaling each send.

Real credentials are injected by the flusher (``egress/flush.py``), never here. Every successful
send is appended to the journal and fsynced before the next one starts, so a crash mid-flush is
recovered as an explicit ``PARTIAL`` with the exact flushed / pending split.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from pydantic import JsonValue

from forkvault.core.errors import CommitFailedError, ForkVaultError
from forkvault.core.exchange import FlushOutcome, IntentFlusher
from forkvault.core.journal import CommitJournal
from forkvault.core.services import Services


@dataclass
class FlushReport:
    flushed: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    pending: list[str] = field(default_factory=list)
    first_error: str | None = None

    @property
    def ok(self) -> bool:
        return not self.failed


def plan_intents(svc: Services, base_root: str, head_root: str) -> list[str]:
    """Intents in head but not base, minus any already flushed (e.g. by a retried commit)."""
    return [i for i in svc.intents.between(base_root, head_root) if not svc.intents.is_flushed(i)]


def require_flusher(svc: Services, intents: list[str]) -> IntentFlusher | None:
    """The flusher iff there is something to flush (checked before anything is prepared)."""
    if not intents:
        return None
    if svc.flusher is None:
        raise CommitFailedError(
            "the branch has staged HTTP intents but no flusher is configured",
            context={"intents": len(intents)},
        )
    return svc.flusher


def _send(flusher: IntentFlusher, svc: Services, intent_id: str) -> FlushOutcome:
    intent = svc.intents.intent(intent_id)
    try:
        return flusher.flush(intent, svc.intents.body(intent))
    except ForkVaultError as exc:  # e.g. a binding without a value: never sent, reported
        return FlushOutcome(ok=False, status=None, error=f"{exc.code}: {exc.message}")


def flush_intents(
    svc: Services, flusher: IntentFlusher, journal: CommitJournal
) -> tuple[CommitJournal, FlushReport]:
    report = FlushReport()
    stop_on_error = svc.engine.policy.http.flush.stop_on_error
    svc.intents.mark(list(journal.intents), "approved", unless=("flushed",))
    for index, intent_id in enumerate(journal.intents):
        status = svc.intents.status(intent_id)
        attempt = status.attempts + 1
        svc.intents.set_status(status.model_copy(update={"state": "flushing", "attempts": attempt}))
        outcome = _send(flusher, svc, intent_id)
        body_id = svc.store.put_blob(outcome.response_body) if outcome.response_body else None
        data: dict[str, JsonValue] = {
            "commit_id": journal.commit_id,
            "intent_id": intent_id,
            "status": outcome.status,
            "attempt": attempt,
            "ok": outcome.ok,
        }
        svc.bus.emit(
            "commit.intent_flushed",
            data,
            branch=journal.branch,
            severity="info" if outcome.ok else "warn",
        )
        update: dict[str, object] = {
            "response_status": outcome.status,
            "response_body": body_id,
            "attempts": attempt,
        }
        if outcome.ok:
            journal = svc.journal.record_flushed(journal, intent_id)
            report.flushed.append(intent_id)
            svc.intents.set_status(status.model_copy(update={**update, "state": "flushed"}))
            continue
        report.failed.append(intent_id)
        error = outcome.error or f"HTTP {outcome.status}"
        report.first_error = report.first_error or error
        svc.intents.set_status(
            status.model_copy(update={**update, "state": "failed", "error": error})
        )
        if stop_on_error:
            report.pending = list(journal.intents[index + 1 :])
            break
    return journal, report
