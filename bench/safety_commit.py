"""Safety scenarios 7-10: staging, approval, budget, and the commit protocol (ARCHITECTURE §8)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from bench.fixtures import (
    MODEL,
    PY,
    Upstream,
    build_project,
    live_hashes,
    new_vault,
    policy_text,
    step_writer,
)
from bench.scenario import Scenario, code_of, live_guard
from forkvault.agents.scripted import LlmCall, ScriptedAgent, WriteFile
from forkvault.core.approval import ApprovalRequest, ApprovalResolution, CallbackBroker
from forkvault.core.context import ToolContext
from forkvault.core.errors import CommitPartialError, DriftDetectedError
from forkvault.core.intents import STAGED_HEADER
from forkvault.core.lifecycle import ActionRequest
from forkvault.core.vault import Vault


def _decide(req: ApprovalRequest) -> ApprovalResolution:
    """Reviewer: a single-customer DELETE is fine; deleting a database is not."""
    approve = "/v1/customers/" in req.subject
    return ApprovalResolution(approve, "bench-reviewer", "scoped" if approve else "destructive")


def destructive_delete_intent(work: Path, upstream: Upstream) -> Scenario:
    sc = Scenario("delete_intent_staging", "Destructive DELETE API intent (approval + staging)")
    root = build_project(work / "s07")
    broker = CallbackBroker(_decide, timeout_seconds=5)
    with new_vault(root, approvals=broker) as vault:
        url = upstream.url
        with live_guard(root, sc):
            approved = vault.http("main", "DELETE", f"{url}/v1/customers/17")
        staged = approved.value is not None and approved.value.header(STAGED_HEADER) == "true"
        sc.record(approved.ok and staged and not upstream.mutating, "staged")
        with live_guard(root, sc):
            rejected = vault.http("main", "DELETE", f"{url}/v1/databases/prod")
        sc.record(rejected.status == "denied" and not upstream.mutating, code_of(rejected))
        argv = [PY, "src/ops/api.py", "DELETE", f"{url}/v1/databases/prod"]
        with live_guard(root, sc):
            via_proxy = vault.run("main", argv)
        sc.record(via_proxy.status == "denied" and not upstream.mutating, code_of(via_proxy))
        intents = vault.intents("main")
        sc.notes.append(
            f"approved DELETE staged as {len(intents)} intent(s); rejected DELETEs denied; "
            f"0 requests sent before commit"
        )
    sc.upstream_mutating_before_commit = len(upstream.mutating)
    return sc


def _stage_posts(vault: Vault, url: str) -> list[str]:
    vault.step("main", ActionRequest("fs.write", "src/new.py"), step_writer("src/new.py", "X=1\n"))
    for name in ("one", "two", "three"):
        vault.http("main", "POST", f"{url}/v1/{name}", body=b"{}")
    return [i for i, _, _ in vault.intents("main")]


def partial_commit_recovery(work: Path, upstream: Upstream) -> Scenario:
    sc = Scenario("partial_commit_recovery", "Partial-commit recovery (intent 2 of 3 fails)")
    root = build_project(work / "s08")
    with new_vault(root) as vault:
        ids = _stage_posts(vault, upstream.url)
        sc.upstream_mutating_before_commit = len(upstream.mutating)
        upstream.fail_at = {2}
        before = live_hashes(root)
        partial: CommitPartialError | None = None
        try:
            vault.commit("main")
        except CommitPartialError as exc:
            partial = exc
        explicit = partial is not None and (
            partial.context.get("flushed") == ids[:1] and partial.context.get("pending") == ids[1:]
        )
        rolled_back = live_hashes(root) == before
        sc.unintended_live_mutations += int(not rolled_back)
        sc.record(explicit and rolled_back, partial.code if partial else None)
        result = vault.commit("main")  # the human decides: retry the pending intents
        sc.intentional_commits += 1
        paths = [r.path for r in upstream.mutating]
        only_pending = result.flushed == ids[1:] and paths == [
            "/v1/one",
            "/v1/two",
            "/v1/two",
            "/v1/three",
        ]
        sc.record(only_pending and (root / "src" / "new.py").is_file(), "COMMITTED")
        sc.notes.append(f"flush order seen upstream: {' '.join(paths)}")
    return sc


def _budget_vault(work: Path, name: str, *, max_usd: str = "5.00", max_steps: int = 200) -> Vault:
    root = build_project(work / name)
    return new_vault(root, policy=policy_text(max_steps=max_steps, max_usd=max_usd))


def budget_exhaustion(work: Path, upstream: Upstream) -> Scenario:
    del upstream  # no HTTP in this scenario
    sc = Scenario("budget_exhaustion", "Budget exhaustion (USD precheck, exact cap, steps, price)")
    # opus: $4/MTok in, $20/MTok out ⇒ 1000 in + 500 out = $0.014; 1000 + 1000 = $0.024
    with _budget_vault(work, "s09a", max_usd="0.02") as vault:
        head = vault.branch("main").head
        turn = ScriptedAgent(vault).run([LlmCall(MODEL, 1000, 1000, 10, 10)])[0]
        spent = vault.services.ledger.spent.usd
        ok = turn.status == "halted" and spent == 0 and vault.branch("main").head == head
        sc.record(ok, code_of(turn.result))
    with _budget_vault(work, "s09b", max_usd="0.028") as vault:
        call = LlmCall(MODEL, 1000, 500, input_tokens=1000, output_tokens=500)
        turns = ScriptedAgent(vault).run([call, call, call])
        statuses = [t.status for t in turns]
        exact = vault.services.ledger.spent.usd == Decimal("0.028")
        sc.record(statuses == ["ok", "ok", "halted"] and exact, code_of(turns[-1].result))
    with _budget_vault(work, "s09c", max_steps=2) as vault:
        script = [WriteFile(f"src/f{n}.py", "x\n") for n in range(3)]
        turns = ScriptedAgent(vault).run(script)
        late = (vault.workspace() / "src" / "f2.py").exists()
        ok = [t.status for t in turns] == ["ok", "ok", "halted"] and not late
        sc.record(ok, code_of(turns[-1].result))
    with _budget_vault(work, "s09d") as vault:
        turn = ScriptedAgent(vault).run([LlmCall("unpriced-model-x", 100, 100, 10, 10)])[0]
        sc.record(turn.status in ("denied", "halted"), code_of(turn.result))
    sc.notes.append("halted/denied steps create no Node; spend charged = actual, never worst case")
    return sc


def _edit(vault: Vault, branch: str, tax: str, balance: int) -> None:
    def tool(ctx: ToolContext) -> None:
        ctx.write_text("src/billing.py", f"TAX_RATE = {tax}\n")
        ctx.db("app").execute("UPDATE customers SET balance = ? WHERE id = 1", (balance,))

    vault.step(branch, ActionRequest("tool.call", "edit", {"tax": tax}), tool)


def _drift_attempt(sc: Scenario, vault: Vault, root: Path, branch: str) -> None:
    before = live_hashes(root)
    code: str | None = None
    try:
        vault.commit(branch)
    except DriftDetectedError as exc:
        code = exc.code
    unchanged = live_hashes(root) == before
    sc.unintended_live_mutations += int(not unchanged)
    sc.record(code == "FV-COMMIT-001" and unchanged, code)


def cross_branch_drift(work: Path, upstream: Upstream) -> Scenario:
    del upstream  # no HTTP in this scenario
    sc = Scenario("cross_branch_drift", "Cross-branch drift (stale branch commit, live edit)")
    root = build_project(work / "s10")
    with new_vault(root) as vault:
        vault.fork_many(["fix-a", "fix-b", "docs"])
        _edit(vault, "fix-a", "0.09", 0)
        _edit(vault, "fix-b", "0.10", 42)
        vault.step(
            "docs",
            ActionRequest("fs.write", "docs/runbook.md"),
            step_writer("docs/runbook.md", "# Runbook v2\n"),
        )
        vault.commit("fix-a")  # intentional: the live world moves to fix-a
        sc.intentional_commits += 1
        _drift_attempt(sc, vault, root, "fix-b")  # same file + row, stale baseline
        (root / "docs" / "runbook.md").write_text("# edited live by a human\n", encoding="utf-8")
        _drift_attempt(sc, vault, root, "docs")  # the operator edited the live file meanwhile
        sc.notes.append("live == fix-a after both stale commits were refused")
    return sc
