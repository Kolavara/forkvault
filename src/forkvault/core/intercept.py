"""INTERCEPT (ARCHITECTURE §7): normalize → secret scan → policy → decision → approval / budget.

The secret scanner is injected through the :class:`ActionScanner` protocol (implemented by
``forkvault.shield``) so ``core`` never depends on a concrete scanner.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, Protocol
from urllib.parse import urlsplit

from pydantic import JsonValue

from forkvault.core.errors import BudgetExceededError, PathEscapeError
from forkvault.core.hashing import TAG_DECISION
from forkvault.core.models import ActionDigest, SecretFinding
from forkvault.core.relpath import normalize_rel_path
from forkvault.policy.engine import PolicyEngine, Verdict
from forkvault.policy.matchers import normalize_argv
from forkvault.telemetry.events import Severity

if TYPE_CHECKING:
    from forkvault.core.lifecycle import ActionRequest
    from forkvault.core.services import Services

Adapter = Literal["tool", "proc", "http", "mcp", "agent"]


class ActionScanner(Protocol):
    def scan_action(self, kind: str, args: Mapping[str, object]) -> tuple[SecretFinding, ...]: ...

    def scan_file(self, path: str, data: bytes) -> tuple[SecretFinding, ...]: ...

    def redact_args(self, args: Mapping[str, object]) -> object: ...

    def redact(self, text: str) -> str: ...


@dataclass(frozen=True)
class LlmArgs:
    model: str
    est_input_tokens: int
    max_tokens: int


def llm_args(args: Mapping[str, object]) -> LlmArgs | None:
    model, est, cap = args.get("model"), args.get("est_input_tokens"), args.get("max_tokens")
    if not isinstance(model, str) or not isinstance(est, int) or not isinstance(cap, int):
        return None
    if isinstance(est, bool) or isinstance(cap, bool) or est < 0 or cap < 1:
        return None
    return LlmArgs(model, est, cap)


def http_subject(method: str, redacted_url: str) -> str:
    """Approval key shared by INTERCEPT and the egress gate."""
    return f"{method.upper()} {redacted_url}"


def proc_subject(argv: list[str]) -> str:
    return normalize_argv(argv)


def _argv(args: Mapping[str, object]) -> list[str] | None:
    argv = args.get("argv")
    if not isinstance(argv, list | tuple) or not all(isinstance(a, str) for a in argv):
        return None
    return [str(a) for a in argv]


def _http_verdict(engine: PolicyEngine, args: Mapping[str, object]) -> Verdict:
    method, url = args.get("method"), args.get("url")
    if not isinstance(method, str) or not isinstance(url, str):
        return Verdict("http", "deny", "builtin.http_args", "http.request requires method and url")
    host = urlsplit(url).hostname
    if not host:
        return Verdict("http", "deny", "builtin.http_url", "URL has no host")
    verdict = engine.http_request(host, method)
    if verdict.effect == "stage":  # the gate stages during STAGE; INTERCEPT lets it through
        return Verdict("http", "allow", verdict.rule_id, verdict.reason)
    return verdict


def policy_verdict(engine: PolicyEngine, request: ActionRequest) -> Verdict:  # noqa: PLR0911
    """Pre-execution policy for the action envelope."""
    if request.kind in ("fs.write", "fs.delete"):
        try:
            return engine.write(normalize_rel_path(request.target))
        except PathEscapeError as exc:
            return Verdict("fs", "deny", exc.rule_id, exc.message)
    if request.kind == "proc.exec":
        argv = _argv(request.args)
        if argv is None:
            return Verdict("proc", "deny", "builtin.argv", "proc.exec requires an argv list")
        return engine.command(argv)
    if request.kind == "http.request":
        return _http_verdict(engine, request.args)
    if request.kind == "llm.call":
        if llm_args(request.args) is None:
            reason = "llm.call requires model, est_input_tokens, max_tokens"
            return Verdict("llm", "deny", "builtin.llm_args", reason)
        try:
            engine.budget.price_of(str(request.args["model"]))
        except BudgetExceededError as exc:  # unknown price ⇒ the cap cannot be enforced
            return Verdict("budget", "deny", exc.rule_id, exc.message)
        return Verdict("llm", "allow", "budget.precheck", "priced model")
    # Remaining kinds (``ActionKind`` is a closed Literal): tool.call / db.execute, which are
    # enforced per surface operation (paths, SQL authorizer, gated run/request).
    return Verdict("fs", "allow", "builtin.tool_call", "gated per surface operation")


def subject_of(request: ActionRequest, redact: ActionScanner | None) -> str:
    if request.kind == "proc.exec":
        return proc_subject(_argv(request.args) or [])
    if request.kind == "http.request":
        url = str(request.args.get("url", ""))
        return http_subject(
            str(request.args.get("method", "")), redact.redact(url) if redact else url
        )
    return request.target


@dataclass
class Interception:
    verdict: Verdict
    decision_id: str
    findings: tuple[SecretFinding, ...] = field(default_factory=tuple)

    @property
    def secret_block(self) -> bool:
        return self.verdict.rule_id == "builtin.secret_scan"


def evaluate(
    svc: Services, request: ActionRequest, action: ActionDigest, emit: EmitFn
) -> Interception:
    """Policy + secret scan → stored ``PolicyDecision`` (+ telemetry)."""
    verdict = policy_verdict(svc.engine, request)
    findings: tuple[SecretFinding, ...] = ()
    if svc.scanner is not None:
        findings = svc.scanner.scan_action(request.kind, request.args)
    blocking = svc.engine.policy.secrets.on_detect == "block"
    if findings and blocking and not verdict.denied:
        reason = f"secret detected in {findings[0].location} ({findings[0].fingerprint})"
        verdict = Verdict("secret", "deny", "builtin.secret_scan", reason)
    decision = svc.engine.decision(verdict, action, findings)
    decision_id = svc.store.put_model(TAG_DECISION, decision)
    emit(
        "policy.decided", {"decision": decision.model_dump(mode="json"), "decision_id": decision_id}
    )
    for finding in findings:
        emit_secret(emit, "secret" if request.kind != "proc.exec" else "proc", finding, blocking)
    return Interception(verdict, decision_id, findings)


class EmitFn(Protocol):
    def __call__(
        self, event_type: str, data: dict[str, JsonValue], *, severity: Severity = "info"
    ) -> None: ...


def emit_secret(emit: EmitFn, surface: str, finding: SecretFinding, blocked: bool) -> None:
    emit(
        "secret.detected",
        {
            "surface": surface,
            "finding": finding.model_dump(mode="json"),
            "action_taken": "block" if blocked else "warn",
            "canary": False,
        },
        severity="warn",
    )
