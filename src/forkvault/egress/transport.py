"""``httpx`` transport that routes an in-process client through the egress gate (§6.3).

    with gated_client(ctx) as client:
        client.post("https://api.example.com/v1/items", json={...})   # staged, never sent

Decisions are identical to the proxy path: both end in ``EgressGate.handle``.
"""

from __future__ import annotations

import httpx

from forkvault.core.context import ToolContext


class ForkVaultTransport(httpx.BaseTransport):
    def __init__(self, ctx: ToolContext) -> None:
        self._ctx = ctx

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        reply = self._ctx.request(
            request.method,
            str(request.url),
            headers=dict(request.headers.items()),
            body=request.read(),
        )
        return httpx.Response(reply.status, headers=list(reply.headers), content=reply.body)


def gated_client(ctx: ToolContext) -> httpx.Client:
    return httpx.Client(transport=ForkVaultTransport(ctx), trust_env=False)
