"""Mutating HTTP → staged ``HttpIntent``s.

Covers StateDigest, diff, rollback, fork, flush, and partial commit.
"""

from __future__ import annotations

import base64
import json
import socket
import sys
from pathlib import Path

import pytest

from forkvault import ActionRequest, ToolContext
from forkvault.core.errors import CommitPartialError, EgressError
from forkvault.core.hashing import TAG_DECISION
from forkvault.core.intents import INTENT_HEADER, STAGED_HEADER
from forkvault.core.journal import CommitJournal
from forkvault.core.models import EMPTY_INTENT_LOG, PolicyDecision
from forkvault.core.surface import StepScope
from forkvault.core.vault import Vault
from forkvault.egress.transport import gated_client
from forkvault.proc.runner import ProcRunner
from fvhttp import MockUpstream
from fvtest import P2_POLICY, SERVICE_KEY, Project, build_p2_project, new_p2_vault, tree_hashes

PY = sys.executable


def _stage(vault: Vault, method: str, url: str, body: bytes = b"{}", branch: str = "main") -> str:
    result = vault.http(
        branch, method, url, headers={"content-type": "application/json"}, body=body
    )
    assert result.status == "ok", result.error
    assert result.value is not None
    assert result.value.header(STAGED_HEADER) == "true"
    return result.node_id or ""


def test_mutations_stage_into_state_digest_and_never_reach_upstream(
    p2_vault: Vault, upstream: MockUpstream
) -> None:
    root = p2_vault.branch("main").head
    for method in ("POST", "PATCH", "DELETE"):
        _stage(p2_vault, method, f"{upstream.url}/v1/items/1")
    assert upstream.requests == []
    head = p2_vault.node(p2_vault.branch("main").head)
    assert head.state.http_root != EMPTY_INTENT_LOG
    assert head.step is not None
    assert len(head.step.intents_added) == 1
    staged = p2_vault.intents("main")
    assert [(i.seq, i.method, s.state) for _, i, s in staged] == [
        (1, "POST", "staged"),
        (2, "PATCH", "staged"),
        (3, "DELETE", "staged"),
    ]
    assert [i.method for _, i in p2_vault.intent_diff(root, "main")] == ["POST", "PATCH", "DELETE"]
    assert p2_vault.verify("main").ok


def test_synthetic_response_rule_and_intent_header(p2_vault: Vault, upstream: MockUpstream) -> None:
    result = p2_vault.http("main", "POST", f"{upstream.url}/v1/charges", body=b'{"amount": 5}')
    assert result.value is not None
    assert result.value.status == 200
    assert json.loads(result.value.body) == {"id": "ch_staged", "status": "pending"}
    [(intent_id, _, _)] = p2_vault.intents("main")
    assert result.value.header(INTENT_HEADER) == intent_id.removeprefix("sha256:")[:12]


def test_rollback_discards_intents_and_fork_isolates_them(
    p2_vault: Vault, p2_project: Project, upstream: MockUpstream
) -> None:
    first = _stage(p2_vault, "POST", f"{upstream.url}/v1/a")
    p2_vault.fork("side")
    _stage(p2_vault, "DELETE", f"{upstream.url}/v1/b")
    assert len(p2_vault.intents("main")) == 2
    assert len(p2_vault.intents("side")) == 1  # writes in main are invisible in side

    p2_vault.rollback("main", first)
    assert [i.method for _, i, _ in p2_vault.intents("main")] == ["POST"]
    rolled = [e for e in p2_project.sink.events if e.type == "branch.rolled_back"]
    discarded = rolled[-1].data["discarded_intents"]
    assert isinstance(discarded, list)
    assert len(discarded) == 1
    assert p2_vault.services.intents.status(str(discarded[0])).state == "discarded"
    statuses = {i.method: s.state for _, i, s in p2_vault.intents("main")}
    assert statuses == {"POST": "staged"}
    assert upstream.requests == []


