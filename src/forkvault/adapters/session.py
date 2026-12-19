"""Python SDK (ARCHITECTURE §13, §20): run any Python agent loop inside ForkVault.

    from forkvault.adapters import ForkVaultSession, ToolContext, vault_tool

    @vault_tool
    def edit(ctx: ToolContext, path: str, text: str) -> int:
        ctx.write_text(path, text)
        return len(text)

    with ForkVaultSession.open("my-project") as session:
        result = edit("src/app.py", "print('v2')\\n")   # one checkpointed step on ``main``
        trial = session.fork("trial")                    # a parallel branch, same vault
        with trial.activate():
            edit("src/app.py", "print('v3')\\n")         # lands on ``trial`` only
        print(session.compare("trial").files)
        session.commit(approved=True)                    # the only live-world mutation

``@vault_tool`` functions run on the *active* session (a ``ContextVar``, so threads and asyncio
tasks each see their own). ``agent_result`` turns any step result into the JSON an LLM agent or a
LangGraph tool node should see: a structured value or a structured error, never a traceback.
"""

from __future__ import annotations

import base64
import contextlib
import functools
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextvars import ContextVar, Token
from pathlib import Path
from types import TracebackType
from typing import Concatenate, Self

from pydantic import BaseModel, JsonValue

from forkvault.core import commit as commit_ops
from forkvault.core.approval import ApprovalBroker
from forkvault.core.context import ToolContext
from forkvault.core.errors import ConfigError
from forkvault.core.exchange import HttpReply, ProcOutcome
from forkvault.core.lifecycle import ActionRequest, StepResult
from forkvault.core.models import ActionKind, Branch
from forkvault.core.models.views import Comparison
from forkvault.core.vault import Vault
from forkvault.policy.loader import LoadedPolicy
from forkvault.runtime import RuntimeOptions, init_vault, open_vault

_ACTIVE: ContextVar[ForkVaultSession | None] = ContextVar("forkvault_session", default=None)


def current_session() -> ForkVaultSession:
    session = _ACTIVE.get()
    if session is None:
        raise ConfigError("no active ForkVault session (use `with session:` or .activate())")
    return session


