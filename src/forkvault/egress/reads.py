"""Read path of the gate (GET / HEAD / OPTIONS): ``passthrough`` | ``record`` | ``replay``.

``replay`` serves only from the cassette and a miss is a denial (``FV-HTTP-004``, fail closed):
offline runs are therefore deterministic. ``passthrough`` and ``record`` forward with bound-host
injection; ``record`` also stores the response.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from pydantic import JsonValue

from forkvault.core.errors import PolicyDeniedError
from forkvault.core.exchange import Headers, HttpReply
from forkvault.egress.bindings import materialize
from forkvault.egress.cassette import Cassette
from forkvault.egress.upstream import Upstream
from forkvault.policy.schema import Policy
from forkvault.shield.scanner import Shield

if TYPE_CHECKING:
    from forkvault.core.surface import StepScope
    from forkvault.telemetry.bus import EventBus


@dataclass(frozen=True)
class ReadRequest:
    method: str
    url: str
    host: str
    headers: Headers
    body: bytes
    bound: frozenset[str]


class ReadPath:
    def __init__(
        self, policy: Policy, shield: Shield, cassette: Cassette, upstream: Upstream, bus: EventBus
    ) -> None:
        self._policy = policy
        self._shield = shield
        self._cassette = cassette
        self._upstream = upstream
        self._bus = bus

    def read(self, scope: StepScope, req: ReadRequest) -> HttpReply:
        mode = self._policy.http.read_mode
        key_url = self._shield.to_placeholders(req.url, req.bound)
        if mode == "replay":
            reply = self._cassette.get(req.method, key_url)
            if reply is None:
                raise PolicyDeniedError(
                    "replay miss: no recorded response for this request",
                    code="FV-HTTP-004",
                    context={"rule_id": "http.read_mode"},
                )
            self._emit(scope, req, key_url, reply.status, hit=True)
            return reply
        url, headers, body = materialize(
            self._shield,
            self._policy.secrets.bindings,
            host=req.host,
            url=req.url,
            headers=req.headers,
            body=req.body,
        )
        reply = self._upstream.send(req.method, url, headers, body)
        if mode == "record":
            self._cassette.put(req.method, key_url, reply)
        self._emit(scope, req, key_url, reply.status, hit=False)
        return reply

    def _emit(
        self, scope: StepScope, req: ReadRequest, url: str, status: int, *, hit: bool
    ) -> None:
        data: dict[str, JsonValue] = {
            "method": req.method,
            "url": self._shield.redact(url),
            "mode": self._policy.http.read_mode,
            "status": status,
            "cassette_hit": hit,
        }
        self._bus.emit("http.read", data, branch=scope.branch, step_seq=scope.seq)