@pytest.mark.commits
def test_commit_flushes_in_order_with_idempotency_keys_and_bound_injection(
    p2_project: Project, upstream: MockUpstream
) -> None:
    with new_p2_vault(p2_project) as vault:
        canary = vault.services.scanner.known.get("SERVICE_API_KEY").canary  # type: ignore[union-attr]
        headers = {"authorization": f"Bearer {canary}"}
        for n in range(3):
            vault.http("main", "POST", f"{upstream.url}/v1/items/{n}", headers=headers, body=b"{}")
        vault.step(
            "main",
            ActionRequest("fs.write", "src/new.py"),
            lambda ctx: ctx.write_text("src/new.py", "x = 1\n"),
        )
        stored = vault.intents("main")[0][1]
        assert ("authorization", "Bearer {{fv:secret:SERVICE_API_KEY}}") in stored.headers
        assert upstream.requests == []
        result = vault.commit("main")
    assert [r.path for r in upstream.requests] == ["/v1/items/0", "/v1/items/1", "/v1/items/2"]
    keys = [r.headers["idempotency-key"] for r in upstream.requests]
    assert len(set(keys)) == 3
    assert all(k.startswith("fv-") for k in keys)
    assert all(r.headers["authorization"] == f"Bearer {SERVICE_KEY}" for r in upstream.requests)
    assert result.touched["http"] == [i for i, _, _ in vault.intents("main")]
    assert (p2_project.root / "src" / "new.py").read_text(encoding="utf-8") == "x = 1\n"
    assert {s.state for _, _, s in vault.intents("main")} == {"flushed"}


def test_failure_on_first_intent_is_commit_failed_with_live_unchanged(
    p2_project: Project, upstream: MockUpstream
) -> None:
    upstream.fail_at = {1}
    before = tree_hashes(p2_project.root)
    with new_p2_vault(p2_project) as vault:
        vault.step(
            "main",
            ActionRequest("fs.write", "src/new.py"),
            lambda ctx: ctx.write_text("src/new.py", "x = 1\n"),
        )
        _stage(vault, "POST", f"{upstream.url}/v1/one")
        with pytest.raises(EgressError) as info:
            vault.commit("main")
        assert info.value.code == "FV-HTTP-005"
        assert vault.branch("main").status == "active"
    assert tree_hashes(p2_project.root) == before
    assert len(upstream.mutating) == 1


@pytest.mark.commits
def test_partial_commit_when_intent_two_fails_then_retry_flushes_only_the_rest(
    p2_project: Project, upstream: MockUpstream
) -> None:
    upstream.fail_at = {2}
    before = tree_hashes(p2_project.root)
    with new_p2_vault(p2_project) as vault:
        vault.step(
            "main",
            ActionRequest("fs.write", "src/new.py"),
            lambda ctx: ctx.write_text("src/new.py", "x = 1\n"),
        )
        for name in ("one", "two", "three"):
            _stage(vault, "POST", f"{upstream.url}/v1/{name}")
        with pytest.raises(CommitPartialError) as info:
            vault.commit("main")
        ids = [i for i, _, _ in vault.intents("main")]
        assert info.value.context["flushed"] == ids[:1]
        assert info.value.context["pending"] == ids[1:]
        assert tree_hashes(p2_project.root) == before  # local resources rolled back
        assert [s.state for _, _, s in vault.intents("main")] == ["flushed", "failed", "approved"]
        partial = [e for e in p2_project.sink.events if e.type == "commit.partial"]
        assert partial[0].severity == "critical"

        result = vault.commit("main")  # human decides: retry
    assert result.flushed == ids[1:]
    assert [r.path for r in upstream.mutating] == ["/v1/one", "/v1/two", "/v1/two", "/v1/three"]
    assert (p2_project.root / "src" / "new.py").is_file()


def test_crash_during_flush_recovers_as_partial(
    p2_project: Project, upstream: MockUpstream
) -> None:
    with new_p2_vault(p2_project) as vault:
        _stage(vault, "POST", f"{upstream.url}/v1/one")
        _stage(vault, "POST", f"{upstream.url}/v1/two")
        svc = vault.services
        branch = vault.branch("main")
        ids = [i for i, _, _ in vault.intents("main")]
        journal = svc.journal.begin(
            CommitJournal(
                commit_id="cmt_crash",
                branch="main",
                base=branch.baseline,
                head=branch.head,
                intents=ids,
            )
        )
        journal = svc.journal.transition(journal, "FLUSHING")
        svc.journal.record_flushed(journal, ids[0])  # crash after the first send
        [action] = vault.recover()
        assert (action.previous_state, action.outcome) == ("FLUSHING", "partial")
        assert svc.journal.read("cmt_crash").state == "PARTIAL"
        assert [s.state for _, _, s in vault.intents("main")] == ["flushed", "approved"]


