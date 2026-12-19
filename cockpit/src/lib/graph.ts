// One layout model for both stage engines (2D React Flow and 3D Three.js), computed by Dagre.
import { Graph, layout } from "@dagrejs/dagre";
import type { DagView, NodeSummary } from "../api/types";
import type { Attempt } from "./steps";
import { attemptParent } from "./steps";

export const SIZE = {
  checkpoint: { w: 192, h: 72 },
  root: { w: 148, h: 44 },
  attempt: { w: 192, h: 50 },
} as const;

export type Tone = "committed" | "active" | "staged" | "blocked" | "root";

export interface GraphNode {
  id: string;
  kind: "checkpoint" | "attempt";
  x: number; // center
  y: number; // center
  w: number;
  h: number;
  summary: NodeSummary | null;
  attempt: Attempt | null;
  lane: string;
  committed: boolean;
  heads: string[];
  laneStart: boolean; // first checkpoint of a lane after a fork (labels the column)
  tone: Tone;
}

export interface GraphEdge {
  id: string;
  source: string;
  target: string;
  kind: "lineage" | "attempt";
  tone: "committed" | "main" | "branch" | "blocked";
}

export interface GraphModel {
  nodes: GraphNode[];
  edges: GraphEdge[];
  byId: Map<string, GraphNode>;
  width: number;
  height: number;
}

/** The baseline and all of its ancestors are committed (they are the live world's history). */
export function committedSet(dag: DagView): Set<string> {
  const parent = new Map(dag.nodes.map((n) => [n.node_id, n.parent]));
  const out = new Set<string>();
  let cursor: string | null | undefined = dag.baseline;
  while (cursor && !out.has(cursor)) {
    out.add(cursor);
    cursor = parent.get(cursor);
  }
  return out;
}

function toneOf(n: NodeSummary, committed: boolean): Tone {
  if (n.kind === "root") return committed ? "committed" : "root";
  if (n.alerts.critical > 0 || n.alerts.secrets > 0) return "blocked";
  if (committed) return "committed";
  if (n.intents_added > 0) return "staged";
  return "active";
}

export function attemptId(attempt: Attempt): string {
  return `attempt:${attempt.key}`;
}

/** "TB": time flows down, branches are columns (2D stage). "LR": time flows right (3D vault). */
export type Direction = "TB" | "LR";

export function buildGraph(dag: DagView, attempts: readonly Attempt[], direction: Direction = "TB"): GraphModel {
  const committed = committedSet(dag);
  const heads = new Map<string, string[]>();
  for (const b of dag.branches) heads.set(b.head, [...(heads.get(b.head) ?? []), b.name]);
  const known = new Set(dag.nodes.map((n) => n.node_id));
  const headOf = new Map(dag.branches.map((b) => [b.name, b.head]));

  const g = new Graph<object, { width: number; height: number; x?: number; y?: number }, { weight: number; minlen: number }>();
  const spacing = direction === "TB" ? { nodesep: 28, ranksep: 40 } : { nodesep: 22, ranksep: 56 };
  g.setGraph({ rankdir: direction, ...spacing, marginx: 32, marginy: 32, ranker: "network-simplex" });
  g.setDefaultEdgeLabel(() => ({ weight: 1, minlen: 1 }));

  const nodes: GraphNode[] = [];
  for (const n of dag.nodes) {
    const size = n.kind === "root" ? SIZE.root : SIZE.checkpoint;
    const isCommitted = committed.has(n.node_id);
    nodes.push({
      id: n.node_id, kind: "checkpoint", x: 0, y: 0, w: size.w, h: size.h, summary: n, attempt: null,
      lane: n.branch_at_creation ?? "main", committed: isCommitted, heads: heads.get(n.node_id) ?? [],
      laneStart: false, tone: toneOf(n, isCommitted),
    });
    g.setNode(n.node_id, { width: size.w, height: size.h });
  }

  const laneOf = new Map(nodes.map((n) => [n.id, n.lane]));
  for (const n of nodes) {
    const parent = n.summary?.parent;
    n.laneStart = parent !== null && parent !== undefined && laneOf.get(parent) !== n.lane;
  }
  const edges: GraphEdge[] = [];
  for (const e of dag.edges) {
    if (!known.has(e.parent) || !known.has(e.child)) continue;
    const sameLane = laneOf.get(e.parent) === laneOf.get(e.child);
    g.setEdge(e.parent, e.child, { weight: sameLane ? 8 : 1, minlen: 1 });
    const lane = laneOf.get(e.child) ?? "main";
    const tone = committed.has(e.child) ? "committed" : lane === "main" ? "main" : "branch";
    edges.push({ id: `${e.parent}->${e.child}`, source: e.parent, target: e.child, kind: "lineage", tone });
  }

  for (const a of attempts) {
    const parent = attemptParent(a, dag.nodes, headOf.get(a.branch));
    if (!parent || !known.has(parent)) continue;
    const id = attemptId(a);
    nodes.push({
      id, kind: "attempt", x: 0, y: 0, w: SIZE.attempt.w, h: SIZE.attempt.h, summary: null, attempt: a,
      lane: a.branch, committed: false, heads: [], laneStart: false, tone: "blocked",
    });
    g.setNode(id, { width: SIZE.attempt.w, height: SIZE.attempt.h });
    g.setEdge(parent, id, { weight: 1, minlen: 1 });
    edges.push({ id: `${parent}->${id}`, source: parent, target: id, kind: "attempt", tone: "blocked" });
  }

  layout(g);
  for (const n of nodes) {
    const placed = g.node(n.id);
    n.x = placed.x ?? 0;
    n.y = placed.y ?? 0;
  }
  const label = g.graph() as { width?: number; height?: number };
  return { nodes, edges, byId: new Map(nodes.map((n) => [n.id, n])), width: label.width ?? 0, height: label.height ?? 0 };
}

/** Node ids from `head` back to the root (inclusive). */
export function lineage(dag: DagView, head: string | null | undefined): Set<string> {
  const parent = new Map(dag.nodes.map((n) => [n.node_id, n.parent]));
  const out = new Set<string>();
  let cursor = head ?? null;
  while (cursor && !out.has(cursor)) {
    out.add(cursor);
    cursor = parent.get(cursor) ?? null;
  }
  return out;
}
