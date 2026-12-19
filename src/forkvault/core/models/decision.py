"""Policy decisions and secret findings (ARCHITECTURE §4)."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import StringConstraints

from forkvault.core.models.base import FrozenModel, Hash

Surface = Literal["fs", "db", "proc", "http", "secret", "budget", "commit", "llm"]
Effect = Literal["allow", "stage", "deny", "require_approval"]
Fingerprint = Annotated[str, StringConstraints(pattern=r"^fp:[0-9a-f]{12}$")]


class SecretFinding(FrozenModel):
    rule_id: str
    location: str
    fingerprint: Fingerprint
    encoding: Literal["raw", "base64", "url", "hex"]


class PolicyDecision(FrozenModel):  # id = H(fv.decision.v1, canon(self))
    surface: Surface
    action: Hash  # ActionDigest id (fv.action.v1)
    effect: Effect
    rule_id: str
    reason: str
    findings: tuple[SecretFinding, ...] = ()
    policy_digest: Hash
