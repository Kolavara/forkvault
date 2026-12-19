"""The live agent's tool box: Claude ``tool_use`` blocks → ForkVault steps (ARCHITECTURE §13, §22).

Every call becomes exactly one lifecycle step, so it passes INTERCEPT (policy, secret scan of the
arguments, approvals, budget) and a successful one checkpoints. Inputs are parsed into strict
pydantic models (``extra="forbid"``); an unknown tool or invalid input still runs as a
``tool.call`` step that ends in ``tool_error``, so it is scanned, recorded, and reported to the
model as a structured error, never a traceback.

Tool results go back to the model through the Secret Shield's ``redact`` (fingerprints only), so a
secret that a tool happened to read cannot leave through the model channel either (I-10).
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError, field_validator

from forkvault.adapters.session import agent_result
from forkvault.core.context import ToolContext
from forkvault.core.lifecycle import ActionRequest, StepResult
from forkvault.core.vault import Vault

MAX_LIST: Final = 500
MAX_ROWS: Final = 200
MAX_TEXT: Final = 20_000


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class ListFiles(_Input):
    prefix: str


class ReadFile(_Input):
    path: str


class WriteFile(_Input):
    path: str
    content: str


class QueryDb(_Input):
    db: str
    sql: str


class HttpRequest(_Input):
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
    url: str
    body: str


class RunCommand(_Input):
    argv: list[str]

    @field_validator("argv")
    @classmethod
    def _non_empty(cls, argv: list[str]) -> list[str]:
        if not argv or not argv[0]:
            raise ValueError("argv must name a program")
        return argv


def _schema(props: dict[str, JsonValue]) -> dict[str, JsonValue]:
    return {
        "type": "object",
        "properties": props,
        "required": list(props),
        "additionalProperties": False,
    }


_STR: Final[JsonValue] = {"type": "string"}

TOOL_SPECS: Final[tuple[dict[str, JsonValue], ...]] = (
    {
        "name": "list_files",
        "description": 'List workspace files whose path starts with `prefix` ("" for all). '
        "Call this first to discover the project layout.",
        "input_schema": _schema({"prefix": _STR}),
    },
    {
        "name": "read_file",
        "description": "Read a UTF-8 text file from the workspace by relative POSIX path.",
        "input_schema": _schema({"path": _STR}),
    },
    {
        "name": "write_file",
        "description": "Create or overwrite a workspace text file. Staged on the branch, not "
        "applied to the live project until a human commits.",
        "input_schema": _schema({"path": _STR, "content": _STR}),
    },
    {
        "name": "query_db",
        "description": "Run one SQL statement on a declared SQLite database (`db` is its alias). "
        "SELECT returns rows; writes run on the branch copy and report rows changed.",
        "input_schema": _schema({"db": _STR, "sql": _STR}),
    },
    {
        "name": "http_request",
        "description": "Send an HTTP request through the egress gate. GET reads pass through to "
        "allowed hosts; POST/PUT/PATCH/DELETE are staged as intents and answered with a "
        'synthetic response. Use body "" when there is none.',
        "input_schema": _schema(
            {
                "method": {"type": "string", "enum": ["GET", "POST", "PUT", "PATCH", "DELETE"]},
                "url": _STR,
                "body": _STR,
            }
        ),
    },
    {
        "name": "run_command",
        "description": "Run a program (argv list, no shell) in the workspace. Commands are "
        "allow-listed by policy; a denied command never starts.",
        "input_schema": _schema({"argv": {"type": "array", "items": _STR}}),
    },
)


def tool_specs(*, strict: bool = True) -> list[dict[str, JsonValue]]:
    return [{**spec, "strict": strict} for spec in TOOL_SPECS]


@dataclass(frozen=True)
class ToolOutcome:
    tool_use_id: str
    name: str
    result: StepResult[object]
    content: str  # redacted JSON the model sees

    @property
    def is_error(self) -> bool:
        return self.result.status != "ok"

    def block(self) -> dict[str, JsonValue]:
        return {
            "type": "tool_result",
            "tool_use_id": self.tool_use_id,
            "content": self.content,
            "is_error": self.is_error,
        }


def _clip(text: str) -> str:
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + "\n[... truncated by ForkVault]"


class ToolBox:
    """Executes validated tool calls as steps on one branch of a vault."""

    def __init__(self, vault: Vault, branch: str) -> None:
        self.vault = vault
        self.branch = branch

    def execute(self, tool_use_id: str, name: str, raw_input: JsonValue) -> ToolOutcome:
        args = raw_input if isinstance(raw_input, dict) else {"input": raw_input}
        handler = self._handlers().get(name)
        if handler is None:
            result = self._invalid(name, args, f"unknown tool {name!r}")
        else:
            try:
                result = handler(args)
            except ValidationError as exc:
                result = self._invalid(name, args, f"invalid input: {exc.error_count()} error(s)")
        content = json.dumps(agent_result(result), sort_keys=True, ensure_ascii=False)
        return ToolOutcome(tool_use_id, name, result, _clip(self.redact(content)))

    def redact(self, text: str) -> str:
        scanner = self.vault.services.scanner
        return scanner.redact(text) if scanner is not None else text

    # ------------------------------------------------------------------ dispatch
    def _handlers(self) -> dict[str, Callable[[Mapping[str, JsonValue]], StepResult[object]]]:
        return {
            "list_files": self._list_files,
            "read_file": self._read_file,
            "write_file": self._write_file,
            "query_db": self._query_db,
            "http_request": self._http,
            "run_command": self._run,
        }

    def _step(
        self, request: ActionRequest, fn: Callable[[ToolContext], object]
    ) -> StepResult[object]:
        return self.vault.step(self.branch, request, fn)

    def _invalid(self, name: str, args: Mapping[str, JsonValue], reason: str) -> StepResult[object]:
        def fail(ctx: ToolContext) -> object:
            ctx.mark_tool_error("invalid_tool_call", reason)
            return None

        return self._step(ActionRequest("tool.call", name or "?", dict(args), "agent"), fail)

    def _list_files(self, args: Mapping[str, JsonValue]) -> StepResult[object]:
        call = ListFiles.model_validate(args)

        def run(ctx: ToolContext) -> object:
            root = ctx.workspace
            names = sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())
            return [n for n in names if n.startswith(call.prefix)][:MAX_LIST]

        return self._step(ActionRequest("tool.call", "list_files", dict(args), "agent"), run)

    def _read_file(self, args: Mapping[str, JsonValue]) -> StepResult[object]:
        call = ReadFile.model_validate(args)
        request = ActionRequest("tool.call", "read_file", {"path": call.path}, "agent")
        return self._step(request, lambda ctx: _clip(ctx.read_text(call.path)))

    def _write_file(self, args: Mapping[str, JsonValue]) -> StepResult[object]:
        call = WriteFile.model_validate(args)

        def run(ctx: ToolContext) -> object:
            ctx.write_text(call.path, call.content)
            return {"written": call.path, "bytes": len(call.content.encode("utf-8"))}

        return self._step(
            ActionRequest("fs.write", call.path, {"text": call.content}, "agent"), run
        )

    def _query_db(self, args: Mapping[str, JsonValue]) -> StepResult[object]:
        call = QueryDb.model_validate(args)

        def run(ctx: ToolContext) -> object:
            cursor = ctx.db(call.db).execute(call.sql)
            if cursor.description is None:
                return {"rows_changed": cursor.rowcount}
            columns = [d[0] for d in cursor.description]
            rows = [list(r) for r in cursor.fetchmany(MAX_ROWS)]
            return {"columns": columns, "rows": rows, "truncated": len(rows) == MAX_ROWS}

        request = ActionRequest("db.execute", call.db, {"sql": call.sql, "params": []}, "agent")
        return self._step(request, run)

    def _http(self, args: Mapping[str, JsonValue]) -> StepResult[object]:
        call = HttpRequest.model_validate(args)
        headers = {"content-type": "application/json"} if call.body else {}
        result = self.vault.http(
            self.branch, call.method, call.url, headers=headers, body=call.body.encode("utf-8")
        )
        return StepResult(result.status, result.node_id, result.value, result.error)

    def _run(self, args: Mapping[str, JsonValue]) -> StepResult[object]:
        call = RunCommand.model_validate(args)
        result = self.vault.run(self.branch, call.argv)
        return StepResult(result.status, result.node_id, result.value, result.error)
