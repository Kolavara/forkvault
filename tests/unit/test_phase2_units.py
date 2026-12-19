"""Unit tests: approval brokers, budget ledger, proxy wire format, bindings, policy rules, env."""

from __future__ import annotations

import asyncio
import threading
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from forkvault.core.approval import (
    ApprovalRequest,
    CallbackBroker,
    InteractiveBroker,
    StaticBroker,
    resolve_with_timeout,
)
from forkvault.core.clock import SteppingClock
from forkvault.core.errors import BudgetExceededError, ConfigError, EgressError, PolicyDeniedError
from forkvault.core.exchange import HttpReply, HttpRequestSpec
from forkvault.egress.bindings import bound_names, materialize
from forkvault.egress.proxy import ProxyEndpoint
from forkvault.egress.synthetic import synthetic_for
from forkvault.egress.upstream import Upstream, clean_headers
from forkvault.egress.wire import WireError, parse_head, read_body, render
from forkvault.policy import PolicyEngine, load_policy_text
from forkvault.policy.budget import BudgetEvaluator
from forkvault.policy.ledger import RunLedger
from forkvault.policy.schema import BudgetCfg, CommandEnvCfg, SecretsCfg
from forkvault.proc.argv import check_paths, validate_argv
from forkvault.proc.env import build_env
from forkvault.runtime import broker_from_config
from forkvault.shield.known import load_known
from forkvault.shield.scanner import Shield

REQ = ApprovalRequest("apr_1", "http", "DELETE https://x/y", "rule", "why", "main", 1)


# ---------------------------------------------------------------------- approvals
def test_static_and_callback_brokers() -> None:
    assert StaticBroker(approve=True, by="t").request(REQ).approved
    assert not StaticBroker(approve=False, by="t").request(REQ).approved
    assert CallbackBroker(lambda r: True, timeout_seconds=2).request(REQ).approved
    assert not CallbackBroker(lambda r: False, timeout_seconds=2).request(REQ).approved


def test_callback_errors_and_timeouts_reject() -> None:
    def boom(req: ApprovalRequest) -> bool:
        raise ValueError("broken approver")

    failed = CallbackBroker(boom, timeout_seconds=2).request(REQ)
    assert (failed.approved, failed.reason) == (False, "approver failed: ValueError")
    gate = threading.Event()
    slow = resolve_with_timeout(
        lambda: (gate.wait(5), StaticBroker(approve=True, by="x").request(REQ))[1], 0.05, "x"
    )
    gate.set()
    assert (slow.approved, slow.reason) == (False, "approval timed out")


@pytest.mark.parametrize(
    ("answer", "approved"), [("y", True), ("YES", True), ("n", False), ("", False)]
)
def test_interactive_broker(answer: str, approved: bool) -> None:
    prompts: list[str] = []

    def prompt(text: str) -> str:
        prompts.append(text)
        return answer

    result = InteractiveBroker(prompt, timeout_seconds=2).request(REQ)
    assert result.approved is approved
    assert "DELETE https://x/y" in prompts[0]


def test_broker_from_config_modes() -> None:
    def cfg(mode: str) -> object:
        return load_policy_text(f"version: 1\napprovals: {{mode: {mode}}}\n").policy.approvals

    assert not broker_from_config(cfg("auto_deny"), {}, interactive=True).request(REQ).approved  # type: ignore[arg-type]
    with pytest.raises(ConfigError):
        broker_from_config(cfg("auto_approve"), {}, interactive=True)  # type: ignore[arg-type]
    auto = broker_from_config(cfg("auto_approve"), {"FORKVAULT_TEST": "1"}, interactive=False)  # type: ignore[arg-type]
    assert auto.request(REQ).approved
    ci = broker_from_config(cfg("interactive"), {}, interactive=False)  # type: ignore[arg-type]
    assert ci.request(REQ).by == "non_interactive"
    assert isinstance(
        broker_from_config(cfg("interactive"), {}, interactive=True), InteractiveBroker
    )  # type: ignore[arg-type]


