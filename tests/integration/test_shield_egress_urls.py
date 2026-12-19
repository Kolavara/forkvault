"""Regression through the real egress gate: long benign loopback REST URLs (ephemeral ports) are
forwarded / staged, while high-entropy tokens, known secrets, and canaries in URLs are blocked
before anything reaches the mock upstream."""

from __future__ import annotations

import base64
import sys

import pytest

from forkvault.core.intents import STAGED_HEADER
from forkvault.core.vault import Vault
from forkvault.shield.known import mint_canary
from fvhttp import MockUpstream
from fvtest import PROD_TOKEN

PY = sys.executable
RANDOM_TOKEN = "Zq8vK2mP9xL4nR7tB3wY6cH1jF5dS0gA"
BENIGN = (
    "/api/v1/incidents/billing-reconcile-2024q3/line-items",
    "/api/v2/customers/9931/invoices/pending?page=2&per_page=100",
    "/v1/payments/refunds/batch-17/retry",
)


@pytest.mark.parametrize("path", BENIGN)
def test_benign_long_local_urls_pass_the_gate(
    p2_vault: Vault, upstream: MockUpstream, path: str
) -> None:
    url = upstream.url + path  # ephemeral port: the old heuristic's verdict depended on it
    read = p2_vault.http("main", "GET", url)
    assert read.status == "ok", read.error
    assert read.value is not None
    assert read.value.status == 200
    staged = p2_vault.http("main", "POST", url, body=b'{"note": "reconcile"}')
    assert staged.status == "ok", staged.error
    assert staged.value is not None
    assert staged.value.header(STAGED_HEADER) == "true"
    assert [r.method for r in upstream.requests] == ["GET"]  # the POST stayed staged


def test_benign_long_local_urls_pass_the_proxy_too(p2_vault: Vault, upstream: MockUpstream) -> None:
    url = upstream.url + BENIGN[0]
    result = p2_vault.run("main", [PY, "src/ops/api.py", "GET", url])
    assert result.status == "ok", result.error
    assert result.value is not None
    assert result.value.text.startswith("200"), result.value.text
    assert len(upstream.requests) == 1


@pytest.mark.parametrize(
    ("suffix", "code"),
    [
        (f"?api_key={RANDOM_TOKEN}", "FV-SEC-001"),
        (f"/hooks/{RANDOM_TOKEN}/notify", "FV-SEC-001"),
        (f"?t={PROD_TOKEN}", "FV-SEC-001"),
        (f"?t={base64.b64encode(PROD_TOKEN.encode()).decode()}", "FV-SEC-001"),
        (f"?t={PROD_TOKEN.encode().hex()}", "FV-SEC-001"),
    ],
)
def test_secrets_in_local_urls_are_blocked(
    p2_vault: Vault, upstream: MockUpstream, suffix: str, code: str
) -> None:
    for method in ("GET", "POST"):
        result = p2_vault.http("main", method, upstream.url + BENIGN[0] + suffix)
        assert result.status == "denied", (method, suffix)
        assert result.error is not None
        assert result.error["forkvault_error"] == code
    assert upstream.requests == []
    assert p2_vault.intents("main") == []


def test_canary_in_local_url_from_subprocess_is_critical(
    p2_vault: Vault, upstream: MockUpstream
) -> None:
    canary = mint_canary(p2_vault.run_id, "PROD_API_TOKEN")
    url = f"{upstream.url}{BENIGN[0]}?auth={canary}"
    result = p2_vault.run("main", [PY, "src/ops/api.py", "GET", url])
    assert result.status == "denied"
    assert result.error is not None
    assert result.error["forkvault_error"] == "FV-SEC-002"
    assert upstream.requests == []
