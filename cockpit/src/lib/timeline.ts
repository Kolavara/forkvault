// Time-travel timeline: a branch's checkpoints from the root to its head, oldest first.
import type { GraphModel, GraphNode } from "./graph";

export interface Tick {
  id: string;
  seq: number;
  node: GraphNode;
}

export function branchTimeline(graph: GraphModel, head: string | null | undefined): Tick[] {
  const out: Tick[] = [];
  const seen = new Set<string>();
  let cursor = head ? graph.byId.get(head) : undefined;
  while (cursor?.summary && !seen.has(cursor.id)) {
    seen.add(cursor.id);
    out.push({ id: cursor.id, seq: cursor.summary.seq, node: cursor });
    const parent = cursor.summary.parent;
    cursor = parent ? graph.byId.get(parent) : undefined;
  }
  return out.reverse();
}

/** Index of the selected checkpoint on the timeline, or -1 when it is not on this branch. */
export function tickIndex(ticks: readonly Tick[], selected: string | null | undefined): number {
  return selected ? ticks.findIndex((t) => t.id === selected) : -1;
}

/** The next tick to play from `at` (-1 starts at the root). Null at the head. */
export function nextTick(ticks: readonly Tick[], at: number): Tick | null {
  return ticks[at + 1] ?? null;
}
