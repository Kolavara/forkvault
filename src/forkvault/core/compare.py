"""Cross-branch comparison (ARCHITECTURE §20): one diff over files, DB rows, and staged intents.

``compare(a, b)`` works between any two nodes, related or not. File and row deltas are the
surface diffs ``a → b``. Intent logs are compared as sets of content ids: an intent staged on both
lineages before they diverged has the same id on both (ids include the lineage position), so it
is counted as shared; everything else is reported on the side that staged it.
"""

from __future__ import annotations

from forkvault.core.branch_ops import resolve_node
from forkvault.core.dag import ancestry
from forkvault.core.models.views import Comparison, IntentEntry
from forkvault.core.services import Services


def merge_base(svc: Services, a: str, b: str) -> str | None:
    """Nearest common ancestor on the first-parent chains (``None`` for unrelated nodes)."""
    seen = {node_id for node_id, _ in ancestry(svc.node, a)}
    for node_id, _ in ancestry(svc.node, b):
        if node_id in seen:
            return node_id
    return None


def compare(svc: Services, a_ref: str, b_ref: str) -> Comparison:
    a_id, b_id = resolve_node(svc, a_ref), resolve_node(svc, b_ref)
    a, b = svc.node(a_id), svc.node(b_id)
    fs = svc.surface("fs")
    db = svc.surface("db")
    files = fs.diff(fs.root_of(a.state), fs.root_of(b.state)).fs
    rows = db.diff(db.root_of(a.state), db.root_of(b.state)).db
    log_a = svc.intents.log(a.state.http_root)
    log_b = svc.intents.log(b.state.http_root)
    shared = set(log_a) & set(log_b)

    def entries(log: tuple[str, ...]) -> tuple[IntentEntry, ...]:
        return tuple(
            IntentEntry(intent_id=i, intent=svc.intents.intent(i)) for i in log if i not in shared
        )

    return Comparison(
        from_id=a_id,
        to_id=b_id,
        merge_base=merge_base(svc, a_id, b_id),
        files=files,
        db=rows,
        http_only_in_from=entries(log_a),
        http_only_in_to=entries(log_b),
        http_shared=len(shared),
    )
