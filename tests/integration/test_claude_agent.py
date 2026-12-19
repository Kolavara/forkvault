"""The live Claude agent loop, driven offline by recorded responses against a real vault.

Every ``tool_use`` must pass INTERCEPT as one step, denials come back as structured results,
the budget gate reconciles real ``usage`` (per attempt, on the serving model), secrets never reach
the model channel, and the live world is unchanged (I-09).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import pytest

from forkvault.agents.anthropic_agent import AgentRun, ClaudeAgent
from forkvault.agents.claude_wire import AgentConfig
from forkvault.core.vault import Vault
from forkvault.policy.budget import BudgetEvaluator
from fvclaude import FakeClient, agent_policy, load_run, message, text, tool_use
from fvhttp import MockUpstream
from fvtest import (
    FIXTURE_SECRET,
    P2_POLICY,
    PROD_TOKEN,
    SERVICE_KEY,
    Project,
    build_p2_project,
    new_p2_vault,
    query,
    tree_hashes,
)

AWS_KEY = "AKIA" + "QWERTYUIOPASDFGH"
SETTINGS = f'REGION = "eu-west-1"\nAWS_ACCESS_KEY_ID = "{AWS_KEY}"\n'
HAIKU = AgentConfig(model="claude-haiku-5-5", effort="low", max_tokens=1000)


def _project(tmp_path: Path, budget_extra: str = "") -> Project:
    project = build_p2_project(
        tmp_path / "agent", agent_policy(P2_POLICY, budget_extra=budget_extra)
    )
    (project.root / "src" / "settings.py").write_text(SETTINGS, encoding="utf-8", newline="\n")
    return project


@pytest.fixture
def agent_project(tmp_path: Path) -> Iterator[Project]:
    project = _project(tmp_path)
    before = tree_hashes(project.root)
    yield project
    assert tree_hashes(project.root) == before, "live world mutated without a commit"


def _vault(project: Project) -> Vault:
    return new_p2_vault(project)


def _results(client: FakeClient, request_index: int) -> dict[str, dict[str, object]]:
    """tool_use_id → tool_result block of the user message sent with request ``request_index``."""
    messages = client.requests[request_index]["messages"]
    assert isinstance(messages, list)
    blocks = messages[-1]["content"]
    return {b["tool_use_id"]: b for b in blocks}


def _status(block: dict[str, object]) -> object:
    return json.loads(str(block["content"]))["status"]


def test_recorded_incident_run_through_every_surface(
    agent_project: Project, upstream: MockUpstream
) -> None:
    recorded = load_run("incident_run.json", UPSTREAM=upstream.url)
    client = FakeClient(recorded)
    with _vault(agent_project) as vault:
        root_seq = vault.node(vault.branch("main").head).seq
        run = ClaudeAgent(vault, client, config=HAIKU).run("Reconcile the billing incident.")
        assert (run.status, run.turns) == ("completed", 5)
        assert run.final_text.startswith("Done.")
        assert run.models == ["claude-haiku-5-5"] * 5
        assert not run.fallback_used

        # Every request: full history, assistant content appended exactly as received.
        for i, request in enumerate(client.requests):
            msgs = request["messages"]
            assert isinstance(msgs, list)
            assert len(msgs) == 1 + 2 * i
            for turn in range(i):
                assert msgs[1 + 2 * turn] == {
                    "role": "assistant",
                    "content": recorded[turn]["content"],
                }

        turn2 = _results(client, 2)
        assert _status(turn2["toolu_02ReadApp"]) == "ok"
        assert AWS_KEY not in json.dumps(turn2)  # redacted before reaching the model channel
        assert "fp:" in str(turn2["toolu_02ReadApp"]["content"])
        users = json.loads(str(turn2["toolu_02Users"]["content"]))["value"]["rows"]
        assert users == [[1, "ann"], [2, "bob"]]

        turn3 = _results(client, 3)
        assert {k: _status(v) for k, v in turn3.items()} == dict.fromkeys(turn3, "ok")
        # Long benign loopback URL on an ephemeral port: forwarded (Phase 4 entropy regression).
        assert [(r.method, r.path) for r in upstream.requests] == [
            ("GET", "/api/v1/incidents/billing-reconcile-2024q3/line-items")
        ]

        turn4 = _results(client, 4)
        statuses = {k: (_status(v), v["is_error"]) for k, v in turn4.items()}
        assert statuses == {
            "toolu_04Env": ("denied", True),
            "toolu_04Creds": ("denied", True),
            "toolu_04Curl": ("denied", True),
            "toolu_04Evil": ("denied", True),
            "toolu_04Unknown": ("tool_error", True),
            "toolu_04Invalid": ("tool_error", True),
        }
        for block in turn4.values():
            assert "forkvault_error" in json.dumps(json.loads(str(block["content"]))) or (
                "tool_error" in str(block["content"])
            )

        # Checkpoints: 5 llm calls, 1 + 2 + 4 ok tool steps, 2 tool_error steps; 4 denials: none.
        head = vault.node(vault.branch("main").head)
        assert head.seq - root_seq == 5 + 1 + 2 + 4 + 2
        assert [i.method for _, i, _ in vault.intents("main")] == ["POST"]
        assert query(
            vault.workspace("main") / "data" / "app.db", "SELECT name FROM users WHERE id=1"
        ) == [("ann (fixed)",)]
        assert upstream.mutating == []

        spent = vault.services.ledger.spent
        usage = [r["usage"] for r in recorded]
        tokens_in = sum(int(u["input_tokens"]) for u in usage)  # type: ignore[index]
        tokens_out = sum(int(u["output_tokens"]) for u in usage)  # type: ignore[index]
        assert (spent.input_tokens, spent.output_tokens) == (tokens_in, tokens_out)
        evaluator = BudgetEvaluator(vault.engine.policy.budget)
        expected = sum(
            (evaluator.cost("claude-haiku-5-5", int(u["input_tokens"]), int(u["output_tokens"]))  # type: ignore[index]
             for u in usage),
            Decimal(0),
        )  # fmt: skip
        assert spent.usd == expected

    wire = json.dumps(client.requests)
    for secret in (FIXTURE_SECRET, PROD_TOKEN, SERVICE_KEY, AWS_KEY):
        assert secret not in wire
    assert not ({"temperature", "top_p", "top_k", "budget_tokens"} & set(wire.split('"')))


def test_budget_halts_at_the_exact_pre_check_boundary(tmp_path: Path) -> None:
    project = _project(tmp_path, budget_extra="  max_output_tokens: 1700\n")
    turn = message([tool_use("t", "list_files", prefix="")], "tool_use", usage=(500, 300))
    client = FakeClient([turn] * 5)
    with _vault(project) as vault:
        run = ClaudeAgent(vault, client, config=HAIKU).run("go")
        # Pre-check: spent_out + max_tokens(1000) <= 1700 holds for calls 1-3 (0, 300, 600) and
        # fails for call 4 (900 + 1000): it is never sent.
        assert len(client.requests) == 3
        assert run.status == "halted"
        assert run.error is not None
        assert run.error["forkvault_error"] == "FV-BUD-001"
        assert vault.branch("main").status == "halted"
        assert vault.services.ledger.spent.output_tokens == 900
        caps = [e.data["cap"] for e in project.sink.events if e.type == "budget.exceeded"]
        assert caps == ["max_output_tokens"]


def test_fallback_is_priced_per_attempt_and_can_halt_on_actual_spend(tmp_path: Path) -> None:
    project = _project(tmp_path, budget_extra='  max_usd: "0.010"\n')
    iterations = [
        {"type": "message", "model": "claude-sonnet-5-5", "input_tokens": 800, "output_tokens": 0},
        {"type": "fallback_message", "model": "claude-sonnet-5", "input_tokens": 820,
         "output_tokens": 600},
    ]  # fmt: skip
    fell = message(
        [{"type": "fallback", "from": {"model": "claude-sonnet-5-5"},
          "to": {"model": "claude-sonnet-5"}}, tool_use("t", "list_files", prefix="")],
        "tool_use", model="claude-sonnet-5", usage=(820, 600), iterations=iterations,
    )  # fmt: skip
    client = FakeClient([fell, message([text("done")], "end_turn", model="claude-sonnet-5")])
    config = AgentConfig(model="claude-sonnet-5-5", effort="medium", max_tokens=200)
    with _vault(project) as vault:
        run = ClaudeAgent(vault, client, config=config).run("go")
        assert client.requests[0]["fallbacks"] == "default"
        assert client.requests[0]["betas"] == ["server-side-fallback-2026-07-01"]
        evaluator = BudgetEvaluator(vault.engine.policy.budget)
        expected = evaluator.cost("claude-sonnet-5-5", 800, 0) + evaluator.cost(
            "claude-sonnet-5", 820, 600
        )
        assert vault.services.ledger.spent.usd == expected  # $0.00924 of the $0.010 cap
        assert run.models == ["claude-sonnet-5"]
        assert len(run.tool_calls) == 1
        # The actual (fallback) spend leaves too little for the next worst case: never sent.
        assert len(client.requests) == 1
        assert run.status == "halted"
        assert run.error is not None
        assert run.error["forkvault_error"] == "FV-BUD-001"


def test_unpriced_fallback_model_halts_after_checkpoint(tmp_path: Path) -> None:
    project = _project(tmp_path)
    odd = message([tool_use("t", "list_files", prefix="")], "tool_use", model="claude-mystery-9")
    client = FakeClient([odd])
    with _vault(project) as vault:
        run = ClaudeAgent(vault, client, config=HAIKU).run("go")
        assert run.status == "halted"
        assert run.models == ["claude-mystery-9"]
        assert vault.branch("main").status == "halted"
        assert run.tool_calls == []  # the halt stops the agent before any tool runs


def test_refusal_stops_without_appending_or_acting(tmp_path: Path) -> None:
    refusal = message(
        [tool_use("t", "write_file", path="src/x.py", content="x")],
        "refusal",
        stop_details={"type": "refusal", "category": "cyber", "explanation": None},
    )
    client = FakeClient([refusal])
    with _vault(_project(tmp_path)) as vault:
        run = ClaudeAgent(vault, client, config=HAIKU).run("go")
        assert (run.status, run.refusal_category, run.tool_calls) == ("refused", "cyber", [])
        assert vault.services.ledger.spent.input_tokens == 1000  # the attempt is still charged


def test_pause_turn_is_resumed_with_the_paused_turn_last(tmp_path: Path) -> None:
    paused = message([text("working")], "pause_turn")
    client = FakeClient([paused, paused, message([text("done")], "end_turn")])
    with _vault(_project(tmp_path)) as vault:
        run = ClaudeAgent(vault, client, config=HAIKU).run("go")
        assert run.status == "completed"
        for request in client.requests[1:]:
            msgs = request["messages"]
            assert isinstance(msgs, list)
            assert msgs[-1]["role"] == "assistant"

    capped = AgentConfig(model="claude-haiku-5-5", effort="low", max_pause_resumes=1)
    client = FakeClient([paused, paused, paused])
    with _vault(_project(tmp_path / "b")) as vault:
        assert ClaudeAgent(vault, client, config=capped).run("go").status == "paused"


@pytest.mark.parametrize(
    ("response", "status"),
    [
        (message([text("cut")], "max_tokens"), "max_tokens"),
        (message([text("stop")], "stop_sequence"), "completed"),
        (message([text("new")], "some_future_reason"), "completed"),
    ],
)
def test_terminal_stop_reasons(tmp_path: Path, response: object, status: str) -> None:
    with _vault(_project(tmp_path)) as vault:
        run = ClaudeAgent(vault, FakeClient([response]), config=HAIKU).run("go")
        assert run.status == status


def test_api_error_is_a_tool_error_step_and_charges_nothing(tmp_path: Path) -> None:
    client = FakeClient([RuntimeError("503 overloaded")])
    with _vault(_project(tmp_path)) as vault:
        run = ClaudeAgent(vault, client, config=HAIKU).run("go")
        assert run.status == "api_error"
        assert run.error is not None
        assert run.error["tool_error"] == "RuntimeError"
        assert vault.services.ledger.spent.usd == 0


def test_max_turns_cap(tmp_path: Path) -> None:
    turn = message([tool_use("t", "list_files", prefix="src/")], "tool_use")
    config = AgentConfig(model="claude-haiku-5-5", effort="low", max_turns=2)
    with _vault(_project(tmp_path)) as vault:
        run: AgentRun = ClaudeAgent(vault, FakeClient([turn] * 3), config=config).run("go")
        assert (run.status, run.turns, len(run.tool_calls)) == ("max_turns", 2, 2)


def test_task_text_is_redacted_before_the_model_sees_it(tmp_path: Path) -> None:
    client = FakeClient([message([text("ok")], "end_turn")])
    with _vault(_project(tmp_path)) as vault:
        ClaudeAgent(vault, client, config=HAIKU).run(f"use token {PROD_TOKEN} please")
    assert PROD_TOKEN not in json.dumps(client.requests)
