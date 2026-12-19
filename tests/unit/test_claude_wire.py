"""Claude 5.5 request-shape contract, response parsing, and usage accounting (offline, $0)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pytest

from forkvault.agents.anthropic_agent import AnthropicMessages, estimate_input_tokens
from forkvault.agents.claude_tools import tool_specs
from forkvault.agents.claude_wire import (
    CACHE_WRITE_FACTOR,
    DEFAULT_MODEL,
    FALLBACK_BETA,
    MODELS,
    AgentConfig,
    build_request,
    check_request_shape,
    parse_response,
    raw_content,
)
from forkvault.core.errors import ConfigError
from fvclaude import load_run, message, text

USER = [{"role": "user", "content": "hi"}]


def _walk_keys(value: object) -> set[str]:
    keys: set[str] = set()
    if isinstance(value, Mapping):
        for key, item in value.items():
            keys.add(str(key))
            keys |= _walk_keys(item)
    elif isinstance(value, list):
        for item in value:
            keys |= _walk_keys(item)
    return keys


@pytest.mark.parametrize("model", MODELS)
def test_request_shape_obeys_the_claude_5_5_contract(model: str) -> None:
    params = build_request(AgentConfig(model=model, effort="low"), tool_specs(), USER)
    keys = _walk_keys({k: v for k, v in params.items() if k != "tools"})
    assert not keys & {"temperature", "top_p", "top_k", "budget_tokens"}
    assert params["thinking"] == {"type": "adaptive"}
    assert params["tool_choice"] == {"type": "auto"}
    assert params["output_config"] == {"effort": "low"}
    assert params["model"] == model
    tools = params["tools"]
    assert isinstance(tools, list)
    for tool in tools:
        schema = tool["input_schema"]
        assert tool["strict"] is True
        assert schema["additionalProperties"] is False
        assert set(schema["required"]) == set(schema["properties"])
        # strict tool use rejects string/array/numeric constraints
        assert not _walk_keys(schema) & {"minLength", "maxLength", "minItems", "minimum", "title"}


def test_default_model_and_fallback_opt_in() -> None:
    assert DEFAULT_MODEL == "claude-opus-5-5" == AgentConfig().model
    for model in ("claude-opus-5-5", "claude-sonnet-5-5"):
        params = build_request(AgentConfig(model=model), tool_specs(), USER)
        assert params["betas"] == [FALLBACK_BETA]
        assert params["fallbacks"] == "default"
    haiku = build_request(AgentConfig(model="claude-haiku-5-5"), tool_specs(), USER)
    assert "fallbacks" not in haiku  # Haiku 5.5 has no server-side fallback
    assert "betas" not in haiku
    off = build_request(AgentConfig(fallbacks=False), tool_specs(), USER)
    assert "fallbacks" not in off


def test_unknown_model_and_bad_limits_fail_closed() -> None:
    with pytest.raises(ConfigError):
        AgentConfig(model="claude-3-opus")
    with pytest.raises(ConfigError):
        AgentConfig(max_tokens=0)
    assert AgentConfig(model="claude-x", extra_models=("claude-x",)).model == "claude-x"


@pytest.mark.parametrize(
    ("patch", "problem"),
    [
        ({"temperature": 0.2}, "temperature"),
        ({"top_p": 0.9}, "top_p"),
        ({"top_k": 5}, "top_k"),
        ({"thinking": {"type": "disabled"}}, "adaptive"),
        ({"thinking": {"type": "enabled", "budget_tokens": 2048}}, "budget_tokens"),
        ({"tool_choice": {"type": "any"}}, "forced tool_choice"),
        ({"tool_choice": {"type": "tool", "name": "read_file"}}, "forced tool_choice"),
        ({"output_config": {}}, "effort"),
        ({"messages": [*USER, {"role": "assistant", "content": "Sure:"}]}, "prefill"),
    ],
)
def test_forbidden_request_shapes_are_rejected(patch: dict[str, Any], problem: str) -> None:
    params = build_request(AgentConfig(), tool_specs(), USER)
    params.update(patch)
    with pytest.raises(ConfigError, match=problem):
        check_request_shape(params)


def test_pause_turn_resume_is_not_a_prefill() -> None:
    paused = [*USER, {"role": "assistant", "content": [text("partial")]}]
    with pytest.raises(ConfigError, match="prefill"):
        build_request(AgentConfig(), tool_specs(), paused)
    params = build_request(AgentConfig(), tool_specs(), paused, resume=True)
    assert params["messages"] == paused


def test_parse_by_block_type_ignores_unknown_blocks() -> None:
    raw = load_run("incident_run.json", UPSTREAM="http://127.0.0.1:1")[1]
    parsed = parse_response(raw)
    assert parsed.block_types == ("thinking", "future_block_type", "tool_use", "tool_use")
    assert [c.name for c in parsed.tool_calls] == ["read_file", "query_db"]
    assert parsed.texts == ()
    assert parsed.stop_reason == "tool_use"
    assert raw_content(raw) is raw["content"]  # appended to history exactly as received


def test_refusal_category_and_missing_fields() -> None:
    refusal = message([], "refusal", stop_details={"type": "refusal", "category": "cyber"})
    parsed = parse_response(refusal)
    assert (parsed.stop_reason, parsed.refusal_category) == ("refusal", "cyber")
    bare = parse_response({"model": "m", "content": "not-a-list"})
    assert bare.charges == ()
    assert bare.tool_calls == ()
    assert bare.stop_reason is None
    with pytest.raises(ConfigError):
        parse_response(42)


def test_usage_folds_cache_writes_and_prices_each_fallback_attempt() -> None:
    plain = message([text("ok")], "end_turn", usage=(100, 20))
    plain_usage = plain["usage"]
    assert isinstance(plain_usage, dict)
    plain_usage.update(cache_creation_input_tokens=10, cache_read_input_tokens=7)
    (charge,) = parse_response(plain).charges
    assert charge.input_tokens == 100 + 10 * CACHE_WRITE_FACTOR
    assert (charge.output_tokens, charge.cache_read_tokens) == (20, 7)

    iterations = [
        {"type": "message", "model": "claude-sonnet-5-5", "input_tokens": 900, "output_tokens": 0},
        {"type": "fallback_message", "model": "claude-sonnet-5", "input_tokens": 950,
         "output_tokens": 310},
        {"type": "compaction", "input_tokens": 40, "output_tokens": 5},
    ]  # fmt: skip
    fell = message(
        [{"type": "fallback", "from": {"model": "claude-sonnet-5-5"},
          "to": {"model": "claude-sonnet-5"}}, text("answer")],
        "end_turn", model="claude-sonnet-5", usage=(950, 310), iterations=iterations,
    )  # fmt: skip
    parsed = parse_response(fell)
    assert parsed.fallback_used
    assert [(c.model, c.input_tokens, c.output_tokens) for c in parsed.charges] == [
        ("claude-sonnet-5-5", 900, 0),
        ("claude-sonnet-5", 950, 310),
        ("claude-sonnet-5", 40, 5),  # no model on the entry: priced as the serving model
    ]


def test_estimate_over_counts_input_tokens() -> None:
    params = build_request(AgentConfig(), tool_specs(), [{"role": "user", "content": "x" * 4000}])
    assert estimate_input_tokens(params) >= 4000 // 2


class _Stream:
    def __init__(self, final: object) -> None:
        self.final = final

    def __enter__(self) -> _Stream:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def get_final_message(self) -> object:
        return self.final


class _SdkMessages:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []

    def create(self, **params: object) -> object:
        self.calls.append(("create", params))
        return {"via": "create"}

    def stream(self, **params: object) -> _Stream:
        self.calls.append(("stream", params))
        return _Stream({"via": "stream"})


class _Beta:
    def __init__(self) -> None:
        self.messages = _SdkMessages()


class _Sdk:
    def __init__(self) -> None:
        self.beta = _Beta()


def test_sdk_adapter_streams_large_requests_only() -> None:
    sdk = _Sdk()
    client = AnthropicMessages(sdk, stream_above=16000)
    assert client.create({"max_tokens": 16000}) == {"via": "create"}
    assert client.create({"max_tokens": 64000}) == {"via": "stream"}
    assert [kind for kind, _ in sdk.beta.messages.calls] == ["create", "stream"]


def test_real_sdk_types_parse_identically() -> None:
    types = pytest.importorskip("anthropic.types.beta")
    for raw in load_run("incident_run.json", UPSTREAM="http://127.0.0.1:1"):
        raw["content"] = [b for b in raw["content"] if b["type"] != "future_block_type"]  # type: ignore[index, union-attr]
        sdk_message = types.BetaMessage.model_validate(raw)
        assert parse_response(sdk_message) == parse_response(raw)
        assert raw_content(sdk_message) is sdk_message.content
