"""``Vault``: the public facade over the DAG, lifecycle, branches, and commit (ARCHITECTURE §1)."""

from __future__ import annotations

import functools
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from types import TracebackType
from typing import Concatenate, Self

from pydantic import JsonValue

from forkvault.core import branch_ops, compare, lifecycle, parallel
from forkvault.core import commit as commit_ops
from forkvault.core.context import ToolContext
from forkvault.core.errors import ConfigError
from forkvault.core.exchange import HttpReply, ProcOutcome
from forkvault.core.index import DagIndex
from forkvault.core.models import Branch, DeltaSet, HttpIntent, IntentStatus, Node, StateDigest
from forkvault.core.models.state import EMPTY_INTENT_LOG
from forkvault.core.models.views import Comparison, DagView
from forkvault.core.services import Services
from forkvault.policy.engine import PolicyEngine
from forkvault.policy.matchers import normalize_argv


class Vault:
    def __init__(self, svc: Services) -> None:
        self._svc = svc
        self._index: DagIndex | None = None

    def close(self) -> None:
        """Stop background resources (egress proxy, HTTP clients). Idempotent."""
        self._svc.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    # ------------------------------------------------------------------ properties
    @property
    def services(self) -> Services:
        return self._svc

    @property
    def run_id(self) -> str:
        return self._svc.run_id

    @property
    def engine(self) -> PolicyEngine:
        return self._svc.engine

    @property
    def root(self) -> Path:
        return self._svc.layout.root

    def workspace(self, branch: str = "main") -> Path:
        return self._svc.layout.workspace(branch)

    # ------------------------------------------------------------------ setup
    def initialize(self, *, main: str = "main") -> str:
        """Ingest the live world as the baseline root node and create ``main``."""
        svc = self._svc
        if svc.refs.has_branch(main):
            raise ConfigError("vault is already initialized", code="FV-CFG-004")
        roots = {s.name: s.ingest_live() for s in svc.surfaces}
        state = StateDigest.build(roots["fs"], roots["db"], EMPTY_INTENT_LOG)
        root_id = svc.put_node(Node(kind="root", parents=(), state=state, step=None))
        svc.refs.write_baseline(root_id)
        svc.refs.create_branch(
            Branch(name=main, head=root_id, fork_point=root_id, baseline=root_id)
        )
        for surface in svc.surfaces:
            surface.materialize(main, surface.root_of(state))
        self.announce()
        return root_id

    def announce(self, agent_kind: str = "scripted") -> None:
        budget = self._svc.engine.policy.budget
        caps: dict[str, JsonValue] = {"max_steps": budget.max_steps, "max_usd": budget.max_usd}
        self._svc.bus.emit(
            "run.started",
            {
                "policy_digest": self._svc.engine.digest,
                "baseline_node": self._svc.refs.read_baseline(),
                "budget": caps,
                "agent": {"kind": agent_kind},
            },
        )

    # ------------------------------------------------------------------ steps
    def step[T](
        self,
        branch: str,
        request: lifecycle.ActionRequest,
        fn: Callable[[ToolContext], T],
    ) -> lifecycle.StepResult[T]:
        return lifecycle.run_step(self._svc, branch, request, fn)

    def tool[**P, T](
        self, branch: str = "main"
    ) -> Callable[[Callable[Concatenate[ToolContext, P], T]], Callable[P, lifecycle.StepResult[T]]]:
        """Decorator: each call of the wrapped function runs as one intercepted step."""

        def decorate(
            fn: Callable[Concatenate[ToolContext, P], T],
        ) -> Callable[P, lifecycle.StepResult[T]]:
            @functools.wraps(fn)
            def wrapper(*args: P.args, **kwargs: P.kwargs) -> lifecycle.StepResult[T]:
                request = lifecycle.ActionRequest(
                    kind="tool.call", target=fn.__name__, args={"args": list(args), **kwargs}
                )
                return self.step(branch, request, lambda ctx: fn(ctx, *args, **kwargs))

            return wrapper

        return decorate

    def run(
        self,
        branch: str,
        argv: Sequence[str],
        *,
        stdin: bytes | None = None,
        timeout_seconds: float | None = None,
        base_urls: Mapping[str, str] | None = None,
    ) -> lifecycle.StepResult[ProcOutcome]:
        """One ``proc.exec`` step: gated subprocess in the branch workspace (§13).

        A non-zero exit or a timeout checkpoints with ``outcome=tool_error`` (the agent sees it).
        """
        args = list(argv)
        request = lifecycle.ActionRequest(
            "proc.exec", normalize_argv(args), {"argv": args}, adapter="proc"
        )

        def call(ctx: ToolContext) -> ProcOutcome:
            outcome = ctx.run(
                args, stdin=stdin, timeout_seconds=timeout_seconds, base_urls=base_urls
            )
            if not outcome.ok:
                kind = "timeout" if outcome.timed_out else "exit_status"
                ctx.mark_tool_error(kind, f"{outcome.argv_normalized} -> {outcome.exit_code}")
            return outcome

        return self.step(branch, request, call)

    def http(
        self,
        branch: str,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        body: bytes = b"",
    ) -> lifecycle.StepResult[HttpReply]:
        """One ``http.request`` step through the egress gate (mutations are staged)."""
        args: dict[str, object] = {
            "method": method.upper(),
            "url": url,
            "headers": dict(headers or {}),
            "body": body,
        }
        request = lifecycle.ActionRequest("http.request", url, args, adapter="http")
        return self.step(
            branch, request, lambda ctx: ctx.request(method, url, headers=headers, body=body)
        )

    def llm[T](
        self,
        branch: str,
        *,
        model: str,
        est_input_tokens: int,
        max_tokens: int,
        call: Callable[[ToolContext], T],
    ) -> lifecycle.StepResult[T]:
        """One ``llm.call`` step: worst-case budget pre-check, then ``call`` reports usage."""
        args: dict[str, object] = {
            "model": model,
            "est_input_tokens": est_input_tokens,
            "max_tokens": max_tokens,
        }
        request = lifecycle.ActionRequest("llm.call", model, args, adapter="agent")
        return self.step(branch, request, call)

    # ------------------------------------------------------------------ intents
    def intents(self, branch: str = "main") -> list[tuple[str, HttpIntent, IntentStatus]]:
        """The branch head's intent log with flush statuses."""
        queue = self._svc.intents
        head = self._svc.node(self._svc.refs.read_branch(branch).head)
        return [(i, queue.intent(i), queue.status(i)) for i in queue.log(head.state.http_root)]

    def intent_diff(self, a: str, b: str) -> list[tuple[str, HttpIntent]]:
        return branch_ops.intent_diff(self._svc, a, b)

    # ------------------------------------------------------------------ branches
    def branches(self) -> list[Branch]:
        return self._svc.refs.list_branches()

    def branch(self, name: str) -> Branch:
        return self._svc.refs.read_branch(name)

    def node(self, node_id: str) -> Node:
        return self._svc.node(node_id)

    def fork(self, new_name: str, source: str = "main") -> Branch:
        return branch_ops.fork(self._svc, new_name, source)

    def rollback(self, branch: str, target: str) -> Branch:
        return branch_ops.rollback(self._svc, branch, target)

    def log(self, branch: str = "main") -> list[tuple[str, Node]]:
        return branch_ops.log(self._svc, branch)

    def diff(self, a: str, b: str) -> Mapping[str, DeltaSet]:
        return branch_ops.diff(self._svc, a, b)

    def fork_many(self, names: Sequence[str], source: str = "main") -> list[Branch]:
        """Fork every name from the same checkpoint (parallel time travel, §20)."""
        return parallel.fork_many(self._svc, source, names)

    def run_parallel[T](
        self, jobs: Mapping[str, Callable[[str], T]], *, max_workers: int | None = None
    ) -> dict[str, T]:
        """Run ``jobs[branch](branch)`` concurrently, one thread per branch."""
        return parallel.run_parallel(jobs, max_workers=max_workers)

    def compare(self, a: str, b: str) -> Comparison:
        """Unified cross-branch diff over files, DB rows, and staged HTTP intents."""
        return compare.compare(self._svc, a, b)

    @property
    def index(self) -> DagIndex:
        """The derived, rebuildable DAG index (I-11)."""
        if self._index is None:
            self._index = DagIndex(self._svc)
        return self._index

    def dag(self) -> DagView:
        return self.index.dag()

    def resolve(self, ref: str) -> str:
        return branch_ops.resolve_node(self._svc, ref)

    def verify(self, branch: str = "main") -> branch_ops.VerifyReport:
        return branch_ops.verify(self._svc, branch)

    # ------------------------------------------------------------------ commit
    def commit(self, branch: str, *, approved: bool = False) -> commit_ops.CommitResult:
        return commit_ops.commit(self._svc, branch, approved=approved)

    def recover(self, branch: str | None = None) -> list[commit_ops.RecoveryAction]:
        return commit_ops.recover(self._svc, branch=branch)
