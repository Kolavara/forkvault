"""``ToolContext``: the sandboxed API handed to in-process tools (ARCHITECTURE §13).

Paths are RelPaths into the branch workspace; reads and writes are policy-checked up front
(writes are re-checked post hoc by the FS surface). ``db(alias)`` returns the step's authorized
branch connection. Tools must not ``os.chdir`` (process-global; breaks parallel branches).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from forkvault.core.errors import ConfigError, DbError, PolicyDeniedError
from forkvault.core.exchange import (
    HttpProvider,
    HttpReply,
    HttpRequestSpec,
    ProcOptions,
    ProcOutcome,
    ProcProvider,
)
from forkvault.core.fsutil import join_inside
from forkvault.core.relpath import normalize_rel_path
from forkvault.core.surface import LlmUsage, StepScope
from forkvault.policy.engine import PolicyEngine, Verdict


class DbConnectionProvider(Protocol):
    def connection(self, scope: StepScope, alias: str) -> sqlite3.Connection: ...


def _raise_if_denied(verdict: Verdict, path: str) -> None:
    if verdict.denied:
        raise PolicyDeniedError(
            f"{verdict.reason}: {path}", context={"rule_id": verdict.rule_id, "path": path}
        )


@dataclass(frozen=True)
class Providers:
    proc: ProcProvider | None = None
    http: HttpProvider | None = None


class ToolContext:
    def __init__(
        self,
        scope: StepScope,
        engine: PolicyEngine,
        db: DbConnectionProvider | None,
        providers: Providers | None = None,
    ) -> None:
        self._scope = scope
        self._engine = engine
        self._db = db
        self._providers = providers or Providers()

    @property
    def workspace(self) -> Path:
        return self._scope.workspace

    @property
    def branch(self) -> str:
        return self._scope.branch

    @property
    def seq(self) -> int:
        return self._scope.seq

    def path(self, rel: str) -> Path:
        """Absolute workspace path for ``rel`` (escape-checked; not policy-checked)."""
        return join_inside(self._scope.workspace, rel)

    def exists(self, rel: str) -> bool:
        return self.path(rel).exists()

    def read_bytes(self, rel: str) -> bytes:
        norm = normalize_rel_path(rel)
        _raise_if_denied(self._engine.read(norm), norm)
        return self.path(norm).read_bytes()

    def read_text(self, rel: str) -> str:
        return self.read_bytes(rel).decode("utf-8")

    def write_bytes(self, rel: str, data: bytes) -> None:
        norm = normalize_rel_path(rel)
        _raise_if_denied(self._engine.write(norm), norm)
        _raise_if_denied(self._engine.file_size(len(data)), norm)
        target = self.path(norm)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def write_text(self, rel: str, text: str) -> None:
        self.write_bytes(rel, text.encode("utf-8"))

    def delete(self, rel: str) -> None:
        norm = normalize_rel_path(rel)
        _raise_if_denied(self._engine.write(norm), norm)
        self.path(norm).unlink()

    def db(self, alias: str) -> sqlite3.Connection:
        if self._db is None:
            raise DbError("no database surface is configured", code="FV-DB-005")
        return self._db.connection(self._scope, alias)

    # ------------------------------------------------------------------ gated processes / HTTP
    def run(
        self,
        argv: Sequence[str],
        *,
        stdin: bytes | None = None,
        timeout_seconds: float | None = None,
        base_urls: Mapping[str, str] | None = None,
    ) -> ProcOutcome:
        """Run a policy-gated subprocess in the branch workspace (scrubbed env, staging proxy)."""
        if self._providers.proc is None:
            raise ConfigError("no process runner is configured")
        options = ProcOptions(stdin, timeout_seconds, dict(base_urls or {}))
        return self._providers.proc.run(self._scope, list(argv), options)

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        body: bytes = b"",
    ) -> HttpReply:
        """Send an HTTP request through the egress gate (mutations are staged, never sent)."""
        if self._providers.http is None:
            raise ConfigError("no egress gate is configured")
        spec = HttpRequestSpec(method.upper(), url, tuple((headers or {}).items()), body)
        return self._providers.http.request(self._scope, spec)

    def report_usage(
        self, model: str, input_tokens: int, output_tokens: int, cache_read_tokens: int = 0
    ) -> None:
        """Record a model call's actual usage; the budget reconciles it at CHECKPOINT (§11)."""
        with self._scope.lock:
            self._scope.usage.append(
                LlmUsage(model, input_tokens, output_tokens, cache_read_tokens)
            )

    def mark_tool_error(self, error_type: str, message: str) -> None:
        """Checkpoint this step with ``outcome=tool_error`` (e.g. a failing command)."""
        with self._scope.lock:
            self._scope.tool_error = {"tool_error": error_type, "message": message}