# ---------------------------------------------------------------------- ledger
def _ledger(tmp_path: Path, **caps: object) -> RunLedger:
    cfg = BudgetCfg(
        pricing_usd_per_mtok={"m": {"input": "1.00", "output": "2.00"}},  # type: ignore[dict-item]
        **caps,  # type: ignore[arg-type]
    )
    clock = SteppingClock(datetime(2026, 1, 1, tzinfo=UTC), timedelta(seconds=1))
    return RunLedger(BudgetEvaluator(cfg), clock, tmp_path / "run.json")


def test_ledger_reconcile_snapshot_and_persistence(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path, max_usd="1.00")
    assert ledger.precheck_llm("m", 1000, 1000) == Decimal("0.003")
    charge = ledger.reconcile("m", (1000, 10, 0), Decimal("0.003"))
    assert (charge.usd, charge.priced) == (Decimal("0.001020"), True)
    unknown = ledger.reconcile("zzz", (1, 1, 0), Decimal("0.5"))
    assert (unknown.usd, unknown.priced) == (Decimal("0.5"), False)
    ledger.record_step(2)
    snap = ledger.snapshot()
    assert snap["spent"] == {  # type: ignore[comparison-overlap]
        "usd": "0.501020",
        "input_tokens": 1001,
        "output_tokens": 11,
        "steps": 1,
        "intents": 2,
    }
    assert (tmp_path / "run.json").is_file()
    assert ledger.over_cap() is None
    ledger.reconcile("m", (0, 300_000, 0), Decimal(0))
    over = ledger.over_cap()
    assert over is not None
    assert over.context["cap"] == "max_usd"


def test_ledger_wall_clock_and_intents(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path, max_wall_seconds=2, max_http_intents=1)
    ledger.check_start(1)  # 1 s elapsed (the clock steps 1 s per read)
    ledger.check_intents(1)
    with pytest.raises(BudgetExceededError):
        ledger.check_intents(2)
    ledger.check_start(1)  # 2 s elapsed: exactly at the cap, still allowed
    with pytest.raises(BudgetExceededError) as info:
        ledger.check_start(1)  # 3 s elapsed
    assert info.value.context["cap"] == "max_wall_seconds"


# ---------------------------------------------------------------------- wire / proxy
def _reader(data: bytes) -> asyncio.StreamReader:
    reader = asyncio.StreamReader()
    reader.feed_data(data)
    reader.feed_eof()
    return reader


def test_parse_head_and_errors() -> None:
    head = parse_head(b"POST http://h/x HTTP/1.1\r\nHost: h\r\nContent-Length: 3")
    assert (head.method, head.target, head.header("content-length")) == ("POST", "http://h/x", "3")
    for bad in (b"GARBAGE", b"GET / HTTP/1.1\r\nno-colon", b"GET / HTTP/1.1\r\n bad: x"):
        with pytest.raises(WireError):
            parse_head(bad)


def test_read_body_lengths_and_chunked() -> None:
    async def go() -> None:
        head = parse_head(b"POST / HTTP/1.1\r\nTransfer-Encoding: chunked")
        assert (
            await read_body(_reader(b"3\r\nabc\r\n2;x=y\r\nde\r\n0\r\nT: 1\r\n\r\n"), head)
            == b"abcde"
        )
        assert await read_body(_reader(b""), parse_head(b"GET / HTTP/1.1")) == b""
        with pytest.raises(WireError):
            await read_body(_reader(b"zz\r\n"), head)
        for length in (b"abc", b"-1", b"999999999"):
            with pytest.raises(WireError):
                await read_body(
                    _reader(b""), parse_head(b"POST / HTTP/1.1\r\nContent-Length: " + length)
                )

    asyncio.run(go())


def test_render_and_endpoint_urls() -> None:
    raw = render(HttpReply(403, (("x", "1"),), b"no"))
    assert raw.startswith(b"HTTP/1.1 403 Forbidden\r\n")
    assert raw.endswith(b"content-length: 2\r\nconnection: close\r\n\r\nno")
    endpoint = ProxyEndpoint("127.0.0.1", 8080, "tok")
    assert endpoint.proxy_url == "http://fv:tok@127.0.0.1:8080"
    assert (
        endpoint.base_url("https://api.x.com/v1")
        == "http://127.0.0.1:8080/__fv/tok/https/api.x.com/v1"
    )
    with pytest.raises(EgressError):
        endpoint.base_url("ftp://x")


