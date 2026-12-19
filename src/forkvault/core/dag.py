"""DAG traversal: ancestry walks and ancestor tests (no merges in v1)."""

from __future__ import annotations

from collections.abc import Callable, Iterator

from forkvault.core.models import Node

NodeLoader = Callable[[str], Node]


def ancestry(load: NodeLoader, node_id: str) -> Iterator[tuple[str, Node]]:
    """Yield ``(id, node)`` from ``node_id`` back to the root (first-parent chain)."""
    current: str | None = node_id
    while current is not None:
        node = load(current)
        yield current, node
        current = node.parents[0] if node.parents else None


def is_ancestor(load: NodeLoader, ancestor: str, descendant: str) -> bool:
    """True if ``ancestor`` is ``descendant`` or lies on its parent chain."""
    return any(node_id == ancestor for node_id, _ in ancestry(load, descendant))


def root_of(load: NodeLoader, node_id: str) -> str:
    last = node_id
    for last, _ in ancestry(load, node_id):  # noqa: B007 - we want the final id
        pass
    return last
