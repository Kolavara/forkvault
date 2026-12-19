"""FORK, ROLLBACK, verification (I-04), log, and diff (ARCHITECTURE §7)."""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import JsonValue, ValidationError

from forkvault.core.dag import ancestry, is_ancestor, root_of
from forkvault.core.errors import (
    BranchNotFoundError,
    BranchStateError,
    InvalidTargetError,
    ObjectMissingError,
)
from forkvault.core.hashing import HASH_PREFIX, TAG_NODE, digest
from forkvault.core.models import Branch, DeltaSet, HttpIntent, Node, StateDigest
from forkvault.core.services import Services


def resolve_node(svc: Services, ref: str) -> str:
    """A branch name, a full ``sha256:…`` id, or an unambiguous hex prefix (≥ 4 chars)."""
    if svc.refs.has_branch(ref):
        return svc.refs.read_branch(ref).head
    if ref.startswith(HASH_PREFIX) and len(ref) == len(HASH_PREFIX) + 64:
        if not svc.store.has(ref):
            raise ObjectMissingError("node not found", context={"object_id": ref})
        return ref
    matches = [m for m in svc.store.find_prefix(ref) if _is_node(svc, m)]
    if len(matches) != 1:
        raise InvalidTargetError(
            "reference is unknown or ambiguous", context={"ref": ref, "matches": len(matches)}
        )
    return matches[0]


def _is_node(svc: Services, oid: str) -> bool:
    """An object is a node iff it re-hashes to its id under the node tag."""
    return digest(TAG_NODE, svc.store.path_of(oid).read_bytes()) == oid


def fork(svc: Services, new_name: str, source_ref: str) -> Branch:
    node_id = resolve_node(svc, source_ref)
    return fork_at(svc, new_name, node_id, baseline_for(svc, source_ref, node_id))


def fork_at(svc: Services, new_name: str, node_id: str, baseline: str) -> Branch:
    """Create ``new_name`` at an already-resolved node (parallel forks pin one checkpoint)."""
    node = svc.node(node_id)
    try:
        branch = Branch(name=new_name, head=node_id, fork_point=node_id, baseline=baseline)
    except ValidationError as exc:
        raise InvalidTargetError(
            "invalid branch name (lowercase a-z, 0-9, '.', '_', '-'; max 63)",
            context={"branch": new_name},
        ) from exc
    with svc.refs.lock(new_name), svc.guard(new_name):
        svc.refs.create_branch(branch)
        _materialize(svc, new_name, node.state)
    svc.bus.emit("branch.forked", {"from_node": node_id, "new_branch": new_name}, branch=new_name)
    return branch


def baseline_for(svc: Services, source_ref: str, node_id: str) -> str:
    """The live baseline if the fork point descends from it; else the source's own baseline."""
    live = svc.refs.read_baseline()
    if is_ancestor(svc.node, live, node_id):
        return live
    if svc.refs.has_branch(source_ref):
        return svc.refs.read_branch(source_ref).baseline
    return root_of(svc.node, node_id)


def _materialize(svc: Services, branch: str, state: StateDigest) -> None:
    svc.layout.workspace(branch).mkdir(parents=True, exist_ok=True)
    for surface in svc.surfaces:
        surface.materialize(branch, surface.root_of(state))


def rollback(svc: Services, branch_name: str, target_ref: str) -> Branch:
    with svc.refs.lock(branch_name), svc.guard(branch_name):
        branch = svc.refs.read_branch(branch_name)
        if branch.status in ("committed", "quarantined"):
            raise BranchStateError(
                "branch cannot be rolled back", context={"status": branch.status}
            )
        target = resolve_node(svc, target_ref)
        if not is_ancestor(svc.node, target, branch.head):
            raise InvalidTargetError(
                "rollback target is not an ancestor of the branch head",
                context={"branch": branch_name},
            )
        target_state = svc.node(target).state
        _materialize(svc, branch_name, target_state)
        updated = svc.refs.update_branch(
            branch.model_copy(update={"head": target}), branch.generation
        )
        head_http = svc.node(branch.head).state.http_root
        discarded = svc.intents.between(target_state.http_root, head_http)
        svc.intents.mark(discarded, "discarded", unless=("flushed",))
    discarded_json: list[JsonValue] = list(discarded)
    svc.bus.emit(
        "branch.rolled_back",
        {"from_node": branch.head, "to_node": target, "discarded_intents": discarded_json},
        branch=branch_name,
    )
    return updated


@dataclass(frozen=True)
class VerifyReport:
    branch: str
    head: str
    expected: StateDigest
    actual: StateDigest
    nodes_checked: int

    @property
    def ok(self) -> bool:
        return self.expected == self.actual


def verify(svc: Services, branch_name: str) -> VerifyReport:
    """Re-hash every reachable object (I-01) and recompute the workspace digest (I-04)."""
    with svc.guard(branch_name):
        branch = svc.refs.read_branch(branch_name)
        count = 0
        for _, node in ancestry(svc.node, branch.head):
            count += 1
            for surface in svc.surfaces:
                surface.verify_objects(surface.root_of(node.state))
            svc.intents.verify(node.state.http_root)
        expected = svc.node(branch.head).state
        roots = {s.name: s.recompute(branch_name) for s in svc.surfaces}
        actual = StateDigest.build(roots["fs"], roots["db"], expected.http_root)
    return VerifyReport(branch_name, branch.head, expected, actual, count)


def log(svc: Services, branch_name: str) -> list[tuple[str, Node]]:
    if not svc.refs.has_branch(branch_name):
        raise BranchNotFoundError("branch not found", context={"branch": branch_name})
    with svc.guard(branch_name):
        return list(ancestry(svc.node, svc.refs.read_branch(branch_name).head))


def diff(svc: Services, a_ref: str, b_ref: str) -> dict[str, DeltaSet]:
    a, b = svc.node(resolve_node(svc, a_ref)), svc.node(resolve_node(svc, b_ref))
    return {s.name: s.diff(s.root_of(a.state), s.root_of(b.state)) for s in svc.surfaces}


def intent_diff(svc: Services, a_ref: str, b_ref: str) -> list[tuple[str, HttpIntent]]:
    """Staged intents present in ``b``'s log but not in ``a``'s (the HTTP part of a diff)."""
    a, b = svc.node(resolve_node(svc, a_ref)), svc.node(resolve_node(svc, b_ref))
    return [
        (i, svc.intents.intent(i))
        for i in svc.intents.between(a.state.http_root, b.state.http_root)
    ]
