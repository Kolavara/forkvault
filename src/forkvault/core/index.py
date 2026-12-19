"""Derived DAG index (I-11): a rebuildable SQLite cache for fast DAG queries.

The index is **never** a source of truth. Nodes come from the CAS, branch records from
``refs/``, node metadata from the ``meta/`` sidecars, and alert counts from the append-only
``runs/*/events.jsonl`` telemetry. ``index.sqlite`` can be deleted at any time; :meth:`rebuild`
recreates it from those sources, and the rebuilt content (:meth:`dump`) is deterministic.

:meth:`sync` is incremental: it indexes nodes reachable from the baseline and branch heads plus
every node with a ``meta/`` sidecar (which includes nodes orphaned by a rollback), and tails the
event files from the byte offset it reached last time.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
from collections.abc import Iterable, Iterator
from decimal import Decimal
from pathlib import Path
from typing import Final

from pydantic import ValidationError

from forkvault.core.clock import format_ts
from forkvault.core.dag import ancestry
from forkvault.core.errors import IntegrityError
from forkvault.core.hashing import HASH_PREFIX, TAG_DELTASET, TAG_NODE, digest
from forkvault.core.models import DeltaSet, Node, NodeMeta, Usage
from forkvault.core.models.views import (
    AlertCounts,
    BranchSummary,
    DagEdge,
    DagView,
    NodeSummary,
)
from forkvault.core.services import Services

INDEX_FILENAME: Final = "index.sqlite"
SCHEMA_VERSION: Final = "1"
_ZERO_USAGE: Final = Usage()
_NODE_PREFIX: Final = b'{"kind":'  # canonical JSON of a Node starts with its first sorted key

_DDL: Final = (
    "CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS nodes(id TEXT PRIMARY KEY, seq INTEGER NOT NULL, "
    "parent TEXT, body TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS alerts(scope TEXT NOT NULL, key TEXT NOT NULL, "
    "warn INTEGER NOT NULL, critical INTEGER NOT NULL, secrets INTEGER NOT NULL, "
    "PRIMARY KEY(scope, key))",
    "CREATE TABLE IF NOT EXISTS event_files(name TEXT PRIMARY KEY, pos INTEGER NOT NULL)",
)
_UPSERT_ALERT: Final = (
    "INSERT INTO alerts(scope, key, warn, critical, secrets) VALUES (?, ?, ?, ?, ?) "
    "ON CONFLICT(scope, key) DO UPDATE SET warn = warn + excluded.warn, "
    "critical = critical + excluded.critical, secrets = secrets + excluded.secrets"
)


class DagIndex:
    def __init__(self, svc: Services) -> None:
        self._svc = svc
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self._svc.layout.state / INDEX_FILENAME

    @contextlib.contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=30)
        try:
            with conn:
                for statement in _DDL:
                    conn.execute(statement)
                conn.execute(
                    "INSERT OR IGNORE INTO meta(key, value) VALUES ('schema', ?)", (SCHEMA_VERSION,)
                )
                yield conn
        finally:
            conn.close()

    # ------------------------------------------------------------------ maintenance
    def sync(self) -> int:
        """Index new nodes and new telemetry; returns the number of nodes added."""
        with self._lock, self._connect() as conn:
            known = {row[0] for row in conn.execute("SELECT id FROM nodes")}
            added = self._add_nodes(conn, self._new_nodes(known))
            self._tail_events(conn)
        return added

    def rebuild(self) -> int:
        """Drop the index and recreate it from the CAS, refs, sidecars, and telemetry."""
        with self._lock:
            self.path.unlink(missing_ok=True)
            with self._connect() as conn:
                added = self._add_nodes(conn, self._all_cas_nodes())
                self._tail_events(conn)
        return added

    def _new_nodes(self, known: set[str]) -> dict[str, Node]:
        svc = self._svc
        starts = [svc.refs.read_baseline(), *(b.head for b in svc.refs.list_branches())]
        if svc.layout.meta.is_dir():
            starts += sorted(HASH_PREFIX + p.stem for p in svc.layout.meta.glob("*.json"))
        found: dict[str, Node] = {}
        for start in starts:
            for node_id, node in ancestry(svc.node, start):
                if node_id in known or node_id in found:
                    break
                found[node_id] = node
        return found

    def _all_cas_nodes(self) -> dict[str, Node]:
        found: dict[str, Node] = {}
        for oid in self._svc.store.iter_ids():
            payload = self._svc.store.path_of(oid).read_bytes()
            if payload.startswith(_NODE_PREFIX) and digest(TAG_NODE, payload) == oid:
                found[oid] = self._svc.node(oid)
        return found

    def _add_nodes(self, conn: sqlite3.Connection, nodes: dict[str, Node]) -> int:
        """Insert parents before children (seq order) so lineage totals can accumulate."""
        for node_id in sorted(nodes, key=lambda n: (nodes[n].seq, n)):
            node = nodes[node_id]
            parent = node.parents[0] if node.parents else None
            summary = self._summarize(node_id, node, self._cumulative(conn, parent))
            conn.execute(
                "INSERT OR REPLACE INTO nodes(id, seq, parent, body) VALUES (?, ?, ?, ?)",
                (node_id, node.seq, parent, summary.model_dump_json()),
            )
        return len(nodes)

    @staticmethod
    def _cumulative(conn: sqlite3.Connection, parent: str | None) -> Decimal:
        if parent is None:
            return Decimal(0)
        row = conn.execute("SELECT body FROM nodes WHERE id = ?", (parent,)).fetchone()
        if row is None:  # parent not indexed (corrupt lineage): totals restart at zero
            return Decimal(0)
        return Decimal(NodeSummary.model_validate_json(row[0]).cumulative_usd)

    def _summarize(self, node_id: str, node: Node, parent_usd: Decimal) -> NodeSummary:
        step = node.step
        meta = self._meta(node_id)
        fs = db = 0
        if step is not None:
            fs = len(self._svc.store.get_model(step.fs_deltas, TAG_DELTASET, DeltaSet).fs)
            db = len(self._svc.store.get_model(step.db_deltas, TAG_DELTASET, DeltaSet).db)
        usage = step.usage if step is not None else None
        return NodeSummary(
            node_id=node_id,
            kind=node.kind,
            parent=node.parents[0] if node.parents else None,
            seq=node.seq,
            state=node.state,
            action_kind=step.action.kind if step else None,
            action_target=step.action.target if step else None,
            outcome=step.outcome if step else None,
            fs_changes=fs,
            db_changes=db,
            intents_added=len(step.intents_added) if step else 0,
            usage=usage if usage is not None else _ZERO_USAGE,
            cumulative_usd=str(parent_usd + Decimal(usage.usd if usage else "0")),
            alerts=AlertCounts(),
            branch_at_creation=meta.branch_at_creation if meta else None,
            created_at=format_ts(meta.created_at) if meta else None,
        )

    def _meta(self, node_id: str) -> NodeMeta | None:
        path = self._svc.layout.meta / f"{node_id.removeprefix(HASH_PREFIX)}.json"
        if not path.is_file():
            return None
        try:
            return NodeMeta.model_validate_json(path.read_bytes())
        except ValidationError as exc:
            raise IntegrityError("corrupt node sidecar", context={"object_id": node_id}) from exc

    # ------------------------------------------------------------------ telemetry tail
    def _tail_events(self, conn: sqlite3.Connection) -> None:
        runs = self._svc.layout.runs
        files = sorted(runs.glob("*/events.jsonl")) if runs.is_dir() else []
        for path in files:
            name = path.parent.name
            row = conn.execute("SELECT pos FROM event_files WHERE name = ?", (name,)).fetchone()
            start = int(row[0]) if row else 0
            with path.open("rb") as handle:
                handle.seek(start)
                data = handle.read()
            complete = data[: data.rfind(b"\n") + 1]  # a half-written last line waits
            for line in complete.splitlines():
                self._count(conn, name, line)
            conn.execute(
                "INSERT OR REPLACE INTO event_files(name, pos) VALUES (?, ?)",
                (name, start + len(complete)),
            )

    @staticmethod
    def _count(conn: sqlite3.Connection, run: str, line: bytes) -> None:
        try:
            event = json.loads(line)
            severity, kind = str(event["severity"]), str(event["type"])
            node_id, branch = event.get("node_id"), event.get("branch")
        except (ValueError, KeyError, TypeError) as exc:
            raise IntegrityError("corrupt telemetry line", context={"run_id": run}) from exc
        warn, critical = int(severity == "warn"), int(severity == "critical")
        secrets = int(kind == "secret.detected")
        if not (warn or critical or secrets):
            return
        for scope, key in (("node", node_id), ("branch", branch)):
            if isinstance(key, str):
                conn.execute(_UPSERT_ALERT, (scope, key, warn, critical, secrets))

    # ------------------------------------------------------------------ queries
    def _alerts(self, conn: sqlite3.Connection, scope: str) -> dict[str, AlertCounts]:
        rows = conn.execute(
            "SELECT key, warn, critical, secrets FROM alerts WHERE scope = ?", (scope,)
        )
        return {k: AlertCounts(warn=w, critical=c, secrets=s) for k, w, c, s in rows}

    def nodes(self, ids: Iterable[str] | None = None) -> list[NodeSummary]:
        """Indexed node summaries ordered by ``(seq, node_id)`` (after a :meth:`sync`)."""
        wanted = None if ids is None else set(ids)
        with self._lock, self._connect() as conn:
            alerts = self._alerts(conn, "node")
            rows = conn.execute("SELECT id, body FROM nodes ORDER BY seq, id").fetchall()
        out = []
        for node_id, body in rows:
            if wanted is not None and node_id not in wanted:
                continue
            summary = NodeSummary.model_validate_json(body)
            out.append(summary.model_copy(update={"alerts": alerts.get(node_id, AlertCounts())}))
        return out

    def summary(self, node_id: str) -> NodeSummary:
        self.sync()
        found = self.nodes([node_id])
        if not found:
            self._svc.node(node_id)  # raises ObjectMissingError / IntegrityError
            self.rebuild()  # a node outside every lineage and sidecar: full CAS scan
            found = self.nodes([node_id])
        return found[0]

    def dag(self) -> DagView:
        self.sync()
        svc = self._svc
        with self._lock, self._connect() as conn:
            branch_alerts = self._alerts(conn, "branch")
        branches = tuple(
            BranchSummary(
                name=b.name,
                head=b.head,
                fork_point=b.fork_point,
                baseline=b.baseline,
                generation=b.generation,
                status=b.status,
                alerts=branch_alerts.get(b.name, AlertCounts()),
            )
            for b in svc.refs.list_branches()
        )
        nodes = tuple(self.nodes())
        edges = tuple(
            DagEdge(parent=n.parent, child=n.node_id) for n in nodes if n.parent is not None
        )
        return DagView(
            baseline=svc.refs.read_baseline(), branches=branches, nodes=nodes, edges=edges
        )

    def dump(self) -> str:
        """Canonical content of the index (nodes + alerts): equal after any rebuild."""
        with self._lock, self._connect() as conn:
            nodes = [json.loads(b) for (b,) in conn.execute("SELECT body FROM nodes ORDER BY id")]
            alerts = conn.execute(
                "SELECT scope, key, warn, critical, secrets FROM alerts ORDER BY scope, key"
            ).fetchall()
        return json.dumps({"nodes": nodes, "alerts": alerts}, sort_keys=True)
