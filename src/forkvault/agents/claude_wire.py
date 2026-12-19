"""Claude Messages API wire layer for the live agent (ARCHITECTURE §13, §22).

Three jobs, all pure (no network, no SDK import), so request shapes are unit-tested offline:

* :func:`build_request` builds the request parameters and refuses any shape the Claude 5.5 API
  rejects or ForkVault forbids (:func:`check_request_shape`): no ``temperature``/``top_p``/
  ``top_k``, no ``thinking.type`` other than ``adaptive``, no ``budget_tokens``, no forced
  ``tool_choice``, no assistant prefill. Effort is always explicit in ``output_config``.
* :func:`parse_response` reads a response (SDK object or plain dict) by ``block.type`` into a
  strict, frozen model. Unknown block types are ignored; the raw content is kept separately so the
  caller can append it to the history unchanged (thinking blocks included).
* :func:`usage_charges` turns ``usage`` into per-attempt charges priced by the model that ran each
  attempt. With server-side fallbacks ``usage.iterations`` is the per-attempt source of truth.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final, Literal

from pydantic import JsonValue

from forkvault.core.errors import ConfigError
from forkvault.core.models.base import FrozenModel

MODELS: Final = ("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5")
DEFAULT_MODEL: Final = "claude-opus-5-5"
FALLBACK_BETA: Final = "server-side-fallback-2026-07-01"
# Claude Haiku 5.5 has no server-side fallback: a ``fallbacks`` list is a 400 there.
_FALLBACK_MODELS: Final = frozenset({"claude-opus-5-5", "claude-sonnet-5-5"})
_FORBIDDEN_KEYS: Final = frozenset({"temperature", "top_p", "top_k", "budget_tokens"})
# Cache writes cost up to 2x input (1-hour TTL); folded into input tokens so spend is never
# under-counted. The agent sets no cache_control, so this is normally zero.
CACHE_WRITE_FACTOR: Final = 2

Effort = Literal["low", "medium", "high", "xhigh", "max"]

DEFAULT_SYSTEM: Final = (
    "You are a careful engineer working inside a ForkVault sandbox. Every tool call you make runs "
    "as one checkpointed step on a private branch: file writes, database changes, and mutating "
    "HTTP requests are staged, not applied, until a human commits the branch. A tool result with "
    'status "denied" or "halted" means policy blocked that action; do not retry it in another '
    "form. Never try to read or send credentials. Keep changes minimal, verify them with the "
    "tools, and finish with a short summary of what you changed and what is staged."
)


@dataclass(frozen=True)
class AgentConfig:
    model: str = DEFAULT_MODEL
    effort: Effort = "medium"
    max_tokens: int = 16000
    max_turns: int = 24
    max_pause_resumes: int = 5
    fallbacks: bool = True
    system: str = DEFAULT_SYSTEM
    stream_above_tokens: int = 16000  # larger max_tokens are streamed (HTTP timeouts)
    extra_models: tuple[str, ...] = field(default=())  # opt-in models beyond MODELS

    def __post_init__(self) -> None:
        if self.model not in MODELS and self.model not in self.extra_models:
            raise ConfigError(
                f"unsupported model {self.model!r}; expected one of {', '.join(MODELS)}",
                code="FV-CFG-002",
            )
        if self.max_tokens < 1 or self.max_turns < 1:
            raise ConfigError("max_tokens and max_turns must be positive", code="FV-CFG-002")


def build_request(
    cfg: AgentConfig,
    tools: Sequence[Mapping[str, JsonValue]],
    messages: Sequence[Mapping[str, object]],
    *,
    resume: bool = False,
) -> dict[str, object]:
    """Request parameters. ``resume`` re-sends a ``pause_turn`` response as the last message,
    which the API continues; any other trailing assistant message is a prefill and rejected."""
    params: dict[str, object] = {
        "model": cfg.model,
        "max_tokens": cfg.max_tokens,
        "system": cfg.system,
        "tools": list(tools),
        "tool_choice": {"type": "auto"},
        "thinking": {"type": "adaptive"},
        "output_config": {"effort": cfg.effort},
        "messages": list(messages),
    }
    if cfg.fallbacks and cfg.model in _FALLBACK_MODELS:
        params["betas"] = [FALLBACK_BETA]
        params["fallbacks"] = "default"
    check_request_shape(params, resume=resume)
    return params


def _forbidden_paths(value: object, path: str = "") -> list[str]:
    found: list[str] = []
    if isinstance(value, Mapping):
        for key, item in value.items():
            here = f"{path}.{key}" if path else str(key)
            if key in _FORBIDDEN_KEYS:
                found.append(here)
            found += _forbidden_paths(item, here)
    return found


def check_request_shape(params: Mapping[str, object], *, resume: bool = False) -> None:
    """Fail closed on any request shape the Phase 5 contract forbids (ARCHITECTURE §13)."""
    problems = _forbidden_paths({k: v for k, v in params.items() if k != "messages"})
    thinking = params.get("thinking")
    if thinking is not None and (
        not isinstance(thinking, Mapping) or thinking.get("type") != "adaptive"
    ):
        problems.append("thinking.type must be adaptive (or omitted)")
    choice = params.get("tool_choice")
    if isinstance(choice, Mapping) and choice.get("type") in ("any", "tool"):
        problems.append("forced tool_choice")
    config = params.get("output_config")
    if not isinstance(config, Mapping) or "effort" not in config:
        problems.append("output_config.effort must be set explicitly")
    messages = params.get("messages")
    if isinstance(messages, Sequence) and messages and not resume:
        last = messages[-1]
        if isinstance(last, Mapping) and last.get("role") == "assistant":
            problems.append("assistant prefill")
    if problems:
        raise ConfigError(
            "request shape rejected: " + "; ".join(problems),
            code="FV-CFG-002",
            context={"problems": problems},
        )


# ---------------------------------------------------------------------- response parsing
class ToolCall(FrozenModel):
    id: str
    name: str
    input: JsonValue


class Charge(FrozenModel):
    model: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int


class ParsedResponse(FrozenModel):
    model: str
    stop_reason: str | None
    texts: tuple[str, ...]
    tool_calls: tuple[ToolCall, ...]
    block_types: tuple[str, ...]
    refusal_category: str | None
    fallback_used: bool
    charges: tuple[Charge, ...]

    @property
    def text(self) -> str:
        return "\n".join(t for t in self.texts if t)


def as_dict(raw: object) -> dict[str, JsonValue]:
    """A response (pydantic SDK object or dict) as plain JSON data."""
    if isinstance(raw, Mapping):
        return {str(k): v for k, v in raw.items()}
    dump = getattr(raw, "model_dump", None)
    if callable(dump):
        data = dump(mode="json", by_alias=True)
        if isinstance(data, dict):
            return {str(k): v for k, v in data.items()}
    raise ConfigError(f"unparseable model response of type {type(raw).__name__}")


def _int(data: Mapping[str, JsonValue], key: str) -> int:
    value = data.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _charge(usage: Mapping[str, JsonValue], model: str) -> Charge:
    cache_write = _int(usage, "cache_creation_input_tokens") * CACHE_WRITE_FACTOR
    return Charge(
        model=model,
        input_tokens=_int(usage, "input_tokens") + cache_write,
        output_tokens=_int(usage, "output_tokens"),
        cache_read_tokens=_int(usage, "cache_read_input_tokens"),
    )


def usage_charges(data: Mapping[str, JsonValue]) -> tuple[Charge, ...]:
    """Per-attempt charges. Attempts that name no model are priced as the serving model."""
    served = str(data.get("model") or "")
    usage = data.get("usage")
    if not isinstance(usage, Mapping):
        return ()
    iterations = usage.get("iterations")
    if isinstance(iterations, list) and iterations:
        charges = []
        for entry in iterations:
            if isinstance(entry, Mapping):
                model = entry.get("model")
                charges.append(_charge(entry, model if isinstance(model, str) else served))
        return tuple(charges)
    return (_charge(usage, served),)


def _blocks(data: Mapping[str, JsonValue]) -> list[Mapping[str, JsonValue]]:
    content = data.get("content")
    if not isinstance(content, list):
        return []
    return [b for b in content if isinstance(b, Mapping)]


def _fallback_used(data: Mapping[str, JsonValue], types: Sequence[str]) -> bool:
    usage = data.get("usage")
    iterations = usage.get("iterations") if isinstance(usage, Mapping) else None
    if isinstance(iterations, list):
        kinds = [e.get("type") for e in iterations if isinstance(e, Mapping)]
        if "fallback_message" in kinds:
            return True
    return "fallback" in types


def parse_response(raw: object) -> ParsedResponse:
    data = as_dict(raw)
    blocks = _blocks(data)
    types = tuple(str(b.get("type", "")) for b in blocks)
    texts = tuple(str(b.get("text", "")) for b in blocks if b.get("type") == "text")
    calls = tuple(
        ToolCall(id=str(b.get("id", "")), name=str(b.get("name", "")), input=b.get("input"))
        for b in blocks
        if b.get("type") == "tool_use"
    )
    details = data.get("stop_details")
    category = details.get("category") if isinstance(details, Mapping) else None
    stop = data.get("stop_reason")
    return ParsedResponse(
        model=str(data.get("model") or ""),
        stop_reason=stop if isinstance(stop, str) else None,
        texts=texts,
        tool_calls=calls,
        block_types=types,
        refusal_category=category if isinstance(category, str) else None,
        fallback_used=_fallback_used(data, types),
        charges=usage_charges(data),
    )


def raw_content(raw: object) -> object:
    """The response's ``content`` exactly as received, for appending to the history."""
    if isinstance(raw, Mapping):
        return raw.get("content", [])
    return getattr(raw, "content", [])