def test_upstream_maps_transport_errors() -> None:
    upstream = Upstream(1.0)
    try:
        with pytest.raises(EgressError) as info:
            upstream.send("GET", "http://127.0.0.1:9/never", (), b"")
        assert info.value.code == "FV-HTTP-003"
    finally:
        upstream.close()
    assert clean_headers((("Host", "h"), ("X-A", "1"), ("Connection", "c"))) == (("x-a", "1"),)


# ---------------------------------------------------------------------- bindings / synthetic
def test_materialize_injects_only_for_bound_hosts(tmp_path: Path) -> None:
    cfg = SecretsCfg(
        bindings=(
            {
                "name": "KEY",
                "hosts": ("*.good.com",),
                "inject": {"header": "X-Key", "format": "K {value}"},
            },
        ),  # type: ignore[arg-type]
    )
    shield = Shield(cfg, load_known(tmp_path, cfg, {"KEY": "realkey12345"}, "r"))
    canary = shield.known.get("KEY").canary  # type: ignore[union-attr]
    assert bound_names(cfg.bindings, "api.good.com") == frozenset({"KEY"})
    assert bound_names(cfg.bindings, "good.com") == frozenset()
    url, headers, body = materialize(
        shield,
        cfg.bindings,
        host="api.good.com",
        url="https://api.good.com/?k={{fv:secret:KEY}}",
        headers=(("a", canary),),
        body=canary.encode(),
    )
    assert url.endswith("k=realkey12345")
    assert dict(headers) == {"a": "realkey12345", "x-key": "K realkey12345"}
    assert body == b"realkey12345"
    with pytest.raises(EgressError) as info:
        materialize(
            shield,
            cfg.bindings,
            host="evil.com",
            url="https://evil.com/{{fv:secret:KEY}}",
            headers=(),
            body=b"",
        )
    assert info.value.code == "FV-HTTP-006"


def test_synthetic_rules(tmp_path: Path) -> None:
    from forkvault.core.cas import ObjectStore  # noqa: PLC0415

    policy = load_policy_text(
        "version: 1\nhttp:\n  mutating:\n    default_status: 201\n    synthetic_responses:\n"
        "      - {match: {host: '*.x.com', method: POST, path: '/v1/*'},"
        " status: 200, body: {a: 1}}\n"
    ).policy
    store = ObjectStore(tmp_path / "o")
    hit, body = synthetic_for(
        policy.http.mutating, store, host="api.x.com", method="POST", path="/v1/z"
    )
    assert (hit.status, body) == (200, b'{"a": 1}')
    for host, method, path in (
        ("y.com", "POST", "/v1/z"),
        ("api.x.com", "PUT", "/v1/z"),
        ("api.x.com", "POST", "/v2"),
    ):
        miss, empty = synthetic_for(
            policy.http.mutating, store, host=host, method=method, path=path
        )
        assert (miss.status, empty) == (201, b"")


# ---------------------------------------------------------------------- policy engine rules
def test_engine_http_and_approval_rules() -> None:
    engine = PolicyEngine(
        load_policy_text(
            "version: 1\n"
            "commands: {default: allow, allow: [{pattern: '^git ', reason: r}]}\n"
            "http:\n  allow_hosts: [a.com]\n  mutating: {methods: [POST, DELETE]}\n"
            "databases: [{alias: app, path: d.db, allow_ddl: true}]\n"
            "approvals:\n  required_for:\n"
            "    - {surface: http, methods: [DELETE]}\n"
            "    - {surface: proc, pattern: '^git push'}\n"
            "    - {surface: db, ops: [ddl]}\n"
        )
    )
    assert engine.http_request("a.com", "GET").effect == "allow"
    assert engine.http_request("a.com", "POST").effect == "stage"
    assert engine.http_request("a.com", "DELETE").effect == "require_approval"
    assert engine.http_request("a.com", "PUT").rule_id == "http.mutating.methods"
    assert engine.http_request("b.com", "GET").denied
    assert engine.command(["git", "push"]).effect == "require_approval"
    assert engine.command(["make"]).effect == "allow"
    assert engine.command(["git", "status"]).effect == "allow"
    assert engine.db_access("app", None, "ddl").rule_id == "approvals.required_for[2]"
    assert engine.db_access("app", "t", "write").effect == "allow"
    read_deny = PolicyEngine(
        load_policy_text(
            "version: 1\nhttp: {default: allow, read_mode: deny, mutating: {mode: deny}}\n"
        )
    )
    assert read_deny.http_request("x", "GET").rule_id == "http.read_mode"
    assert read_deny.http_request("x", "POST").rule_id == "http.mutating.mode"


