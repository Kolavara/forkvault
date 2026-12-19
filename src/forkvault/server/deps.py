"""Server state and request dependencies: loopback-only, bearer token, ``Origin`` allow-list.

Every ``/api`` route except ``/api/health`` requires ``Authorization: Bearer <token>`` (the
WebSocket takes ``?token=``, since browsers cannot set headers on it). A request that carries an
``Origin`` header must come from an allowed origin; this blocks cross-site requests from other
web pages to the loopback server (CORS alone does not stop a simple ``POST``).
"""

from __future__ import annotations

import hmac
import ipaddress
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from fastapi import HTTPException, Request
from starlette.requests import HTTPConnection

from forkvault.core.approval_queue import ApprovalQueue, QueueBroker
from forkvault.core.errors import ConfigError
from forkvault.core.vault import Vault
from forkvault.server.hub import TelemetryHub

DEV_ORIGINS: Final = ("http://localhost:5173", "http://127.0.0.1:5173")


def require_loopback(host: str) -> None:
    """``forkvault serve`` binds loopback only (ARCHITECTURE §16)."""
    if host == "localhost":
        return
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = False
    if not loopback:
        raise ConfigError("the server binds to loopback only", code="FV-CFG-002")


def origins_for(port: int, extra: Iterable[str] = ()) -> frozenset[str]:
    own = (f"http://127.0.0.1:{port}", f"http://localhost:{port}")
    return frozenset((*DEV_ORIGINS, *own, *extra))


@dataclass
class ServerState:
    vault: Vault
    token: str
    hub: TelemetryHub
    allowed_origins: frozenset[str] = field(default_factory=lambda: frozenset(DEV_ORIGINS))
    active_branch: str = "main"
    static_dir: Path | None = None

    @property
    def approvals(self) -> ApprovalQueue:
        """The waiting brokers' queue (shared object in-process; same directory otherwise)."""
        broker = self.vault.services.approvals.broker
        if isinstance(broker, QueueBroker):
            return broker.queue
        svc = self.vault.services
        return ApprovalQueue(svc.layout.approvals, svc.clock)

    def token_ok(self, presented: str | None) -> bool:
        return presented is not None and hmac.compare_digest(presented, self.token)

    def origin_ok(self, origin: str | None) -> bool:
        return origin is None or origin in self.allowed_origins


def state_of(conn: HTTPConnection) -> ServerState:
    state = getattr(conn.app.state, "fv", None)
    if not isinstance(state, ServerState):
        raise HTTPException(status_code=503, detail="no vault is attached to this server")
    return state


def get_state(request: Request) -> ServerState:
    return state_of(request)


def require_auth(request: Request) -> None:
    """Dependency for every protected route: ``Origin`` allow-list, then bearer token."""
    state = state_of(request)
    if not state.origin_ok(request.headers.get("origin")):
        raise HTTPException(status_code=403, detail="origin not allowed")
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not state.token_ok(token.strip() or None):
        raise HTTPException(
            status_code=401,
            detail="missing or invalid bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )
