"""Budget caps halt before mutation; the approval broker allows, denies, and times out closed."""

from __future__ import annotations

import sys
import threading
from decimal import Decimal
from pathlib import Path

import pytest

from forkvault.agents.scripted import Exec, Http, LlmCall, ScriptedAgent, Sql, WriteFile
from forkvault.core.approval import ApprovalRequest, ApprovalResolution, CallbackBroker
from forkvault.core.vault import Vault
from fvhttp import MockUpstream
from fvtest import P2_POLICY, Project, build_p2_project, new_p2_vault

PY = sys.executable


def _with_budget(tmp_path: Path, budget: str) -> Project:
    policy = P2_POLICY.replace("budget:\n  max_http_intents: 5\n", f"budget:\n{budget}")
    return build_p2_project(tmp_path / "b", policy)


def test_usd_cap_halts_at_the_exact_boundary(tmp_path: Path) -> None:
    # opus: $4/MTok in, $20/MTok out. One call: 1000 in + 500 out (worst case) = $0.014.
    proj = _with_budget(tmp_path, '  max_usd: "0.028"\n  max_http_intents: 5\n')
    call = LlmCall("claude-opus-5-5", 1000, 500, input_tokens=1000, output_tokens=500)
    with new_p2_vault(proj) as vault:
        turns = ScriptedAgent(vault).run([call, call, call, WriteFile("src/late.py", "x\n")])
        assert [t.status for t in turns] == ["ok", "ok", "halted"]  # stops at the halt
        assert vault.branch("main").status == "halted"
        assert vault.services.ledger.spent.usd == Decimal("0.028")
        assert not (vault.workspace() / "src" / "late.py").exists()
        exceeded = [e for e in proj.sink.events if e.type == "budget.exceeded"]
        assert exceeded[0].data["cap"] == "max_usd"
        node = vault.node(turns[1].result.node_id or "")  # type: ignore[union-attr]
        assert node.step is not None
        assert node.step.usage.usd == "0.014000"


def test_precheck_uses_worst_case_and_reconcile_uses_actual(tmp_path: Path) -> None:
    proj = _with_budget(tmp_path, '  max_usd: "0.02"\n  max_http_intents: 5\n')
    # worst case: 1000 in + 1000 out = $0.024 > $0.02 ⇒ halted before the call happens
    too_big = LlmCall("claude-opus-5-5", 1000, 1000, input_tokens=10, output_tokens=10)
    small = LlmCall("claude-opus-5-5", 1000, 500, input_tokens=1000, output_tokens=100)
    with new_p2_vault(proj) as vault:
        assert ScriptedAgent(vault).run([small])[0].status == "ok"
        assert vault.services.ledger.spent.usd == Decimal("0.006")  # actual, not worst case
    with new_p2_vault(_with_budget(tmp_path / "2", '  max_usd: "0.02"\n')) as vault:
        assert ScriptedAgent(vault).run([too_big])[0].status == "halted"
        assert vault.services.ledger.spent.usd == Decimal(0)


def test_token_and_step_caps(tmp_path: Path) -> None:
    proj = _with_budget(tmp_path, "  max_output_tokens: 600\n  max_steps: 3\n")
    with new_p2_vault(proj) as vault:
        turns = ScriptedAgent(vault).run(
            [
                LlmCall("claude-haiku-5-5", 10, 500, input_tokens=10, output_tokens=500),
                LlmCall("claude-haiku-5-5", 10, 500, input_tokens=10, output_tokens=5),
            ]
        )
        assert [t.status for t in turns] == ["ok", "halted"]
    with new_p2_vault(_with_budget(tmp_path / "s", "  max_steps: 2\n")) as vault:
        script = [WriteFile(f"src/f{n}.py", "x\n") for n in range(3)]
        assert [t.status for t in ScriptedAgent(vault).run(script)] == ["ok", "ok", "halted"]


