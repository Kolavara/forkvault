"""Filesystem surface: branch workspaces, step collection, post-hoc policy, commit apply."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import JsonValue

from forkvault.core.cas import ObjectStore
from forkvault.core.errors import CommitFailedError, PolicyDeniedError
from forkvault.core.hashing import TAG_DELTASET
from forkvault.core.layout import Layout
from forkvault.core.models import DeltaSet, FileDelta, StateDigest
from forkvault.core.surface import PreparedSurface, StepScope, SurfaceResult
from forkvault.fs import apply
from forkvault.fs.diff import diff_flat
from forkvault.fs.materialize import Materializer
from forkvault.fs.scanner import StatCache, scan_tree
from forkvault.fs.tree import FlatTree, build_tree, load_tree
from forkvault.policy.engine import PolicyEngine
from forkvault.policy.matchers import PathSelector
from forkvault.telemetry.events import INLINE_DELTA_LIMIT


@dataclass
class _StepState:
    parent: FlatTree
    cache: StatCache


class FsSurface:
    def __init__(
        self, layout: Layout, store: ObjectStore, engine: PolicyEngine, selector: PathSelector
    ) -> None:
        self._layout = layout
        self._store = store
        self._engine = engine
        self._selector = selector
        self._materializer = Materializer(
            store, engine.policy.filesystem.workspace_strategy, engine.is_readonly
        )
        self._live = apply.LiveTree(layout.root, selector, store)
        self._steps: dict[tuple[str, int], _StepState] = {}

    @property
    def name(self) -> Literal["fs"]:
        return "fs"

    def root_of(self, state: StateDigest) -> str:
        return state.fs_root

    def _cache(self, branch: str) -> StatCache:
        return StatCache(self._layout.branch_dir(branch) / "statcache.json")

    def load(self, root: str) -> FlatTree:
        return load_tree(self._store, root)

    # ------------------------------------------------------------------ baseline / workspaces
    def ingest_live(self) -> str:
        flat = scan_tree(self._layout.root, self._selector, store=self._store)
        return build_tree(flat, self._store)

    def materialize(self, branch: str, root: str) -> None:
        workspace = self._layout.workspace(branch)
        workspace.mkdir(parents=True, exist_ok=True)
        target = self.load(root)
        current = scan_tree(workspace, self._selector, prev=target)
        self._materializer.sync(workspace, current, target)
        cache = self._cache(branch)
        cache.replace({})
        cache.save()

    def discard(self, branch: str) -> None:
        workspace = self._layout.workspace(branch)
        if workspace.is_dir():
            current = scan_tree(workspace, self._selector)
            self._materializer.remove_tree(workspace, current)

    def workspace_tree(self, branch: str, prev: FlatTree | None = None) -> FlatTree:
        return scan_tree(self._layout.workspace(branch), self._selector, prev=prev)

    # ------------------------------------------------------------------ step lifecycle
    def begin_step(self, scope: StepScope) -> None:
        self._steps[scope.key] = _StepState(
            parent=self.load(scope.parent.fs_root), cache=self._cache(scope.branch)
        )

    def collect(self, scope: StepScope) -> SurfaceResult:
        state = self._steps[scope.key]
        current = scan_tree(
            scope.workspace, self._selector, prev=state.parent, store=self._store, cache=state.cache
        )
        deltas = diff_flat(self._store, state.parent, current)
        self._enforce(deltas)
        root = build_tree(current, self._store)
        deltaset = self._store.put_model(TAG_DELTASET, DeltaSet(surface="fs", fs=deltas))
        state.cache.save()
        inline: list[JsonValue] = [d.model_dump(mode="json") for d in deltas[:INLINE_DELTA_LIMIT]]
        return SurfaceResult(
            root=root,
            deltaset=deltaset,
            count=len(deltas),
            events=(
                ("fs.delta", {"deltas": inline, "truncated": len(deltas) > INLINE_DELTA_LIMIT}),
            ),
        )

    def _enforce(self, deltas: tuple[FileDelta, ...]) -> None:
        """Post-hoc policy (§6.1): denied writes or oversize files abort the whole step."""
        for delta in deltas:
            verdict = self._engine.write(delta.path)
            if verdict.denied:
                raise PolicyDeniedError(
                    f"{verdict.reason}: {delta.path}",
                    context={"rule_id": verdict.rule_id, "path": delta.path},
                )
            if delta.size_after is not None and self._engine.file_size(delta.size_after).denied:
                raise PolicyDeniedError(
                    f"file too large: {delta.path}",
                    context={"rule_id": "filesystem.max_file_bytes", "path": delta.path},
                )

    def release(self, scope: StepScope) -> None:
        self._steps.pop(scope.key, None)

    def abort(self, scope: StepScope) -> None:
        state = self._steps.pop(scope.key, None)
        parent = state.parent if state is not None else self.load(scope.parent.fs_root)
        current = scan_tree(scope.workspace, self._selector, prev=parent)
        self._materializer.sync(scope.workspace, current, parent)

    # ------------------------------------------------------------------ verification / diff
    def recompute(self, branch: str) -> str:
        return build_tree(self.workspace_tree(branch), None)

    def verify_objects(self, root: str) -> None:
        for entry in self.load(root).values():
            self._store.get_blob(entry.oid)

    def diff(self, a_root: str, b_root: str) -> DeltaSet:
        return DeltaSet(
            surface="fs", fs=diff_flat(self._store, self.load(a_root), self.load(b_root))
        )

    # ------------------------------------------------------------------ commit (I-09)
    def prepare_commit(self, commit_id: str, base_root: str, head_root: str) -> PreparedSurface:
        base, head = self.load(base_root), self.load(head_root)
        full = self._engine.policy.commit.drift_check == "full"
        apply.check_drift(self._live, base, apply.touched_paths(base, head), full=full)
        return apply.prepare(self._live, commit_id, base, head)

    def finalize_commit(self, prepared: PreparedSurface) -> None:
        apply.finalize(_as_fs(prepared))

    def abort_commit(self, prepared: PreparedSurface) -> None:
        apply.abort(_as_fs(prepared))

    def recover(self, commit_id: str, base_root: str, head_root: str, *, redo: bool) -> None:
        apply.recover(self._live, commit_id, self.load(base_root), self.load(head_root), redo=redo)


def _as_fs(prepared: PreparedSurface) -> apply.FsPrepared:
    if not isinstance(prepared, apply.FsPrepared):
        raise CommitFailedError("prepared handle does not belong to the fs surface")
    return prepared
