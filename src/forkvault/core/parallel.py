"""Parallel time travel (ARCHITECTURE §20): fork N branches from one checkpoint and run them
concurrently.

Branches are isolated by construction: each has its own workspace, branch-private DB copy,
content-addressed intent log, ref file, and lock (I-08: one writer per branch, any number of
branches in parallel). Node ids depend only on content, so the digests a branch reaches do not
depend on how its steps interleave with other branches.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor

from forkvault.core.branch_ops import baseline_for, fork_at, resolve_node
from forkvault.core.errors import BranchExistsError, ForkVaultError, ParallelBranchError
from forkvault.core.models import Branch
from forkvault.core.services import Services


def fork_many(svc: Services, source_ref: str, names: Sequence[str]) -> list[Branch]:
    """Fork every name from the *same* checkpoint (resolved once, before any fork is made)."""
    if len(set(names)) != len(names):
        raise BranchExistsError("duplicate branch names", context={"branches": list(names)})
    existing = [n for n in names if svc.refs.has_branch(n)]
    if existing:
        raise BranchExistsError("branch already exists", context={"branches": existing})
    node_id = resolve_node(svc, source_ref)
    baseline = baseline_for(svc, source_ref, node_id)
    return [fork_at(svc, name, node_id, baseline) for name in names]


def run_parallel[T](
    jobs: Mapping[str, Callable[[str], T]], *, max_workers: int | None = None
) -> dict[str, T]:
    """Run ``jobs[branch](branch)`` concurrently, one thread per branch, and wait for all.

    Every job runs to completion even if another fails. ForkVault errors are collected into one
    :class:`ParallelBranchError` (``results`` keeps the successful branches); any other exception
    is a bug and is re-raised unchanged.
    """
    if not jobs:
        return {}
    workers = max_workers or len(jobs)
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="fv-branch") as pool:
        futures: dict[str, Future[T]] = {name: pool.submit(fn, name) for name, fn in jobs.items()}
    results: dict[str, T] = {}
    failed: dict[str, ForkVaultError] = {}
    for name, future in futures.items():
        exc = future.exception()
        if exc is None:
            results[name] = future.result()
        elif isinstance(exc, ForkVaultError):
            failed[name] = exc
        else:
            raise exc
    if failed:
        kept: dict[str, object] = dict(results)
        error = ParallelBranchError("parallel branches failed", failed=failed, results=kept)
        raise error from next(iter(failed.values()))
    return results