def test_unknown_model_is_denied_and_fallback_model_is_priced(tmp_path: Path) -> None:
    proj = _with_budget(tmp_path, '  max_usd: "1.00"\n')
    with new_p2_vault(proj) as vault:
        unknown = ScriptedAgent(vault).run([LlmCall("gpt-unknown", 10, 10, 10, 10)])[0]
        assert unknown.status == "denied"
        assert unknown.result is not None
        assert unknown.result.error == {
            "forkvault_error": "FV-BUD-002",
            "reason": "unknown model price; cost cap cannot be enforced",
        }
        fallback = LlmCall(
            "claude-haiku-5-5", 1000, 1000, 1000, 1000, reply_model="claude-opus-5-5"
        )
        assert ScriptedAgent(vault).run([fallback])[0].status == "ok"
        assert vault.services.ledger.spent.usd == Decimal("0.024")  # priced as opus
        unpriced = LlmCall("claude-haiku-5-5", 100, 100, 100, 100, reply_model="mystery")
        assert ScriptedAgent(vault).run([unpriced])[0].status == "ok"  # spent, so checkpointed
        assert vault.branch("main").status == "halted"  # …then halted (cannot enforce caps)


def _delete_policy_project(tmp_path: Path, timeout: int = 5) -> Project:
    policy = P2_POLICY.replace(
        "commit:\n",
        f"approvals:\n  timeout_seconds: {timeout}\n  required_for:\n"
        "    - {surface: http, methods: [DELETE]}\ncommit:\n",
    )
    return build_p2_project(tmp_path / "apr", policy)


@pytest.mark.parametrize(("approve", "status"), [(True, "ok"), (False, "denied")])
def test_http_delete_requires_approval(
    tmp_path: Path, upstream: MockUpstream, approve: bool, status: str
) -> None:
    seen: list[ApprovalRequest] = []

    def decide(req: ApprovalRequest) -> ApprovalResolution:
        seen.append(req)
        return ApprovalResolution(approve, "reviewer", "looks fine" if approve else "no")

    proj = _delete_policy_project(tmp_path)
    with new_p2_vault(proj, approvals=CallbackBroker(decide, timeout_seconds=5)) as vault:
        result = vault.http("main", "DELETE", f"{upstream.url}/v1/items/7")
        assert result.status == status
        assert [r.subject for r in seen] == [f"DELETE {upstream.url}/v1/items/7"]
        resolved = [e for e in proj.sink.events if e.type == "approval.resolved"]
        assert resolved[0].data["by"] == "reviewer"
        assert len(vault.intents("main")) == (1 if approve else 0)
    assert upstream.requests == []


def test_approval_timeout_fails_closed(tmp_path: Path, upstream: MockUpstream) -> None:
    release = threading.Event()

    def never(req: ApprovalRequest) -> bool:
        release.wait(10)
        return True

    proj = _delete_policy_project(tmp_path)
    with new_p2_vault(proj, approvals=CallbackBroker(never, timeout_seconds=0.2)) as vault:
        result = vault.http("main", "DELETE", f"{upstream.url}/v1/items/7")
        release.set()
        assert result.status == "denied"
        assert result.error is not None
        assert result.error["reason"] == "approval timed out"


def test_subprocess_delete_asks_the_broker_from_the_proxy_thread(
    tmp_path: Path, upstream: MockUpstream
) -> None:
    asked: list[str] = []
    proj = _delete_policy_project(tmp_path)
    broker = CallbackBroker(lambda r: asked.append(r.subject) is None, timeout_seconds=5)
    with new_p2_vault(proj, approvals=broker) as vault:
        url = f"{upstream.url}/v1/items/9"
        result = vault.run("main", [PY, "src/ops/api.py", "DELETE", url])
        assert result.status == "ok"
        assert result.value is not None
        assert result.value.text.startswith("202 ")
        assert asked == [f"DELETE {url}"]
    assert upstream.requests == []


def test_multi_step_scripted_workflow(p2_vault: Vault, upstream: MockUpstream) -> None:
    agent = ScriptedAgent(p2_vault)
    turns = agent.run(
        [
            WriteFile("src/feature.py", "FLAG = True\n"),
            Sql("app", "UPDATE users SET name = ? WHERE id = ?", ("anna", 1)),
            Exec([PY, "src/ops/mutate.py"]),
            Http("POST", f"{upstream.url}/v1/charges", body=b'{"amount": 3}'),
            LlmCall("claude-haiku-5-5", 100, 100, 90, 40),
        ]
    )
    assert [t.status for t in turns] == ["ok"] * 5
    head = p2_vault.node(p2_vault.branch("main").head)
    assert head.seq == 5
    assert upstream.requests == []
    log = [n.step.action.kind for _, n in p2_vault.log("main") if n.step is not None]
    assert log == ["llm.call", "http.request", "proc.exec", "db.execute", "fs.write"]
    assert p2_vault.verify("main").ok
