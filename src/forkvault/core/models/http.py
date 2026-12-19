"""Staged HTTP intents (ARCHITECTURE §4, §6.3). Populated from Phase 3; defined now for the DAG."""

from __future__ import annotations

from typing import Literal

from forkvault.core.models.base import FrozenModel, Hash, MutableModel


class SyntheticResponse(FrozenModel):
    status: int
    headers: tuple[tuple[str, str], ...]
    body: Hash | None


class HttpIntent(FrozenModel):  # id = H(fv.intent.v1, canon(self))
    seq: int
    step_seq: int
    method: Literal["POST", "PUT", "PATCH", "DELETE"]
    url: str
    headers: tuple[tuple[str, str], ...]
    body: Hash | None
    media_type: str | None
    idempotency_key: str
    decision: Hash
    synthetic: SyntheticResponse


class IntentLog(FrozenModel):  # fv.intentlog.v1
    intents: tuple[Hash, ...]


class IntentStatus(MutableModel):
    intent_id: Hash
    state: Literal["staged", "approved", "denied", "flushing", "flushed", "failed", "discarded"]
    attempts: int = 0
    response_status: int | None = None
    response_body: Hash | None = None
    error: str | None = None
