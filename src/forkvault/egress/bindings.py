"""Bound-host credential injection (ARCHITECTURE §10 *Bindings*). Only ``egress/`` calls this.

The agent and its subprocesses only ever hold canaries or ``{{fv:secret:NAME}}`` placeholders.
Real values are substituted here, and only when the destination host is listed in that binding's
``hosts``: on GET passthrough/record and at commit flush. Any placeholder left unresolved after
injection means the destination is not bound to it, so the request is refused (never sent).
"""

from __future__ import annotations

from collections.abc import Sequence

from forkvault.core.errors import EgressError
from forkvault.core.exchange import Headers
from forkvault.core.intents import placeholder
from forkvault.policy.matchers import host_matches
from forkvault.policy.schema import BindingCfg
from forkvault.shield.scanner import Shield


def bound_names(bindings: Sequence[BindingCfg], host: str) -> frozenset[str]:
    return frozenset(b.name for b in bindings if any(host_matches(h, host) for h in b.hosts))


def _inject_body(shield: Shield, body: bytes, names: frozenset[str]) -> bytes:
    for name in sorted(names):
        secret = shield.known.get(name)
        if secret is None:
            continue
        value = secret.value.encode("utf-8")
        body = body.replace(placeholder(name).encode("ascii"), value)
        body = body.replace(secret.canary.encode("ascii"), value)
    return body


def materialize(
    shield: Shield,
    bindings: Sequence[BindingCfg],
    *,
    host: str,
    url: str,
    headers: Headers,
    body: bytes,
) -> tuple[str, Headers, bytes]:
    """Real-credential form of a request to ``host`` (never stored, never logged)."""
    names = bound_names(bindings, host)
    url = shield.inject(url, names)
    out = {k.lower(): shield.inject(v, names) for k, v in headers}
    body = _inject_body(shield, body, names)
    for binding in bindings:
        secret = shield.known.get(binding.name)
        if binding.name in names and secret is not None:
            out[binding.inject.header.lower()] = binding.inject.format.replace(
                "{value}", secret.value
            )
    text = url + "\n" + "\n".join(out.values()) + "\n" + body.decode("utf-8", errors="replace")
    leftover = sorted(Shield.placeholders_in(text))
    if leftover:
        raise EgressError(
            "unresolved secret placeholder for a host that is not bound to it",
            code="FV-HTTP-006",
            context={"placeholders": leftover},
        )
    return url, tuple(sorted(out.items())), body
