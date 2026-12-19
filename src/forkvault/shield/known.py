"""Known secret set and deterministic canaries (ARCHITECTURE §10).

Known secrets (exact values) come from: parent-environment variables whose names match
``secrets.env_name_patterns``, every assignment in ``secrets.sources`` files (``.env``…), and all
binding names. Values shorter than ``MIN_SECRET_LEN`` are ignored (``DEBUG=1`` is not a secret).

Each known secret gets a canary ``fvcanary_<12 hex>`` = short hash of (run_id, name): unique per
run and deterministic under a seeded run id. Subprocesses only ever see canaries.
"""

from __future__ import annotations

import base64
import binascii
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, Literal
from urllib.parse import quote

from forkvault.core.errors import ConfigError
from forkvault.core.hashing import TAG_BLOB, fingerprint, hash_obj, short
from forkvault.policy.schema import SecretsCfg

MIN_SECRET_LEN: Final = 8
Encoding = Literal["raw", "base64", "url", "hex"]
_ASSIGN: Final = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_.-]*)\s*=\s*(.*?)\s*$")


def mint_canary(run_id: str, name: str) -> str:
    return "fvcanary_" + short(hash_obj(TAG_BLOB, ["fv-canary", run_id, name]))


def _b64_variants(raw: bytes) -> set[str]:
    """Base64 of ``raw`` at all three alignments (the chars fully determined by ``raw``)."""
    out: set[str] = set()
    n = len(raw)
    for k in range(3):
        enc = base64.b64encode(b"\x00" * k + raw).decode("ascii")
        start = -(-8 * k // 6)  # ceil
        end = (8 * (k + n)) // 6
        core = enc[start:end]
        if len(core) >= MIN_SECRET_LEN:
            out.add(core)
            out.add(core.replace("+", "-").replace("/", "_"))
    return out


def needles(value: str) -> list[tuple[str, Encoding]]:
    """Every searchable encoding of ``value``: raw, URL-encoded, base64 (3 alignments), hex."""
    raw = value.encode("utf-8")
    found: list[tuple[str, Encoding]] = [(value, "raw")]
    url = quote(value, safe="")
    if url != value:
        found.append((url, "url"))
    found += [(v, "base64") for v in sorted(_b64_variants(raw))]
    hexed = binascii.hexlify(raw).decode("ascii")
    found += [(hexed, "hex"), (hexed.upper(), "hex")]
    return found


@dataclass(frozen=True)
class KnownSecret:
    name: str
    value: str = field(repr=False)
    source: str  # "env" | source file name | "binding"
    canary: str

    @property
    def fingerprint(self) -> str:
        return fingerprint(self.value)


@dataclass
class SecretSet:
    secrets: dict[str, KnownSecret] = field(default_factory=dict)

    def __iter__(self) -> Iterator[KnownSecret]:
        return iter(self.secrets.values())

    def __len__(self) -> int:
        return len(self.secrets)

    def get(self, name: str) -> KnownSecret | None:
        return self.secrets.get(name)

    def by_canary(self) -> dict[str, KnownSecret]:
        return {s.canary: s for s in self}


def parse_env_file(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = _ASSIGN.match(line)
        if match is None:
            continue
        value = match.group(2)
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        out[match.group(1)] = value
    return out


def _source_values(root: Path, cfg: SecretsCfg) -> dict[str, tuple[str, str]]:
    found: dict[str, tuple[str, str]] = {}
    for pattern in cfg.sources:
        for path in sorted(root.glob(pattern)):
            if not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:  # fail closed: its values could not be protected
                raise ConfigError(
                    "cannot read a secrets source file", context={"path": path.name}
                ) from exc
            for name, value in parse_env_file(text).items():
                found.setdefault(name, (value, path.name))
    return found


def load_known(root: Path, cfg: SecretsCfg, environ: Mapping[str, str], run_id: str) -> SecretSet:
    patterns = [re.compile(p) for p in cfg.env_name_patterns]
    candidates: dict[str, tuple[str, str]] = {
        name: (value, "env")
        for name, value in sorted(environ.items())
        if any(p.search(name) for p in patterns)
    }
    for name, (value, source) in _source_values(root, cfg).items():
        candidates.setdefault(name, (value, source))
    for binding in cfg.bindings:
        if binding.name in environ:
            candidates[binding.name] = (environ[binding.name], "binding")
    out = SecretSet()
    for name, (value, source) in sorted(candidates.items()):
        if len(value) >= MIN_SECRET_LEN:
            out.secrets[name] = KnownSecret(name, value, source, mint_canary(run_id, name))
    return out
