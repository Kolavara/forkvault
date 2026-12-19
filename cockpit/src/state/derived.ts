// Memoized derivations shared by many components (computed once per data change, not per use).
import type { DagView, FvEvent } from "../api/types";
import { buildGraph, type Direction, type GraphModel } from "../lib/graph";
import { indexSteps, type StepIndex } from "../lib/steps";
import { useCockpit } from "./store";

let stepMemo: { events: FvEvent[]; index: StepIndex } | null = null;
const graphMemo: Record<Direction, { dag: DagView; attempts: StepIndex["attempts"]; graph: GraphModel } | null> = { TB: null, LR: null };

export function stepIndexFor(events: FvEvent[]): StepIndex {
  if (stepMemo?.events !== events) stepMemo = { events, index: indexSteps(events) };
  return stepMemo.index;
}

export function graphFor(dag: DagView, attempts: StepIndex["attempts"], direction: Direction = "TB"): GraphModel {
  const memo = graphMemo[direction];
  if (memo?.dag === dag && memo.attempts === attempts) return memo.graph;
  const graph = buildGraph(dag, attempts, direction);
  graphMemo[direction] = { dag, attempts, graph };
  return graph;
}

export function useStepIndex(): StepIndex {
  return stepIndexFor(useCockpit((s) => s.events));
}

export function useGraph(direction: Direction = "TB"): GraphModel | null {
  const dag = useCockpit((s) => s.dag);
  const index = useStepIndex();
  return dag ? graphFor(dag, index.attempts, direction) : null;
}
