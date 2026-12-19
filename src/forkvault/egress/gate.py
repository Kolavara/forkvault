"""``EgressGate``: the only egress decision point (ARCHITECTURE §6.3). Both entry points — the
in-process transport (``ToolContext.request``) and the loopback proxy — call :meth:`handle`.

Order (first terminal verdict wins):
1. Secret shield on URL, headers, body. A canary (placeholder credential) bound for a host that
   is not bound to it is a confirmed exfiltration attempt ⇒ ``critical`` alert + deny. Raw secrets
   ⇒ ``secrets.on_detect`` (``block``; on egress ``warn`` behaves like ``redact``: I-10).
2. Host policy (``deny_hosts`` > ``allow_hosts`` > ``default``), then method class.
3. Reads ⇒ ``read_mode``. Mutations ⇒ approval rules, the intent budget, then STAGE: an
   ``HttpIntent`` is appended to the step and a synthetic response is returned. Nothing is sent.

Every denial is sticky on the step scope: the step is denied even if the process ignores the 403.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from urllib.parse import urlsplit

from pydantic import JsonValue

from forkvault.core.approval import Approvals, ApprovalSubject
from forkvault.core.cas import ObjectStore
from forkvault.core.errors import (
    EgressError,
    ForkVaultError,
    PolicyDeniedError,
    SecretLeakBlockedError,
)
from forkvault.core.exchange import HttpReply, HttpRequestSpec
from forkvault.core.hashing import TAG_BLOB, TAG_DECISION, hash_obj, short
from forkvault.core.intents import INTENT_HEADER, STAGED_HEADER, IntentDraft, IntentQueue
from forkvault.core.intercept import http_subject
from forkvault.core.models import ActionDigest
from forkvault.core.surface import StepScope
from forkvault.egress.bindings import bound_names
from forkvault.egress.reads import ReadPath, ReadRequest
from forkvault.egress.synthetic import synthetic_for
from forkvault.egress.upstream import clean_headers
from forkvault.policy.engine import READ_METHODS, PolicyEngine, Verdict
from forkvault.policy.ledger import RunLedger
from forkvault.shield.scanner import Hit, Shield
from forkvault.telemetry.bus import EventBus


def error_reply(status: int, exc: ForkVaultError) -> HttpReply:
    body = json.dumps(exc.to_result(), sort_keys=True).encode("utf-8")
    return HttpReply(status, (("content-type", "application/json"),), body)


@dataclass(frozen=True)
class GateDeps:
    engine: PolicyEngine
    shield: Shield
    intents: IntentQueue
    store: ObjectStore
    bus: EventBus
    approvals: Approvals
    ledger: RunLedger
    reads: ReadPath


class EgressGate:
    def __init__(self, deps: GateDeps) -> None:
        self._d = deps
        self._policy = deps.engine.policy

    # ------------------------------------------------------------------ entry points
    def request(self, scope: StepScope, spec: HttpRequestSpec) -> HttpReply:
        """In-process path (``HttpProvider``): a denial raises into the tool."""
        reply = self.handle(scope, spec)
        if scope.denial is not None:
            raise scope.denial
        return reply

    def handle(self, scope: StepScope, spec: HttpRequestSpec) -> HttpReply:
        """Proxy path: a denial becomes a 403 for the client and is sticky on the step."""
        try:
            return self._decide(scope, spec)
        except PolicyDeniedError as exc:
            scope.deny(exc)
            return error_reply(403, exc)
        except EgressError as exc:  # upstream failure on a read: not a policy event
            return error_reply(502, exc)

    def tunnel(self, scope: StepScope, host: str) -> None:
        """``CONNECT``: host-level gating only; the host must be in ``opaque_tunnel_hosts``."""
        verdict = self._d.engine.host(host)
        if not verdict.denied and not any(
            h.lower() == host.lower() for h in self._policy.http.opaque_tunnel_hosts
        ):
            reason = "CONNECT is only allowed to opaque_tunnel_hosts (TLS is not inspected)"
            verdict = Verdict("http", "deny", "http.opaque_tunnel_hosts", reason)
        if verdict.denied:
            exc = PolicyDeniedError(verdict.reason, context={"rule_id": verdict.rule_id})
            scope.deny(exc)
            raise exc

    # ------------------------------------------------------------------ decision
    def _decide(self, scope: StepScope, spec: HttpRequestSpec) -> HttpReply:
        split = urlsplit(spec.url)
        host = (split.hostname or "").lower()
        if split.scheme not in ("http", "https") or not host:
            raise PolicyDeniedError(
                "only absolute http(s) URLs are allowed", context={"rule_id": "builtin.http_url"}
            )
        bound = bound_names(self._policy.secrets.bindings, host)
        req = ReadRequest(
            spec.method.upper(), spec.url, host, clean_headers(spec.headers), spec.body, bound
        )
        req = self._scan(scope, req)
        verdict = self._d.engine.http_request(host, req.method)
        decision_id = self._record(verdict, req)
        if verdict.denied:
            raise PolicyDeniedError(verdict.reason, context={"rule_id": verdict.rule_id})
        if verdict.effect == "require_approval":
            self._approve(scope, verdict, req, decision_id)
        if req.method in READ_METHODS:
            return self._d.reads.read(scope, req)
        return self._stage(scope, req, decision_id, split.path)

    def _scan(self, scope: StepScope, req: ReadRequest) -> ReadRequest:
        shield = self._d.shield
        hits = shield.scan_text(req.url, "http.url")
        for name, value in req.headers:
            hits += shield.scan_text(f"{name}: {value}", f"http.header:{name}")
        hits += shield.scan_bytes(req.body, "http.body")
        leaks = [h for h in hits if h.kind == "canary" and h.name not in req.bound]
        if leaks:
            for hit in leaks:
                self._alert(scope, hit, "block", critical=True)
            raise SecretLeakBlockedError(
                "placeholder credential observed on egress: confirmed exfiltration attempt",
                code="FV-SEC-002",
                context={"rule_id": "builtin.canary", "fingerprint": leaks[0].fingerprint},
            )
        text = req.url + "\n" + "\n".join(v for _, v in req.headers) + "\n"
        stray = (
            Shield.placeholders_in(text + req.body.decode("utf-8", errors="replace")) - req.bound
        )
        if stray:
            raise SecretLeakBlockedError(
                "secret placeholder addressed to a host that is not bound to it",
                context={"rule_id": "secrets.bindings", "placeholders": sorted(stray)},
            )
        raw = [h for h in hits if h.kind != "canary"]
        if not raw:
            return req
        block = self._policy.secrets.on_detect == "block"
        for hit in raw:
            self._alert(scope, hit, "block" if block else "redact", critical=False)
        if block:
            raise SecretLeakBlockedError(
                f"secret detected in {raw[0].location} ({raw[0].fingerprint})",
                context={"rule_id": raw[0].rule_id},
            )
        return replace(
            req,
            url=shield.redact(req.url),
            headers=tuple((k, shield.redact(v)) for k, v in req.headers),
            body=shield.redact(req.body.decode("utf-8", errors="replace")).encode("utf-8"),
        )

    def _alert(self, scope: StepScope, hit: Hit, action: str, *, critical: bool) -> None:
        data: dict[str, JsonValue] = {
            "surface": "http",
            "finding": hit.finding().model_dump(mode="json"),
            "action_taken": action,
            "canary": hit.kind == "canary",
        }
        self._d.bus.emit(
            "secret.detected",
            data,
            branch=scope.branch,
            step_seq=scope.seq,
            severity="critical" if critical else "warn",
        )

    def _stored(self, req: ReadRequest) -> ReadRequest:
        """Secret-free form: bound canaries → ``{{fv:secret:NAME}}`` placeholders."""
        shield, bound = self._d.shield, req.bound
        body = req.body.decode("latin-1")
        return replace(
            req,
            url=shield.to_placeholders(req.url, bound),
            headers=tuple((k, shield.to_placeholders(v, bound)) for k, v in req.headers),
            body=shield.to_placeholders(body, bound).encode("latin-1"),
        )

    def _record(self, verdict: Verdict, req: ReadRequest) -> str:
        stored = self._stored(req)
        args: list[JsonValue] = [
            stored.method,
            stored.url,
            [list(h) for h in stored.headers],
            hash_obj(TAG_BLOB, stored.body),
        ]
        action = ActionDigest(
            kind="http.request", target=stored.url, args_hash=hash_obj(TAG_BLOB, args)
        )
        return self._d.store.put_model(TAG_DECISION, self._d.engine.decision(verdict, action))

    def _approve(
        self, scope: StepScope, verdict: Verdict, req: ReadRequest, decision_id: str
    ) -> None:
        subject = http_subject(req.method, self._d.shield.redact(req.url))
        with scope.lock:
            if subject in scope.approved:
                return
        item = ApprovalSubject("http", subject, verdict.rule_id, verdict.reason, decision_id)
        resolution = self._d.approvals.ask(scope.branch, scope.seq, item)
        if not resolution.approved:
            raise PolicyDeniedError(
                f"approval rejected: {resolution.reason}",
                code="FV-APR-002",
                context={"rule_id": verdict.rule_id},
            )
        with scope.lock:
            scope.approved.add(subject)

    def _stage(self, scope: StepScope, req: ReadRequest, decision_id: str, path: str) -> HttpReply:
        self._d.ledger.check_intents(self._d.intents.pending_count(scope) + 1)
        stored = self._stored(req)
        synthetic, synthetic_body = synthetic_for(
            self._policy.http.mutating, self._d.store, host=req.host, method=req.method, path=path
        )
        media_type = dict(stored.headers).get("content-type")
        draft = IntentDraft(
            method=stored.method,  # type: ignore[arg-type]  # mutating methods only reach here
            url=stored.url,
            headers=stored.headers,
            body=stored.body or None,
            media_type=media_type,
            decision=decision_id,
            synthetic=synthetic,
        )
        intent_id, intent = self._d.intents.stage(scope, draft)
        scope.defer(
            "http.intent.staged",
            {
                "intent_id": intent_id,
                "intent": intent.model_dump(mode="json"),
                "synthetic_status": synthetic.status,
            },
        )
        headers = (*synthetic.headers, (STAGED_HEADER, "true"), (INTENT_HEADER, short(intent_id)))
        return HttpReply(synthetic.status, headers, synthetic_body)