# ---------------------------------------------------------------------- proc helpers
class _Endpoint:
    proxy_url = "http://fv:t@127.0.0.1:1"

    def base_url(self, upstream: str) -> str:
        return "http://127.0.0.1:1/__fv/t/" + upstream.replace("://", "/")


def test_build_env_scrubs_and_sets_proxy(tmp_path: Path) -> None:
    cfg = SecretsCfg(env_name_patterns=("TOKEN",))
    shield = Shield(cfg, load_known(tmp_path, cfg, {"MY_TOKEN": "tokvalue12345"}, "r"))
    env = build_env(
        parent={
            "PATH": "/bin",
            "LEAKY": "tokvalue12345",
            "AWS": "AKIAABCDEFGHIJKLMNOP",
            "OTHER": "x",
        },
        cfg=CommandEnvCfg(passthrough=("PATH", "LEAKY", "AWS")),
        shield=shield,
        endpoint=_Endpoint(),
        base_urls={"API_BASE": "https://api.x.com/v1"},
    )
    canary = shield.known.get("MY_TOKEN").canary  # type: ignore[union-attr]
    upper = {k.upper(): v for k, v in env.items()}
    assert upper["PATH"] == "/bin"
    assert upper["LEAKY"] == canary
    assert "AWS" not in upper
    assert "OTHER" not in upper
    assert upper["MY_TOKEN"] == canary
    assert upper["HTTP_PROXY"] == _Endpoint.proxy_url
    assert upper["NO_PROXY"] == ""
    assert upper["API_BASE"] == "http://127.0.0.1:1/__fv/t/https/api.x.com/v1"
    with pytest.raises(ConfigError):
        build_env(
            parent={},
            cfg=CommandEnvCfg(),
            shield=shield,
            endpoint=_Endpoint(),
            base_urls={"1BAD": "http://x"},
        )
    unscrubbed = build_env(
        parent={"PATH": "tokvalue12345"},
        cfg=CommandEnvCfg(passthrough=("PATH",), scrub_secrets=False),
        shield=shield,
        endpoint=_Endpoint(),
        base_urls={},
    )
    assert {k.upper(): v for k, v in unscrubbed.items()}["PATH"] == "tokvalue12345"


def test_argv_validation_and_paths(tmp_path: Path) -> None:
    for bad in ([], [1], ["a\x00"]):
        with pytest.raises(PolicyDeniedError):
            validate_argv(bad)  # type: ignore[arg-type]
    root = tmp_path / "root"
    ws = root / ".forkvault" / "branches" / "main" / "workspace"
    ws.mkdir(parents=True)
    check_paths(["py", "a.py", f"--out={ws / 'x'}", "sub/../ok"], live_root=root, workspace=ws)
    for arg in (str(root / "src"), "--file=../../x", "../../../../etc"):
        with pytest.raises(PolicyDeniedError):
            check_paths(["py", arg], live_root=root, workspace=ws)


def test_spec_and_reply_header_lookup() -> None:
    spec = HttpRequestSpec("GET", "http://x", (("X-A", "1"),))
    assert spec.header("x-a") == "1"
    assert spec.header("missing") is None
    reply = HttpReply(200, (("Content-Type", "t"),), b"hi")
    assert (reply.header("content-type"), reply.header("nope"), reply.text) == ("t", None, "hi")
