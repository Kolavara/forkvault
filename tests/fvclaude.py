"""Offline doubles for the live Claude agent: a recording fake client and response builders.

Responses are plain dicts in the Messages API's JSON shape (the agent also accepts SDK objects).
The fake client snapshots every request as JSON, so tests can assert the exact wire shape.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Mapping, Sequence
from pathlib import Path

from forkvault.agents.claude_wire import as_dict
from forkvault.core.errors import ConfigError

FIXTURES = Path(__file__).parent / "fixtures" / "claude"
Response = dict[str, object]


def load_run(name: str, **subst: str) -> list[Response]:
    text = (FIXTURES / name).read_text(encoding="utf-8")
    for key, value in subst.items():
        text = text.replace("{" + key + "}", value)
    loaded: list[Response] = json.loads(text)
    return loaded


def message(
    content: Sequence[Mapping[str, object]],
    stop_reason: str,
    *,
    model: str = "claude-haiku-5-5",
    usage: tuple[int, int] = (1000, 200),
    iterations: list[dict[str, object]] | None = None,
    stop_details: dict[str, object] | None = None,
) -> Response:
    used: dict[str, object] = {
        "input_tokens": usage[0],
        "output_tokens": usage[1],
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 0,
    }
    if iterations is not None:
        used["iterations"] = iterations
    return {
        "id": "msg_01FVtest",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": [dict(b) for b in content],
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "stop_details": stop_details,
        "usage": used,
    }


def text(value: str) -> dict[str, object]:
    return {"type": "text", "text": value}


def tool_use(tool_id: str, name: str, **inputs: object) -> dict[str, object]:
    return {"type": "tool_use", "id": tool_id, "name": name, "input": inputs}


def _snapshot(value: object) -> object:
    try:
        return as_dict(value)
    except ConfigError:
        return repr(value)


class FakeClient:
    """Answers from a script; an ``Exception`` entry is raised instead of returned."""

    def __init__(self, responses: Sequence[object]) -> None:
        self.responses = list(responses)
        self.requests: list[dict[str, object]] = []

    def create(self, params: Mapping[str, object]) -> object:
        self.requests.append(json.loads(json.dumps(params, default=_snapshot)))
        if not self.responses:
            raise AssertionError("the agent made more model calls than the script has")
        nxt = self.responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return copy.deepcopy(nxt)


AGENT_POLICY_PRICING = """    claude-opus-5-5: {input: "4.00", output: "20.00"}
    claude-sonnet-5-5: {input: "2.00", output: "10.00"}
    claude-sonnet-5: {input: "2.00", output: "10.00"}
    claude-opus-4-8: {input: "5.00", output: "25.00"}
    claude-haiku-5-5: {input: "0.10", output: "0.50"}
"""


def agent_policy(base: str, *, budget_extra: str = "") -> str:
    """``base`` (the Phase 2 policy) with every agent model priced and optional extra caps."""
    pricing_head = "  pricing_usd_per_mtok:\n"
    start = base.index(pricing_head) + len(pricing_head)
    end = base.index("commit:", start)
    policy = base[:start] + AGENT_POLICY_PRICING + base[end:]
    if budget_extra:
        policy = policy.replace("budget:\n", "budget:\n" + budget_extra, 1)
    return policy
