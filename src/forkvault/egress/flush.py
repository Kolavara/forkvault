"""Commit-time HTTP flush (ARCHITECTURE §8 FLUSH_HTTP). The only path that sends a mutation.

Each intent is sent exactly as staged, with real credentials injected only for hosts bound to
them (``egress/bindings.py``) and an ``Idempotency-Key`` derived from the intent content, so a
retried commit (after ``COMMIT_PARTIAL``) is safe for idempotency-aware servers.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from forkvault.core.errors import EgressError
from forkvault.core.exchange import FlushOutcome
from forkvault.core.models import HttpIntent
from forkvault.egress.bindings import materialize
from forkvault.egress.upstream import Upstream
from forkvault.policy.schema import Policy
from forkvault.shield.scanner import Shield


class HttpFlusher:
    def __init__(self, policy: Policy, shield: Shield, upstream: Upstream) -> None:
        self._policy = policy
        self._shield = shield
        self._upstream = upstream

    def flush(self, intent: HttpIntent, body: bytes | None) -> FlushOutcome:
        host = (urlsplit(intent.url).hostname or "").lower()
        idempotency = (self._policy.http.flush.idempotency_header.lower(), intent.idempotency_key)
        try:
            url, headers, payload = materialize(
                self._shield,
                self._policy.secrets.bindings,
                host=host,
                url=intent.url,
                headers=(*intent.headers, idempotency),
                body=body or b"",
            )
            reply = self._upstream.send(intent.method, url, headers, payload)
        except EgressError as exc:
            return FlushOutcome(ok=False, status=None, error=f"{exc.code}: {exc.message}")
        ok = reply.status < 400
        return FlushOutcome(
            ok=ok,
            status=reply.status,
            error=None if ok else f"HTTP {reply.status}",
            response_body=reply.body,
        )
