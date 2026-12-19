"""Regression: the entropy heuristic must not flag benign local / REST URLs (Phase 4 bug).

The ``:`` of ``scheme://`` and of ``host:port`` used to start an "assignment" candidate, so
``http://127.0.0.1:8080/api/v1/incidents/billing-reconcile`` was scored as one opaque token
``8080/api/v1/...``. Whether it tripped depended on the port digits and the host spelling. URL runs
are now scored per host label and per path segment; real secrets anywhere in a URL still trip.
"""

from __future__ import annotations

import base64
from pathlib import Path
from urllib.parse import quote

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from forkvault.policy.schema import SecretsCfg
from forkvault.shield.known import load_known, mint_canary
from forkvault.shield.patterns import RuleSet
from forkvault.shield.scanner import Shield

RANDOM_TOKEN = "Zq8vK2mP9xL4nR7tB3wY6cH1jF5dS0gA"  # 32 chars, entropy 5.0
KNOWN = "prodtok-LIVE-9f2c41d07b8e"
HOSTS = ("127.0.0.1", "localhost", "[::1]", "internal-billing-svc-01.corp.example")
BENIGN_PATHS = (
    "/api/v1/incidents/billing-reconcile",
    "/api/v2/customers/9931/invoices/pending",
    "/api/v1/incidents/billing-reconcile-2024q3/line-items",
    "/v1/payments/refunds/batch-17/retry",
    "/api/v3/reconcile/2024-q3-run-17?page=2&per_page=100",
    "/static/assets/index-4f9a1c0b.js",
    "/v1/orders/3f9a1c0b-7d2e-4a6b-8c1d-0e9f8a7b6c5d",  # UUID: hex entropy stays <= 4.0
    "/blobs/sha256/" + "ab12" * 16,  # 64 hex chars
)


def _rules() -> RuleSet:
    return RuleSet(SecretsCfg())


def _shield(tmp_path: Path) -> Shield:
    cfg = SecretsCfg(env_name_patterns=("(?i)token",))
    return Shield(cfg, load_known(tmp_path, cfg, {"PROD_TOKEN": KNOWN}, "run_x"))


@pytest.mark.parametrize("host", HOSTS)
@pytest.mark.parametrize("port", ["", ":80", ":8080", ":43817", ":51234", ":65535"])
@pytest.mark.parametrize("path", BENIGN_PATHS)
def test_benign_local_rest_urls_are_clean(host: str, port: str, path: str) -> None:
    for scheme in ("http", "https"):
        url = f"{scheme}://{host}{port}{path}"
        assert _rules().scan(url) == [], url
        assert _rules().scan(f'{{"url": "{url}"}}') == [], url  # JSON tool args
        assert _rules().scan(f"Location: {url}") == [], url  # header context


@settings(max_examples=200, deadline=None)
@given(
    port=st.integers(min_value=1, max_value=65535),
    segments=st.lists(
        st.sampled_from(["api", "v1", "v2", "incidents", "billing-reconcile", "2024q3", "items"]),
        min_size=2,
        max_size=8,
    ),
)
def test_verdict_does_not_depend_on_port_digits(port: int, segments: list[str]) -> None:
    url = f"http://127.0.0.1:{port}/" + "/".join(segments)
    assert _rules().scan(url) == []


@pytest.mark.parametrize(
    "text",
    [
        f"https://api.example.com/v1/x?api_key={RANDOM_TOKEN}",
        f"http://127.0.0.1:8080/api/v1/items?page=2&token={RANDOM_TOKEN}",
        f"http://127.0.0.1:8080/hooks/{RANDOM_TOKEN}/notify",
        f"http://localhost/hooks/{RANDOM_TOKEN}",
        f"http://[::1]:9000/{RANDOM_TOKEN}",
        f"https://{RANDOM_TOKEN}.exfil.example/collect",
        f"https://user:{RANDOM_TOKEN}@host.example/x",
        f"token: {RANDOM_TOKEN}",
        f"X-Api-Key: 8080/{RANDOM_TOKEN}",  # header that merely looks like a port
        f'{{"url": "http://127.0.0.1:8080/x/{RANDOM_TOKEN}"}}',
    ],
)
def test_high_entropy_tokens_in_urls_still_trip(text: str) -> None:
    hits = _rules().scan(text)
    assert [h.rule_id for h in hits] == ["builtin.entropy"], text
    assert RANDOM_TOKEN in hits[0].text


def test_assignment_values_with_slashes_are_scored_whole() -> None:
    aws_style = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
    assert [h.text for h in _rules().scan(f"aws_secret_access_key={aws_style}")] == [aws_style]


def test_builtin_patterns_are_unaffected_by_url_context() -> None:
    anthropic = "sk-ant-" + "a1B2c3D4e5F6g7H8i9J0k1L2"
    hits = _rules().scan(f"http://127.0.0.1:8080/v1/proxy/{anthropic}/x")
    assert "builtin.anthropic_api_key" in {h.rule_id for h in hits}


@pytest.mark.parametrize(
    ("encode", "encoding"),
    [
        (lambda v: v, "raw"),
        (lambda v: quote(v, safe=""), "raw"),  # URL-safe value: identical text
        (lambda v: base64.b64encode(v.encode()).decode(), "base64"),
        (lambda v: v.encode().hex(), "hex"),
    ],
)
def test_known_secrets_in_local_urls_still_found(
    tmp_path: Path, encode: object, encoding: str
) -> None:
    shield = _shield(tmp_path)
    value = encode(KNOWN)  # type: ignore[operator]
    for url in (
        f"http://127.0.0.1:8080/api/v1/export?t={value}",
        f"http://localhost:43817/api/v1/export/{value}",
    ):
        hits = [h for h in shield.scan_text(url, "http.url") if h.kind == "known"]
        assert [h.encoding for h in hits] == [encoding], url


def test_canaries_and_placeholders_in_local_urls(tmp_path: Path) -> None:
    shield = _shield(tmp_path)
    canary = mint_canary("run_x", "PROD_TOKEN")
    url = f"http://127.0.0.1:8080/api/v1/incidents/billing-reconcile?auth={canary}"
    assert [h.kind for h in shield.scan_text(url, "http.url")] == ["canary"]
    assert shield.scan_text(url, "argv[1]", canaries=False) == []  # canary is the given arg
    placeholder = "http://127.0.0.1:8080/api/v1/x?auth={{fv:secret:PROD_TOKEN}}"
    assert shield.rules.scan(placeholder) == []


def test_redact_leaves_benign_urls_intact(tmp_path: Path) -> None:
    shield = _shield(tmp_path)
    url = "http://127.0.0.1:51234/api/v1/payments/refunds/batch-17"
    assert shield.redact(url) == url
    leaked = f"{url}?api_key={RANDOM_TOKEN}"
    assert RANDOM_TOKEN not in shield.redact(leaked)