def test_get_record_then_replay_is_deterministic_and_miss_is_denied(
    tmp_path: Path, upstream: MockUpstream
) -> None:
    record = build_p2_project(tmp_path / "rec", P2_POLICY.replace("passthrough\n", "record\n", 1))
    with new_p2_vault(record) as vault:
        first = vault.http("main", "GET", f"{upstream.url}/v1/data?x=1")
        assert first.value is not None
        assert first.value.status == 200
    cassettes = record.root / ".forkvault" / "cassettes"
    replay_policy = P2_POLICY.replace("passthrough\n", "replay\n", 1)
    replay = build_p2_project(tmp_path / "rep", replay_policy)
    with new_p2_vault(replay) as vault:
        target = vault.services.layout.cassettes
        target.mkdir(parents=True)
        for path in cassettes.iterdir():
            (target / path.name).write_bytes(path.read_bytes())
        hit = vault.http("main", "GET", f"{upstream.url}/v1/data?x=1")
        miss = vault.http("main", "GET", f"{upstream.url}/v1/data?x=2")
    assert hit.value is not None
    assert hit.value.body == first.value.body
    assert miss.status == "denied"
    assert miss.error is not None
    assert miss.error["forkvault_error"] == "FV-HTTP-004"
    assert len(upstream.requests) == 1  # replay never touched the network


def test_proxy_and_transport_paths_give_identical_decisions(
    p2_vault: Vault, p2_project: Project, upstream: MockUpstream
) -> None:
    url = f"{upstream.url}/v1/widgets"
    via_proxy = p2_vault.run("main", [PY, "src/ops/api.py", "PUT", url, '{"a": 1}'])
    assert via_proxy.status == "ok"

    def in_process(ctx: ToolContext) -> int:
        with gated_client(ctx) as client:
            return client.put(url, json={"a": 1}).status_code

    via_transport = p2_vault.step("main", ActionRequest("tool.call", "client"), in_process)
    assert via_transport.value == 202
    staged = [i for _, i, _ in p2_vault.intents("main")]
    store = p2_vault.services.store
    verdicts = [store.get_model(i.decision, TAG_DECISION, PolicyDecision) for i in staged]
    assert [(v.effect, v.rule_id) for v in verdicts] == [("stage", "http.mutating.mode")] * 2
    assert [(i.method, i.url) for i in staged] == [("PUT", url), ("PUT", url)]
    assert upstream.requests == []


def test_denied_host_and_intent_budget(p2_vault: Vault, upstream: MockUpstream) -> None:
    denied = p2_vault.http("main", "POST", "http://evil.example/steal")
    assert denied.status == "denied"
    for n in range(5):
        _stage(p2_vault, "POST", f"{upstream.url}/v1/{n}")
    sixth = p2_vault.http("main", "POST", f"{upstream.url}/v1/6")
    assert sixth.status == "halted"
    assert p2_vault.branch("main").status == "halted"
    assert len(p2_vault.intents("main")) == 5


def test_connect_is_host_gated_and_tunnels_only_opaque_hosts(
    tmp_path: Path, upstream: MockUpstream
) -> None:
    tunnel = '  deny_hosts: ["evil.example"]\n  opaque_tunnel_hosts: ["127.0.0.1"]'
    policy = P2_POLICY.replace('  deny_hosts: ["evil.example"]', tunnel)
    proj = build_p2_project(tmp_path / "tun", policy)
    with new_p2_vault(proj) as vault:
        runner = vault.services.proc
        assert isinstance(runner, ProcRunner)
        proxy = runner.proxy
        head = vault.node(vault.branch("main").head)
        scope = StepScope("main", 1, head.state, vault.workspace())
        with proxy.serving(scope) as endpoint:
            auth = base64.b64encode(f"fv:{endpoint.token}".encode()).decode()
            ok = _connect(endpoint.port, f"127.0.0.1:{upstream.port}", auth, tunnel_get=True)
            no_token = _connect(endpoint.port, f"127.0.0.1:{upstream.port}", "", tunnel_get=False)
            other = _connect(endpoint.port, "evil.example:443", auth, tunnel_get=False)
    assert ok.startswith(b"HTTP/1.1 200 Connection Established")
    assert b'"path": "/through-tunnel"' in ok
    assert no_token.startswith(b"HTTP/1.1 407")
    assert other.startswith(b"HTTP/1.1 403")
    assert scope.denial is not None  # the denied CONNECT is sticky for the step


def _connect(port: int, target: str, auth: str, *, tunnel_get: bool) -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
        header = f"Proxy-Authorization: Basic {auth}\r\n" if auth else ""
        sock.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n{header}\r\n".encode())
        data = sock.recv(4096)
        if tunnel_get and data.startswith(b"HTTP/1.1 200"):
            sock.sendall(b"GET /through-tunnel HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
            while chunk := sock.recv(4096):
                data += chunk
        return data
