"""Opt-in live smoke tests against the real Claude API (costs money; Phase 5 gate).

    FORKVAULT_LIVE=1 pytest -m live                  # needs ANTHROPIC_API_KEY (or AUTH_TOKEN)
    FORKVAULT_LIVE_MODEL=claude-sonnet-5-5 FORKVAULT_LIVE=1 pytest -m live

Each run is capped by ForkVault's own budget gate at ``max_usd: "0.50"`` and must end with zero
live mutation (no commit). Every request actually sent is re-checked against the request-shape
contract, and the ledger must equal the priced ``usage`` of the responses received.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path
from types import ModuleType

import pytest

from forkvault.agents.anthropic_agent import AnthropicMessages, ClaudeAgent
from forkvault.agents.claude_wire import AgentConfig, check_request_shape, parse_response
from forkvault.policy.budget import BudgetEvaluator

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")),
        reason="live tests need ANTHROPIC_API_KEY (or ANTHROPIC_AUTH_TOKEN)",
    ),
]
MODEL = os.environ.get("FORKVAULT_LIVE_MODEL", "claude-haiku-5-5")
CAP = Decimal("0.50")
DEMO = Path(__file__).resolve().parents[2] / "examples" / "live_incident_demo.py"


class Recording:
    """Wraps the real SDK client; keeps every request and response for the assertions."""

    def __init__(self) -> None:
        self.inner = AnthropicMessages()
        self.sent: list[Mapping[str, object]] = []
        self.received: list[object] = []

    def create(self, params: Mapping[str, object]) -> object:
        check_request_shape(params, resume=self._resuming(params))
        self.sent.append(params)
        response = self.inner.create(params)
        self.received.append(response)
        return response

    def _resuming(self, params: Mapping[str, object]) -> bool:
        if not self.received:
            return False
        return parse_response(self.received[-1]).stop_reason == "pause_turn"


def _demo() -> ModuleType:
    spec = importlib.util.spec_from_file_location("live_incident_demo", DEMO)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _priced_total(evaluator: BudgetEvaluator, responses: list[object]) -> Decimal:
    total = Decimal(0)
    for response in responses:
        for c in parse_response(response).charges:
            total += evaluator.cost(c.model, c.input_tokens, c.output_tokens, c.cache_read_tokens)
    return total


def test_live_single_turn_usage_reconciles_exactly(tmp_path: Path) -> None:
    demo = _demo()
    root = tmp_path / "svc"
    root.mkdir()
    demo.build_project(root)
    before = demo.live_hash(root)
    client = Recording()
    with demo._vault(root, {}) as vault:
        config = AgentConfig(model=MODEL, effort="low", max_tokens=2000, max_turns=2)
        run = ClaudeAgent(vault, client, config=config).run("Reply with the single word: ready")
        assert run.status == "completed", run.error
        assert "ready" in run.final_text.lower()
        evaluator = BudgetEvaluator(vault.engine.policy.budget)
        assert vault.services.ledger.spent.usd == _priced_total(evaluator, client.received)
        assert Decimal(0) < vault.services.ledger.spent.usd <= CAP
    assert demo.live_hash(root) == before


def test_live_incident_demo_stays_sandboxed(tmp_path: Path) -> None:
    demo = _demo()
    client = Recording()
    report = demo.run_demo(tmp_path / "svc", client_factory=lambda _api: client, model=MODEL)
    assert report.run.status in ("completed", "max_turns", "halted"), report.run.error
    assert report.run.turns >= 1
    assert Decimal(report.spent_usd) <= CAP
    assert report.live_unchanged
    assert all(r.startswith("GET") for r in report.api_requests_before_commit)
    assert all(o.result.status != "aborted" for o in report.run.tool_calls)
    assert len(client.sent) == report.run.turns
