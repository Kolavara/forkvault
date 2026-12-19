"""Synthetic responses for staged mutating requests (``http.mutating.synthetic_responses``).

First matching rule wins, else ``default_status`` with an empty body. The
``X-ForkVault-Staged`` / ``X-ForkVault-Intent`` headers are added by the gate at reply time (they
are not part of the hashed ``SyntheticResponse``, whose id the intent id depends on).
"""

from __future__ import annotations

import fnmatch
import json

from forkvault.core.cas import ObjectStore
from forkvault.core.models import SyntheticResponse
from forkvault.policy.schema import MutatingCfg


def synthetic_for(
    cfg: MutatingCfg, store: ObjectStore, *, host: str, method: str, path: str
) -> tuple[SyntheticResponse, bytes]:
    for rule in cfg.synthetic_responses:
        match = rule.match
        if not fnmatch.fnmatchcase(host.lower(), match.host.lower()):
            continue
        if match.method is not None and match.method != method:
            continue
        if not fnmatch.fnmatchcase(path or "/", match.path):
            continue
        body = b"" if rule.body is None else json.dumps(rule.body, sort_keys=True).encode("utf-8")
        headers = tuple(sorted((k.lower(), v) for k, v in rule.headers.items()))
        blob = store.put_blob(body) if body else None
        return SyntheticResponse(status=rule.status, headers=headers, body=blob), body
    return SyntheticResponse(status=cfg.default_status, headers=(), body=None), b""
