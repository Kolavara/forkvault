"""Live Claude agent: a manual tool-use loop in which every action is a ForkVault step (§13, §22).

    vault = open_vault(project)
    agent = ClaudeAgent(vault, AnthropicMessages(), config=AgentConfig(model="claude-haiku-5-5"))
    run = agent.run("Fix the invoice rounding bug and stage the refund API calls.")

Each model call is one ``llm.call`` step: the budget pre-checks the worst case (estimated input +
full ``max_tokens``) before the request, and the step reports the response's real ``usage`` so
the ledger reconciles it at CHECKPOINT, priced per attempt by the model that served it (server-side
refusal fallbacks may switch models). Each ``tool_use`` block is one more step through INTERCEPT.

Why a manual loop and not the SDK tool runner: ForkVault must see, gate, and possibly deny every
call before it runs, return denials as structured results, and stop the loop the moment the
budget halts the branch.

The ``anthropic`` SDK is optional (extra ``[anthropic]``) and imported lazily by
:class:`AnthropicMessages`; everything else here runs offline against any :class:`MessagesClient`.
"""

from __future__ import annotations

import importlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Final, Literal, Protocol

from pydantic import JsonValue

from forkvault.agents.claude_tools import ToolBox, ToolOutcome, tool_specs
from forkvault.agents.claude_wire import (
    AgentConfig,
    ParsedResponse,
    as_dict,
    build_request,
    parse_response,
    raw_content,
)
from forkvault.core.context import ToolContext
from forkvault.core.errors import ConfigError
from forkvault.core.lifecycle import StepResult
from forkvault.core.vault import Vault

# Input-token estimate for the worst-case pre-check: serialized request bytes / 2 (+ overhead).
# Real tokens average 3-4 bytes, so this over-estimates (fails closed); actual usage reconciles.
_BYTES_PER_TOKEN: Final = 2
_TOKEN_OVERHEAD: Final = 512

RunStatus = Literal[
    "completed", "refused", "max_tokens", "max_turns", "paused", "halted", "denied", "api_error"
]


class MessagesClient(Protocol):
    def create(self, params: Mapping[str, object]) -> object: ...


class AnthropicMessages:
    """:class:`MessagesClient` over the official SDK (``client.beta.messages``).

    The beta surface carries the server-side fallback parameters; requests whose ``max_tokens``
    exceeds ``stream_above`` are streamed and assembled with ``get_final_message()``.
    """

    def __init__(self, client: object | None = None, *, stream_above: int = 16000) -> None:
        if client is None:
            try:
                sdk: Any = importlib.import_module("anthropic")
            except ImportError as exc:
                raise ConfigError(
                    "the live agent needs the anthropic SDK: pip install 'forkvault[anthropic]'"
                ) from exc
            client = sdk.Anthropic()
        sdk_client: Any = client
        self._messages: Any = sdk_client.beta.messages
        self._stream_above = stream_above

    def create(self, params: Mapping[str, object]) -> object:
        max_tokens = params.get("max_tokens")
        if isinstance(max_tokens, int) and max_tokens > self._stream_above:
            with self._messages.stream(**params) as stream:
                return stream.get_final_message()
        return self._messages.create(**params)


@dataclass
class AgentRun:
    status: RunStatus
    final_text: str = ""
    turns: int = 0
    llm_steps: list[StepResult[Any]] = field(default_factory=list)
    tool_calls: list[ToolOutcome] = field(default_factory=list)
    models: list[str] = field(default_factory=list)  # the model that served each turn
    refusal_category: str | None = None
    error: dict[str, str] | None = None

    @property
    def fallback_used(self) -> bool:
        return len(set(self.models)) > 1


def estimate_input_tokens(params: Mapping[str, object]) -> int:
    body = json.dumps(params, default=_jsonish, sort_keys=True, ensure_ascii=False)
    return len(body.encode("utf-8")) // _BYTES_PER_TOKEN + _TOKEN_OVERHEAD


def _jsonish(value: object) -> object:
    try:
        return as_dict(value)
    except ConfigError:
        return repr(value)


