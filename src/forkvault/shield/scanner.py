"""The Secret Shield: exact known-secret / canary matching + pattern rules (ARCHITECTURE §10).

Findings carry fingerprints only (I-10). Canary hits are reported separately because a canary on
an egress path is a *confirmed* exfiltration attempt; in argv, tool args, and file writes a canary
is just the placeholder the process was given, so those scans skip canaries.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from typing import Literal
from urllib.parse import unquote_plus

from forkvault.core.hashing import canonical_bytes, fingerprint, normalize
from forkvault.core.intents import placeholder
from forkvault.core.models import SecretFinding
from forkvault.policy.schema import SecretsCfg
from forkvault.shield.known import Encoding, KnownSecret, SecretSet, needles
from forkvault.shield.patterns import PLACEHOLDER_RE, RuleSet

HitKind = Literal["canary", "known", "pattern", "entropy"]


@dataclass(frozen=True)
class Hit:
    kind: HitKind
    rule_id: str
    location: str
    fingerprint: str
    encoding: Encoding
    name: str | None  # secret name for canary / known hits

    def finding(self) -> SecretFinding:
        return SecretFinding(
            rule_id=self.rule_id,
            location=self.location,
            fingerprint=self.fingerprint,
            encoding=self.encoding,
        )


@dataclass(frozen=True)
class _Needle:
    text: str
    encoding: Encoding
    secret: KnownSecret
    canary: bool


class Shield:
    def __init__(self, cfg: SecretsCfg, known: SecretSet) -> None:
        self.cfg = cfg
        self.known = known
        self.rules = RuleSet(cfg)
        self._needles: list[_Needle] = []
        for secret in known:
            self._needles += [_Needle(t, e, secret, False) for t, e in needles(secret.value)]
            self._needles += [_Needle(t, e, secret, True) for t, e in needles(secret.canary)]
        # Longest first, so a value is attributed to its most specific encoding.
        self._needles.sort(key=lambda n: (-len(n.text), n.text))

    # ------------------------------------------------------------------ scanning
    def scan_text(self, text: str, location: str, *, canaries: bool = True) -> list[Hit]:
        hits: dict[tuple[str, str], Hit] = {}
        decoded = unquote_plus(text) if "%" in text or "+" in text else text
        for needle in self._needles:
            if needle.canary and not canaries:
                continue
            encoding: Encoding | None = None
            if needle.text in text:
                encoding = needle.encoding
            elif needle.encoding == "raw" and needle.text in decoded:
                encoding = "url"
            if encoding is None:
                continue
            secret = needle.secret
            fp = fingerprint(secret.canary if needle.canary else secret.value)
            kind: HitKind = "canary" if needle.canary else "known"
            rule = "builtin.canary" if needle.canary else f"secrets.known[{secret.name}]"
            hits.setdefault((fp, kind), Hit(kind, rule, location, fp, encoding, secret.name))
        known_values = {s.value for s in self.known}
        for pattern in self.rules.scan(text):
            if pattern.text in known_values:
                continue  # already reported as an exact known secret
            kind = "entropy" if pattern.rule_id == "builtin.entropy" else "pattern"
            fp = fingerprint(pattern.text)
            hits.setdefault((fp, kind), Hit(kind, pattern.rule_id, location, fp, "raw", None))
        return list(hits.values())

    def scan_bytes(self, data: bytes, location: str, *, canaries: bool = True) -> list[Hit]:
        return self.scan_text(data.decode("utf-8", errors="replace"), location, canaries=canaries)

    # ------------------------------------------------------------------ core ActionScanner
    def scan_action(self, kind: str, args: Mapping[str, object]) -> tuple[SecretFinding, ...]:
        """INTERCEPT-time scan of argv / tool args (canaries are expected there)."""
        scan = self.cfg.scan
        hits: list[Hit] = []
        argv = args.get("argv")
        if kind == "proc.exec" and scan.argv and isinstance(argv, list | tuple):
            for i, arg in enumerate(argv):
                hits += self.scan_text(str(arg), f"argv[{i}]", canaries=False)
        elif kind == "http.request" and scan.http:
            hits += self.scan_text(_canon_text(args), "http.request", canaries=False)
        elif scan.tool_args:
            hits += self.scan_text(_canon_text(args), "tool_args", canaries=False)
        return tuple(h.finding() for h in hits)

    def scan_file(self, path: str, data: bytes) -> tuple[SecretFinding, ...]:
        hits = self.scan_bytes(data, f"file:{path}", canaries=False)
        return tuple(h.finding() for h in hits if h.kind != "entropy")

    def redact_args(self, args: Mapping[str, object]) -> object:
        """Args for hashing / telemetry with every secret replaced by its fingerprint (I-10)."""
        return _map_strings(normalize(dict(args)), self.redact)

    # ------------------------------------------------------------------ rewriting
    def redact(self, text: str) -> str:
        for needle in self._needles:
            if not needle.canary and needle.text in text:
                text = text.replace(needle.text, needle.secret.fingerprint)
        for pattern in self.rules.scan(text):
            text = text.replace(pattern.text, fingerprint(pattern.text))
        return text

    def to_placeholders(self, text: str, names: Collection[str]) -> str:
        """Canaries of ``names`` → ``{{fv:secret:NAME}}`` (what intents and cassettes store)."""
        for secret in self.known:
            if secret.name in names:
                text = text.replace(secret.canary, placeholder(secret.name))
        return text

    def inject(self, text: str, names: Collection[str]) -> str:
        """Placeholders and canaries of ``names`` → real values. Only egress/ may call this."""
        for secret in self.known:
            if secret.name in names:
                text = text.replace(placeholder(secret.name), secret.value)
                text = text.replace(secret.canary, secret.value)
        return text

    @staticmethod
    def placeholders_in(text: str) -> set[str]:
        return {m.group(0)[len("{{fv:secret:") : -2] for m in PLACEHOLDER_RE.finditer(text)}


def _canon_text(args: Mapping[str, object]) -> str:
    """Args as canonical text for scanning. Byte values are scanned as (lossy) text, not as their
    base64 canonical form: base64 of any body would otherwise trip the entropy heuristic, and
    encoded known secrets are still matched by the needle search."""
    return canonical_bytes(_bytes_as_text(dict(args))).decode("utf-8")


def _bytes_as_text(value: object) -> object:
    if isinstance(value, bytes | bytearray):
        return bytes(value).decode("utf-8", errors="replace")
    if isinstance(value, list | tuple):
        return [_bytes_as_text(v) for v in value]
    if isinstance(value, dict):
        return {k: _bytes_as_text(v) for k, v in value.items()}
    return value


def _map_strings(value: object, fn: Callable[[str], str]) -> object:
    if isinstance(value, str):
        return fn(value)
    if isinstance(value, list):
        return [_map_strings(v, fn) for v in value]
    if isinstance(value, dict):
        return {k: _map_strings(v, fn) for k, v in value.items()}
    return value