class ForkVaultSession:
    """One branch of one vault. Sessions made by :meth:`fork` share the vault."""

    def __init__(self, vault: Vault, branch: str = "main", *, owns_vault: bool = True) -> None:
        vault.branch(branch)  # raises BranchNotFoundError early
        self.vault = vault
        self.branch = branch
        self._owns = owns_vault
        self._tokens: list[Token[ForkVaultSession | None]] = []

    @classmethod
    def open(
        cls,
        project: Path | str,
        *,
        branch: str = "main",
        policy: LoadedPolicy | None = None,
        approvals: ApprovalBroker | None = None,
        approval_queue: bool = False,
        environ: Mapping[str, str] | None = None,
    ) -> ForkVaultSession:
        """Open the vault at ``project`` (initializing it on first use).

        ``approval_queue=True`` parks ``require_approval`` steps until the Cockpit / REST API
        answers them (``POST /api/approvals/{id}``), bounded by ``approvals.timeout_seconds``.
        """
        options = RuntimeOptions(
            approvals=approvals, environ=environ, approval_queue=approval_queue
        )
        root = Path(project)
        if not root.is_dir():
            raise ConfigError("project directory does not exist", context={"project": root.name})
        try:
            vault = open_vault(root, policy=policy, options=options)
        except ConfigError as exc:
            if exc.code != "FV-CFG-005":
                raise
            vault = init_vault(root, policy=policy, options=options)
        return cls(vault, branch)

    # ------------------------------------------------------------------ lifecycle
    def close(self) -> None:
        if self._owns:
            self.vault.close()

    @contextlib.contextmanager
    def activate(self) -> Iterator[Self]:
        """Route ``@vault_tool`` calls in this context (thread / task) to this session."""
        token = _ACTIVE.set(self)
        try:
            yield self
        finally:
            _ACTIVE.reset(token)

    def __enter__(self) -> Self:
        self._tokens.append(_ACTIVE.set(self))
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._tokens:
            _ACTIVE.reset(self._tokens.pop())
        self.close()

    # ------------------------------------------------------------------ steps
    @property
    def head(self) -> str:
        return self.vault.branch(self.branch).head

    def step[T](
        self,
        fn: Callable[[ToolContext], T],
        *,
        kind: ActionKind = "tool.call",
        target: str | None = None,
        args: Mapping[str, object] | None = None,
    ) -> StepResult[T]:
        """Run ``fn(ctx)`` as one transactional step on this session's branch."""
        name = target or getattr(fn, "__name__", "step")
        request = ActionRequest(kind, name, dict(args or {}), adapter="tool")
        return self.vault.step(self.branch, request, fn)

    def call[**P, T](
        self, fn: Callable[Concatenate[ToolContext, P], T], *args: P.args, **kwargs: P.kwargs
    ) -> StepResult[T]:
        """Call ``fn(ctx, *args, **kwargs)`` as one step (args must be JSON-like)."""
        request_args: dict[str, object] = {"args": list(args), **kwargs}
        return self.step(
            lambda ctx: fn(ctx, *args, **kwargs), target=fn.__name__, args=request_args
        )

    def run(
        self, argv: Sequence[str], *, timeout_seconds: float | None = None
    ) -> StepResult[ProcOutcome]:
        return self.vault.run(self.branch, argv, timeout_seconds=timeout_seconds)

    def http(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        body: bytes = b"",
    ) -> StepResult[HttpReply]:
        return self.vault.http(self.branch, method, url, headers=headers, body=body)

    # ------------------------------------------------------------------ time travel
    def checkout(self, branch: str) -> ForkVaultSession:
        """A session on another branch of the same vault."""
        return ForkVaultSession(self.vault, branch, owns_vault=False)

    def fork(self, name: str, *, at: str | None = None) -> ForkVaultSession:
        """Fork ``name`` from this branch's head (or ``at``: any node / branch ref)."""
        self.vault.fork(name, at or self.branch)
        return self.checkout(name)

    def fork_many(self, names: Sequence[str], *, at: str | None = None) -> list[ForkVaultSession]:
        self.vault.fork_many(names, at or self.branch)
        return [self.checkout(n) for n in names]

    def parallel[T](
        self, jobs: Mapping[str, Callable[[ForkVaultSession], T]], *, max_workers: int | None = None
    ) -> dict[str, T]:
        """Run ``jobs[branch](session)`` concurrently, each with an activated branch session."""

        def runner(job: Callable[[ForkVaultSession], T]) -> Callable[[str], T]:
            def go(branch: str) -> T:
                with self.checkout(branch).activate() as session:
                    return job(session)

            return go

        wrapped = {name: runner(job) for name, job in jobs.items()}
        return self.vault.run_parallel(wrapped, max_workers=max_workers)

    def rollback(self, target: str) -> Branch:
        return self.vault.rollback(self.branch, target)

    def compare(self, other: str) -> Comparison:
        """Unified diff from this branch's head to ``other`` (branch or node)."""
        return self.vault.compare(self.branch, other)

    def commit(self, *, approved: bool = False) -> commit_ops.CommitResult:
        return self.vault.commit(self.branch, approved=approved)


class VaultTool[**P, T]:
    """A tool function whose every call is one ForkVault step on the active session."""

    def __init__(self, fn: Callable[Concatenate[ToolContext, P], T], name: str) -> None:
        self.fn = fn
        self.name = name
        functools.update_wrapper(self, fn)

    def on(self, session: ForkVaultSession, *args: P.args, **kwargs: P.kwargs) -> StepResult[T]:
        request_args: dict[str, object] = {"args": list(args), **kwargs}
        fn = self.fn
        return session.step(
            lambda ctx: fn(ctx, *args, **kwargs), target=self.name, args=request_args
        )

    def __call__(self, *args: P.args, **kwargs: P.kwargs) -> StepResult[T]:
        return self.on(current_session(), *args, **kwargs)


def vault_tool[**P, T](fn: Callable[Concatenate[ToolContext, P], T]) -> VaultTool[P, T]:
    """Decorator: ``fn(ctx, ...)`` becomes a transactional tool bound to the active session."""
    return VaultTool(fn, fn.__name__)


def agent_result(result: StepResult[object]) -> dict[str, JsonValue]:
    """The agent-facing JSON for a step: ``ok`` + ``value`` or a structured ``error``."""
    out: dict[str, JsonValue] = {"status": result.status, "node_id": result.node_id}
    if result.value is not None:
        value = result.value
        if isinstance(value, ProcOutcome):
            value = {
                "exit_code": value.exit_code,
                "stdout": value.text,
                "timed_out": value.timed_out,
            }
        elif isinstance(value, HttpReply):
            value = {"status": value.status, "body": value.text}
        out["value"] = _jsonable(value)
    if result.error is not None:
        out["error"] = dict(result.error)
    return out


def _jsonable(value: object) -> JsonValue:
    """Plain JSON for the agent; values JSON cannot express are rendered with ``repr``."""
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, list | tuple):
        return [_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, bytes):
        return {"$b": base64.b64encode(value).decode("ascii")}
    if isinstance(value, BaseModel):
        dumped: JsonValue = value.model_dump(mode="json")
        return dumped
    return repr(value)
