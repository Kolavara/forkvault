"""The only live HTTP client in ForkVault (I-09): GET passthrough / record and commit-time flush.

``trust_env=False``: ForkVault never inherits ``HTTP(S)_PROXY`` from its own environment, and
redirects are not followed (a redirect to another host would bypass the host gate).
"""

from __future__ import annotations

from typing import Final

import httpx

from forkvault.core.errors import EgressError
from forkvault.core.exchange import Headers, HttpReply

# Never forwarded upstream, and never relayed back (the body is re-framed by ForkVault).
HOP_BY_HOP: Final = frozenset(
    {
        "connection",
        "proxy-connection",
        "keep-alive",
        "proxy-authorization",
        "proxy-authenticate",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
        "host",
        "content-length",
        "expect",
    }
)


def clean_headers(headers: Headers) -> Headers:
    """Drop hop-by-hop headers; lowercase names; stable order (ARCHITECTURE §4 HttpIntent)."""
    kept = [(k.lower(), v) for k, v in headers if k.lower() not in HOP_BY_HOP]
    return tuple(sorted(kept))


class Upstream:
    def __init__(self, timeout_seconds: float) -> None:
        self._client = httpx.Client(
            trust_env=False, follow_redirects=False, timeout=timeout_seconds
        )

    def send(self, method: str, url: str, headers: Headers, body: bytes) -> HttpReply:
        try:
            response = self._client.request(
                method, url, headers=list(headers), content=body or None
            )
        except httpx.HTTPError as exc:
            raise EgressError(
                f"upstream request failed: {type(exc).__name__}",
                code="FV-HTTP-003",
                context={"method": method},
            ) from exc
        relayed = tuple(
            (k.lower(), v)
            for k, v in response.headers.multi_items()
            if k.lower() not in HOP_BY_HOP and k.lower() != "content-encoding"
        )
        return HttpReply(response.status_code, relayed, response.content)

    def close(self) -> None:
        self._client.close()
