"""The branch intent queue: staged mutating HTTP requests (ARCHITECTURE §4 ``HttpIntent``, §6.3).

An intent log is a CAS object (``fv.intentlog.v1``) whose id is the state's ``http_root``; staging
an intent during a step appends to the step scope and the checkpoint extends the parent's log.
Rolling back or forking therefore needs no extra work: the log is part of the node state.

Flush status is a mutable sidecar (``.forkvault/intents.json``), keyed by intent id. Intent ids
are content hashes that include the lineage position (``seq``) and the staging decision, so the
same id on two branches denotes the same staged request: once flushed, it is flushed for all.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

from pydantic import JsonValue

from forkvault.core.cas import ObjectStore
from forkvault.core.fsutil import atomic_write_bytes
from forkvault.core.hashing import TAG_BLOB, TAG_INTENT, TAG_INTENTLOG, hash_obj, short
from forkvault.core.models import HttpIntent, IntentLog, IntentStatus, SyntheticResponse
from forkvault.core.models.state import EMPTY_INTENT_LOG
from forkvault.core.surface import StepScope

PLACEHOLDER_PREFIX: Final = "{{fv:secret:"
PLACEHOLDER_SUFFIX: Final = "}}"
INTENT_HEADER: Final = "X-ForkVault-Intent"
STAGED_HEADER: Final = "X-ForkVault-Staged"


def placeholder(name: str) -> str:
    """Binding placeholder stored in intents instead of a credential (§10)."""
    return f"{PLACEHOLDER_PREFIX}{name}{PLACEHOLDER_SUFFIX}"


@dataclass(frozen=True)
class IntentDraft:
    """A mutating request the gate decided to stage; secret-free (bindings as placeholders)."""

    method: Literal["POST", "PUT", "PATCH", "DELETE"]
    url: str
    headers: tuple[tuple[str, str], ...]
    body: bytes | None
    media_type: str | None
    decision: str
    synthetic: SyntheticResponse


class IntentQueue:
    def __init__(self, store: ObjectStore, status_path: Path) -> None:
        self._store = store
        self._status_path = status_path
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ logs
    def log(self, root: str) -> tuple[str, ...]:
        if root == EMPTY_INTENT_LOG:
            return ()
        return self._store.get_model(root, TAG_INTENTLOG, IntentLog).intents

    def extend(self, parent_root: str, added: list[str]) -> str:
        if not added:
            return parent_root
        log = IntentLog(intents=(*self.log(parent_root), *added))
        return self._store.put_model(TAG_INTENTLOG, log)

    def intent(self, intent_id: str) -> HttpIntent:
        return self._store.get_model(intent_id, TAG_INTENT, HttpIntent)

    def body(self, intent: HttpIntent) -> bytes | None:
        return None if intent.body is None else self._store.get_blob(intent.body)

    def between(self, base_root: str, head_root: str) -> list[str]:
        """Intents in ``head``'s log that are not in ``base``'s (the commit / rollback delta)."""
        base = set(self.log(base_root))
        return [i for i in self.log(head_root) if i not in base]

    def verify(self, root: str) -> None:
        """Re-hash the log, every intent, and every body blob (I-01)."""
        for intent_id in self.log(root):
            intent = self.intent(intent_id)
            if intent.body is not None:
                self._store.get_blob(intent.body)
            if intent.synthetic.body is not None:
                self._store.get_blob(intent.synthetic.body)

    # ------------------------------------------------------------------ staging
    def stage(self, scope: StepScope, draft: IntentDraft) -> tuple[str, HttpIntent]:
        """Build the deterministic ``HttpIntent`` and append it to the step (thread-safe)."""
        with scope.lock:
            seq = len(self.log(scope.parent.http_root)) + len(scope.intents) + 1
            body_id = None if draft.body is None else self._store.put_blob(draft.body)
            material: list[JsonValue] = [
                "fv-idempotency",
                scope.parent.http_root,
                seq,
                draft.method,
                draft.url,
                [list(h) for h in draft.headers],
                body_id,
            ]
            intent = HttpIntent(
                seq=seq,
                step_seq=scope.seq,
                method=draft.method,
                url=draft.url,
                headers=draft.headers,
                body=body_id,
                media_type=draft.media_type,
                idempotency_key="fv-" + short(hash_obj(TAG_BLOB, material)),
                decision=draft.decision,
                synthetic=draft.synthetic,
            )
            intent_id = self._store.put_model(TAG_INTENT, intent)
            scope.intents.append(intent_id)
        return intent_id, intent

    def pending_count(self, scope: StepScope) -> int:
        with scope.lock:
            return len(self.log(scope.parent.http_root)) + len(scope.intents)

    # ------------------------------------------------------------------ status sidecar
    def statuses(self) -> dict[str, IntentStatus]:
        with self._lock:
            if not self._status_path.is_file():
                return {}
            raw = json.loads(self._status_path.read_text(encoding="utf-8"))
            return {k: IntentStatus.model_validate(v) for k, v in raw.items()}

    def status(self, intent_id: str) -> IntentStatus:
        return self.statuses().get(intent_id) or IntentStatus(intent_id=intent_id, state="staged")

    def set_status(self, status: IntentStatus) -> None:
        with self._lock:
            current = self.statuses()
            current[status.intent_id] = status
            payload = {k: v.model_dump(mode="json") for k, v in sorted(current.items())}
            atomic_write_bytes(self._status_path, json.dumps(payload, indent=2).encode("utf-8"))

    def mark(self, intent_ids: list[str], state: str, *, unless: tuple[str, ...] = ()) -> None:
        for intent_id in intent_ids:
            current = self.status(intent_id)
            if current.state in unless:
                continue
            self.set_status(current.model_copy(update={"state": state}))

    def is_flushed(self, intent_id: str) -> bool:
        return self.status(intent_id).state == "flushed"


def render_intent(intent: HttpIntent, body: bytes | None) -> str:
    """Unified-diff style rendering of one staged request (display only)."""
    lines = [
        f"+++ http intent #{intent.seq} (step {intent.step_seq})",
        f"+{intent.method} {intent.url}",
    ]
    lines += [f"+{name}: {value}" for name, value in intent.headers]
    if body:
        text = body.decode("utf-8", errors="replace")
        lines += ["+", *(f"+{line}" for line in text.splitlines())]
    return "\n".join(lines) + "\n"
