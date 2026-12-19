"""Secret pattern rules: built-ins + user ``secrets.rules`` + entropy heuristic (ARCHITECTURE §10).

Pattern and entropy hits are subject to ``secrets.allowlist``; canaries and binding placeholders
are never reported by these rules (they are tracked exactly by the known-secret matcher).
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Final, Literal

from forkvault.policy.schema import SecretsCfg

Severity = Literal["high", "medium"]

BUILTIN_RULES: Final[tuple[tuple[str, str, Severity], ...]] = (
    ("anthropic_api_key", r"sk-ant-[A-Za-z0-9_-]{20,}", "high"),
    ("aws_access_key_id", r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b", "high"),
    ("github_token", r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})", "high"),
    ("slack_token", r"\bxox[abprs]-[A-Za-z0-9-]{10,}", "high"),
    ("stripe_secret_key", r"\b[rs]k_live_[A-Za-z0-9]{16,}", "high"),
    ("google_api_key", r"\bAIza[0-9A-Za-z_-]{35}", "high"),
    ("private_key_pem", r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----", "high"),
    ("jwt", r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}", "medium"),
    ("bearer_token", r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{20,}", "medium"),
)

CANARY_RE: Final = re.compile(r"fvcanary_[0-9a-f]{12}")
PLACEHOLDER_RE: Final = re.compile(r"\{\{fv:secret:[A-Za-z_][A-Za-z0-9_]*\}\}")
# Entropy candidates: long tokens in assignment / header contexts (``k=v``, ``k: v``, JSON).
_ENTROPY_CANDIDATE: Final = r"([=:])\s*[\"']?([A-Za-z0-9+/_\-.~]{%d,})"
# A ``:`` is not an assignment when it is a URL's scheme separator (``https://``) or port
# separator (``//host:8080/``). Those runs are scored per host label / path segment instead.
_SCHEME_BEFORE: Final = re.compile(r"(?<![A-Za-z0-9+.\-])[A-Za-z][A-Za-z0-9+.\-]*\Z")
_HOST_BEFORE: Final = re.compile(
    r"//(?:[^\s/@:]+(?::[^\s/@]*)?@)?(?:\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9.\-]+)\Z"
)
_PORT_THEN_PATH: Final = re.compile(r"\d{1,5}(?=/|\Z)")


@dataclass(frozen=True)
class PatternRule:
    rule_id: str
    regex: re.Pattern[str]
    severity: Severity


@dataclass(frozen=True)
class PatternHit:
    rule_id: str
    text: str
    severity: Severity


def token_like(token: str) -> bool:
    """Credential-shaped: contains a digit and a letter (filters media types, words, paths)."""
    return any(c.isdigit() for c in token) and any(c.isalpha() for c in token)


def shannon_entropy(token: str) -> float:
    counts = Counter(token)
    total = len(token)
    return -sum((n / total) * math.log2(n / total) for n in counts.values())


def entropy_candidates(text: str, match: re.Match[str]) -> list[str]:
    """The tokens one entropy-regex match contributes.

    In an assignment context (``key=value``, ``Header: value``) that is the whole value. In a URL
    context it is each host label and path segment: ``//host:8080/api/v1/billing-reconcile`` is
    structure, not one opaque value, and scoring the whole run made the verdict depend on the
    port digits and the host spelling. A random path segment or subdomain is still one candidate.
    """
    sep, token = match.group(1), match.group(2)
    if sep != ":":
        return [token]
    start = match.start(1)
    if token.startswith("//") and _SCHEME_BEFORE.search(text, 0, start):
        host, _, path = token[2:].partition("/")
        return [*host.split("."), *path.split("/")]
    port = _PORT_THEN_PATH.match(token)
    if port and _HOST_BEFORE.search(text, 0, start):
        return token[port.end() :].split("/")
    return [token]


class RuleSet:
    def __init__(self, cfg: SecretsCfg) -> None:
        self._cfg = cfg
        rules = [
            PatternRule(f"builtin.{rid}", re.compile(rx), sev) for rid, rx, sev in BUILTIN_RULES
        ]
        rules += [
            PatternRule(f"secrets.rules[{i}]", re.compile(rule.pattern), rule.severity)
            for i, rule in enumerate(cfg.rules)
        ]
        self.rules: tuple[PatternRule, ...] = tuple(rules)
        self._allow = tuple(re.compile(p) for p in cfg.allowlist)
        self._entropy = re.compile(_ENTROPY_CANDIDATE % cfg.entropy.min_length)

    def _allowed(self, text: str) -> bool:
        if CANARY_RE.search(text) or PLACEHOLDER_RE.search(text):
            return True
        return any(rx.search(text) for rx in self._allow)

    def scan(self, text: str) -> list[PatternHit]:
        hits: list[PatternHit] = []
        seen: set[str] = set()
        for rule in self.rules:
            for match in rule.regex.finditer(text):
                found = match.group(0)
                if found in seen or self._allowed(found):
                    continue
                seen.add(found)
                hits.append(PatternHit(rule.rule_id, found, rule.severity))
        if self._cfg.entropy.enabled:
            hits += self._entropy_hits(text, seen)
        return hits

    def _entropy_hits(self, text: str, seen: set[str]) -> list[PatternHit]:
        hits: list[PatternHit] = []
        threshold = self._cfg.entropy.threshold
        min_length = self._cfg.entropy.min_length
        for match in self._entropy.finditer(text):
            for token in entropy_candidates(text, match):
                if len(token) < min_length or not token_like(token):
                    continue
                if token in seen or any(token in s or s in token for s in seen):
                    continue
                if shannon_entropy(token) <= threshold or self._allowed(token):
                    continue
                seen.add(token)
                hits.append(PatternHit("builtin.entropy", token, "medium"))
        return hits