class ClaudeAgent:
    def __init__(
        self,
        vault: Vault,
        client: MessagesClient,
        *,
        branch: str = "main",
        config: AgentConfig | None = None,
    ) -> None:
        self.vault = vault
        self.client = client
        self.branch = branch
        self.config = config or AgentConfig()
        self.tools = ToolBox(vault, branch)
        self.messages: list[dict[str, object]] = []
        self._resumes = 0
        self._last_stop: str | None = None

    def run(self, task: str) -> AgentRun:
        """Drive the loop until ``end_turn``, a refusal, a cap, or a budget halt."""
        self.messages = [{"role": "user", "content": self.tools.redact(task)}]
        self._resumes, self._last_stop = 0, None
        run = AgentRun(status="max_turns")
        for _ in range(self.config.max_turns):
            step = self._call()
            run.llm_steps.append(step)
            run.turns += 1
            checked = self._check(step, run)
            if isinstance(checked, AgentRun):
                return checked
            raw, parsed = checked
            run.models.append(parsed.model)
            status = self._react(raw, parsed, run)
            if status is not None:
                run.status, run.final_text = status, parsed.text
                if status == "refused":
                    run.refusal_category = parsed.refusal_category
                return run
        return run

    def _react(self, raw: object, parsed: ParsedResponse, run: AgentRun) -> RunStatus | None:
        """Act on ``stop_reason``: a terminal status, or ``None`` to call the model again."""
        self._last_stop = parsed.stop_reason
        if parsed.stop_reason == "refusal":
            return "refused"  # content is empty or partial: never appended, never acted on
        self.messages.append({"role": "assistant", "content": raw_content(raw)})
        if parsed.stop_reason == "pause_turn":
            self._resumes += 1
            return "paused" if self._resumes > self.config.max_pause_resumes else None
        if parsed.stop_reason == "tool_use" and parsed.tool_calls:
            self.messages.append({"role": "user", "content": self._tool_results(parsed, run)})
            return "halted" if self._halted() else None
        if parsed.stop_reason == "max_tokens":
            return "max_tokens"
        return "completed"  # end_turn, stop_sequence, or a stop reason added later

    # ------------------------------------------------------------------ one model call
    def _call(self) -> StepResult[tuple[object, ParsedResponse]]:
        resume = self._last_stop == "pause_turn"
        params = build_request(self.config, tool_specs(), self.messages, resume=resume)

        def call(ctx: ToolContext) -> tuple[object, ParsedResponse]:
            raw = self.client.create(params)
            parsed = parse_response(raw)
            for charge in parsed.charges:
                ctx.report_usage(
                    charge.model,
                    charge.input_tokens,
                    charge.output_tokens,
                    charge.cache_read_tokens,
                )
            return raw, parsed

        return self.vault.llm(
            self.branch,
            model=self.config.model,
            est_input_tokens=estimate_input_tokens(params),
            max_tokens=self.config.max_tokens,
            call=call,
        )

    def _check(
        self, step: StepResult[tuple[object, ParsedResponse]], run: AgentRun
    ) -> AgentRun | tuple[object, ParsedResponse]:
        """The call's (raw, parsed) response, or the finished run if the loop must stop."""
        value = step.value if step.status == "ok" else None
        if step.status == "halted" or (value is not None and self._halted()):
            if value is not None:  # reconciled spend crossed a cap: the call checkpointed
                run.models.append(value[1].model)
            run.status, run.error = "halted", step.error
            return run
        if value is None:
            failed = step.status in ("denied", "aborted")
            run.status, run.error = ("denied" if failed else "api_error"), step.error
            return run
        return value

    def _halted(self) -> bool:
        return self.vault.branch(self.branch).status == "halted"

    def _tool_results(self, parsed: ParsedResponse, run: AgentRun) -> list[JsonValue]:
        """One ``tool_result`` per ``tool_use``, all in a single user message."""
        blocks: list[JsonValue] = []
        for call in parsed.tool_calls:
            if self._halted():
                outcome = _skipped(call.id, call.name)
            else:
                outcome = self.tools.execute(call.id, call.name, call.input)
                run.tool_calls.append(outcome)
            blocks.append(outcome.block())
        return blocks


def _skipped(tool_use_id: str, name: str) -> ToolOutcome:
    error = {"forkvault_error": "FV-BUD-001", "reason": "budget halted the branch"}
    result: StepResult[object] = StepResult("halted", error=error)
    content = json.dumps({"status": "halted", "error": error}, sort_keys=True)
    return ToolOutcome(tool_use_id, name, result, content)
