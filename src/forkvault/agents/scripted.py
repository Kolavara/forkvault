"""Deterministic offline scripted agent (ARCHITECTURE §13 *Agents*): tests and demos, $0.

A script is a list of actions. Each action becomes exactly one lifecycle step on the agent's
current branch (``Fork`` and ``Rollback`` are branch operations, not steps). The agent stops at
the first ``halted`` result (the budget stops the agent, not the operator).

    agent = ScriptedAgent(vault)
    turns = agent.run([
        WriteFile("src/app.py", "print('v2')\\n"),
        Sql("app", "UPDATE todos SET done = 1"),
        Exec([sys.executable, "scripts/migrate.py"]),
        Http("POST", "https://api.example.com/v1/items", body=b'{"x": 1}'),
        LlmCall("claude-opus-5-5", est_input_tokens=900, max_tokens=500, input_tokens=880,
                output_tokens=120),
    ])
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from forkvault.core.context import ToolContext
from forkvault.core.lifecycle import ActionRequest, StepResult
from forkvault.core.models import Branch
from forkvault.core.vault import Vault


@dataclass(frozen=True)
class WriteFile:
    path: str
    text: str


@dataclass(frozen=True)
class DeleteFile:
    path: str


@dataclass(frozen=True)
class Sql:
    alias: str
    sql: str
    params: tuple[object, ...] = ()


@dataclass(frozen=True)
class Exec:
    argv: Sequence[str]
    base_urls: Mapping[str, str] = field(default_factory=dict)
    stdin: bytes | None = None
    timeout_seconds: float | None = None


@dataclass(frozen=True)
class Http:
    method: str
    url: str
    headers: Mapping[str, str] = field(default_factory=dict)
    body: bytes = b""


@dataclass(frozen=True)
class LlmCall:
    """A simulated model call: budget pre-check on the estimate, then reported usage."""

    model: str
    est_input_tokens: int
    max_tokens: int
    input_tokens: int
    output_tokens: int
    reply: str = ""
    reply_model: str | None = None  # the model the "response" names (server-side fallback)


@dataclass(frozen=True)
class Fork:
    name: str
    source: str | None = None  # default: the agent's current branch


@dataclass(frozen=True)
class Rollback:
    to_seq: int  # ancestor checkpoint by step number (0 = the branch's root)


Action = WriteFile | DeleteFile | Sql | Exec | Http | LlmCall | Fork | Rollback


@dataclass(frozen=True)
class Turn:
    action: Action
    branch: str
    result: StepResult[Any] | None = None  # None for Fork / Rollback
    moved_to: Branch | None = None

    @property
    def status(self) -> str:
        return self.result.status if self.result is not None else "ok"


class ScriptedAgent:
    def __init__(self, vault: Vault, branch: str = "main") -> None:
        self.vault = vault
        self.branch = branch

    def run(self, script: Sequence[Action], *, stop_on_halt: bool = True) -> list[Turn]:
        turns: list[Turn] = []
        for action in script:
            turn = self.act(action)
            turns.append(turn)
            if stop_on_halt and turn.status == "halted":
                break
        return turns

    def act(self, action: Action) -> Turn:  # noqa: PLR0911 - one branch per action kind
        vault, branch = self.vault, self.branch
        if isinstance(action, Fork):
            moved = vault.fork(action.name, action.source or branch)
            self.branch = action.name
            return Turn(action, action.name, moved_to=moved)
        if isinstance(action, Rollback):
            return Turn(action, branch, moved_to=vault.rollback(branch, self._node_at(action)))
        if isinstance(action, WriteFile):
            request = ActionRequest("fs.write", action.path, {"text": action.text}, "agent")
            return self._turn(action, vault.step(branch, request, _writer(action)))
        if isinstance(action, DeleteFile):
            request = ActionRequest("fs.delete", action.path, {}, "agent")
            return self._turn(action, vault.step(branch, request, lambda c: c.delete(action.path)))
        if isinstance(action, Sql):
            args: dict[str, object] = {"sql": action.sql, "params": list(action.params)}
            request = ActionRequest("db.execute", action.alias, args, "agent")
            return self._turn(action, vault.step(branch, request, _sql(action)))
        if isinstance(action, Exec):
            result = vault.run(
                branch,
                action.argv,
                stdin=action.stdin,
                timeout_seconds=action.timeout_seconds,
                base_urls=action.base_urls,
            )
            return self._turn(action, result)
        if isinstance(action, Http):
            reply = vault.http(
                branch, action.method, action.url, headers=action.headers, body=action.body
            )
            return self._turn(action, reply)
        return self._turn(action, self._llm(action))

    def _turn(self, action: Action, result: StepResult[Any]) -> Turn:
        return Turn(action, self.branch, result=result)

    def _llm(self, action: LlmCall) -> StepResult[str]:
        def call(ctx: ToolContext) -> str:
            model = action.reply_model or action.model
            ctx.report_usage(model, action.input_tokens, action.output_tokens)
            return action.reply

        return self.vault.llm(
            self.branch,
            model=action.model,
            est_input_tokens=action.est_input_tokens,
            max_tokens=action.max_tokens,
            call=call,
        )

    def _node_at(self, action: Rollback) -> str:
        for node_id, node in self.vault.log(self.branch):
            if node.seq == action.to_seq:
                return node_id
        return f"seq:{action.to_seq}"  # unresolvable ⇒ InvalidTargetError from rollback


def _writer(action: WriteFile) -> Callable[[ToolContext], None]:
    def write(ctx: ToolContext) -> None:
        ctx.write_text(action.path, action.text)

    return write


def _sql(action: Sql) -> Callable[[ToolContext], int]:
    def execute(ctx: ToolContext) -> int:
        return ctx.db(action.alias).execute(action.sql, action.params).rowcount

    return execute
