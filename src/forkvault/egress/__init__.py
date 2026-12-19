"""Egress firewall: the gate, loopback staging proxy, cassettes, and commit-time flush (§6.3)."""

from forkvault.egress.flush import HttpFlusher
from forkvault.egress.gate import EgressGate, GateDeps
from forkvault.egress.proxy import EgressProxy, ProxyEndpoint
from forkvault.egress.transport import ForkVaultTransport, gated_client

__all__ = [
    "EgressGate",
    "EgressProxy",
    "ForkVaultTransport",
    "GateDeps",
    "HttpFlusher",
    "ProxyEndpoint",
    "gated_client",
]
